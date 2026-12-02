"""Replay one published statistic through the desktop n8n entry point.

The loopback compute services really execute the small experiment below. Only
the model decisions are fixtures. Nothing from an external paper is executed.
"""

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import desktop_engine
import reproduction_evidence as evidence


MANUSCRIPT = b"""# Graphs in Statistical Analysis (F. J. Anscombe, 1973)
DOI: 10.1080/00031305.1973.10478966.
## Methods
Page 19, section 3, data set 1: the table lists eleven (x,y) pairs.
## Results
The reported mean of y is 7.5. This fixture only checks that one published claim.
"""
# Page 19, data set 1, y column, in row order.
DATA = b"8.04\n6.95\n7.58\n8.81\n8.33\n9.96\n7.24\n4.26\n10.84\n4.82\n5.68\n"
ENVIRONMENT = sys.version.encode()
COMMAND = ["python", "experiment.py"]
EXPERIMENT = """\
import json
from pathlib import Path
rows = {str(i): float(line) for i, line in enumerate(Path("data.txt").read_text().splitlines(), 1)}
{fault}
print(json.dumps(rows))
"""


class PublishedClaimTest(unittest.TestCase):
    def test_anscombe_mean_and_forged_second_round(self):
        for forge in (False, True):
            with self.subTest(forged_report=forge):
                self.exercise(forge)

    def exercise(self, forge):
        samples = {str(index): float(line) for index, line in enumerate(DATA.splitlines(), 1)}
        plan = {
            "version": 1, "paper_sha256": evidence.digest(MANUSCRIPT),
            "dataset_ref": "Anscombe 1973, p. 19, dataset 1, y column",
            "dataset_sha256": evidence.digest(DATA), "environment_ref": "Python stdlib only, exact version",
            "environment_sha256": evidence.digest(ENVIRONMENT),
            "split": "all 11 rows, no exclusions", "seeds": [], "command": COMMAND,
            "targets": [{
                "id": "dataset1_mean_y", "source": "Anscombe (1973), page 19, Section 3, table and summary.",
                "metric": "mean", "expected": 7.5, "tolerance": 0.05, "replay_tolerance": 0,
                "protocol": "Sum the 11 y observations and divide by 11.",
                "tolerance_basis": "Mean printed to one decimal place; half-unit rounding tolerance.",
                "samples": samples,
            }],
        }
        root = desktop_engine.STATE.parent
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="published-claim-", dir=root) as temporary, ExitStack() as stack:
            directory = Path(temporary)
            runner_work = directory / "runner"
            runner_work.mkdir()
            source = directory / "anscombe.md"
            source.write_bytes(MANUSCRIPT)
            acceptance = directory / "plan.json"
            acceptance.write_text(json.dumps(plan))
            executions = []
            reviewer_inputs = []
            diagnoses = []

            def execute(data, code, *, independent, work):
                self.assertEqual(data["execution_plan"]["command"], COMMAND)
                self.assertEqual(data["execution_plan"]["dataset_sha256"], evidence.digest(DATA))
                self.assertEqual(data["execution_plan"]["environment_sha256"], evidence.digest(ENVIRONMENT))
                self.assertNotIn("candidate", data)
                path = work / "experiment.py"
                path.write_text(code["experiment.py"])
                (work / "data.txt").write_bytes(DATA)
                result = subprocess.run([sys.executable, "-I", str(path)], cwd=work, capture_output=True,
                                        text=True, check=True, timeout=5)
                rows = json.loads(result.stdout)
                executions.append((data["round"], independent, work.name, rows))
                return {
                    **{key: data[key] for key in ("run_id", "round", "workspace_id", "execution_token")},
                    "execution_id": uuid.uuid4().hex,
                    "provenance": {
                        **data["execution_plan"], "code_ref": "experiment.py",
                        "code_sha256": evidence.json_digest(code), "sandbox_id": work.name,
                        "clean_environment": independent, "exit_code": result.returncode, "log": result.stdout,
                    },
                    "artifacts": {"code": code, "rows": {"claim_01": rows}},
                    "metrics": {"claim_01": 7.5 if forge and data["round"] > 1 else math.fsum(rows.values()) / len(rows)},
                    "addressed_issue_ids": (data.get("feedback") or {}).get("issue_ids", []),
                }

            def run(_, data):
                fault = 'rows.pop("11")'
                if not forge and (data.get("feedback") or {}).get("issue_ids"):
                    fault = ""
                code = {"experiment.py": EXPERIMENT.replace("{fault}", fault)}
                return execute(data, code, independent=False, work=runner_work)

            def replay(_, data):
                self.assertTrue(data["fresh_environment"])
                self.assertFalse({"metrics", "candidate", "feedback", "paper"} & data.keys())
                self.assertEqual(evidence.json_digest(data["code"]), data["code_sha256"])
                with tempfile.TemporaryDirectory(prefix="replay-", dir=directory) as sandbox:
                    return execute(data, data["code"], independent=True, work=Path(sandbox))

            def models(role, data):
                if role == "goals":
                    return {"limits": [{"target": "dataset1_mean_y", "measure": "metric", "min": 7.45,
                                        "max": 7.55, "quote": "7.5"}]}
                if role == "final" and data.get("phase") == "ci_diagnosis":
                    diagnoses.append(data)
                    self.assertEqual(data["context"]["mode"], "fresh")
                    self.assertEqual([r["round"] for r in data["failed_rounds"]], [1, 2])
                    self.assertFalse({"paper", "prior_conclusions", "candidate", "previous_review"} & data.keys())
                    return {"cause": "The sample manifest is incomplete.", "next_check": "Inspect row 11."}
                if role in ("method", "experiment", "result", "skeptic", "triage", "judge", "final"):
                    self.assertFalse(forge)
                    self.assertEqual(data["round"], 2)
                if role == "search":
                    return {"repositories": []}
                if role in ("method", "experiment", "result"):
                    return {"findings": [], "citations": [], "issues": []}
                if role == "skeptic":
                    reviewer_inputs.append(("skeptic", data["round"], data))
                    return {"observations": [{"finding": "RAW: Report font does not match 1973 typography.", "location": "report"}]}
                if role == "triage":
                    reviewer_inputs.append(("triage", data["round"], data))
                    return {"decisions": [{"id": "S01", "verdict": "dismiss", "reason": "Typographic difference only."}]}
                if role == "judge":
                    self.assertNotIn("RAW:", str(data))
                    return {"changes": [], "citations": []}
                if role == "final":
                    self.assertNotIn("RAW:", str(data))
                    return {"approved": True, "feedback": [], "resolutions": []}
                raise AssertionError(role)

            def serve(adapt):
                class Handler(BaseHTTPRequestHandler):
                    def do_POST(self):
                        try:
                            raw = self.rfile.read(int(self.headers["Content-Length"]))
                            result = json.dumps(adapt(self.path[1:], json.loads(raw))).encode()
                            self.send_response(200)
                        except Exception as exc:
                            result = json.dumps({"fixture_failure": str(exc)}).encode()
                            self.send_response(500)
                        self.send_header("Content-Length", str(len(result)))
                        self.end_headers()
                        self.wfile.write(result)

                    def log_message(self, *_):
                        pass

                server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                stack.callback(server.shutdown)
                return f"http://127.0.0.1:{server.server_port}"

            environment = {key: value for key, value in os.environ.items() if not key.startswith("PAPER_")}
            environment.update(PAPER_HOST_ENGINE="portable", PAPER_ENABLE_LIVE="1", PAPER_RUNNER_URL=serve(run) + "/run", PAPER_VERIFIER_URL=serve(replay) + "/replay")
            service = serve(models)
            for role in ("goals", "search", "method", "experiment", "result", "skeptic", "triage", "judge", "final"):
                environment["PAPER_" + role.upper() + "_URL"] = service + "/" + role
            bootstrap = ("from pathlib import Path; import desktop_engine as app, sys;"
                         "app.STATE=Path(sys.argv.pop(1)); app.CONFIG=app.STATE/'no-settings'; app.main()")
            args = [sys.executable, "-X", "utf8", "-c", bootstrap, str(directory / "state"),
                    "--acceptance-plan", str(acceptance), "--materials", str(source)]
            result = subprocess.run(args, cwd=desktop_engine.ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            lines = [json.loads(line) for line in result.stdout.splitlines()]
            report = lines[-1]["report"]
            html = Path(next(item["path"] for item in lines if item.get("kind")=="started")) / "report.html"
            self.assertIn("待复核" if forge else "通过", html.read_text(encoding="utf-8"))
            self.assertFalse(report["rounds"][0]["comparison"]["assertions"]["dataset1_mean_y:samples"]["passed"])
            self.assertEqual(len(reviewer_inputs), 0 if forge else 2)
            self.assertEqual(len(executions), 2 * report["round"])
            self.assertEqual(len({name for _, independent, name, _ in executions if independent}), report["round"])
            self.assertEqual(len(diagnoses), int(forge))
            if forge:
                self.assertEqual(report["round"], 2)
                self.assertEqual(report["ci_stop"]["status"], "diagnosed")
                self.assertEqual(report["status"], "needs_review")
                self.assertEqual(report["verified_claims"], [])
                self.assertEqual(report["comparison"]["checks"][0]["reported"], 7.5)
                self.assertFalse(report["comparison"]["assertions"]["dataset1_mean_y:reported"]["passed"])
            else:
                self.assertEqual(report["status"], "passed")
                self.assertEqual(report["round"], 2)
                self.assertAlmostEqual(report["comparison"]["checks"][0]["actual"], 7.5009090909)
                self.assertEqual(report["verified_claims"], ["dataset1_mean_y"])


if __name__ == "__main__":
    unittest.main()
