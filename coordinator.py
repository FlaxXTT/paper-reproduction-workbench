"""Loopback job coordinator shared by the desktop and n8n workflows."""

from portable_runtime import exclusive_lock
from visual_report import write_html
import base64
import concurrent.futures
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import closing, contextmanager
from adversarial_review import ROLES as ADVERSARIAL_ROLES, findings as skeptical_findings, select_actionable
from agent_routes import bridge_url, call_bridge, call_cli, configured, validate_native
from blind_paper import blind_execution_plan, blind_targets, methods_view, safe_repairs
from live_adapters import MODELS, ask, model_config, model_instructions, parse, search, web_search
from paper_limits import compile_limits, evaluate_limits, figure_notes, short_text
from paper_materials import DEMO_SOURCE, decode_files, normalize
from reproduction_evidence import (
    active_findings, code_snapshot, demo_assertions, demo_plan, describe_case, digest, evidence_ref,
    execution_plan, json_digest, numeric_observations, preflight_verdict, public_goals, revisions, validate_plan,
)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state" / "coordinator"
AUDITORS = ("method", "experiment", "result")
ROLES = ("parse", "search", "goals", "runner", "verifier", *AUDITORS, *ADVERSARIAL_ROLES, "judge", "final")
MAX_BYTES = 16 * 1024 * 1024
MAX_POLLS = 1200
POOL = concurrent.futures.ThreadPoolExecutor(max_workers=12)
LOCK = threading.RLock()
PENDING = {}
WORKSPACE_PROMPTS = None
WORKSPACE_SKILLS = {}
AGENT_ROUTES = {}
REVIEW_ROLES = {*AUDITORS, *ADVERSARIAL_ROLES, "judge", "final"}
MASKED_RUNNER_INSTRUCTIONS = (
    "Implement only the supplied methodology and locked execution protocol. The original paper, abstract, results, "
    "target values and reviewer messages are withheld. Do not fetch the paper, search for its results or use prior "
    "outside knowledge as an expected target. Execute the experiment and archive the real code, process log and raw "
    "observations. Optional artifacts.figures may include data-only PNG/JPEG/WebP image_data_url, opaque target, panel and caption. Never copy original figures. Use the opaque claim IDs provided in goals for metrics and artifacts.rows. On a rerun, use only "
    "the result-blind repair instructions and this run's own implementation history."
)


@contextmanager
def connect():
    with closing(sqlite3.connect(STATE / "jobs.sqlite3", timeout=20)) as connection, connection:
        yield connection


def initialize(*, recover_interrupted=True):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            run TEXT, round INTEGER, role TEXT, status TEXT, result TEXT,
            PRIMARY KEY (run, round, role))""")
        if recover_interrupted:
            db.execute("UPDATE jobs SET status='error', result=? WHERE status='running'",
                       (json.dumps({"error": "Coordinator restarted"}),))


def load(run, name):
    return json.loads((STATE / run / name).read_text(encoding="utf-8"))


def save(run, name, value):
    path = STATE / run / name
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as output:
            temp = Path(output.name)
            json.dump(value, output, ensure_ascii=False, indent=2)
        temp.replace(path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def demo(role, data):
    if role == "final" and data.get("phase") == "ci_diagnosis":
        first = data["failed_rounds"][-1]["failures"][0]["id"]
        return {"cause": f"连续两轮 CI 失败，本轮仍有断言 {first} 未通过。",
                "next_check": "核对失败断言对应的输入与复算记录。"}
    if role == "parse":
        return {"title": "Synthetic Mean Reproduction",
                "markdown": "# Synthetic Mean Reproduction\nMean of [2, 4, 6] is 4.",
                "figures": [{"id": "fig-1", "page": 1, "description": "Three toy inputs and mean"}]}
    if role == "search":
        return {"repositories": [], "notes": "Synthetic fixture has no external repositories"}
    if role == "goals":
        return {"limits": [{"target": "mean", "measure": "metric", "min": 4, "max": 4,
                            "quote": "Mean of [2, 4, 6] is 4."}]}
    if role == "runner":
        time.sleep(0.35)
        previous = data.get("previous_execution") or {}
        values = previous.get("inputs", [2, 4])
        feedback = data.get("feedback") or {}
        operations = feedback.get("input_changes") or {}
        if operations:
            values = list(values)
            for value in operations["remove"]:
                if value in values:
                    values.remove(value)
            values.extend(operations["add"])
        return {"metrics": {"mean": numeric_observations(values)},
                "artifacts": {"inputs": values, "execution": "locally evaluated synthetic statistic"},
                "workspace_id": data["workspace_id"], "run_id": data["run_id"], "round": data["round"],
                "execution_token": data["execution_token"], "execution_id": uuid.uuid4().hex,
                "addressed_issue_ids": [issue["id"] for issue in feedback.get("issues", [])]}
    if role in AUDITORS:
        time.sleep(0.25)
        candidate = data["candidate"]
        observations = data.get("comparison")
        if observations is None:
            observations = demo_assertions(
                demo_plan(None), candidate, data.get("run_id"), data.get("round"), candidate.get("execution_token"), [],
            )
        flags = observations["assertions"]
        rows = flags["mean:inputs"]["observed"]
        findings = []
        if rows["missing"]:
            findings.append(f"Missing locked input values: {rows['missing']}.")
        if rows["unexpected"]:
            findings.append(f"Unexpected input values: {rows['unexpected']}.")
        if not flags["mean:reported"]["passed"]:
            findings.append("The reported mean disagrees with the archived inputs or cannot be recomputed.")
        return {"role": role, "findings": findings, "citations": ["acceptance-plan.json", "candidate.artifacts.inputs"]}
    if role == "judge":
        fixes = sorted({finding for note in data["opinions"] for finding in note["findings"]})
        return {"changes": fixes, "citations": ["page 1", "candidate.artifacts.inputs"]}
    if role == "skeptic":
        return {"observations": [{
            "finding": "The implementation's input manifest format is not identical to the style of the paper.",
            "location": "archived inputs",
            "source": evidence_ref("paper.json", "markdown"),
            "evidence": evidence_ref(f"candidate-{data['round']}.json", "artifacts", "inputs"),
        }]}
    if role == "triage":
        return {"decisions": [{"id": item["id"], "verdict": "dismiss",
                               "reason": "Formatting does not change the observations or the result."}
                              for item in data["skeptical_observations"]]}
    if role == "final":
        # The fixture has no independent language model. Corrections come from the failed assertions.
        return {"approved": data["comparison"]["passed"], "feedback": []}


def endpoint(role):
    url = os.environ.get("PAPER_" + role.upper() + "_URL", "")
    target = urllib.parse.urlsplit(url)
    if not target.hostname or target.username or target.password or (
        target.scheme != "https" and not (
            target.scheme == "http" and target.hostname in {"127.0.0.1", "localhost", "::1"}
        )
    ):
        raise ValueError("Configure PAPER_" + role.upper() + "_URL as HTTPS or loopback HTTP")
    return url


def verifier_endpoint():
    runner = bridge_url("runner") if configured("runner", AGENT_ROUTES)["provider"] == "bridge" else endpoint("runner")
    verifier = endpoint("verifier")
    def origin(url):
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        if host in ("localhost", "::1"):
            host = "127.0.0.1"
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)
    if origin(runner) == origin(verifier):
        raise ValueError("PAPER_VERIFIER_URL must be served by a separate replay service on a different host or port.")
    return verifier


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def invoke(role, data, mode):
    if (role in REVIEW_ROLES and data.get("round", 1) > 1 and "previous_review" not in data
            and data.get("phase") != "ci_diagnosis"):
        previous = comparisons_previous(data["run_id"], data["round"])
        data = {**data, "prior_conclusions": compact_issues(previous["issues"])}
    if mode == "demo":
        return demo(role, data)
    if mode != "live":
        raise ValueError("Unsupported execution mode")
    opener = urllib.request.build_opener(NoRedirect())
    skills = WORKSPACE_SKILLS.get(role, ())
    route = configured(role, AGENT_ROUTES)
    if route["provider"] != "api":
        instructions = (MASKED_RUNNER_INSTRUCTIONS if role == "runner" and data.get("input_visibility") == "methods_only"
                        else model_instructions(role, data, WORKSPACE_PROMPTS, skills))
        if role == "search":
            instructions += "\nUse live web retrieval and return {repositories:[{url,evidence_url,relationship,reason}]}."
        previous = None
        if role == "runner" and data["round"] > 1:
            previous = load(data["run_id"], f"agent-session-runner-{data['round'] - 1}.json")["session_id"]
        if route["provider"] == "bridge":
            result, session_id = call_bridge(role, route, instructions, data, opener, previous)
        else:
            result, session_id = call_cli(role, route, instructions, data)
        archive_agent_session(role, route, data, session_id)
        return result
    if not os.environ.get("PAPER_" + role.upper() + "_URL"):
        if role == "parse":
            return parse(data)
        if role == "search":
            if route["model"] or os.environ.get("PAPER_SEARCH_MODEL"):
                return web_search(data, opener, WORKSPACE_PROMPTS, skills, model_override=route["model"])
            return search(data, opener)
        if role in MODELS:
            return ask(role, data, opener, WORKSPACE_PROMPTS, skills, model_override=route["model"])
    url = endpoint(role)
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("PAPER_" + role.upper() + "_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    if role == "runner" and data.get("input_visibility") == "methods_only":
        data = {**data, "instructions": MASKED_RUNNER_INSTRUCTIONS}
    elif role in REVIEW_ROLES or (WORKSPACE_PROMPTS is not None and role != "verifier"):
        data = {**data, "instructions": model_instructions(role, data, WORKSPACE_PROMPTS, skills)}
    if role == "runner" and (model := route["model"] or os.environ.get("PAPER_RUNNER_MODEL")):
        data = {**data, "model": model}
    if role in REVIEW_ROLES:
        data = {**data, "context": {"mode": "fresh", "request_id": uuid.uuid4().hex}}
    request = urllib.request.Request(url, json.dumps(data).encode(), headers, method="POST")
    with opener.open(request, timeout=900 if role in ("runner", "verifier") else 120) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Adapter response exceeded the size limit")
    result = json.loads(raw, parse_constant=reject_nonfinite)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object from " + role)
    return result


def reject_nonfinite(value):
    raise ValueError(f"Non-finite number in adapter response: {value}")


def archive_agent_session(role, route, data, session_id):
    run, attempt = data["run_id"], data["round"]
    with LOCK:
        if role != "runner":
            for path in (STATE / run).glob("agent-session-*.json"):
                if load(run, path.name).get("session_id") == session_id:
                    raise ValueError("审阅 Agent 重用了已有会话，拒绝结果。")
        name = f"agent-session-{role}-{attempt}" + ("" if role == "runner" else f"-{uuid.uuid4().hex}")
        save(run, name + ".json", {"provider": route["provider"], "session_id": session_id})


def job(run, attempt, role):
    with connect() as db:
        row = db.execute("SELECT status,result FROM jobs WHERE run=? AND round=? AND role=?",
                         (run, attempt, role)).fetchone()
    return row and (row[0], json.loads(row[1]) if row[1] else None)


def execute_job(run, attempt, role, task):
    try:
        value = task()
        if not isinstance(value, dict):
            raise ValueError("Job did not return an object")
        status = "done"
    except Exception as exc:
        status, value = "error", {"error": type(exc).__name__, "message": str(exc)[:500]}
    with connect() as db:
        db.execute("UPDATE jobs SET status=?,result=? WHERE run=? AND round=? AND role=?",
                   (status, json.dumps(value), run, attempt, role))
    return status, value


def submit(run, attempt, role, task):
    key = (run, attempt, role)
    with LOCK:
        if job(*key) is None:
            with connect() as db:
                db.execute("INSERT INTO jobs VALUES (?,?,?,'running',NULL)", key)
            future = POOL.submit(execute_job, *key, task)
            PENDING[key] = future
            future.add_done_callback(lambda completed: forget(key, completed))
    return {"accepted": True, "role": role, "run_id": run, "round": attempt}


def forget(key, future):
    with LOCK:
        if PENDING.get(key) is future:
            PENDING.pop(key)


def finished(run, attempt, role):
    value = job(run, attempt, role)
    if value is None or value[0] != "done":
        raise ValueError("Required job has not completed: " + role)
    return value[1]


def audit_note(role, data, mode):
    note = invoke(role, data, mode)
    for key in ("findings", "citations"):
        items = note.get(key)
        if not isinstance(items, list) or len(items) > 24 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 2000 for item in items
        ):
            raise ValueError("Audit requires lists of findings and citations")
    if mode == "live" and "candidate" in data and not isinstance(note.get("issues"), list):
        raise ValueError("Candidate audit must explicitly return its structured blocking issues (or an empty issues list).")
    return {"findings": note["findings"], "citations": note["citations"], "issues": note.get("issues", [])}


def intake(data, material_files=None):
    mode = data.get("mode", "demo")
    profile = data.get("profile", "default")
    if mode not in {"demo", "live"}:
        raise ValueError("Unsupported execution mode")
    if profile not in {"default", "desktop"}:
        raise ValueError("Unsupported execution profile")
    if "materials" in data:
        material_files = decode_files(data["materials"])
    if mode == "demo" and profile == "desktop":
        material_files = [("demo-paper.md", DEMO_SOURCE)]
    structured = material_files is not None
    if profile == "desktop" and not structured:
        raise ValueError("请提交 Markdown 或 LaTeX 正文和配套材料。")
    paper = normalize(material_files) if structured else None
    if not structured:
        pdf = base64.b64decode(data.get("pdf_base64", ""), validate=True) if mode == "live" else (ROOT / "demo-paper.pdf").read_bytes()
        if len(pdf) > 10 * 1024 * 1024 or not pdf.startswith(b"%PDF-"):
            raise ValueError("Expected a PDF no larger than 10 MiB")
    primary = next(raw for name, raw in material_files if name == paper["primary_file"]) if structured else pdf
    paper_sha256 = digest(primary)
    masked = mode == "live"
    if mode == "live":
        if os.environ.get("PAPER_ENABLE_LIVE") != "1":
            raise ValueError("Live mode is disabled")
        if not structured:
            raise ValueError("盲态复现请提供 Markdown/LaTeX 正文；旧 PDF 入口只支持合成演示。")
        supplied = data.get("acceptance_plan")
        if supplied is None:
            raise ValueError("真实验收须提交独立编写的验收计划。")
        if isinstance(supplied, dict) and supplied.get("paper_sha256") != paper_sha256:
            name = paper["primary_file"] if structured else "paper.pdf"
            raise ValueError(f"验收计划须绑定主文档 {name} 的 SHA-256：{paper_sha256}")
        plan = validate_plan(supplied, paper_sha256)
        masked_paper = methods_view(primary.decode("utf-8-sig"), plan)
        blind_execution_plan(plan)
        verifier_endpoint()
        for role in ROLES:
            if role == "parse" and structured:
                continue
            route = configured(role, AGENT_ROUTES)
            if route["provider"] != "api":
                if route["provider"] == "bridge":
                    bridge_url(role)
                else:
                    validate_native(role, route)
                continue
            if role == "runner" or os.environ.get("PAPER_" + role.upper() + "_URL"):
                endpoint(role)
            elif role == "search" and (profile == "desktop" or os.environ.get("PAPER_SEARCH_MODEL")):
                if not (route["model"] or os.environ.get("PAPER_SEARCH_MODEL")):
                    raise ValueError("Configure PAPER_SEARCH_MODEL or PAPER_SEARCH_URL for web search")
                model_config("search", "responses", override=route["model"])
            elif role in MODELS:
                model_config(role, override=route["model"])
    else:
        plan = demo_plan(paper_sha256)
    run = uuid.uuid4().hex
    directory = STATE / run
    directory.mkdir(mode=0o700)
    if structured:
        source = directory / "materials"
        source.mkdir(mode=0o700)
        for name, raw in material_files:
            (source / name).write_bytes(raw)
        save(run, "paper.json", paper)
        (directory / "paper.md").write_text(paper["markdown"], encoding="utf-8")
    else:
        (directory / "paper.pdf").write_bytes(pdf)
    save(run, "acceptance-plan.json", plan)
    if masked:
        save(run, "methods-only.json", masked_paper)
    save(run, "request.json", {"mode": mode, "profile": profile, "structured": structured,
                              "limits_version": 1, "acceptance_plan_sha256": json_digest(plan),
                              "input_visibility": "methods_only" if masked else "full"})
    return {"run_id": run, "round": 1, "mode": mode, "max_rounds": 3}


def comparisons_previous(run, number):
    if number == 1:
        return None
    previous = load(run, f"feedback-{number - 1}.json")
    return {"round": number - 1, "issues": previous["issues"]}


def compact_issues(issues):
    return [{"id": issue["id"], "finding": issue["finding"][:240],
             **({"assertion": issue["assertion"]} if issue.get("assertion") else {})} for issue in issues]


def compare_execution(run, number, mode, plan, candidate, request):
    previous_review = comparisons_previous(run, number)
    is_blind = request.get("input_visibility") == "methods_only"
    issue_ids = safe_repairs(previous_review)["issue_ids"] if is_blind else (
        [issue["id"] for issue in previous_review["issues"]] if previous_review else []
    )
    prior = {"execution_ids": [], "verifier_sandboxes": [], "candidate": None, "issue_ids": issue_ids}
    for earlier in range(1, number):
        checked_comparison(run, earlier)
        previous = load(run, f"candidate-{earlier}.json")
        prior["candidate"] = previous
        prior["execution_ids"].append(previous.get("execution_id"))
        if mode == "live":
            previous_replay = load(run, f"replay-{earlier}.json")
            prior["execution_ids"].append(previous_replay.get("execution_id"))
            info = previous_replay.get("provenance")
            if isinstance(info, dict):
                prior["verifier_sandboxes"].append(info.get("sandbox_id"))

    scope = {key: request[key] for key in ("run_id", "round", "workspace_id", "execution_token")}
    if mode == "demo":
        return demo_assertions(plan, candidate, run, number, scope["execution_token"], prior["execution_ids"], issue_ids)

    verifier_scope = {**scope, "workspace_id": uuid.uuid4().hex, "execution_token": uuid.uuid4().hex}
    info, snapshot = candidate.get("provenance"), code_snapshot(candidate)
    replay, error = {}, None
    if (not isinstance(info, dict) or snapshot is None or info.get("code_sha256") != json_digest(snapshot)
            or not all(candidate.get(key) == value for key, value in scope.items())):
        error = "Candidate must provide a scope-bound, hashed source snapshot before independent replay."
    else:
        data = {**verifier_scope, "fresh_environment": True, "plan_sha256": json_digest(plan),
                "execution_plan": request["execution_plan"], "goals": request["goals"],
                "code_sha256": info["code_sha256"], "code_ref": info.get("code_ref"), "code": snapshot}
        try:
            replay = invoke("verifier", data, mode)
        except (RuntimeError, ValueError, OSError) as exc:
            error = f"Independent verifier request did not finish successfully ({type(exc).__name__})."
    replay = restore_claim_ids(replay, plan) if is_blind else replay
    save(run, f"replay-{number}.json", replay)
    return describe_case(plan, number, candidate, replay, scope, verifier_scope, prior, replay_error=error)


def restore_claim_ids(execution, plan):
    mapping = {f"claim_{index:02d}": target["id"] for index, target in enumerate(plan["targets"], 1)}
    result = dict(execution)
    if isinstance(result.get("metrics"), dict):
        result["metrics"] = {mapping[key]: value for key, value in result["metrics"].items() if key in mapping}
    if isinstance(result.get("artifacts"), dict) and isinstance(result["artifacts"].get("rows"), dict):
        result["artifacts"] = {**result["artifacts"], "rows": {
            mapping[key]: value for key, value in result["artifacts"]["rows"].items() if key in mapping
        }}
    artifacts = result.get("artifacts")
    if isinstance(artifacts, dict) and isinstance(artifacts.get("figures"), list):
        result["artifacts"] = {**artifacts, "figures": [
            {**f, "target": mapping.get(f.get("target"), "")} if isinstance(f, dict) and isinstance(f.get("target"), str) else f
            for f in artifacts["figures"]
        ]}
    return result


def run_candidate(run, number, mode, request, plan):
    candidate = invoke("runner", request, mode)
    if request.get("input_visibility") == "methods_only":
        save(run, f"blind-candidate-{number}.json", candidate)
        candidate = restore_claim_ids(candidate, plan)
    save(run, f"candidate-{number}.json", candidate)
    comparison = compare_execution(run, number, mode, plan, candidate, request)
    limits = load(run, "limits.json")
    if json_digest(limits) != load(run, "request.json").get("limits_sha256"):
        raise ValueError("论文 limits 已更改，请重新开始运行。")
    evaluate_limits(limits, comparison, candidate, load(run, f"replay-{number}.json") if mode == "live" else None, number)
    comparison["evidence_sha256"] = {f"candidate-{number}.json": json_digest(candidate)}
    if mode == "live":
        name = f"replay-{number}.json"
        comparison["evidence_sha256"][name] = json_digest(load(run, name))
    save(run, f"comparison-{number}.json", comparison)
    if request.get("input_visibility") == "methods_only":
        save(run, f"reveal-{number}.json", {
            "candidate_sha256": comparison["evidence_sha256"][f"candidate-{number}.json"],
            "archived_before_reveal": True,
        })
    return candidate


def checked_comparison(run, number):
    comparison = load(run, f"comparison-{number}.json")
    if any(json_digest(load(run, name)) != sha256 for name, sha256 in comparison["evidence_sha256"].items()):
        raise ValueError("Archived execution evidence no longer matches the verified round.")
    return comparison


def audit_inputs(run, number, base, candidate):
    inputs = {**base, "candidate": candidate, "comparison": checked_comparison(run, number),
               "source_files": {"paper": "paper.json", "candidate": f"candidate-{number}.json"}}
    return inputs


def post_reveal_search(run, scope, paper, mode):
    result = invoke("search", {**scope, "paper": paper}, mode)
    if not isinstance(result.get("repositories"), list):
        raise ValueError("Search adapter must return a repository list")
    save(run, "search.json", result)
    return result


def adversarial_review(run, scope, mode, paper, goals, candidate):
    number = scope["round"]
    candidate_file = f"candidate-{number}.json"
    directory = STATE / run
    comparison = checked_comparison(run, number)
    plan = load(run, "acceptance-plan.json")
    artifacts = candidate.get("artifacts", {})
    evidence = ({key: value for key, value in artifacts.items() if key in {"inputs", "code", "rows", "figures", "notes"}}
                if isinstance(artifacts, dict) else {})
    context = {
        **scope, "paper": paper, "goals": goals,
        "candidate": {"metrics": candidate.get("metrics"), "provenance": candidate.get("provenance"), "artifacts": evidence},
        "execution_plan": execution_plan(plan),
        "source_files": {"paper": "paper.json", "acceptance_plan": "acceptance-plan.json", "candidate": candidate_file},
        "comparison": {"passed": comparison["passed"], "checks": comparison["checks"]},
    }
    # No conversation ID, completion history, previous-round critique, or other reviewer output.
    initial = invoke("skeptic", context, mode)
    critique = skeptical_findings(directory, initial, candidate_file)
    save(run, f"skeptical-review-{number}.json", critique)
    selection = invoke("triage", {**context, "skeptical_observations": critique}, mode)
    decisions, actionable = select_actionable(directory, selection, critique, goals, candidate_file)
    save(run, f"adversarial-decisions-{number}.json", decisions)
    return actionable


def failure_summary(run, number):
    comparison = checked_comparison(run, number)
    failed = [item for item in comparison["assertions"].values() if not item["passed"]]
    # Keep both paper-specific limits and independent execution failures in the packet.
    failed.sort(key=lambda item: not item["id"].startswith("limit:"))
    selected = failed[:8]
    if len(failed) > 8 and all(item["id"].startswith("limit:") for item in selected):
        selected[-1] = failed[-1]
    summary = []
    for item in selected:
        observed = item.get("observed")
        if isinstance(observed, dict):
            observed = {key: value for key, value in observed.items() if key != "diff"}
        preview = json.dumps(observed, ensure_ascii=False)[:240]
        summary.append({"id": item["id"], "requirement": item["requirement"][:200], "observed": preview})
    return {"round": number, "failure_count": len(failed), "failures": summary}


def diagnose_and_stop(run, number, mode):
    directory = STATE / run
    with exclusive_lock(directory / "ci-diagnosis.lock"):
        if (directory / "ci-stop.json").exists():
            return load(run, "ci-stop.json")
        history = [failure_summary(run, n) for n in (number - 1, number)]
        stop = {"round": number, "reason": "consecutive_ci_failures", "status": "diagnosis_unavailable",
                "failed_rounds": history}
        # Reserve the one call durably before dispatch, including across a process restart.
        save(run, "ci-stop.json", stop)
        try:
            reply = invoke("final", {"run_id": run, "round": number, "phase": "ci_diagnosis",
                                     "failed_rounds": history}, mode)
            if not isinstance(reply, dict) or not all(short_text(reply.get(k)) for k in ("cause", "next_check")):
                raise ValueError("Invalid diagnosis")
            stop.update(status="diagnosed", cause=reply["cause"], next_check=reply["next_check"])
        except Exception as exc:
            stop["error_type"] = type(exc).__name__
        save(run, "ci-stop.json", stop)
        return stop


def incomplete_report(run, attempt, mode, stages):
    """Record a technical failure without manufacturing a scientific verdict."""
    directory = STATE / run
    if (directory / "report.json").exists():
        return
    data = {"run_id": run, "round": attempt, "mode": mode, "status": "error",
            "failed_stages": sorted(stages), "html_report": "report.html", "verified_claims": [],
            "candidate": {}, "limits": [], "comparison": {"passed": False, "checks": [], "assertions": {}},
            "rounds": []}
    paper = load(run, "paper.json") if (directory / "paper.json").is_file() else {}
    write_html(directory, paper, load(run, "acceptance-plan.json"), data, {})
    save(run, "report.json", data)


def dispatch(path, data):
    if path == "/intake":
        return intake(data)
    run, attempt = data.get("run_id"), data.get("round")
    if not isinstance(run, str) or not re.fullmatch(r"[a-f0-9]{32}", run) or type(attempt) is not int or not 1 <= attempt <= 3:
        raise ValueError("Invalid run or round")
    if (STATE / run / "ci-stop.json").exists():
        stop = load(run, "ci-stop.json")
        if path not in ("/final", "/report", "/poll") or attempt != stop["round"]:
            raise ValueError("连续两轮 CI 失败，已停止自动重试。")
    request = load(run, "request.json")
    mode = request["mode"]
    if not request.get("acceptance_plan_sha256"):
        raise ValueError("旧运行未锁定独立验收计划，请重新开始新运行；历史结果仍可查看。")
    plan = load(run, "acceptance-plan.json")
    if request["acceptance_plan_sha256"] != json_digest(plan):
        raise ValueError("验收计划在运行开始后发生了修改。")
    if request.get("limits_version") != 1:
        raise ValueError("此历史运行未锁定论文 limits，请重新开始新运行。")
    if path not in ("/parse", "/search", "/goals") and not request.get("limits_sha256"):
        raise ValueError("须先生成并锁定论文 limits。")
    if request.get("limits_sha256") and request["limits_sha256"] != json_digest(load(run, "limits.json")):
        raise ValueError("锁定的论文 limits 已更改。")
    masked = mode == "live" and request.get("input_visibility") == "methods_only"
    scope = {"run_id": run, "round": attempt}
    if path == "/parse":
        if request.get("structured"):
            # An old graph can retain a custom material checkpoint. Intake already normalized the sources.
            return scope
        pdf = base64.b64encode((STATE / run / "paper.pdf").read_bytes()).decode()
        paper = invoke("parse", {**scope, "pdf_base64": pdf}, mode)
        if not isinstance(paper.get("markdown"), str) or not paper["markdown"].strip() or not isinstance(paper.get("figures"), list):
            raise ValueError("Parser must provide Markdown and a figure list")
        save(run, "paper.json", paper)
        (STATE / run / "paper.md").write_text(paper["markdown"], encoding="utf-8")
        return scope
    paper = load(run, "paper.json")
    if path in {"/search", "/goals"}:
        role = path[1:]
        if role == "goals":
            result = public_goals(plan)
            with exclusive_lock(STATE / run / "limits.lock"):
                request = load(run, "request.json")
                if not request.get("limits_sha256"):
                    extracted = invoke("goals", {**scope, "paper": paper, "goals": result}, mode)
                    figures = [fig["file"] for fig in paper["figures"] if "file" in fig]
                    limits = compile_limits(extracted, paper["markdown"], plan, figures)
                    notes = figure_notes(extracted, figures, limits)
                    save(run, "figure-notes.json", notes)
                    save(run, "limits.json", limits)
                    save(run, "request.json", {**request, "limits_sha256": json_digest(limits)})
            if (STATE / run / "figure-notes.json").exists():
                result["figure_notes"] = load(run, "figure-notes.json")
        elif masked:
            result = {"repositories": [], "deferred_until_reveal": True}
        else:
            result = invoke(role, {**scope, "paper": paper}, mode)
        if role == "search" and not isinstance(result.get("repositories"), list):
            raise ValueError("Search adapter must return a repository list")
        save(run, role + ".json", result)
        return scope
    goals = load(run, "goals.json")
    if path == "/runner":
        feedback = load(run, f"feedback-{attempt - 1}.json") if attempt > 1 else None
        previous = load(run, f"candidate-{attempt - 1}.json") if attempt > 1 else None
        request = {**scope, "workspace_id": run, "paper": paper, "goals": goals,
                    "repositories": load(run, "search.json")["repositories"], "feedback": feedback,
                    "plan_sha256": json_digest(plan), "execution_plan": execution_plan(plan),
                    "execution_token": uuid.uuid4().hex}
        if masked:
            request.update(paper=load(run, "methods-only.json"), goals=blind_targets(plan),
                           repositories=[], feedback=safe_repairs(feedback, (code_snapshot(previous) or {}) if previous else {}) if feedback else None,
                           execution_plan=blind_execution_plan(plan), input_visibility="methods_only")
        if previous is not None:
            provenance = previous.get("provenance", {})
            request["previous_execution"] = {
                "execution_id": previous.get("execution_id"),
                "code_sha256": provenance.get("code_sha256") if isinstance(provenance, dict) else None,
            }
            if mode == "demo":
                artifacts = previous.get("artifacts", {})
                request["previous_execution"]["inputs"] = artifacts.get("inputs", []) if isinstance(artifacts, dict) else []
        if data.get("mcp_evidence") and not masked:
            request["mcp_evidence"] = data["mcp_evidence"]
        return submit(run, attempt, "runner", lambda: run_candidate(run, attempt, mode, request, plan))
    if path.startswith("/audit/") and path.rsplit("/", 1)[1] in AUDITORS:
        role = path.rsplit("/", 1)[1]
        def audit():
            materials = {**scope, "paper": paper, "goals": goals}
            for _ in range(MAX_POLLS):
                runner = job(run, attempt, "runner")
                if runner and runner[0] == "error":
                    raise ValueError("Runner failed")
                if runner and runner[0] == "done":
                    if masked:
                        load(run, f"reveal-{attempt}.json")
                    if not checked_comparison(run, attempt)["passed"]:
                        return {"skipped": "ci_failed", "findings": [], "issues": [], "citations": []}
                    return audit_note(role, audit_inputs(run, attempt, materials, runner[1]), mode)
                time.sleep(1)
            raise TimeoutError("Runner did not produce a candidate")
        return submit(run, attempt, role, audit)
    if path == "/poll":
        results = {role: job(run, attempt, role) for role in ("runner", *AUDITORS)}
        failures = {role: value[1] for role, value in results.items() if value and value[0] == "error"}
        if failures:
            save(run, f"failures-{attempt}.json", failures)
            incomplete_report(run, attempt, mode, failures)
            return {**scope, "ready": True, "failed": True, "failures": failures}
        ready = all(v and v[0] == "done" for v in results.values())
        return {**scope, "ready": ready, "failed": False,
                "ci_passed": checked_comparison(run, attempt)["passed"] if ready else None}
    candidate = finished(run, attempt, "runner")
    opinions = [finished(run, attempt, role) for role in AUDITORS]
    comparison = checked_comparison(run, attempt)
    prior = comparisons_previous(run, attempt)
    previous_issues = prior["issues"] if prior else []
    artifacts = candidate.get("artifacts")
    evidence = {key: value for key, value in artifacts.items() if key != "code"} if isinstance(artifacts, dict) else {}
    summary = {**comparison, "assertions": {
        id: {key: value for key, value in item.items() if key != "observed" or id != "runner:code_change_trace"}
        for id, item in comparison["assertions"].items()
    }}
    arbiter = {**scope, "goals": goals, "paper_figures": paper["figures"], "comparison": summary,
               "evidence": evidence, "opinions": [
                    {"role": role, **note}
                    for role, note in zip(AUDITORS, opinions)]}
    if path in ("/adversarial", "/judge"):
        # Existing and exported graphs that jump straight to /judge still use the pair.
        name = f"adversarial-actionable-{attempt}.json"
        job_key = (run, attempt, "adversarial")
        if not comparison["passed"]:
            save(run, name, {"issues": [], "skipped": "ci_failed"})
            if path == "/judge":
                save(run, f"judgment-{attempt}.json", {"skipped": "ci_failed"})
            return scope
        submit(*job_key, lambda: adversarial_review(run, scope, mode, paper, goals, candidate))
        with LOCK:
            future = PENDING.get(job_key)
        try:
            state, selection = future.result(timeout=300) if future is not None else job(*job_key)
        except TimeoutError as exc:
            raise ValueError("对抗审阅未在规定时间内完成。") from exc
        if state != "done":
            raise ValueError("对抗审阅未完成：" + selection["message"])
        save(run, name, selection)
        if path == "/adversarial":
            return scope
        arbiter["adversarial_actions"] = selection["issues"]
        save(run, f"judgment-{attempt}.json", invoke("judge", arbiter, mode))
        return scope
    if path == "/compare":
        checked_comparison(run, attempt)
        return scope
    judgment = load(run, f"judgment-{attempt}.json")
    actions = load(run, f"adversarial-actionable-{attempt}.json")["issues"]
    if path == "/final":
        checked_comparison(run, attempt)
        replay = load(run, f"replay-{attempt}.json") if mode == "live" else None
        if replay and isinstance(replay.get("artifacts"), dict):
            replay["artifacts"] = {key: value for key, value in replay["artifacts"].items() if key != "code"}
        if comparison["passed"] and masked and load(run, "search.json").get("deferred_until_reveal"):
            post_reveal_search(run, scope, paper, mode)
        materials = {**scope, "paper": paper, "goals": goals,
                     "repositories": load(run, "search.json"), "candidate": candidate,
                     "opinions": dict(zip(AUDITORS, opinions)), "judgment": judgment,
                      "comparison": comparison,
                       "previous_review": {"round": attempt - 1, "issues": compact_issues(previous_issues)} if prior else None, "replay": replay, "adversarial_actions": actions}
        findings, unsupported = [], []
        if mode == "live":
            directory = STATE / run
            target_ids = {item["id"] for item in goals["targets"]}
            for role, note in zip(AUDITORS, opinions):
                anchored, unanchored = active_findings(directory, role, note, f"candidate-{attempt}.json", target_ids)
                findings.extend(anchored)
                unsupported.extend(unanchored)
        findings.extend({"role": "triage", **item} for item in actions)
        materials["open_audit_findings"] = findings
        materials["unsupported_audit_findings"] = unsupported
        result = (invoke("final", materials, mode) if comparison["passed"] else
                  {"approved": False, "feedback": [], "skipped": "ci_failed"})
        retests = preflight_verdict(STATE / run, result, comparison, previous_issues, attempt)
        result["model_approved"] = result["approved"]
        result["retests"] = retests
        result["unresolved_findings"] = findings + unsupported
        result["approved"] = result["approved"] and comparison["passed"] and not (findings or unsupported) and all(
            check["passed"] for check in retests
        )
        if not comparison["passed"] and attempt >= 2 and not checked_comparison(run, attempt - 1)["passed"]:
            result["ci_stop"] = diagnose_and_stop(run, attempt, mode)
        save(run, f"final-{attempt}.json", result)
        return {**scope, "approved": result["approved"],
                "retry": attempt < 3 and "ci_stop" not in result, "comparison": comparison}
    final = load(run, f"final-{attempt}.json")
    if path == "/feedback":
        checked_comparison(run, attempt)
        if attempt >= 3 or (final["approved"] and comparison["passed"]):
            raise ValueError("This round cannot be retried")
        def discuss(role):
            context = audit_inputs(run, attempt, {**scope, "paper": paper, "goals": goals}, candidate)
            return audit_note(role, {**context, "final_feedback": final["feedback"]}, mode)
        discussion = []
        if comparison["passed"]:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                discussion = list(pool.map(discuss, AUDITORS))
        notes = [{"role": role, **note} for role, note in zip(AUDITORS, discussion)]
        save(run, f"discussion-{attempt}.json", notes)
        issues = revisions(comparison, final, previous_issues)
        feedback = {"issues": issues}
        if comparison["passed"]:
            changes = invoke("judge", {**arbiter, "opinions": notes, "required_retests": compact_issues(issues),
                                       "adversarial_actions": actions}, mode)
            feedback = {**changes, "issues": issues}
        if mode == "demo":
            observations = comparison["assertions"]["mean:inputs"]["observed"]
            feedback["input_changes"] = {"remove": observations["unexpected"], "add": observations["missing"]}
        save(run, f"feedback-{attempt}.json", feedback)
        return {"run_id": run, "round": attempt + 1}
    if path == "/report":
        rounds = [{
            "round": number,
            "comparison": checked_comparison(run, number),
            "review": load(run, f"final-{number}.json"),
            "feedback_for_next_round": load(run, f"feedback-{number}.json") if number < attempt else None,
            "adversarial_actions": load(run, f"adversarial-actionable-{number}.json")["issues"],
        } for number in range(1, attempt + 1)]
        report = {**scope, "mode": mode,
                  "status": "passed" if final["approved"] and comparison["passed"] else "needs_review",
                  "comparison": comparison, "review": final, "judgment": judgment,
                  "candidate": candidate, "rounds": rounds, "limits": load(run, "limits.json"), "adversarial_actions": actions,
                  "acceptance_plan_sha256": json_digest(plan), "execution_visibility": "methods_only" if masked else "full",
                  "reveal_receipts": [load(run, f"reveal-{number}.json") for number in range(1, attempt + 1)] if masked else [],
                  "verified_claims": [check["id"] for check in comparison["checks"]]
                  if mode == "live" and final["approved"] and comparison["passed"] else []}
        if (STATE / run / "figure-notes.json").exists():
            report["figure_notes"] = load(run, "figure-notes.json")
        if "ci_stop" in final:
            report["ci_stop"] = final["ci_stop"]
        directory = STATE / run
        replay = load(run, f"replay-{attempt}.json") if (directory / f"replay-{attempt}.json").exists() else {}
        write_html(directory, paper, plan, report, replay)
        report["html_report"] = "report.html"
        save(run, "report.json", report)
        return report
    raise ValueError("Unknown coordinator operation")


class Handler(BaseHTTPRequestHandler):
    def dispatch_request(self, data):
        return dispatch(self.path, data)

    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"ready": True})
        else:
            self.send_json(404, {"error": "Unknown path"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BYTES or self.headers.get_content_type() != "application/json":
                self.send_json(400, {"error": "Expected a bounded JSON body"})
                return
            data = json.loads(self.rfile.read(length), parse_constant=reject_nonfinite)
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            self.send_json(200, self.dispatch_request(data))
        except (ValueError, KeyError, FileNotFoundError) as exc:
            self.send_json(422, {"error": str(exc)[:500]})
        except RuntimeError as exc:
            self.send_json(422, {"error": str(exc)[:500]})
        except Exception as exc:
            self.send_json(502, {"error": "Adapter or coordinator failure", "type": type(exc).__name__})


if __name__ == "__main__":
    initialize()
    ThreadingHTTPServer(("127.0.0.1", 5689), Handler).serve_forever()
