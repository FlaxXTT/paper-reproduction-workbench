"""Offline final plates derived from the archived run. The renderer has no vote in CI."""

import base64
import binascii
import csv
import html
import math
import os
import tempfile
from pathlib import Path


def esc(value):
    return html.escape(str(value), quote=True)


def number(value):
    return (
        f"{value:.8g}" if type(value) in (float, int) and math.isfinite(value) else "—"
    )


def raster(value):
    """Accept only bounded, inline raster data. Never follow a path or remote URL."""
    if not isinstance(value, str) or len(value) > 3_000_000:
        return ""
    prefix, _, payload = value.partition(",")
    formats = {
        "data:image/png;base64": b"\x89PNG\r\n\x1a\n",
        "data:image/jpeg;base64": b"\xff\xd8\xff",
        "data:image/webp;base64": b"RIFF",
    }
    if prefix not in formats:
        return ""
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error):
        return ""
    if not raw.startswith(formats[prefix]) or (
        formats[prefix] == b"RIFF" and raw[8:12] != b"WEBP"
    ):
        return ""
    return value


def table(headers, rows):
    return (
        '<div class="scroll"><table><thead><tr>'
        + "".join(f"<th>{esc(h)}</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{esc(v)}</td>" for v in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def pane(label, url, caption):
    body = (
        f'<img src="{url}" alt="{esc(label)}" loading="lazy">'
        if url
        else "<p>未提供可核验图像</p>"
    )
    return f"<figure><figcaption>{esc(label)}</figcaption>{body}<small>{esc(caption)}</small></figure>"


def indexed_artifacts(execution, field):
    artifacts = execution.get("artifacts") if isinstance(execution, dict) else None
    rows = artifacts.get(field) if isinstance(artifacts, dict) else None
    return rows if isinstance(rows, list) else []


def plate_inventory(paper, candidate, replay):
    originals = [
        f.get("file") or f.get("id")
        for f in paper.get("figures", [])
        if isinstance(f, dict)
    ]
    originals += [
        t["file"]
        for t in paper.get("materials", [])
        if t["file"].lower().endswith((".csv", ".tsv"))
    ]
    outputs = []
    for role, execution in (("candidate", candidate), ("replay", replay)):
        for kind in ("figures", "tables"):
            for index, item in enumerate(indexed_artifacts(execution, kind)[:32]):
                if not isinstance(item, dict):
                    continue
                if kind == "figures" and not raster(item.get("image_data_url")):
                    continue
                if kind == "tables" and not valid_table(item):
                    continue
                outputs.append(
                    {
                        "role": role,
                        "kind": kind,
                        "index": index,
                        "target": str(item.get("target", ""))[:100],
                        "caption": str(item.get("caption", ""))[:300],
                    }
                )
    return {"originals": [n for n in originals if n], "outputs": outputs}


def valid_table(item):
    headers, rows = item.get("columns"), item.get("rows")
    return (
        isinstance(headers, list)
        and 0 < len(headers) <= 40
        and all(isinstance(h, str) for h in headers)
        and isinstance(rows, list)
        and len(rows) <= 5000
        and all(
            isinstance(r, list)
            and len(r) == len(headers)
            and all(v is None or isinstance(v, (int, float, str, bool)) for v in r)
            for r in rows
        )
    )


def validate_pairs(pairs, inventory):
    if not isinstance(pairs, list) or len(pairs) > 64:
        raise ValueError("At most 64 archived pairs are supported")
    known = {(o["role"], o["kind"], o["index"]) for o in inventory["outputs"]}
    seen = set()
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) - {
            "original",
            "role",
            "kind",
            "index",
            "panel",
            "match",
            "difference",
            "basis",
        }:
            raise ValueError("Invalid comparison fields")
        if (
            not isinstance(pair.get("original"), str)
            or pair["original"] not in inventory["originals"]
            or type(pair.get("index")) is not int
            or not isinstance(pair.get("role"), str)
            or not isinstance(pair.get("kind"), str)
            or (pair["role"], pair["kind"], pair["index"]) not in known
        ):
            raise ValueError("Pair must reference archived evidence from this run")
        if any(
            not isinstance(pair.get(k, ""), str) or len(pair.get(k, "")) > 1200
            for k in ("panel", "match", "difference", "basis")
        ):
            raise ValueError("Comparison annotations must be bounded text")
        key = (pair["original"], pair.get("panel", ""))
        if key in seen:
            raise ValueError("Duplicate original panel")
        seen.add(key)


def explicit_plate(pair, original, report, replay):
    output = indexed_artifacts(
        replay if pair["role"] == "replay" else report["candidate"], pair["kind"]
    )[pair["index"]]
    label = "独立复跑" if pair["role"] == "replay" else "候选运行"
    rendered = (
        pane(label, raster(output.get("image_data_url")), output.get("caption", ""))
        if pair["kind"] == "figures"
        else "<figure><figcaption>"
        + label
        + "</figcaption>"
        + table(output["columns"], output["rows"])
        + "</figure>"
    )
    notes = "".join(
        f"<p><b>{name}</b>　{esc(pair[key])}</p>"
        for key, name in (
            ("match", "一致"),
            ("difference", "差异"),
            ("basis", "归因依据"),
        )
        if pair.get(key)
    )
    return (
        f"<h3>{esc(pair['original'])} {esc(pair.get('panel', ''))}</h3><div class='pair'>"
        + original
        + rendered
        + "</div><small>揭盲后配对 · "
        + esc(pair["role"] + "." + pair["kind"] + "[" + str(pair["index"]) + "]")
        + "</small>"
        + notes
    )


def build_html(paper, plan, report, replay, directory, pairs=()):
    checks = report["comparison"].get("checks", [])
    title = esc(paper.get("title") or "论文复现")
    passed = report["status"] == "passed"
    status_label = {
        "passed": "通过",
        "needs_review": "待复核",
        "error": "技术失败",
    }.get(report["status"], "未完成")
    parts = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">",
        f"<title>{title} · 复现对照</title><style>",
        "*{box-sizing:border-box}body{max-width:1120px;margin:auto;padding:24px;background:#f5f5ef;color:#183a3c;font:16px/1.6 system-ui,sans-serif}h1{font:700 clamp(30px,5vw,52px)/1.2 Georgia,serif}section,details{margin:18px 0;padding:16px;background:white;border:1px solid #ced6cf;border-radius:8px}summary{cursor:pointer;font-weight:650}.pair{display:grid;grid-template-columns:1fr 1fr;gap:16px}.scroll,pre{overflow:auto}table{border-collapse:collapse;min-width:420px;width:100%}td,th{border-bottom:1px solid #d9ddda;padding:6px;text-align:left}figure{margin:0}img{width:100%;object-fit:contain}small{color:#516564}pre{background:#183a3c;color:white;padding:12px}mark{background:#f1debc;padding:4px 9px}.bar{fill:#127567}.ref{fill:#777b82}@media(max-width:640px){.pair{grid-template-columns:1fr}body{padding:12px}}</style>",
        f"<main><h1>{title}</h1><mark>{status_label}</mark>　{esc(report['mode'])} · 第 {esc(report['round'])} 轮",
        "<section><h2>结果对照</h2>",
        table(
            ["主张", "论文目标", "候选复算", "独立复跑", "复跑 − 目标", "容差", "验收"],
            [
                [
                    c["id"],
                    number(c.get("expected")),
                    number(
                        c.get(
                            "candidate_actual",
                            c.get("actual") if report["mode"] == "demo" else None,
                        )
                    ),
                    number(c.get("actual"))
                    if report["mode"] != "demo"
                    else "—（合成演示）",
                    number(c["actual"] - c["expected"])
                    if report["mode"] != "demo"
                    and type(c.get("actual")) in (float, int)
                    and type(c.get("expected")) in (float, int)
                    else "—",
                    number(c.get("tolerance")),
                    "通过" if c.get("passed") else "未通过",
                ]
                for c in checks
            ],
        ),
    ]
    # Plot a shared zero-based signed scale within each claim. Do not mix units across claims.
    for c in checks:
        values = [
            ("目标", c.get("expected")),
            (
                "候选",
                c.get(
                    "candidate_actual",
                    c.get("actual") if report["mode"] == "demo" else None,
                ),
            ),
        ]
        if report["mode"] != "demo":
            values.append(("独立", c.get("actual")))
        valid = [
            (k, v) for k, v in values if type(v) in (int, float) and math.isfinite(v)
        ]
        if not valid:
            continue
        lo = min(0, *[v for _, v in valid])
        hi = max(0, *[v for _, v in valid])

        def point(v):
            return 62 + 260 * (v - lo) / (hi - lo or 1)

        parts.append(
            f'<details open><summary>{esc(c["id"])}</summary><svg viewBox="0 0 440 {len(valid) * 27 + 5}" role="img" aria-label="同一主张的数值对照" style="max-width:500px;width:100%">'
        )
        for i, (label, v) in enumerate(valid):
            y = 27 * i + 2
            parts.append(
                f'<text x="0" y="{y + 14}">{label}</text><rect class="{"ref" if i == 0 else "bar"}" x="{min(point(0), point(v)):.3f}" y="{y}" width="{abs(point(v) - point(0)):.3f}" height="16"/><text x="335" y="{y + 14}">{number(v)}</text>'
            )
        parts.append(
            f"</svg><p><small>{esc(c.get('source', ''))}</small></p></details>"
        )
    parts.append("</section>")
    if report.get("failed_stages"):
        parts.append(
            "<p>未完成的执行步骤 · " + esc(", ".join(report["failed_stages"])) + "</p>"
        )
    targets = {t["id"]: t for t in plan["targets"]}

    def artifacts(execution):
        value = execution.get("artifacts") if isinstance(execution, dict) else None
        return value if isinstance(value, dict) else {}

    attachments = []
    for origin, execution in [
        ("独立复跑", replay),
        ("候选运行", report.get("candidate", {})),
    ]:
        supplied = artifacts(execution).get("figures", [])
        if isinstance(supplied, list):
            attachments.extend(
                (origin, f)
                for f in supplied[:32]
                if isinstance(f, dict) and raster(f.get("image_data_url"))
            )
    used = set()
    parts.append("<section><h2>图版对照</h2>")
    originals = paper.get("figures", [])
    if not originals and not attachments:
        parts.append("<p>未提交独立图版；上方对照图由验收记录生成。</p>")
    for f in originals:
        if not isinstance(f, dict):
            continue
        name = f.get("file") or f.get("id") or f.get("page", "原图")
        selected = [pair for pair in pairs if pair["original"] == name]
        if selected:
            for pair in selected:
                parts.append(
                    explicit_plate(
                        pair,
                        pane(
                            "原文",
                            raster(f.get("image_data_url")),
                            f.get("description", ""),
                        ),
                        report,
                        replay,
                    )
                )
                used.update(
                    i
                    for i, (label, img) in enumerate(attachments)
                    if img
                    is indexed_artifacts(
                        replay if pair["role"] == "replay" else report["candidate"],
                        pair["kind"],
                    )[pair["index"]]
                )
            continue
        rules = [r for r in report.get("limits", []) if r.get("figure") == name]
        panels = list(dict.fromkeys((r["target"], r.get("panel", "")) for r in rules))
        for target, panel in panels or [(None, "")]:
            matches = [
                (i, label, img)
                for i, (label, img) in enumerate(attachments)
                if target
                and img.get("target") == target
                and img.get("panel", "") == panel
            ]
            parts.append(f'<h3>{esc(name)} {esc(panel)}</h3><div class="pair">')
            parts.append(
                pane(
                    "原文",
                    raster(f.get("image_data_url")),
                    f.get("description", f.get("captions", "")),
                )
            )
            # A claim/panel binding must identify one original and one output per execution.
            sources = {
                r.get("figure")
                for r in report.get("limits", [])
                if r.get("target") == target and r.get("panel", "") == panel
            }
            best = [m for m in matches if m[1] == matches[0][1]] if matches else []
            if len(best) == 1 and len(sources) == 1:
                i, label, img = best[0]
                used.add(i)
                parts.append(
                    pane(label, raster(img["image_data_url"]), img.get("caption", ""))
                )
            else:
                parts.append(pane("复现", "", "缺少唯一的目标、面板与运行图像对应关系"))
            parts.append("</div>")
            if rules:
                assertions = report["comparison"]["assertions"]
                parts.append(
                    table(
                        ["本图验收依据", "复算结论"],
                        [
                            [
                                r.get("quote", ""),
                                "通过"
                                if assertions.get(r["id"], {}).get("passed")
                                else "未通过",
                            ]
                            for r in rules
                            if (r["target"], r.get("panel", "")) == (target, panel)
                        ],
                    )
                )
            if len(best) == 1 and len(sources) == 1:
                explanation = best[0][2]
                for key, label in [
                    ("method", "复现方法"),
                    ("difference", "运行方观察"),
                    ("cause_evidence", "原因与证据"),
                ]:
                    if isinstance(explanation.get(key), str):
                        parts.append(
                            f"<p><b>{label}</b>　{esc(explanation[key][:1600])}</p>"
                        )

    for i, (label, img) in enumerate(attachments):
        if i not in used:
            parts.append(
                pane(
                    label + " · 单列图像",
                    raster(img["image_data_url"]),
                    img.get("caption", ""),
                )
            )
    parts.append("</section><section><h2>方法与代码</h2>")
    for t in targets.values():
        parts.append(
            f"<details><summary>{esc(t['id'])} · {esc(t.get('metric', ''))}</summary><p>{esc(t.get('protocol', ''))}</p><small>{esc(t.get('source', ''))}</small></details>"
        )
    protocol = [
        (key, plan[key])
        for key in ("dataset_ref", "environment_ref", "split", "seeds", "command")
        if key in plan
    ]
    if protocol:
        parts.append(
            "<details><summary>锁定的执行条件</summary>"
            + table(["字段", "值"], protocol)
            + "</details>"
        )
    code = artifacts(report.get("candidate")).get("code", {})
    if isinstance(code, dict):
        for filename, source in code.items():
            if isinstance(source, str):
                parts.append(
                    f"<details><summary>{esc(filename)}</summary><pre>{esc(source)}</pre></details>"
                )
    for key, t in targets.items():
        samples = t.get("samples", {})

        def observed(execution):
            rows = artifacts(execution).get("rows")
            values = rows.get(key) if isinstance(rows, dict) else None
            return values if isinstance(values, dict) else {}

        candidate_rows, replay_rows = (
            observed(report.get("candidate")),
            observed(replay),
        )
        if candidate_rows or replay_rows:
            parts.append(f"<details><summary>{esc(key)} · 逐样本对照</summary>")
            parts.append(
                table(
                    ["样本", "锁定参考", "候选实测", "独立实测"],
                    [
                        [
                            i,
                            samples.get(i) if samples.get(i) is not None else "—",
                            candidate_rows.get(i, "—"),
                            replay_rows.get(i, "—"),
                        ]
                        for i in sorted(
                            set(samples) | set(candidate_rows) | set(replay_rows)
                        )
                    ],
                )
            )
            parts.append("</details>")
    for item in paper.get("materials", []):
        name = item.get("file", "")
        if Path(name).name != name or not name.lower().endswith((".csv", ".tsv")):
            continue
        p = directory / "materials" / name
        if p.is_file():
            with p.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.reader(
                    stream, delimiter="\t" if name.lower().endswith(".tsv") else ","
                )
                original = table(next(reader, []), reader)
                selected = [pair for pair in pairs if pair["original"] == name]
                if selected:
                    for pair in selected:
                        parts.append(
                            explicit_plate(
                                pair,
                                "<figure><figcaption>原文数据表</figcaption>"
                                + original
                                + "</figure>",
                                report,
                                replay,
                            )
                        )
                else:
                    parts.append(
                        f"<details><summary>原文数据表 · {esc(name)}</summary>"
                        + original
                        + "</details>"
                    )
    parts.append("</section><section><h2>证据与差异</h2>")
    for turn in report["rounds"]:
        failures = [
            (k, a.get("requirement", ""))
            for k, a in turn["comparison"].get("assertions", {}).items()
            if not a.get("passed")
        ]
        parts.append(
            f"<details><summary>第 {turn['round']} 轮 · {len(failures)} 项断言未通过</summary>"
        )
        parts.append(
            table(["断言", "未满足的要求"], failures)
            if failures
            else "<p>该轮断言均通过。</p>"
        )
        parts.append("</details>")
    for issue in report.get("adversarial_actions", []):
        parts.append(f"<p>{esc(issue.get('finding', issue.get('id', '')))}</p>")
    stop = report.get("ci_stop", {})
    if stop.get("cause"):
        parts.append(f"<p>诊断意见 · {esc(stop['cause'])}</p>")
    if not passed:
        parts.append("<p>尚未通过验收。偏差的成因须由受控试验或作者材料验证。</p>")
    parts.append("</section></main></html>")
    return "".join(parts)


def write_html(directory, paper, plan, report, replay, pairs=()):
    content = build_html(paper, plan, report, replay, directory, pairs)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, delete=False
    ) as out:
        temp = Path(out.name)
        try:
            out.write(content)
        except BaseException:
            out.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, directory / "report.html")
    finally:
        temp.unlink(missing_ok=True)
