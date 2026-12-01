import concurrent.futures
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator as workflow
from adversarial_review import select_actionable
from reproduction_evidence import digest, json_digest


class WorkflowEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.store = tempfile.TemporaryDirectory()
        self.addCleanup(self.store.cleanup)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=12)
        self.addCleanup(self.pool.shutdown)
        self.context = patch.multiple(workflow, STATE=Path(self.store.name), POOL=self.pool)
        self.context.start()
        self.addCleanup(self.context.stop)
        workflow.initialize()

    def step(self, path, scope):
        return workflow.dispatch(path, scope)

    def start_demo(self):
        scope = workflow.intake({"mode": "demo", "profile": "desktop"})
        self.step("/search", scope)
        self.step("/goals", scope)
        return scope

    def advance(self, scope):
        self.step("/runner", scope)
        run, number = scope["run_id"], scope["round"]
        with workflow.LOCK:
            runner = workflow.PENDING.get((run, number, "runner"))
        if runner is not None:
            runner.result(timeout=10)
        for role in workflow.AUDITORS:
            self.step("/audit/" + role, scope)
        with workflow.LOCK:
            workers = list(workflow.PENDING.values())
        for worker in workers:
            worker.result(timeout=10)
        status = self.step("/poll", scope)
        self.assertTrue(status["ready"])
        self.assertFalse(status["failed"], status)
        self.step("/judge", scope)
        self.step("/compare", scope)
        return self.step("/final", scope)

    def test_diagnoses_same_mean_from_different_inputs(self):
        scope = self.start_demo()
        original = workflow.demo

        def variant(role, data):
            value = original(role, data)
            if role == "runner":
                value["artifacts"]["inputs"] = [0, 3, 6]
            return value

        with patch.object(workflow, "demo", variant):
            verdict = self.advance(scope)
            feedback = self.step("/feedback", scope)
        self.assertFalse(verdict["approved"])
        run = scope["run_id"]
        notes = workflow.finished(run, 1, "method")["findings"]
        self.assertIn("Missing locked input values: [2, 4].", notes)
        self.assertIn("Unexpected input values: [0, 3].", notes)
        self.assertNotIn("Missing locked input values: [6].", notes)
        self.assertEqual(feedback["round"], 2)
        self.assertEqual(workflow.load(run, "feedback-1.json")["input_changes"], {"remove": [0, 3], "add": [2, 4]})

    def test_missing_feedback_does_not_fix_runner(self):
        scope = self.start_demo()
        self.assertFalse(self.advance(scope)["approved"])
        next_round = self.step("/feedback", scope)
        original = workflow.demo

        def drop_feedback(role, data):
            return original(role, {**data, "feedback": None} if role == "runner" else data)

        with patch.object(workflow, "demo", drop_feedback):
            verdict = self.advance(next_round)
        self.assertFalse(verdict["approved"])
        self.assertEqual(verdict["comparison"]["checks"][0]["actual"], 3)
        self.assertFalse(verdict["comparison"]["assertions"]["runner:feedback"]["passed"])

    def test_forged_numeric_report_cannot_pass_even_with_approving_model(self):
        scope = self.start_demo()
        self.assertFalse(self.advance(scope)["approved"])
        next_round = self.step("/feedback", scope)
        original = workflow.demo

        def forge(role, data):
            value = original(role, data)
            if role == "runner":
                value["artifacts"]["inputs"] = [2, 4]
                value["metrics"]["mean"] = 4
            if role == "final":
                value["approved"] = True
            return value

        with patch.object(workflow, "demo", forge):
            verdict = self.advance(next_round)
        self.assertFalse(verdict["approved"])
        self.assertEqual(verdict["comparison"]["checks"][0]["actual"], 3)
        self.assertEqual(verdict["comparison"]["checks"][0]["reported"], 4)
        self.assertFalse(verdict["comparison"]["assertions"]["mean:reported"]["passed"])
        report = self.step("/report", next_round)
        self.assertEqual(report["status"], "needs_review")
        self.assertFalse(report["review"]["retests"][0]["passed"])

    def test_feedback_is_applied_and_retested(self):
        scope = self.start_demo()
        self.assertFalse(self.advance(scope)["approved"])
        next_round = self.step("/feedback", scope)
        self.assertTrue(self.advance(next_round)["approved"])
        report = self.step("/report", next_round)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["verified_claims"], [])
        self.assertTrue(all(row["passed"] for row in report["review"]["retests"]))
        self.assertEqual(report["candidate"]["artifacts"]["inputs"], [2, 4, 6])
        self.assertEqual(report["rounds"][0]["feedback_for_next_round"]["input_changes"]["add"], [6])

    def test_adversarial_claim_with_unresolvable_reference_cannot_be_retained(self):
        scope = self.start_demo()
        directory = workflow.STATE / scope["run_id"]
        observation = [{"id": "S01", "finding": "Example", "location": "figure"}]
        decision = {"id": "S01", "verdict": "retain", "reason": "Incorrect style.",
                    "target_id": None, "location": "figure", "finding": "Example", "action": "Fix it.",
                    "source": {"file": "paper.json", "pointer": "/markdown"},
                    "evidence": {"file": "candidate-0.json", "pointer": "/artifacts/figure"}}
        with self.assertRaisesRegex(ValueError, "resolvable references"):
            select_actionable(directory, {"decisions": [decision]}, observation, {"targets": []}, "candidate-1.json")

    def test_live_gate_with_separate_service_contract_and_code_diff(self):
        manuscript = (b"# NUMERIC_TITLE\n## Abstract\nABSTRACT_SECRET\n## Methods\nCompute the arithmetic mean of the locked observations.\n"
                      b"## Results\nRESULT_SECRET: Table 1 reports an arithmetic mean of 4.")
        plan = workflow.demo_plan(digest(manuscript))
        plan["targets"][0]["protocol"] = "PRIVATE_PROTOCOL_SECRET"
        services = {"PAPER_ENABLE_LIVE": "1", "PAPER_RUNNER_URL": "http://127.0.0.1:19001/run",
                    "PAPER_VERIFIER_URL": "http://127.0.0.1:19002/replay"}
        for role in ("search", "method", "experiment", "result", "skeptic", "triage", "judge", "final"):
            services[f"PAPER_{role.upper()}_URL"] = "http://127.0.0.1:19003/" + role
        self.maxDiff = None
        candidate_request = {}
        final_input = {}
        calls = []

        def adapt(role, data, mode):
            if role == "search":
                self.assertTrue(candidate_request)
                self.assertIn("RESULT_SECRET", data["paper"]["markdown"])
                return {"repositories": []}
            if role in ("runner", "verifier"):
                good = data["round"] > 1
                rows = {"a": 2, "b": 4, "c": 6 if good else 3}
                owned_code = {"experiment.py": f"values = {list(rows.values())}\n"}
                if role == "runner":
                    candidate_request.update(copy.deepcopy(data))
                    self.assertNotIn("expected", data["goals"]["targets"][0])
                    self.assertEqual(data["paper"]["visibility"], "methods_only")
                    for secret in ("NUMERIC_TITLE", "ABSTRACT_SECRET", "RESULT_SECRET", "PRIVATE_PROTOCOL_SECRET"):
                        self.assertNotIn(secret, str(data))
                    if data["round"] == 2:
                        self.assertNotIn("Verify study-wide use", str(data))
                else:
                    self.assertNotIn("candidate", data)
                    self.assertNotIn("metrics", data)
                    self.assertNotIn("feedback", data)
                    self.assertEqual(data["code"], owned_code)
                    self.assertNotEqual(data["workspace_id"], candidate_request["workspace_id"])
                    self.assertTrue(data["fresh_environment"])
                return {**{field: data[field] for field in ("run_id", "round", "workspace_id", "execution_token")},
                        "execution_id": f"{role}-{data['round']}",
                        "metrics": {"claim_01": 4 if good else 3},
                        "addressed_issue_ids": (data.get("feedback") or {}).get("issue_ids", []),
                        "provenance": {**data["execution_plan"], "code_sha256": json_digest(owned_code),
                                       "code_ref": "fixture", "sandbox_id": f"{role}-sandbox-{data['round']}",
                                       "clean_environment": role == "verifier", "exit_code": 0, "log": "fixture process completed"},
                        "artifacts": {"rows": {"claim_01": rows}, "code": owned_code}}
            if role in workflow.AUDITORS:
                self.assertIn("RESULT_SECRET", data["paper"]["markdown"])
                self.assertNotIn("previous_review", data)
                issues = []
                if role == "method" and data.get("phase") != "design" and data["round"] == 1:
                    issues = [{
                        "target_id": "mean", "location": "row c",
                        "finding": "The candidate changed the locked input for row c.",
                        "action": "Read row c from the locked dataset, then compare raw rows.",
                        "source": {"file": "acceptance-plan.json", "pointer": "/targets/0/samples/c"},
                        "evidence": {"file": "candidate-1.json", "pointer": "/artifacts/rows/mean/c"},
                    }]
                return {"findings": [], "citations": [], "issues": issues}
            if role == "skeptic":
                calls.append((role, data["round"]))
                self.assertFalse({"messages", "opinions", "previous_review", "skeptical_observations"} & data.keys())
                return {"observations": [
                    {"finding": "RAW: nitpick about label typography.", "location": "legend"},
                    {"finding": "RAW: a misleading finding that may be actionable.", "location": "row c",
                     "source": {"file": "acceptance-plan.json", "pointer": "/targets/0/samples/c"},
                     "evidence": {"file": f"candidate-{data['round']}.json", "pointer": "/artifacts/rows/mean/c"}},
                ]}
            if role == "triage":
                calls.append((role, data["round"]))
                self.assertFalse({"messages", "opinions", "previous_review"} & data.keys())
                self.assertEqual([row["id"] for row in data["skeptical_observations"]], ["S01", "S02"])
                kept = {"id": "S02", "verdict": "retain", "reason": "It changes the actual measured mean.",
                        "target_id": None, "location": "row c", "finding": "Verify study-wide use of the fixed dataset.",
                        "action": "Compare row c with the locked sample value.",
                        "source": {"file": "acceptance-plan.json", "pointer": "/targets/0/samples/c"},
                        "evidence": {"file": "candidate-1.json", "pointer": "/artifacts/rows/mean/c"}}
                dismissed = {"id": "S02", "verdict": "dismiss", "reason": "The updated dataset use is consistent."}
                return {"decisions": [{"id": "S01", "verdict": "dismiss", "reason": "DISMISSED: purely presentational."},
                                      kept if data["round"] == 1 else dismissed]}
            if role == "judge":
                self.assertNotIn("skeptical_observations", data)
                self.assertNotIn("RAW:", str(data))
                self.assertNotIn("DISMISSED:", str(data))
                self.assertEqual(len(data["adversarial_actions"]), int(data["round"] == 1))
                return {"changes": ["Read the pinned data."], "citations": []}
            if role == "final":
                self.assertNotIn("RAW:", str(data))
                self.assertNotIn("DISMISSED:", str(data))
                self.assertIn("ABSTRACT_SECRET", data["paper"]["markdown"])
                final_input.update(copy.deepcopy(data))
                rows = data["previous_review"]["issues"] if data["previous_review"] else []
                resolutions = [{"id": row["id"], "resolved": True, "explanation": "Fresh row matches.",
                                "evidence": [{"file": "replay-2.json", "pointer": "/artifacts/rows/mean/c"}]}
                               for row in rows if not row.get("assertion")]
                return {"approved": True, "feedback": [], "resolutions": resolutions}
            raise AssertionError(role)

        with patch.dict("os.environ", services), patch.object(workflow, "invoke", adapt):
            with self.assertRaisesRegex(ValueError, "验收计划"):
                workflow.intake({"mode": "live", "profile": "desktop"}, [("paper.md", manuscript)])
            with patch.dict("os.environ", PAPER_VERIFIER_URL=services["PAPER_RUNNER_URL"]):
                with self.assertRaisesRegex(ValueError, "separate"):
                    workflow.intake({"mode": "live", "profile": "desktop", "acceptance_plan": plan}, [("paper.md", manuscript)])
            scope = workflow.intake({"mode": "live", "profile": "desktop", "acceptance_plan": plan}, [("paper.md", manuscript)])
            self.step("/search", scope)
            self.step("/goals", scope)
            self.assertFalse(self.advance(scope)["approved"])
            next_round = self.step("/feedback", scope)
            self.assertTrue(self.advance(next_round)["approved"])
            report = self.step("/report", next_round)
        self.assertEqual(report["verified_claims"], ["mean"])
        self.assertTrue(all(row["archived_before_reveal"] for row in report["reveal_receipts"]))
        self.assertEqual(calls, [("skeptic", 1), ("triage", 1), ("skeptic", 2), ("triage", 2)])
        self.assertNotIn("RAW:", str(report))
        self.assertNotIn("DISMISSED:", str(report))
        self.assertTrue(any(issue["finding"] == "Verify study-wide use of the fixed dataset."
                            for issue in final_input["previous_review"]["issues"]))
        self.assertTrue(final_input["previous_review"]["issues"])
        assertion = report["comparison"]["assertions"]["runner:code_change_trace"]
        self.assertIn("+values = [2, 4, 6]", assertion["observed"]["diff"])
        self.assertTrue(all(row["passed"] for row in report["review"]["retests"]))


if __name__ == "__main__":
    unittest.main()
