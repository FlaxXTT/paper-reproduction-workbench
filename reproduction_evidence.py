"""A locked numeric claim, raw observations, and independently replayed evidence."""

import difflib
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath


MAX_PLAN_BYTES = 512 * 1024
MAX_SAMPLES = 5000
MAX_CODE_BYTES = 48_000
PINNED = ("dataset_sha256", "environment_sha256", "split", "seeds", "command")
METRICS = {"mean", "accuracy", "mae", "rmse"}
IDENTIFIER = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def json_digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return digest(raw)


def sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def numeric(value):
    return type(value) in (int, float) and abs(value) <= 1e150 and math.isfinite(value)


def scalar(value):
    return type(value) in (bool, str) or numeric(value)


def text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def load_plan(path):
    with Path(path).open("rb") as source:
        raw = source.read(MAX_PLAN_BYTES + 1)
    if len(raw) > MAX_PLAN_BYTES:
        raise ValueError("验收计划不能超过 512 KiB。")
    return json.loads(raw)


def validate_plan(plan, paper_sha256):
    if not isinstance(plan, dict) or type(plan.get("version")) is not int or plan["version"] != 1:
        raise ValueError("需要版本为 1 的独立验收计划。")
    if plan.get("paper_sha256") != paper_sha256:
        raise ValueError("验收计划的 paper_sha256 与提交的论文正文不匹配。")
    for key in ("dataset_sha256", "environment_sha256"):
        if not sha256(plan.get(key)):
            raise ValueError(f"验收计划需要锁定 {key}。")
    for key in ("dataset_ref", "environment_ref", "split"):
        if not text(plan.get(key), 500):
            raise ValueError(f"验收计划需要 {key}。")
    seeds, command = plan.get("seeds"), plan.get("command")
    if (not isinstance(seeds, list) or len(seeds) > 50
            or any(type(seed) is not int or not -(2**63) <= seed < 2**63 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("seeds 必须为不重复的整数数组；确定性实验可用空数组。")
    if not isinstance(command, list) or not 1 <= len(command) <= 40 or not all(text(arg, 500) for arg in command):
        raise ValueError("command 必须固定为非空的参数数组。")
    targets = plan.get("targets")
    if not isinstance(targets, list) or not 1 <= len(targets) <= 12:
        raise ValueError("验收计划须有 1–12 个可复验的数值主张。")
    clean = {key: plan[key] for key in ("version", "paper_sha256", "dataset_ref", "environment_ref", *PINNED)}
    clean["targets"] = []
    ids, count = set(), 0
    for row in targets:
        if not isinstance(row, dict):
            raise ValueError("验收目标必须是对象。")
        key, metric = row.get("id"), row.get("metric")
        if not isinstance(key, str) or not IDENTIFIER.fullmatch(key) or key in ids:
            raise ValueError("验收目标 ID 无效或重复。")
        ids.add(key)
        if not isinstance(metric, str) or metric not in METRICS:
            raise ValueError(f"目标 {key} 的计算方式未支持；请提供 mean、accuracy、mae 或 rmse。")
        for field in ("source", "protocol", "tolerance_basis"):
            if not text(row.get(field), 600):
                raise ValueError(f"目标 {key} 需要锁定 {field}。")
        expected, tolerance, replay = row.get("expected"), row.get("tolerance"), row.get("replay_tolerance", 0)
        if not numeric(expected) or not numeric(tolerance) or tolerance < 0 or not numeric(replay) or replay < 0:
            raise ValueError(f"目标 {key} 的预期值或容差无效。")
        if (metric == "accuracy" and not 0 <= expected <= 1) or (metric in {"mae", "rmse"} and expected < 0):
            raise ValueError(f"目标 {key} 的预期值超出指标取值范围。")
        samples = row.get("samples")
        if not isinstance(samples, dict) or not samples or not all(text(sample, 120) for sample in samples):
            raise ValueError(f"目标 {key} 需要锁定不为空的逐样本 ID 及参考值。")
        count += len(samples)
        if count > MAX_SAMPLES:
            raise ValueError("验收计划的目标样本合计不能超过 5000。")
        for value in samples.values():
            valid = numeric(value) or (metric == "mean" and value is None)
            if metric == "accuracy":
                valid = scalar(value) and (not isinstance(value, str) or len(value) <= 200)
            if not valid:
                raise ValueError(f"目标 {key} 的逐样本参考值无效。")
        fields = ("id", "metric", "source", "protocol", "tolerance_basis", "expected", "tolerance", "samples")
        clean["targets"].append({**{field: row[field] for field in fields}, "replay_tolerance": replay})
    return clean


def public_goals(plan):
    return {"targets": [{key: value for key, value in row.items() if key != "samples"} for row in plan["targets"]]}


def execution_plan(plan):
    return {key: plan[key] for key in ("dataset_ref", "environment_ref", *PINNED)}


def evidence_ref(file, *parts):
    return {"file": file, "pointer": "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in parts)}


def valid_reference(directory, reference, allowed_files):
    if not isinstance(reference, dict):
        return False
    file, pointer = reference.get("file"), reference.get("pointer")
    if not isinstance(file, str) or file not in allowed_files or not isinstance(pointer, str) or len(pointer) > 512:
        return False
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        return False
    try:
        value = json.loads((directory / file).read_text(encoding="utf-8"))
        for raw in pointer[1:].split("/"):
            key = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(value, dict):
                value = value[key]
            elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]{0,5}", key):
                value = value[int(key)]
            else:
                return False
    except (OSError, ValueError, KeyError, IndexError):
        return False
    return value is not None and value != "" and value != {} and value != []


def code_snapshot(candidate):
    """Read a bounded, text-only snapshot; never execute or resolve its paths locally."""
    artifacts = candidate.get("artifacts")
    files = artifacts.get("code") if isinstance(artifacts, dict) else None
    if not isinstance(files, dict) or not 1 <= len(files) <= 40:
        return None
    size = 0
    for name, content in files.items():
        if (not text(name, 180) or not text(content, MAX_CODE_BYTES) or "\\" in name or "\x00" in content
                or any(part in ("", ".", "..") for part in name.split("/")) or PurePosixPath(name).is_absolute()
                or any(ord(char) < 32 for char in name)):
            return None
        try:
            size += len(content.encode())
        except UnicodeEncodeError:
            return None
        if size > MAX_CODE_BYTES:
            return None
    return files


def code_changes(before, after):
    if before is None or after is None:
        return None
    names = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    pieces = []
    length = 0
    truncated = False
    for name in names:
        for line in difflib.unified_diff(before.get(name, "").splitlines(keepends=True),
                                         after.get(name, "").splitlines(keepends=True),
                                         fromfile=f"a/{name}" if name in before else "/dev/null",
                                         tofile=f"b/{name}" if name in after else "/dev/null", n=3):
            if length + len(line) > 16_000:
                truncated = True
                break
            pieces.append(line)
            length += len(line)
        if truncated:
            break
    return {"before_sha256": json_digest(before), "after_sha256": json_digest(after), "files": names,
            "diff": "".join(pieces), "truncated": truncated}


def same_label(a, b):
    return type(a) is type(b) and a == b


def metric_value(target, rows):
    """Return a metric only for the full locked sample set."""
    if not isinstance(rows, dict) or set(rows) != set(target["samples"]):
        return None
    if target["metric"] == "accuracy":
        if not all(scalar(value) for value in rows.values()):
            return None
        return sum(same_label(value, target["samples"][key]) for key, value in rows.items()) / len(rows)
    if not all(numeric(value) for value in rows.values()):
        return None
    if target["metric"] == "mean":
        return math.fsum(rows.values()) / len(rows)
    errors = [abs(value - target["samples"][key]) for key, value in rows.items()]
    if target["metric"] == "mae":
        return math.fsum(errors) / len(errors)
    return math.sqrt(math.fsum(value * value for value in errors) / len(errors))


def describe_case(plan, number, candidate, replay, candidate_scope, replay_scope, prior, *, replay_error=None):
    """Use only locally recomputed values, with explicit checks for evidence and freshness."""
    assertions = {}

    def check(id, passed, requirement, evidence, *, observed=None, target=None):
        assertions[id] = {"id": id, "passed": bool(passed), "requirement": requirement, "evidence": evidence}
        if observed is not None:
            assertions[id]["observed"] = observed
        if target is not None:
            assertions[id]["target"] = target

    candidate_file, replay_file = f"candidate-{number}.json", f"replay-{number}.json"

    def provenance(execution, scope, source, file):
        info = execution.get("provenance")
        info = info if isinstance(info, dict) else {}
        id = execution.get("execution_id")
        matching_scope = all(type(execution.get(key)) is type(value) and execution[key] == value for key, value in scope.items())
        check(f"{source}:fresh", matching_scope and text(id, 120) and id not in prior["execution_ids"],
              "Return a new execution ID bound to the coordinator's run, round and execution token.",
              [evidence_ref(file, "execution_id")])
        code = code_snapshot(execution)
        mismatched_pins = [key for key in PINNED if info.get(key) != plan[key]]
        if "seeds" not in mismatched_pins and any(type(seed) is not int for seed in info["seeds"]):
            mismatched_pins.append("seeds")
        check(f"{source}:provenance", not mismatched_pins
              and sha256(info.get("code_sha256")) and text(info.get("code_ref"), 500)
              and code is not None and info["code_sha256"] == json_digest(code)
              and type(info.get("exit_code")) is int and info["exit_code"] == 0
              and text(info.get("log"), 16_000)
              and text(info.get("sandbox_id"), 120)
              and (source != "verifier" or (info.get("clean_environment") is True
                                            and info["sandbox_id"] not in prior["verifier_sandboxes"])),
              "Execute the locked dataset, split, environment, seeds and command; archive the code digest and an actual successful process log.",
              [evidence_ref(file, "provenance")],
              observed={"mismatched_pins": mismatched_pins})
        return info

    primary = provenance(candidate, candidate_scope, "runner", candidate_file)
    independent = provenance(replay, replay_scope, "verifier", replay_file)
    check("verifier:independent_code", bool(primary) and independent.get("code_sha256") == primary.get("code_sha256")
          and independent.get("code_ref") == primary.get("code_ref")
          and independent.get("sandbox_id") != primary.get("sandbox_id")
          and replay.get("execution_id") != candidate.get("execution_id"),
          "Replay the exact candidate code in a separate execution and provide its raw outputs.",
          [evidence_ref(candidate_file, "provenance"), evidence_ref(replay_file, "provenance")],
          observed=replay_error)
    if prior["candidate"] is not None:
        diff = code_changes(code_snapshot(prior["candidate"]), code_snapshot(candidate))
        check("runner:code_change_trace", diff is not None,
              "Archive before/after code snapshots and a locally generated diff, even when the files did not change.",
              [evidence_ref(f"candidate-{number - 1}.json", "artifacts", "code"),
               evidence_ref(candidate_file, "artifacts", "code")], observed=diff)
        prior_ids = prior["issue_ids"]
        acknowledged = candidate.get("addressed_issue_ids")
        check("runner:feedback", not prior_ids or (isinstance(acknowledged, list)
              and all(isinstance(id, str) for id in acknowledged) and set(prior_ids) <= set(acknowledged)),
              "The new execution must reference the previous issue IDs. These acknowledgments do not replace retests.",
              [evidence_ref(f"feedback-{number - 1}.json", "issues"), evidence_ref(candidate_file, "addressed_issue_ids")])

    metrics = candidate.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    candidate_artifacts = candidate.get("artifacts")
    replay_artifacts = replay.get("artifacts")
    result = []
    for target in plan["targets"]:
        key, expected, tolerance = target["id"], target["expected"], target["tolerance"]
        allowed_delta = target["replay_tolerance"]
        values = rows_for(candidate_artifacts, key)
        repeated = rows_for(replay_artifacts, key)
        runner_value, independent_value = metric_value(target, values), metric_value(target, repeated)
        source = [evidence_ref(candidate_file, "artifacts", "rows", key), evidence_ref(replay_file, "artifacts", "rows", key)]
        reported = metrics.get(key)
        missing = sorted(set(target["samples"]) - set(values))
        unexpected = sorted(set(values) - set(target["samples"]))
        mismatch = [
            {"id": sample, "expected": reference, "actual": values[sample]}
            for sample, reference in target["samples"].items()
            if target["metric"] == "mean" and reference is not None and sample in values
            and (not numeric(values[sample]) or values[sample] != reference)
        ]
        check(f"{key}:samples", runner_value is not None and not mismatch,
              "Use the locked sample IDs and known inputs. Do not replace a missing sample with a different observation.",
              source[:1], observed={"missing": missing[:20], "unexpected": unexpected[:20], "wrong": mismatch[:20]}, target=key)
        check(f"{key}:reported", runner_value is not None and numeric(reported)
              and math.isclose(runner_value, reported, rel_tol=1e-12, abs_tol=1e-12),
              "The reported metric must agree with the metric computed locally from the candidate's complete raw rows.",
              [evidence_ref(candidate_file, "metrics", key), *source[:1]],
              observed={"reported": reported if numeric(reported) else None, "recomputed": runner_value}, target=key)
        matching = runner_value is not None and independent_value is not None and all(
            same_label(values[sample], repeated[sample]) if target["metric"] == "accuracy"
            else abs(values[sample] - repeated[sample]) <= allowed_delta
            for sample in target["samples"]
        )
        check(f"{key}:replay", matching,
              "A fresh, independent execution must agree with the candidate at the locked sample IDs and replay tolerance.",
              source, observed={"candidate": runner_value, "independent": independent_value}, target=key)
        delta = abs(independent_value - expected) if independent_value is not None else None
        within = delta is not None and delta <= tolerance and runner_value is not None and abs(runner_value - expected) <= tolerance
        check(f"{key}:tolerance", within, "Both independently recomputed numbers must fall within the locked paper tolerance.",
              source, observed={"expected": expected, "tolerance": tolerance, "independent": independent_value}, target=key)
        result.append({
            "id": key, "expected": expected, "tolerance": tolerance, "actual": independent_value,
            "candidate_actual": runner_value, "reported": reported if numeric(reported) else None,
            "delta": delta, "source": target["source"], "passed": within and all(
                assertions[f"{key}:{kind}"]["passed"] for kind in ("samples", "reported", "replay")
            ),
        })
    passed = all(item["passed"] for item in assertions.values())
    return {"passed": passed, "checks": result, "assertions": assertions,
            "method": "independent_replay", "plan_sha256": json_digest(plan)}


def rows_for(artifacts, target):
    rows = artifacts.get("rows") if isinstance(artifacts, dict) else None
    values = rows.get(target) if isinstance(rows, dict) else None
    return values if isinstance(values, dict) else {}


def numeric_observations(rows):
    if not isinstance(rows, list) or not rows or len(rows) > MAX_SAMPLES or not all(numeric(value) for value in rows):
        return None
    return math.fsum(rows) / len(rows)


def demo_assertions(plan, candidate, run, number, token, previous_ids, previous_issues=()):
    wanted = list(plan["targets"][0]["samples"].values())
    artifacts = candidate.get("artifacts")
    values = artifacts.get("inputs") if isinstance(artifacts, dict) else None
    actual = numeric_observations(values)
    observed_rows = values if actual is not None else []
    missing = list((Counter(wanted) - Counter(observed_rows)).elements())
    extra = list((Counter(observed_rows) - Counter(wanted)).elements())
    metrics = candidate.get("metrics")
    reported = metrics.get("mean") if isinstance(metrics, dict) else None
    id = candidate.get("execution_id")
    assertions = {
        "mean:inputs": {
            "passed": actual is not None and not missing and not extra,
            "requirement": "Use exactly the three paper inputs, preserving their multiplicity.",
            "observed": {"missing": missing, "unexpected": extra, "inputs": values},
        },
        "mean:reported": {
            "passed": actual is not None and numeric(reported) and math.isclose(actual, reported, abs_tol=1e-12),
                   "requirement": "The reported mean must equal the value recomputed from the archived inputs.",
            "observed": {"reported": reported if numeric(reported) else None, "recomputed": actual},
        },
        "mean:tolerance": {
            "passed": actual is not None and abs(actual - plan["targets"][0]["expected"]) <= plan["targets"][0]["tolerance"],
            "requirement": "The recomputed mean must be within the locked paper tolerance.",
            "observed": {"recomputed": actual},
        },
        "runner:fresh": {
            "passed": candidate.get("workspace_id") == run and candidate.get("run_id") == run
            and type(candidate.get("round")) is int and candidate["round"] == number
            and candidate.get("execution_token") == token and text(id, 120) and id not in previous_ids,
            "requirement": "Provide a new execution receipt bound to this round.",
        },
    }
    file = f"candidate-{number}.json"
    refs = {
        "mean:inputs": [evidence_ref(file, "artifacts", "inputs")],
        "mean:reported": [evidence_ref(file, "artifacts", "inputs"), evidence_ref(file, "metrics", "mean")],
        "mean:tolerance": [evidence_ref(file, "artifacts", "inputs")],
        "runner:fresh": [evidence_ref(file, "execution_id")],
    }
    for key, assertion in assertions.items():
        assertion.update(id=key, evidence=refs[key])
    if previous_issues:
        acknowledged = candidate.get("addressed_issue_ids", [])
        assertions["runner:feedback"] = {
            "id": "runner:feedback",
            "requirement": "Apply the previous round's feedback and reference its issue IDs before rerunning.",
            "passed": isinstance(acknowledged, list) and all(isinstance(key, str) for key in acknowledged)
            and set(previous_issues) <= set(acknowledged),
            "evidence": [evidence_ref(file, "addressed_issue_ids"), evidence_ref(f"feedback-{number - 1}.json", "issues")],
        }
    target = plan["targets"][0]
    passed = all(assertion["passed"] for assertion in assertions.values())
    return {"method": "synthetic_recalculation", "plan_sha256": json_digest(plan), "passed": passed,
            "assertions": assertions, "checks": [{
                "id": "mean", "expected": target["expected"], "actual": actual,
                "tolerance": target["tolerance"], "delta": abs(actual - target["expected"]) if actual is not None else None,
                "reported": reported if numeric(reported) else None, "source": target["source"], "passed": passed,
            }]}


def demo_plan(paper_sha256):
    return {
        "version": 1, "paper_sha256": paper_sha256,
        "dataset_ref": "synthetic", "dataset_sha256": json_digest([2, 4, 6]),
        "environment_ref": "built-in Python fixture", "environment_sha256": digest(b"synthetic-python"),
        "split": "all three observations", "seeds": [], "command": ["synthetic-mean"],
        "targets": [{
            "id": "mean", "metric": "mean", "expected": 4, "tolerance": 0.001, "replay_tolerance": 0,
            "protocol": "Arithmetic mean of the three observations.", "source": "Synthetic paper · mean claim",
            "tolerance_basis": "Fixture tolerance.", "samples": {"a": 2, "b": 4, "c": 6},
        }],
    }


def active_findings(directory, role, note, candidate_file, target_ids):
    """Separate blocking findings with resolvable source references from discussion text."""
    flags = note.get("issues", [])
    if not isinstance(flags, list) or len(flags) > 12:
        raise ValueError(f"{role} audit issues must be an array of at most 12 entries.")
    result, missing = [], []
    for flag in flags:
        if not isinstance(flag, dict) or not text(flag.get("finding"), 1000) or not text(flag.get("action"), 1000):
            raise ValueError(f"{role} audit issue has no reproducible finding or action.")
        if not isinstance(flag.get("target_id"), str) or flag["target_id"] not in target_ids or not text(flag.get("location"), 240):
            raise ValueError(f"{role} audit issue must identify a claim ID and an exact location.")
        source, evidence = flag.get("source"), flag.get("evidence")
        row = {"role": role, **{key: flag[key] for key in ("target_id", "finding", "action", "location")},
               "source": source, "evidence": evidence}
        if (valid_reference(directory, source, {"paper.json", "acceptance-plan.json"})
                and valid_reference(directory, evidence, {candidate_file})):
            result.append(row)
        else:
            missing.append(row)
    return result, missing


def preflight_verdict(directory, result, comparison, previous, number):
    """Validate independent review, including a cited retest of earlier model-only issues."""
    if (type(result.get("approved")) is not bool or not isinstance(result.get("feedback"), list)
            or any(not text(item, 2000) for item in result["feedback"]) or len(result["feedback"]) > 20):
        raise ValueError("Final review requires a boolean verdict and a list of actionable feedback strings.")
    allowed = {f"candidate-{number}.json", f"replay-{number}.json", f"comparison-{number}.json"}
    pairs, resolutions = {}, result.get("resolutions", [])
    if isinstance(resolutions, list) and len(resolutions) <= 60:
        for item in resolutions:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                key = item["id"]
                pairs[key] = item if key not in pairs else {}
    retests = []
    for issue in previous:
        key = issue["id"]
        if issue.get("assertion"):
            assertion = comparison["assertions"].get(issue["assertion"], {})
            passed = assertion.get("passed") is True
            evidence = assertion.get("evidence", [])
        else:
            row = pairs.get(key, {})
            evidence = row.get("evidence", [])
            passed = (row.get("resolved") is True and text(row.get("explanation"), 1000)
                      and isinstance(evidence, list) and 1 <= len(evidence) <= 5
                      and all(valid_reference(directory, reference, allowed) for reference in evidence))
        retests.append({"id": key, "finding": issue["finding"], "passed": passed,
                        "evidence": evidence if isinstance(evidence, list) else []})
    return retests


def revisions(comparison, final, previous):
    """Carry executable assertion IDs forward and assign stable IDs to evidence-backed human/model issues."""
    issues = {}
    for assertion in comparison["assertions"].values():
        if not assertion["passed"]:
            key = assertion["id"]
            issues[key] = {"id": key, "assertion": key, "finding": assertion["requirement"],
                           "expected_check": assertion["requirement"], "evidence": assertion["evidence"],
                           "observed": assertion.get("observed")}
    for item in previous:
        retest = next((row for row in final.get("retests", []) if row["id"] == item["id"]), None)
        if retest is None or not retest["passed"]:
            issues.setdefault(item["id"], item)
    for item in final.get("unresolved_findings", []):
        key = "audit:" + json_digest([item["role"], item["target_id"], item["finding"], item["location"]])[:12]
        issues.setdefault(key, {"id": key, "role": item["role"], "finding": item["finding"], "expected_check": item["action"],
                                "location": item["location"], "evidence": [item["source"], item["evidence"]]})
    entries = final.get("feedback", [])
    if not final.get("model_approved") and not entries and not issues:
        entries = ["Provide cited evidence that the locked claim was reproduced."]
    if not final.get("model_approved"):
        for entry in entries:
            key = "review:" + digest(entry.encode())[:12]
            issues.setdefault(key, {"id": key, "finding": entry, "expected_check": entry})
    return list(issues.values())
