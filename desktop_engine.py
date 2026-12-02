"""Execute the existing n8n graph for the macOS app, without an editor server."""

import argparse
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import coordinator
import portable_runtime
from desktop_extensions import ExtensionRuntime, invoke_mcp, preview_bindings, read_mcp, skill_context
from desktop_workspace import (
    BY_STAGE, EXTENSIONS, N8N_FILE, PROMPT_CATALOG, SAVED_WORKSPACE, STAGES, STARTER_FILES,
    compile_workflow, default_workspace,
    load_workspace, validate_workspace,
)
from live_adapters import MODEL_FORMATS, model_instructions
from blind_paper import blind_execution_plan, methods_view
from paper_materials import load_paths, normalize
from reproduction_evidence import digest, load_plan, validate_plan


ROOT = Path(__file__).resolve().parent
STATE = portable_runtime.state_path(ROOT / "state" / "desktop")
CONFIG = (STATE / "config.json" if os.name == "nt" else Path.home() / ".config" / "paper-reproduction" / "config.json")
PROGRESS = {
    "/parse": "材料已在入口归档",
    "/search": "已准备代码检索",
    "/goals": "已生成并锁定论文 limits",
    "/runner": "已投递云端复现",
    "/audit/method": "已投递方法审计",
    "/audit/experiment": "已投递实验审计",
    "/audit/result": "已投递结果审计",
    "/adversarial": "已完成两次独立对抗审阅；仅转交去除牛角尖后的保留项",
    "/judge": "已核验三路意见",
    "/compare": "已完成原始产物复算与验收断言",
    "/feedback": "本轮未通过，已汇总修订意见",
}


def emit(kind, **fields):
    print(json.dumps({"kind": kind, **fields}, ensure_ascii=False), flush=True)


def load_settings():
    if not CONFIG.exists():
        return
    with CONFIG.open(encoding="utf-8") as source:
        permissions = os.fstat(source.fileno())
        if os.name != "nt" and (permissions.st_uid != os.getuid() or stat.S_IMODE(permissions.st_mode) & 0o077):
            raise ValueError(f"配置文件权限须为 600：{CONFIG}")
        if os.name == "nt":
            portable_runtime.check_private_acl(CONFIG)
        values = json.load(source)
    if not isinstance(values, dict) or any(
        not name.startswith("PAPER_") or not isinstance(value, str)
        for name, value in values.items()
    ):
        raise ValueError("配置文件须为 JSON 对象，PAPER_* 配置项的值须为字符串。")
    for name, value in values.items():
        os.environ.setdefault(name, value)


def run_n8n(scope, workspace, extensions_enabled):
    token = secrets.token_urlsafe(24)
    prefix = f"/{token}"
    run_id = scope["run_id"]
    directory = STATE / run_id
    nodes = {node["id"]: node for node in workspace["nodes"]}
    paths = tool_paths(workspace)
    names = {id: nodes[id]["stage"] for id in paths}
    runtime = ExtensionRuntime(workspace, directory, emit, names) if extensions_enabled else None
    if runtime:
        coordinator.WORKSPACE_SKILLS = runtime.skills
        start = next(node["id"] for node in nodes.values() if node["stage"] == "start")
        runtime.fire("SessionStart", start, "startup", scope)

    class Handler(coordinator.Handler):
        failure = None

        def do_GET(self):
            self.send_json(404, {"error": "Unknown path"})

        def do_POST(self):
            if not self.path.startswith(prefix + "/"):
                self.send_json(404, {"error": "Unknown path"})
                return
            node_id, _, operation = self.path.removeprefix(prefix + "/").partition("/")
            self.path = "/" + operation
            if paths.get(node_id) != self.path:
                self.send_json(404, {"error": "Unknown operation"})
                return
            self.node_id = node_id
            super().do_POST()

        def dispatch_request(self, data):
            if data.get("run_id") != run_id:
                raise ValueError("请求不属于当前运行。")
            id = self.node_id
            if self.path == "/mcp" and (not runtime or id not in runtime.mcp):
                emit("progress", text="已跳过 MCP（未启用扩展）", node=id, round=data["round"])
                return {"run_id": run_id, "round": data["round"]}
            if not runtime:
                return super().dispatch_request(data)
            tool = runtime.tool_name(id) if self.path == "/mcp" else names[id]
            tool_input = runtime.mcp[id]["arguments"] if self.path == "/mcp" else {
                "run_id": run_id, "round": data["round"],
            }
            call = uuid.uuid4().hex
            arguments = runtime.fire("PreToolUse", id, tool, data, tool_input, tool_use_id=call)
            try:
                if self.path == "/report":
                    runtime.fire("Stop", id, "", data)
                if self.path == "/mcp":
                    result = runtime.mcp_call(id, data, arguments)
                    response = {"run_id": run_id, "round": data["round"]}
                    emit("progress", text=f"MCP 已完成 · {tool}", node=id, round=data["round"])
                else:
                    if self.path == "/runner":
                        data = {**data, "mcp_evidence": runtime.for_runner(data["round"])}
                    response = result = super().dispatch_request(data)
            except Exception as exc:
                runtime.fire("PostToolUseFailure", id, tool, data, arguments,
                             tool_use_id=call, error=str(exc)[:500], is_interrupt=False)
                raise
            serial = json.dumps(result, ensure_ascii=False)
            visible_result = result if len(serial) < 12_000 else {"preview": serial[:12_000], "truncated": True}
            runtime.fire("PostToolUse", id, tool, data, arguments,
                         tool_use_id=call, tool_response=visible_result)
            return response

        def send_json(self, status, value):
            if status >= 400 and self.path in paths.values():
                type(self).failure = value.get("error", "协调器错误")
            if status == 200:
                if self.path in PROGRESS:
                    attempt = value["round"] - (self.path == "/feedback")
                    message = PROGRESS[self.path]
                    if self.path == "/runner" and scope["mode"] == "demo":
                        message = "已投递本机合成复现"
                    elif self.path == "/runner":
                        message = "已投递仅见方法的盲态复现"
                    elif self.path == "/search" and scope["mode"] == "live":
                        message = "代码检索推迟到候选归档揭盲后"
                    emit("progress", text=message, round=attempt, node=self.node_id)
                if self.path == "/final":
                    emit("progress", text=("CI 未通过，已跳过模型评审" if not value["comparison"]["passed"]
                                          else "终审通过" if value["approved"] else "终审未通过"),
                         round=value["round"], node=self.node_id)
                if self.path == "/poll" and value.get("failed"):
                    type(self).failure = "复现或审计任务失败；请查看运行目录中的证据。"
                elif self.path == "/poll" and value.get("ready"):
                    emit("progress", text="已收齐候选与三份审计意见" if value["ci_passed"] else "CI 已打回候选", round=value["round"], node=self.node_id)
                if self.path == "/report":
                    emit("progress", text="已写出报告与证据索引", round=value["round"], node=self.node_id)
            super().send_json(status, value)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        flow = compile_workflow(workspace, endpoint=f"http://127.0.0.1:{server.server_port}{prefix}", scope=scope)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            executor = portable_runtime.execute_graph if os.environ.get("PAPER_HOST_ENGINE") == "portable" or os.name == "nt" else execute_graph
            diagnostics = executor(flow, server.server_port)
        finally:
            server.shutdown()
    report_path = STATE / run_id / "report.json"
    if Handler.failure or not report_path.is_file():
        raise RuntimeError(Handler.failure or f"n8n 未生成报告：{diagnostics}")
    return report_path


def tool_paths(workspace):
    templates = {
        node["name"]: node["parameters"]["url"].removeprefix("http://127.0.0.1:5689")
        for node in json.loads(N8N_FILE.read_text(encoding="utf-8"))["nodes"]
        if node["type"] == "n8n-nodes-base.httpRequest"
    }
    paths = {}
    for node in workspace["nodes"]:
        stage = node["stage"]
        if stage == "mcp":
            paths[node["id"]] = "/mcp"
        elif BY_STAGE[stage]["template"] in templates:
            paths[node["id"]] = templates[BY_STAGE[stage]["template"]]
    return paths


def execute_graph(flow, port):
    node = ROOT / "runtime" / "node24" / "bin" / "node"
    cli = ROOT / "runtime-pnpm" / "node_modules" / "n8n" / "bin" / "n8n"
    if not node.is_file() or not cli.is_file():
        raise ValueError("找不到已有的本机 n8n 运行环境。")
    with tempfile.TemporaryDirectory(prefix="engine-", dir=STATE) as directory:
        home = Path(directory)
        graph = home / "workflow.json"
        graph.write_text(json.dumps(flow, ensure_ascii=False), encoding="utf-8")
        env = {
            "HOME": str(home),
            "PATH": f"{node.parent}:/usr/bin:/bin",
            "TMPDIR": str(home),
            "N8N_USER_FOLDER": str(home),
            "N8N_DIAGNOSTICS_ENABLED": "false",
            "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
            "N8N_TEMPLATES_ENABLED": "false",
            "N8N_COMMUNITY_PACKAGES_ENABLED": "false",
            "N8N_BLOCK_ENV_ACCESS_IN_NODE": "true",
            "N8N_SSRF_PROTECTION_ENABLED": "true",
            "N8N_SSRF_ALLOWED_IP_RANGES": "127.0.0.1/32",
            "N8N_LISTEN_ADDRESS": "127.0.0.1",
            "N8N_RUNNERS_MODE": "external",
            "N8N_RUNNERS_BROKER_PORT": "0",
            "N8N_RUNNERS_AUTH_TOKEN": secrets.token_urlsafe(32),
            "EXECUTIONS_TIMEOUT_MAX": "3600",
        }
        command = [str(node), str(cli)]
        if Path("/usr/bin/sandbox-exec").is_file():
            profile = home / "engine.sb"
            profile.write_text(
                f'''(version 1)
(allow default)
(deny file-read-data (require-all (subpath {json.dumps(str(Path.home()))}) (require-not (subpath {json.dumps(str(ROOT))}))))
(deny file-write* (require-all (require-not (subpath {json.dumps(str(home))})) (require-not (literal "/dev/null"))))
(deny network*)
(allow network* (remote ip "localhost:{port}") (local ip "localhost:*") (local unix-socket))
(deny process-exec (require-not (literal {json.dumps(str(node))})))
''', encoding="utf-8",
            )
            command = ["/usr/bin/sandbox-exec", "-f", str(profile), *command]

        with (home / "n8n.log").open("w+", encoding="utf-8") as log:
            imported = subprocess.run(
                [*command, "import:workflow", f"--input={graph}"],
                cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=90,
            )
            if imported.returncode:
                log.seek(0)
                detail = log.read()[-1000:].strip()
                raise RuntimeError(f"n8n 导入失败：{detail}")
            subprocess.run(
                [*command, "execute", f"--id={flow['id']}", "--rawOutput"],
                cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=3650,
            )
            log.seek(0, os.SEEK_END)
            position = log.tell()
            log.seek(max(0, position - 1600), os.SEEK_SET)
            return log.read().strip()


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--materials", type=Path, nargs="+")
    mode.add_argument("--studio", action="store_true")
    mode.add_argument("--validate", action="store_true")
    mode.add_argument("--export-n8n", action="store_true")
    mode.add_argument("--list-mcp", action="store_true")
    mode.add_argument("--preview-hooks", action="store_true")
    mode.add_argument("--preview-prompt", choices=list(PROMPT_CATALOG))
    mode.add_argument("--preview-mask", type=Path)
    parser.add_argument("--workspace-stdin", action="store_true")
    parser.add_argument("--extensions", action="store_true")
    parser.add_argument("--acceptance-plan", type=Path)
    parser.add_argument("--prompt-phase", choices=("candidate", "design", "feedback"), default="candidate")
    args = parser.parse_args()
    if args.preview_mask is not None:
        if args.acceptance_plan is None:
            raise ValueError("预览前请选择锁定的验收计划。")
        source = load_paths([args.preview_mask])
        normalize(source)
        raw = source[0][1]
        plan = validate_plan(load_plan(args.acceptance_plan), digest(raw))
        blind_execution_plan(plan)
        emit("mask", text=methods_view(raw.decode("utf-8-sig"), plan)["markdown"])
        return
    if args.studio:
        defaults = default_workspace()
        error = None
        try:
            workspace = load_workspace()
        except (ValueError, OSError) as exc:
            workspace = defaults
            error = f"保存的工作区无法加载：{exc}；已显示内置模板。"
        prompts = {key: {**item, "schema": MODEL_FORMATS.get(key)} for key, item in PROMPT_CATALOG.items()}
        emit("studio", workspace=workspace, defaults=defaults, stages=STAGES, prompts=prompts,
             starters=STARTER_FILES, path=str(SAVED_WORKSPACE), text=error)
        return
    if args.list_mcp:
        load_settings()
        raw = sys.stdin.buffer.read(192_001)
        if len(raw) > 192_000:
            raise ValueError("MCP 配置过长。")
        with tempfile.TemporaryDirectory(prefix="paper-mcp-") as folder:
            result = invoke_mcp(read_mcp(raw.decode(), list_only=True), Path(folder), list_only=True)
        emit("tools", tools=result)
        return
    if args.workspace_stdin:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ValueError("工作区 JSON 超过 512 KiB。")
        workspace = json.loads(raw)
    else:
        workspace = load_workspace()
    workspace = validate_workspace(workspace, runnable=not (args.validate or args.preview_hooks or args.preview_prompt))
    if args.preview_prompt:
        role = args.preview_prompt
        phase = {"design": {"phase": "design"}, "feedback": {"final_feedback": []}}.get(args.prompt_phase, {})
        if role in {"audit_design", "audit_feedback"}:
            text = workspace["prompts"][role]
        else:
            skills = [
                skill_context(node["config"]) for node in workspace["nodes"]
                if node["stage"] == "skill" and node["enabled"] and role in node["targets"]
            ]
            text = model_instructions(role, phase, workspace["prompts"], skills)
        emit("prompt", text=text)
        return
    if args.preview_hooks:
        preview = preview_bindings(workspace["nodes"], tool_paths(workspace))
        emit("bindings", **preview)
        return
    if args.validate:
        emit("workspace", workspace=workspace)
        return
    if args.export_n8n:
        emit("n8n", workflow=compile_workflow(workspace))
        return
    request = {"mode": "demo", "profile": "desktop"}
    files = None
    active_extensions = any(node["stage"] in EXTENSIONS and node["enabled"] for node in workspace["nodes"])
    if args.materials is not None:
        if active_extensions and not args.extensions:
            raise ValueError("请确认启用扩展，或在画布停用 Skill、MCP 和 Hook 后再运行。")
        load_settings()
        if args.acceptance_plan is None:
            raise ValueError("真实验收须在论文入口选择验收计划 JSON。")
        request["acceptance_plan"] = load_plan(args.acceptance_plan)
        files = load_paths(args.materials)
        request["mode"] = "live"

    os.umask(0o077)
    coordinator.STATE = STATE
    coordinator.WORKSPACE_PROMPTS = workspace["prompts"]
    coordinator.AGENT_ROUTES = workspace["agent_routes"]
    coordinator.initialize(recover_interrupted=False)
    scope = coordinator.intake(request, files)
    directory = STATE / scope["run_id"]
    if bridge_run := os.environ.get("PAPER_BRIDGE_RUN_ID"):
        if not re.fullmatch(r"[0-9a-f]{32}", bridge_run):
            raise ValueError("Invalid control-plane run ID.")
        (directory / "control-id").write_text(bridge_run, encoding="utf-8")
    # Record exactly what was run without writing any API credentials into the workspace.
    (directory / "workspace.json").write_text(json.dumps(workspace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    start = next(node["id"] for node in workspace["nodes"] if node["stage"] == "start")
    emit("started", path=str(directory), node=start)
    try:
        path = run_n8n(scope, workspace, args.extensions and active_extensions)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
        rounds = [int(p.stem.split("-")[-1]) for p in directory.glob("candidate-[1-3].json")]
        coordinator.incomplete_report(scope["run_id"], max(rounds, default=scope["round"]), request["mode"], ["workflow"])
        raise
    emit("complete", path=str(path), report=json.loads(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        emit("error", text=str(exc))
        raise SystemExit(1)
