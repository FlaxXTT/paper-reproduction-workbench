"""Local, bounded workflow control for MCP clients and the JSON CLI."""

import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import uuid
from pathlib import Path

import desktop_engine as engine
from desktop_workspace import SAVED_WORKSPACE, load_workspace, validate_workspace
from paper_materials import decode_files, normalize
from reproduction_evidence import digest, validate_plan


STATE = engine.STATE / "agent-control"
TOOL_NAMES = {"get_workflow", "apply_workflow", "start_run", "run_status", "cancel_run", "get_report", "stage_inputs"}
_supervisors = {}
ID = re.compile(r"[a-f0-9]{32}")


def atomic_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    try:
        with temporary.open("x", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def get_workflow(_):
    return {"workspace": load_workspace()}


def apply_workflow(arguments):
    workspace = validate_workspace(arguments.get("workspace"))
    # The control surface can edit connectivity and prompts, but never install shell hooks/tools.
    # Only a user-managed desktop workspace may add or edit executable extensions.
    previous = load_workspace()
    trusted = {node["id"]: node for node in previous["nodes"] if node["stage"] in ("mcp", "hook", "skill")}
    if any(node["stage"] in ("mcp", "hook", "skill") and node != trusted.get(node["id"]) for node in workspace["nodes"]):
        raise ValueError("请在桌面工作台确认并编辑可执行扩展；MCP 只能编辑其他节点与连线。")
    atomic_json(SAVED_WORKSPACE, workspace)
    return {"saved": True, "nodes": len(workspace["nodes"])}


def stage_inputs(arguments):
    files = decode_files(arguments.get("materials"))
    paper = normalize(files)
    primary = next(raw for name, raw in files if name == paper["primary_file"])
    plan = validate_plan(arguments.get("acceptance_plan"), digest(primary))
    input_id = uuid.uuid4().hex
    folder = STATE / "inputs" / input_id
    folder.mkdir(mode=0o700, parents=True)
    for name, raw in files:
        (folder / name).write_bytes(raw)
    atomic_json(folder / ".input.json", {"names": [name for name, _ in files], "plan": plan})
    return {"input_id": input_id, "files": len(files)}


def start_run(arguments):
    mode = arguments.get("mode", "demo")
    if mode not in ("demo", "live"):
        raise ValueError("mode 必须是 demo 或 live。")
    workspace = validate_workspace(load_workspace(), runnable=True)
    run_id = uuid.uuid4().hex
    command = [sys.executable, "-u", str(engine.ROOT / "desktop_engine.py"), "--workspace-stdin"]
    if mode == "live":
        input_id = arguments.get("input_id")
        if not isinstance(input_id, str) or not ID.fullmatch(input_id):
            raise ValueError("真实运行先调用 stage_inputs 提交材料和验收计划。")
        input_folder = STATE / "inputs" / input_id
        documented = json.loads((input_folder / ".input.json").read_text(encoding="utf-8"))
        plan = STATE / run_id / "acceptance-plan.json"
        atomic_json(plan, documented["plan"])
        command.extend(["--acceptance-plan", str(plan), "--materials", *(str(input_folder / name) for name in documented["names"])])
    directory = STATE / run_id
    atomic_json(directory / "workspace.json", workspace)
    atomic_json(directory / "request.json", {"mode": mode})
    supervisor = [sys.executable, str(Path(__file__).resolve()), "--supervise", run_id, *command]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    for key, process in list(_supervisors.items()):
        if process.poll() is not None:
            _supervisors.pop(key, None)
    _supervisors[run_id] = subprocess.Popen(
        supervisor, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONUTF8": "1"}, **options)
    return {"run_id": run_id, "status": "running"}


def directory_for(arguments):
    key = arguments.get("run_id")
    if not isinstance(key, str) or not ID.fullmatch(key) or not (STATE / key / "request.json").is_file():
        raise ValueError("找不到该控制运行 ID。")
    return STATE / key


def run_status(arguments):
    directory = directory_for(arguments)
    path = directory / "events.jsonl"
    events = []
    try:
        with path.open("rb") as source:
            length = source.seek(0, os.SEEK_END)
            source.seek(max(0, length - 1024 * 1024))
            for line in source:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    events.append({key: value for key, value in row.items() if key in {"kind", "text", "round", "node"}})
    except FileNotFoundError:
        pass
    end = directory / "exit.json"
    if end.is_file():
        status = json.loads(end.read_text(encoding="utf-8"))["status"]
        process = _supervisors.pop(directory.name, None)
        if process is not None:
            process.wait(timeout=5)
    else:
        status = "running" if (directory / "pid.json").exists() else "starting"
    return {"run_id": directory.name, "status": status, "events": events[-24:]}


def cancel_run(arguments):
    directory = directory_for(arguments)
    if (directory / "exit.json").exists():
        return run_status(arguments)
    try:
        pid = json.loads((directory / "pid.json").read_text(encoding="utf-8"))["pid"]
    except FileNotFoundError:
        (directory / "cancel-requested").touch()
        return {"run_id": directory.name, "status": "cancelling"}
    if os.name == "nt":
        (directory / "cancel-requested").touch()
        return {"run_id": directory.name, "status": "cancelling"}
    result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False)
    if f"{Path(__file__).resolve()} --supervise {directory.name} " not in result.stdout:
        raise ValueError("运行进程已经退出或未就绪。")
    (directory / "cancel-requested").touch()
    os.killpg(pid, signal.SIGTERM)
    return {"run_id": directory.name, "status": "cancelling"}


def get_report(arguments):
    directory = directory_for(arguments)
    for item in engine.STATE.glob("[0-9a-f]" * 32):
        marker = item / "control-id"
        if marker.is_file() and marker.read_text(encoding="utf-8") == directory.name:
            report = item / "report.json"
            if report.is_file():
                result = {"report": json.loads(report.read_text(encoding="utf-8"))}
                html_file = item / "report.html"
                # Existing completed runs may predate the HTML terminal.
                plan = item / "acceptance-plan.json"
                paper = item / "paper.json"
                if not html_file.exists() and plan.is_file() and paper.is_file():
                    from visual_report import write_html
                    archived = result["report"]
                    replay = item / f"replay-{int(archived['round'])}.json"
                    write_html(item, json.loads(paper.read_text(encoding="utf-8")),
                               json.loads(plan.read_text(encoding="utf-8")), archived,
                               json.loads(replay.read_text(encoding="utf-8")) if replay.is_file() else {})
                if html_file.is_file():
                    result["html_path"] = str(html_file.resolve())
                return result
            break
    return run_status(arguments)


def supervise(run_id, command):
    directory = directory_for({"run_id": run_id})
    def stop(_sig, _frame):
        atomic_json(directory / "exit.json", {"status": "cancelled"})
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    atomic_json(directory / "pid.json", {"pid": os.getpid()})
    if (directory / "cancel-requested").exists():
        stop(None, None)
    with (directory / "events.jsonl").open("ab") as output, (directory / "workspace.json").open("rb") as source:
        try:
            child = subprocess.Popen(command, stdin=source, stdout=output, stderr=output,
                                     env={**os.environ, "PAPER_BRIDGE_RUN_ID": run_id})
        except OSError:
            atomic_json(directory / "exit.json", {"status": "error"})
            raise
        with child:
            while True:
                try:
                    code = child.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if os.name == "nt" and (directory / "cancel-requested").exists():
                        child.terminate()
                        code = child.wait()
                        break
    status = "cancelled" if (directory / "cancel-requested").exists() else ("finished" if code == 0 else "error")
    atomic_json(directory / "exit.json", {"status": status})


def main():
    os.umask(0o077)
    if sys.argv[1:2] == ["--supervise"]:
        supervise(sys.argv[2], sys.argv[3:])
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("tool", choices=sorted(TOOL_NAMES))
    role = parser.parse_args().tool
    raw = sys.stdin.buffer.read(engine.coordinator.MAX_BYTES + 1)
    if len(raw) > engine.coordinator.MAX_BYTES:
        raise ValueError("控制请求超出 16 MiB。")
    arguments = json.loads(raw or b"{}")
    if not isinstance(arguments, dict):
        raise ValueError("工具参数须为 JSON 对象。")
    print(json.dumps(globals()[role](arguments), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        print(json.dumps({"error": str(error)[:400]}, ensure_ascii=False))
        raise SystemExit(1)
