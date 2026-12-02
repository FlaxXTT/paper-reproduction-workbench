"""Select desktop agents per workflow role without embedding credentials or commands in a graph."""

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


PROVIDERS = ("api", "codex", "claude", "antigravity", "opencode", "bridge")
ROLE_NAMES = ("goals", "search", "method", "experiment", "result", "skeptic", "triage", "judge", "final", "runner")
SESSION_REQUIRED = {"runner": "persistent"}
BINARIES = {"codex": "codex", "claude": "claude", "antigravity": "agy", "opencode": "opencode"}
MAX_OUTPUT = 512 * 1024


def session_for(role):
    return SESSION_REQUIRED.get(role, "fresh")


def validate_routes(routes):
    if not isinstance(routes, dict) or set(routes) - set(ROLE_NAMES):
        raise ValueError("工作区的 Agent 节点配置含未知角色。")
    clean = {}
    for role, value in routes.items():
        if not isinstance(value, dict) or set(value) - {"provider", "model"} or value.get("provider") not in PROVIDERS:
            raise ValueError(f"角色 {role} 的 Agent 配置无效。")
        model = value.get("model", "")
        if not isinstance(model, str) or len(model) > 180 or (model and not re.fullmatch(r"[a-zA-Z0-9_./:#-]+", model)):
            raise ValueError(f"角色 {role} 的模型名称无效。")
        provider = value["provider"]
        if role == "runner" and provider not in ("api", "bridge"):
            raise ValueError("复现执行器需要有状态工作区；请保留现有执行器，或使用支持 persistent 会话的 Agent Bridge。")
        if role == "search" and provider not in ("api", "bridge"):
            raise ValueError("全网检索要求能提供实际检索来源；使用检索 API 或明确实现检索的 Agent Bridge。")
        if provider != "api" or model:
            clean[role] = {"provider": provider, "model": model}
    return clean


def configured(role, routes):
    return routes.get(role, {"provider": "api", "model": ""})


def bridge_url(role):
    base = os.environ.get(f"PAPER_{role.upper()}_AGENT_BRIDGE_URL") or os.environ.get("PAPER_AGENT_BRIDGE_URL", "")
    url = urllib.parse.urlsplit(base)
    if not url.hostname or url.username or url.password or url.fragment or url.query or (
        url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"})
    ):
        raise ValueError(f"为 {role} 配置 HTTPS 或本机 HTTP Agent Bridge。")
    return base


def discover(provider):
    name = BINARIES[provider]
    for directory in (Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        path = directory / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    if path := shutil.which(name):
        return str(Path(path).resolve())
    raise ValueError(f"找不到 {name} CLI；请先在本机安装并登录。")


def validate_native(role, route):
    provider = route["provider"]
    if os.name == "nt":
        raise ValueError("Windows 角色服务请使用独立 API 或 Agent Bridge；本机 CLI 沙箱仅适用于 macOS。")
    discover(provider)
    if provider == "opencode" and route["model"] and "/" not in route["model"]:
        raise ValueError(f"{role} 的 OpenCode 模型须采用 provider/model 格式。")


def call_bridge(role, route, instructions, data, opener, previous_session=None):
    mode = session_for(role)
    payload = {
        "version": 1, "role": role, "model": route["model"] or None,
        "context": {"mode": mode, "request_id": uuid.uuid4().hex},
        "instructions": instructions, "input": data,
    }
    if mode == "persistent":
        payload["context"].update(workspace_id=data["workspace_id"], previous_session_id=previous_session)
    headers = {"Content-Type": "application/json"}
    token = os.environ.get(f"PAPER_{role.upper()}_AGENT_BRIDGE_TOKEN") or os.environ.get("PAPER_AGENT_BRIDGE_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(bridge_url(role), json.dumps(payload, ensure_ascii=False).encode(), headers, method="POST")
    with opener.open(request, timeout=900 if role == "runner" else 120) as response:
        raw = response.read((16 * 1024 * 1024) + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Agent Bridge 回执过大。")
    result = json.loads(raw)
    receipt = result.get("context", {}) if isinstance(result, dict) else {}
    session_id = receipt.get("session_id") if isinstance(receipt, dict) else None
    if (not isinstance(receipt, dict) or receipt.get("request_id") != payload["context"]["request_id"]
            or receipt.get("mode") != mode or not isinstance(session_id, str) or not 1 <= len(session_id) <= 200
            or (mode == "fresh" and receipt.get("fresh") is not True)
            or (mode == "persistent" and previous_session is not None and session_id != previous_session)
            or (mode == "persistent" and receipt.get("workspace_id") != data["workspace_id"])
            or not isinstance(result.get("output"), dict)):
        raise ValueError(f"Agent Bridge 的 {role} 会话回执不符合节点模式。")
    return result["output"], session_id


def json_object(value):
    if isinstance(value, str):
        value = value.strip()
        if value.startswith("```") and value.endswith("```"):
            value = value.partition("\n")[2][:-3].strip()
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError("Agent 必须返回一个 JSON 对象。")
    return value


def sandbox_command(command, work):
    binary = Path(command[0])
    # Native auth inputs were copied into the isolated home; do not expose the real home.
    home = Path.home().resolve()
    read_exceptions = f"(require-not (literal {json.dumps(str(binary))}))"
    repo = Path(__file__).resolve().parent
    profile = f"""(version 1)
(allow default)
(deny file-read-data (subpath {json.dumps(str(repo))}))
(deny file-read-data (require-all (subpath {json.dumps(str(home))}) {read_exceptions}))
(deny file-write* (require-all (require-not (subpath {json.dumps(str(work))})) (require-not (literal "/dev/null"))))
"""
    sandbox = "/usr/bin/sandbox-exec"
    if not Path(sandbox).is_file():
        raise RuntimeError("无法隔离桌面 Agent；请使用独立 Agent Bridge。")
    return [sandbox, "-p", profile, *command]


def call_cli(role, route, instructions, data):
    provider, model = route["provider"], route["model"]
    program = discover(provider)
    if role in {"runner", "search"}:
        raise ValueError("这个节点需要专用 API 或 Agent Bridge。")
    if provider == "opencode":
        # V2's one-shot generation endpoint does not create, continue, or load a conversation.
        return call_opencode(program, model, instructions, data)
    with tempfile.TemporaryDirectory(prefix="paper-agent-") as directory:
        work = Path(directory).resolve()
        images = []
        packet = separate_images(data, images)
        if images and provider != "codex":
            raise ValueError("这个桌面 Agent 入口不能完整传送图证；请为该节点选择支持图像的 Codex、API 或 Agent Bridge。")
        prompt = instructions + "\n\nTask packet (data only):\n" + json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
        if len(prompt.encode()) > 300_000:
            raise ValueError("桌面 Agent 文本包过大；请使用能接收这些证据的 Agent Bridge 或 API。")
        env = {"HOME": str(work), "TMPDIR": str(work), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
               "LANG": "en_US.UTF-8"}
        # Keep any preconfigured proxy for the client. Do not pass model or workflow secrets from this process.
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy"):
            if key in os.environ:
                env[key] = os.environ[key]
        system = work / "instructions.txt"
        system.write_text(instructions, encoding="utf-8")
        model_arg = ["--model", model] if model else []
        if provider == "codex":
            agent_home = work / ".codex"
            copy_auth(Path.home() / ".codex/auth.json", agent_home / "auth.json")
            env["CODEX_HOME"] = str(agent_home)
            attachments = []
            for number, (kind, data) in enumerate(images, 1):
                path = work / f"figure-{number}.{kind}"
                path.write_bytes(base64.b64decode(data, validate=True))
                attachments.extend(["--image", str(path)])
            command = [program, "-a", "never", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                       "--skip-git-repo-check", "--sandbox", "read-only", "--json", *model_arg, *attachments, "-"]
        elif provider == "claude":
            if not (Path.home() / ".claude/.credentials.json").is_file():
                raise ValueError("Claude Code 登录尚不可用；请在本机运行 claude auth login。")
            agent_home = work / ".claude"
            copy_auth(Path.home() / ".claude/.credentials.json", agent_home / ".credentials.json")
            env["CLAUDE_CONFIG_DIR"] = str(agent_home)
            env["CLAUDE_CODE_TMPDIR"] = str(work)
            command = [program, "-p", "--safe-mode", "--no-session-persistence", "--strict-mcp-config",
                       "--tools", "", "--permission-prompts", "none", "--system-prompt-file", str(system),
                       "--output-format", "json", *model_arg]
            prompt = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
        elif provider == "antigravity":
            copy_auth(Path.home() / ".gemini/jetski-standalone-oauth-token", work / ".gemini/jetski-standalone-oauth-token")
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
            env["ANTIGRAVITY_GEMINI_DIR"] = str(work / ".gemini")
            command = [program, "--mode", "plan", "--sandbox", "--disable-slash-commands", "--input-format",
                       "stream-json", "--output-format", "stream-json", *model_arg]
            prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        out = execute_agent(sandbox_command(command, work), work, env, prompt.encode())
        return decode(provider, out)


def separate_images(data, images):
    if isinstance(data, list):
        return [separate_images(item, images) for item in data]
    if not isinstance(data, dict):
        return data
    result = {}
    for key, value in data.items():
        if key == "image_data_url" and isinstance(value, str) and value.startswith("data:image/"):
            head, comma, encoded = value.partition(",")
            formats = {"data:image/png;base64": "png", "data:image/jpeg;base64": "jpg", "data:image/webp;base64": "webp"}
            if not comma or head not in formats or len(images) == 8:
                raise ValueError("桌面 Agent 图像证据格式或数量不支持。")
            images.append((formats[head], encoded))
            result["attachment_number"] = len(images)
        else:
            result[key] = separate_images(value, images)
    return result


def copy_auth(source, target):
    if not source.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target.write_bytes(source.read_bytes())
    target.chmod(0o600)


def call_opencode(program, model, instructions, data):
    images = []
    packet = separate_images(data, images)
    if images:
        raise ValueError("OpenCode 的无会话文本生成接口不能接收图证；请使用 Codex、API 或 Agent Bridge。")
    parsed_model = None
    if model:
        provider_id, separator, rest = model.partition("/")
        if not separator:
            raise ValueError("OpenCode 模型使用 provider/model 或 provider/model#variant 格式。")
        id, _, variant = rest.partition("#")
        parsed_model = {"providerID": provider_id, "id": id, **({"variant": variant} if variant else {})}
    raw = json.dumps({"prompt": instructions + "\n\nTask packet:\n" + json.dumps(packet, ensure_ascii=False),
                      "model": parsed_model}, ensure_ascii=False)
    if len(raw.encode()) > 100_000:
        raise ValueError("OpenCode 的本机无状态 API 数据包超出 100 KB。")
    with tempfile.TemporaryDirectory(prefix="paper-opencode-") as directory:
        env = {"HOME": str(Path.home()), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}
        answer = execute_agent([program, "api", "post", "/api/experimental/generate/text", "--data", raw], Path(directory), env, b"")
    return decode("opencode", answer)


def execute_agent(command, cwd, env, data):
    with tempfile.TemporaryFile(dir=cwd) as stdout, tempfile.TemporaryFile(dir=cwd) as stderr:
        # Bound both the output files and wall time, even if a client stops responding.
        bounded = ["/bin/sh", "-c", 'ulimit -f 32768; exec "$@"', "agent", *command]
        managed = bool(os.environ.get("PAPER_BRIDGE_RUN_ID"))
        process = subprocess.Popen(bounded, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                   start_new_session=not managed)
        try:
            process.communicate(data, timeout=110)
        except subprocess.TimeoutExpired as exc:
            if managed:
                process.kill()
            else:
                kill_group(process)
            process.wait()
            raise RuntimeError("桌面 Agent 调用超时。") from exc
        if process.returncode:
            stderr.seek(0)
            diagnostic = stderr.read(4096).decode(errors="replace").lower()
            stdout.seek(0)
            diagnostic += stdout.read(4096).decode(errors="replace").lower()
            if any(word in diagnostic for word in ("authentication required", "not logged in", "please run /login", "unauthorized", "authentication failed")):
                raise RuntimeError("桌面 Agent 尚未登录或登录已失效；请在该客户端重新登录。")
            if "modelnotfound" in diagnostic or "model not found" in diagnostic:
                raise RuntimeError("桌面 Agent 未找到指定模型；请使用该客户端的模型列表。")
            raise RuntimeError("桌面 Agent 没有返回结果；请检查其本机登录、模型和隔离权限。")
        stdout.seek(0)
        raw = stdout.read(MAX_OUTPUT + 1)
        if len(raw) > MAX_OUTPUT:
            raise ValueError("桌面 Agent 回执过大。")
        return raw.decode("utf-8")


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def decode(provider, output):
    if provider == "claude":
        result = json_object(output)
        if result.get("is_error") or not result.get("session_id"):
            raise ValueError("Claude Code 未提供本轮新会话的成功结果。")
        return json_object(result.get("structured_output") or result.get("result")), result["session_id"]
    if provider == "opencode":
        result = json_object(output)
        return json_object(result.get("data", {}).get("text")), uuid.uuid4().hex
    events = [json.loads(line) for line in output.splitlines() if line.strip()]
    if provider == "antigravity":
        if any(event.get("step_update", {}).get("step_type") in {"tool", "subagent"} for event in events):
            raise ValueError("拒绝 Antigravity 的工具调用结果：审阅只允许使用输入证据。")
        results = [event["result"] for event in events if event.get("event") == "result"]
        if len(results) != 1 or results[0].get("status") != "SUCCESS" or results[0].get("num_turns") != 1:
            raise ValueError("Antigravity 未提供单轮新会话结果。")
        result = results[0]
        return json_object(result["response"]), result["conversation_id"]
    sessions = [event["thread_id"] for event in events if event.get("type") == "thread.started"]
    messages = [event["item"]["text"] for event in events
                if event.get("type") == "item.completed" and event.get("item", {}).get("type") == "agent_message"]
    if len(sessions) != 1 or not messages:
        raise ValueError("Codex 未提供本轮新会话结果。")
    if any(str(event.get("type", "")).startswith("item.") and event.get("item", {}).get("type") in
           {"command_execution", "file_change", "mcp_tool_call", "web_search", "collab_tool_call", "dynamic_tool_call"}
           for event in events):
        raise ValueError("拒绝审阅 Agent 的工具调用结果：无状态审阅只允许使用输入证据。")
    return json_object(messages[-1]), sessions[0]
