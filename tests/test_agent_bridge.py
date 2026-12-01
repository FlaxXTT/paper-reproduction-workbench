import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator
from agent_routes import call_bridge, validate_routes
from blind_paper import methods_view


class BridgeContractTest(unittest.TestCase):
    def test_context_bound_and_new_review_session(self):
        class Bridge:
            def open(self, request, timeout):
                self.payload = json.loads(request.data)
                scope = self.payload["context"]
                return Reply({"context": {"request_id": scope["request_id"], "mode": scope["mode"],
                                          "workspace_id": scope.get("workspace_id"),
                                          "fresh": True, "session_id": "fixture-session"},
                              "output": {"issues": []}})

        client = Bridge()
        route = {"provider": "bridge", "model": ""}
        with tempfile.TemporaryDirectory() as temporary, patch.object(coordinator, "STATE", Path(temporary)):
            run = "a" * 32
            (Path(temporary) / run).mkdir()
            data = {"run_id": run, "round": 1}
            with patch.dict("os.environ", {"PAPER_AGENT_BRIDGE_URL": "http://127.0.0.1:9876/agent"}):
                result, session = call_bridge("skeptic", route, "Read the supplied evidence", data, client)
                self.assertNotIn("previous_session_id", client.payload["context"])
                self.assertEqual(client.payload["context"]["mode"], "fresh")
                self.assertEqual(result, {"issues": []})
                coordinator.archive_agent_session("skeptic", route, data, session)
                with self.assertRaisesRegex(ValueError, "重用了"):
                    coordinator.archive_agent_session("triage", route, data, session)
                call_bridge("runner", route, "Keep the workspace", {**data, "workspace_id": run}, client, session)
                self.assertEqual(client.payload["context"]["previous_session_id"], session)
                self.assertEqual(client.payload["context"]["mode"], "persistent")
                with self.assertRaisesRegex(ValueError, "会话回执"):
                    call_bridge("runner", route, "Keep the workspace", {**data, "workspace_id": run}, client, "other")
        with self.assertRaisesRegex(ValueError, "有状态"):
            validate_routes({"runner": {"provider": "codex"}})

    def test_mask_allowlist_and_no_supplement_leakage(self):
        plan = {"targets": [{"expected": 0.987, "metric": "accuracy"}]}
        paper = """# TITLE SECRET
## Abstract
ABSTRACT SECRET
## Materials and Methods
Use a fixed stratified split.
### Procedure
Compare held-out predictions with reference labels.
We achieved 0.987 accuracy.
Tuned coefficient from the reference: 98.7%.
[See material](https://example.org/results).
### Results
NESTED RESULT SECRET
### Implementation Details
Use reproducible seeds.
## Discussion
DISCUSSION SECRET
"""
        view = methods_view(paper, plan)
        self.assertIn("Use a fixed stratified split.", view["markdown"])
        self.assertIn("Use reproducible seeds.", view["markdown"])
        for secret in ("SECRET", "example.org", "0.987", "98.7", "achieved"):
            self.assertNotIn(secret, view["markdown"])
        self.assertEqual(view["figures"], [])
        with self.assertRaisesRegex(ValueError, "无法安全识别"):
            methods_view("# A paper\nAn unsectioned full paper.", plan)


class Reply:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, _):
        return json.dumps(self.data).encode()
