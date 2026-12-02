# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==1.27.2", "PyYAML==6.0.3", "PyMuPDF==1.26.7"]
# ///
"""Agent-hosted stdio server. No desktop process or n8n editor is required."""

import json
import os
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP


def default_home():
    if os.name == "nt":
        return (
            Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
            / "PaperReproductionWorkbench"
        )
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/PaperReproductionWorkbench"
    return (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "paper-reproduction"
    )


os.environ.setdefault("PAPER_WORKBENCH_HOME", str(default_home()))
os.environ["PAPER_HOST_ENGINE"] = "portable"
import agent_control as control
from visual_report import plate_inventory, validate_pairs, write_html

server = FastMCP("paper-reproduction-workbench")


@server.tool()
def get_workflow() -> dict[str, Any]:
    """Read saved graph, prompts and role routes."""
    return control.get_workflow({})


@server.tool()
def apply_workflow(workspace: dict) -> dict[str, Any]:
    """Validate and save the graph. Existing executable extension trust rules apply."""
    return control.apply_workflow({"workspace": workspace})


@server.tool()
def stage_inputs(
    materials: list[dict[str, str]], acceptance_plan: dict
) -> dict[str, Any]:
    """Stage named base64 materials and an independently prepared, hash-bound plan for live execution."""
    return control.stage_inputs(
        {"materials": materials, "acceptance_plan": acceptance_plan}
    )


@server.tool()
def start_run(
    mode: Literal["demo", "live"] = "demo", input_id: str | None = None
) -> dict[str, Any]:
    """Start the compiled workflow in a background worker. Live requires a staged input ID."""
    return control.start_run({"mode": mode, "input_id": input_id})


@server.tool()
def run_status(run_id: str) -> dict[str, Any]:
    """Read status and recent progress. Use the ID returned by start_run."""
    return control.run_status({"run_id": run_id})


@server.tool()
def cancel_run(run_id: str) -> dict[str, Any]:
    """Cancel this local workflow. Already-dispatched remote jobs may still complete."""
    return control.cancel_run({"run_id": run_id})


@server.tool()
def get_report(run_id: str) -> dict[str, Any]:
    """Get final verdict, verified claims and paths to the offline HTML and JSON without loading large attachments."""
    result = control.get_report({"run_id": run_id})
    if "report" not in result:
        return result
    report = result["report"]
    output = {
        key: report[key] for key in ("status", "mode", "round", "verified_claims")
    }
    output["run_id"] = run_id
    if "html_path" in result:
        output.update(
            html_path=result["html_path"],
            json_path=str(Path(result["html_path"]).with_name("report.json")),
        )
    if "html_path" in result:
        folder = Path(result["html_path"]).parent
        source = folder / "paper.json"
        replay = folder / f"replay-{report['round']}.json"
        if source.is_file():
            output["plates"] = plate_inventory(
                json.loads(source.read_text(encoding="utf-8")),
                report.get("candidate"),
                json.loads(replay.read_text(encoding="utf-8"))
                if replay.is_file()
                else {},
            )
    return output


@server.tool()
def pair_report_plates(run_id: str, pairs: list[dict]) -> dict[str, Any]:
    """After completion, pair existing original figures/CSV and archived outputs from get_report. Update HTML only."""
    status = control.run_status({"run_id": run_id})
    if status["status"] not in ("finished", "error"):
        raise ValueError("Wait for this run to finish before editing presentation")
    result = control.get_report({"run_id": run_id})
    if not result.get("html_path"):
        raise ValueError("This run has no archived report")
    folder = Path(result["html_path"]).parent

    def read(name):
        return json.loads((folder / name).read_text(encoding="utf-8"))

    report = result["report"]
    replay_name = f"replay-{report['round']}.json"
    replay = read(replay_name) if (folder / replay_name).is_file() else {}
    paper = read("paper.json")
    validate_pairs(pairs, plate_inventory(paper, report.get("candidate"), replay))
    write_html(folder, paper, read("acceptance-plan.json"), report, replay, pairs)
    return {
        "run_id": run_id,
        "status": report["status"],
        "paired": len(pairs),
        "html_path": result["html_path"],
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        print("Paper Reproduction Workbench: agent runtime ready")
    else:
        server.run(transport="stdio")
