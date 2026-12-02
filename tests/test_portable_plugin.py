import asyncio
import os
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from visual_report import build_html

ROOT = Path(__file__).resolve().parents[1]


class PluginTest(unittest.TestCase):
    def test_hosted_demo(self):
        asyncio.run(self.demo())

    async def demo(self):
        with tempfile.TemporaryDirectory(prefix="双端 plugin ") as folder:
            params = StdioServerParameters(
                command=sys.executable,
                args=["-X", "utf8", str(ROOT / "plugin_mcp.py")],
                env={**os.environ, "PAPER_WORKBENCH_HOME": folder, "PYTHONUTF8": "1"},
            )
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(reader, writer) as session,
            ):
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                self.assertEqual(
                    names,
                    {
                        "get_workflow",
                        "apply_workflow",
                        "stage_inputs",
                        "start_run",
                        "run_status",
                        "get_report",
                        "cancel_run",
                        "pair_report_plates",
                    },
                )

                async def call(name, args):
                    result = await session.call_tool(name, args)
                    self.assertFalse(result.isError, result.content)
                    return result.structuredContent or json.loads(
                        result.content[0].text
                    )

                run = await call("start_run", {"mode": "demo"})
                args = {"run_id": run["run_id"]}
                deadline = time.monotonic() + 50
                while time.monotonic() < deadline:
                    status = await call("run_status", args)
                    if status["status"] not in ("starting", "running"):
                        break
                    await asyncio.sleep(0.3)
                self.assertEqual(status["status"], "finished", status)
                result = await call("get_report", args)
                self.assertEqual(result["mode"], "demo")
                doc = Path(result["html_path"])
                self.assertTrue(
                    doc.resolve().is_relative_to(Path(folder).resolve()), (doc, folder)
                )
                self.assertIn("结果对照", doc.read_text(encoding="utf-8"))
                receipt = Path(result["json_path"]).read_bytes()
                refreshed = await call("pair_report_plates", {**args, "pairs": []})
                self.assertEqual(refreshed["status"], result["status"])
                self.assertEqual(receipt, Path(result["json_path"]).read_bytes())

    def test_cancel_background_run(self):
        import agent_control as control
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with (
                patch.object(control, "STATE", state / "agent-control"),
                patch.dict(
                    os.environ,
                    {"PAPER_WORKBENCH_HOME": folder, "PAPER_HOST_ENGINE": "portable"},
                ),
            ):
                run = control.start_run({"mode": "demo"})
                args = {"run_id": run["run_id"]}
                control.cancel_run(args)
                deadline = time.monotonic() + 15
                while (
                    time.monotonic() < deadline
                    and control.run_status(args)["status"] != "cancelled"
                ):
                    time.sleep(0.1)
                self.assertEqual(control.run_status(args)["status"], "cancelled")

    def test_table_pairing_requires_evidence(self):
        from visual_report import plate_inventory, validate_pairs

        paper = {"materials": [{"file": "measurements.csv"}]}
        replay = {
            "artifacts": {
                "tables": [{"columns": ["seed", "result"], "rows": [[7, 4.2]]}]
            }
        }
        report = {
            "round": 1,
            "mode": "live",
            "candidate": {},
            "rounds": [],
            "status": "needs_review",
            "comparison": {"checks": []},
        }
        pair = {
            "original": "measurements.csv",
            "kind": "tables",
            "index": 0,
            "role": "replay",
            "basis": "Same seed.",
        }
        inventory = plate_inventory(paper, {}, replay)
        validate_pairs([pair], inventory)
        with self.assertRaises(ValueError):
            validate_pairs([dict(pair, index=2)], inventory)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "materials").mkdir()
            (directory / "materials/measurements.csv").write_text(
                "seed,result\n7,4.1\n", encoding="utf-8"
            )
            html = build_html(paper, {"targets": []}, report, replay, directory, [pair])
        for token in ("4.1", "4.2", "Same seed.", "待复核", "replay.tables[0]"):
            self.assertIn(token, html)

    def test_report_escapes_and_matches_only_archived_images(self):
        import base64

        image = (
            "data:image/png;base64,"
            + base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode()
        )
        original = {
            "title": "<script>bad()</script>",
            "figures": [{"file": "fig1.png", "image_data_url": image}],
        }
        plan = {"targets": [{"id": "score", "metric": "mean", "samples": {"a": 1}}]}
        report = {
            "mode": "live",
            "round": 1,
            "status": "needs_review",
            "comparison": {"checks": [], "assertions": {}},
            "limits": [
                {
                    "id": "limit:1",
                    "figure": "fig1.png",
                    "target": "score",
                    "panel": "a",
                    "quote": "q",
                }
            ],
            "rounds": [],
            "candidate": {"artifacts": {"rows": {"score": {"a": 2}}}},
        }
        replay = {
            "artifacts": {
                "figures": [
                    {
                        "target": "score",
                        "panel": "a",
                        "image_data_url": image,
                        "caption": "<untrusted>",
                    },
                    {"image_data_url": "file:///private"},
                ]
            }
        }
        doc = build_html(original, plan, report, replay, ROOT)
        self.assertIn("待复核", doc)
        self.assertIn("逐样本对照", doc)
        self.assertIn("&lt;untrusted&gt;", doc)
        self.assertNotIn("<script>", doc)
        self.assertNotIn("file://", doc)
        self.assertEqual(doc.count("<img "), 2)
