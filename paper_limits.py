"""Compile paper-grounded numerical limits and evaluate them on archived observations."""

from reproduction_evidence import evidence_ref, numeric

MEASURES = ("metric", "metric_gap", "sample_count", "minimum_input", "maximum_input")


def compile_limits(response, paper, plan, figures=()):
    rows = response.get("limits")
    targets = {target["id"]: target for target in plan["targets"]}
    if not isinstance(rows, list) or not 1 <= len(rows) <= 48:
        raise ValueError("论文提取须返回 1–48 个可执行 limit。")
    limits = []
    covered = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("limit 必须是对象。")
        claim, measure, quote = (row.get(key) for key in ("target", "measure", "quote"))
        low, high = row.get("min"), row.get("max")
        if (not isinstance(claim, str) or claim not in targets or measure not in MEASURES
                or not isinstance(quote, str) or not quote.strip() or len(quote) > 600 or quote not in paper
                or not (numeric(low) or numeric(high))
                or any(x is not None and not numeric(x) for x in (low, high))
                or (low is not None and high is not None and low > high)):
            raise ValueError("limit 需要有效的目标、测量项、数值边界及论文原文引句。")
        if measure in ("minimum_input", "maximum_input") and targets[claim]["metric"] != "mean":
            raise ValueError("输入极值仅支持 mean 类型目标。")
        if measure == "metric":
            covered.add(claim)
        limits.append({"id": f"limit:{len(limits)+1}", "target": claim, "measure": measure,
                       "min": low, "max": high, "quote": quote})
        if measure == "metric_gap":
            baseline = row.get("baseline")
            if (not isinstance(baseline, str) or baseline not in targets or baseline == claim
                    or targets[baseline]["metric"] != targets[claim]["metric"]):
                raise ValueError("图中差值须引用同指标的另一锁定目标。")
            limits[-1]["baseline"] = baseline
        if row.get("figure") is not None:
            if row["figure"] not in figures or not all(short_text(row.get(k)) for k in ("panel", "why")):
                raise ValueError("图中硬门禁须注明已提交的图、面板及其对主结论的重要性。")
            limits[-1].update({k: row[k] for k in ("figure", "panel", "why")})
    if covered != targets.keys():
        raise ValueError("每个锁定目标至少需要一个指标 limit。")
    return limits


def short_text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 400


def figure_notes(response, figures, limits):
    notes = response.get("figure_notes", [])
    if not isinstance(notes, list) or len(notes) > 64:
        raise ValueError("图中次要项和待证项须为最多 64 条的数组。")
    covered = {rule["figure"] for rule in limits if "figure" in rule}
    clean = []
    for note in notes:
        if (not isinstance(note, dict) or note.get("figure") not in figures
                or note.get("priority") not in ("secondary", "needs_evidence")
                or not all(short_text(note.get(key)) for key in ("panel", "reason"))):
            raise ValueError("图中非门禁项须注明图、面板、分类和依据。")
        clean.append({key: note[key] for key in ("figure", "panel", "priority", "reason")})
        covered.add(note["figure"])
    if covered != set(figures):
        raise ValueError("每张附图都须有硬门禁、次要项或待证项。")
    return clean


def evaluate_limits(limits, comparison, candidate, replay, number):
    checks = {row["id"]: row for row in comparison["checks"]}
    for rule in limits:
        values, evidence = [], []
        claim, measure = rule["target"], rule["measure"]
        for source, execution in (("candidate", candidate), ("replay", replay)):
            if source == "replay" and replay is None:  # synthetic fixture
                continue
            file = f"{source}-{number}.json"
            artifacts = execution.get("artifacts")
            artifacts = artifacts if isinstance(artifacts, dict) else {}
            if replay is None:
                samples = artifacts.get("inputs")
                ref = evidence_ref(file, "artifacts", "inputs")
            else:
                rows = artifacts.get("rows")
                rows = rows.get(claim) if isinstance(rows, dict) else None
                samples = list(rows.values()) if isinstance(rows, dict) else None
                ref = evidence_ref(file, "artifacts", "rows", claim)
            value = None
            if measure in ("metric", "metric_gap"):
                key = "candidate_actual" if source == "candidate" and replay is not None else "actual"
                value = checks[claim].get(key)
                if measure == "metric_gap":
                    baseline = rule["baseline"]
                    other = checks[baseline].get(key)
                    value = value - other if numeric(value) and numeric(other) else None
                    evidence.append(evidence_ref(file, "artifacts", "rows", baseline))
            elif isinstance(samples, list) and samples:
                if measure == "sample_count":
                    value = len(samples)
                elif all(numeric(x) for x in samples):
                    value = min(samples) if measure == "minimum_input" else max(samples)
            values.append(value)
            evidence.append(ref)
        passed = all(numeric(v) and (rule["min"] is None or v >= rule["min"])
                     and (rule["max"] is None or v <= rule["max"]) for v in values)
        comparison["assertions"][rule["id"]] = {
            "id": rule["id"], "passed": passed, "target": claim, "observed": values, "evidence": evidence,
            "requirement": f"{claim} {measure} {rule.get('baseline', '')} in [{rule['min']}, {rule['max']}]; {rule['quote']}"}
        checks[claim]["passed"] = checks[claim]["passed"] and passed
        comparison["passed"] = comparison["passed"] and passed
