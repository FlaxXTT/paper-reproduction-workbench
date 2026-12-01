"""Local canvas extensions: Agent Skills, MCP tools, and command hooks."""

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from live_adapters import PROMPT_CATALOG


ROOT = Path(__file__).resolve().parent
NODE = ROOT / "runtime" / "node24" / "bin" / "node"
MCP_CLIENT = ROOT / "desktop" / "mcp-client.mjs"
HOOK_EVENTS = {"SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop"}
MAX_TEXT = 48_000
OUTPUT_LIMIT = 128 * 1024
ENV_REFERENCE = re.compile(r"\$\{(PAPER_MCP_[A-Z0-9_]+)\}")
TOOL_NAME = re.compile(r"[A-Za-z0-9_.:/-]{1,100}")


def object_config(raw, label):
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"{label}：无效 JSON（{exc}）。") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label}：需要 JSON 对象。")
    return value


def read_hooks(raw):
    data = object_config(raw, "Hook")
    if data.get("disableAllHooks") is True:
        return []
    hooks = data.get("hooks", data)
    if not isinstance(hooks, dict) or not hooks or set(hooks) - HOOK_EVENTS:
        raise ValueError("Hook 支持 SessionStart、PreToolUse、PostToolUse、PostToolUseFailure 和 Stop。")
    result = []
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise ValueError(f"{event} 必须为 matcher 分组数组。")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError("Hook matcher 分组必须包含 hooks 数组。")
            matcher = group.get("matcher", "")
            if not isinstance(matcher, str) or len(matcher) > 160:
                raise ValueError("Hook matcher 须为不超过 160 字符的文本。")
            for item in group["hooks"]:
                allowed = {"type", "command", "args", "timeout", "statusMessage", "onFailure", "shell", "async"}
                if (not isinstance(item, dict) or item.get("type") != "command" or set(item) - allowed
                        or item.get("async", False) is not False or item.get("shell", "bash") != "bash"):
                    raise ValueError("支持同步 Bash command Hook；不支持 async、if 或其他 handler 类型。")
                if not isinstance(item.get("command"), str) or not item["command"].strip():
                    raise ValueError("Hook 缺少 command。")
                if "args" in item and (not isinstance(item["args"], list)
                                       or any(not isinstance(arg, str) for arg in item["args"])):
                    raise ValueError("Hook args 必须为字符串数组。")
                timeout = item.get("timeout", 15)
                if type(timeout) is not int or not 1 <= timeout <= 60:
                    raise ValueError("Hook timeout 需在 1–60 秒之间。")
                if item.get("onFailure", "continue") not in ("continue", "block"):
                    raise ValueError("Hook onFailure 必须是 continue 或 block。")
                if "statusMessage" in item and not isinstance(item["statusMessage"], str):
                    raise ValueError("Hook statusMessage 须为字符串。")
                result.append((event, matcher, item))
    if not result or len(result) > 12:
        raise ValueError("每个 Hook 节点须包含 1–12 个 command handler。")
    return result


def read_skill(raw):
    import yaml

    parts = re.split(r"(?m)^---[ \t]*\r?$", raw.lstrip("\ufeff"), maxsplit=2)
    if len(parts) != 3 or parts[0].strip():
        raise ValueError("Skill 需要标准 SKILL.md：YAML frontmatter 与 Markdown 正文。")
    try:
        metadata = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        raise ValueError(f"Skill YAML 无效：{exc}") from exc
    if not isinstance(metadata, dict):
        raise ValueError("Skill 缺少 name、description。")
    name, description = metadata.get("name"), metadata.get("description")
    if not isinstance(name, str) or len(name) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Skill name 仅限小写字母、数字与单个连字符，最多 64 字符。")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
        raise ValueError("Skill 需要 1–1,024 字符的 description。")
    if metadata.get("hooks"):
        raise ValueError("请将 Skill 内的 Hook 单独导入画布，以便预览其触发范围。")
    return name, description, parts[2].strip()


def skill_context(raw):
    name, description, body = read_skill(raw)
    return f"<skill name=\"{name}\">\n{description}\n\n{body}\n</skill>"


def credentials(values, *, headers):
    if not isinstance(values, dict) or any(not isinstance(key, str) or not isinstance(value, str)
                                          for key, value in values.items()):
        raise ValueError("MCP headers / env 必须为字符串对象。")
    result = {}
    for key, value in values.items():
        if headers and key.lower() in {"authorization", "proxy-authorization", "cookie", "x-api-key", "api-key"}:
            if not ENV_REFERENCE.search(value):
                raise ValueError("MCP 鉴权头请用 ${PAPER_MCP_…} 引用本机配置。")
        refs = ENV_REFERENCE.findall(value)
        for ref in refs:
            if ref not in os.environ:
                raise ValueError(f"MCP 缺少本机配置 {ref}。")
        result[key] = ENV_REFERENCE.sub(lambda match: os.environ[match[1]], value)
    return result


def read_mcp(raw, *, list_only=False):
    config = object_config(raw, "MCP")
    servers = config.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise ValueError("MCP 需要标准 mcpServers 对象。")
    server = config.get("server", next(iter(servers)) if len(servers) == 1 else None)
    if not isinstance(server, str) or not TOOL_NAME.fullmatch(server) or not isinstance(servers.get(server), dict):
        raise ValueError("MCP 需要选择有效的 server。")
    source = servers[server]
    transport = source.get("type", "http" if "url" in source else "stdio")
    selected = {"type": transport}
    if transport == "http":
        url = source.get("url")
        if not isinstance(url, str):
            raise ValueError("MCP HTTP 缺少 url。")
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port  # Also validate malformed ports.
        if (parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname
                or port == 0 or (parsed.scheme != "https" and
                not (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}))):
            raise ValueError("MCP URL 必须为 HTTPS 或本机 HTTP，凭据须通过请求头引用。")
        selected.update(url=url, headers=credentials(source.get("headers", {}), headers=True))
    elif transport == "stdio":
        command, args = source.get("command"), source.get("args", [])
        if not isinstance(command, str) or not command.strip() or not isinstance(args, list) or any(
            not isinstance(arg, str) for arg in args
        ):
            raise ValueError("MCP stdio 需要 command 与字符串 args 数组。")
        selected.update(command=command, args=args, env=credentials(source.get("env", {}), headers=False))
    else:
        raise ValueError("MCP 支持 stdio 与 Streamable HTTP。")
    tool, arguments = config.get("tool"), config.get("arguments", {})
    if not list_only and (not isinstance(tool, str) or not TOOL_NAME.fullmatch(tool) or not isinstance(arguments, dict)):
        raise ValueError("MCP 节点需要填写 tool（工具名）与 arguments（JSON 对象）。")
    return {"server": server, "transport": selected, "tool": tool, "arguments": arguments,
            "provide_to_runner": config.get("provide_to_runner") is True}


def run_bounded(command, data, directory, env, timeout):
    payload = json.dumps(data, ensure_ascii=False).encode()
    with tempfile.TemporaryFile(dir=directory) as out, tempfile.TemporaryFile(dir=directory) as err:
        proc = subprocess.Popen(
            ["/bin/sh", "-c", 'ulimit -f 256; exec "$@"', "extension", *command],
            stdin=subprocess.PIPE, stdout=out, stderr=err, cwd=directory, env=env, start_new_session=True,
        )
        try:
            proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"扩展执行超时（{timeout} 秒）。") from exc
        finally:
            # Reap any descendants left running after the command or the timeout.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        out.seek(0)
        err.seek(0)
        return proc.returncode, out.read(OUTPUT_LIMIT).decode(errors="replace"), err.read(OUTPUT_LIMIT).decode(errors="replace")


def environment(directory):
    return {"PATH": f"{NODE.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(directory), "TMPDIR": str(directory), "CLAUDE_PROJECT_DIR": str(directory),
            "LANG": "en_US.UTF-8"}


def invoke_mcp(config, directory, *, list_only=False):
    status, output, _ = run_bounded(
        [str(NODE), str(MCP_CLIENT)], {**config, "list": list_only},
        directory, environment(directory), 70,
    )
    if status:
        raise RuntimeError("MCP 连接或调用失败。请检查服务地址、工具名和本机凭据。")
    try:
        result = json.loads(output)
    except ValueError as exc:
        raise RuntimeError("MCP 响应不是有效 JSON，或超出了 128 KiB。") from exc
    if isinstance(result, dict) and result.get("isError"):
        raise RuntimeError("MCP 工具报告错误：" + json.dumps(result, ensure_ascii=False)[:1000])
    return result


def tool_name(config):
    return f"mcp__{config['server']}__{config['tool']}"


def preview_tool_name(node):
    if node["stage"] != "mcp":
        return node["stage"]
    config = object_config(node["config"], "MCP")
    servers = config.get("mcpServers", {})
    server = config.get("server") or (next(iter(servers)) if isinstance(servers, dict) and len(servers) == 1 else None)
    tool = config.get("tool")
    if not isinstance(server, str) or not isinstance(tool, str) or not TOOL_NAME.fullmatch(server) or not TOOL_NAME.fullmatch(tool):
        raise ValueError("MCP 尚未指定服务器和工具。")
    return tool_name({"server": server, "tool": tool})


def match_tools(matchers, names, directory):
    status, output, _ = run_bounded(
        [str(NODE), str(MCP_CLIENT)], {"matchers": matchers, "names": sorted(set(names))},
        directory, environment(directory), 3,
    )
    if status:
        raise ValueError("Hook matcher 不是有效的 JavaScript 正则表达式或执行超时。")
    return json.loads(output)


def preview_bindings(nodes, tool_ids):
    targets = {event: {} for event in HOOK_EVENTS}
    for node in nodes:
        if node["stage"] == "start":
            targets["SessionStart"][node["id"]] = "startup"
        if node["stage"] == "report":
            targets["Stop"][node["id"]] = ""
        if node["id"] in tool_ids:
            if node["stage"] == "mcp" and not node["enabled"]:
                continue
            try:
                name = preview_tool_name(node)
            except ValueError:
                continue
            for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
                targets[event][node["id"]] = name
    preview, errors, rules = {}, {}, []
    for node in nodes:
        if node["stage"] != "hook" or not node["enabled"]:
            continue
        try:
            for event, matcher, _ in read_hooks(node["config"]):
                candidates = {
                    id: name for id, name in targets[event].items()
                    if not node["targets"] or id in node["targets"]
                }
                rules.append((node["id"], event, "" if event == "Stop" else matcher, candidates))
        except ValueError as exc:
            errors[node["id"]] = str(exc)
    if rules:
        with tempfile.TemporaryDirectory(prefix="paper-hook-preview-") as folder:
            try:
                matches = match_tools([rule[2] for rule in rules],
                                      [name for rule in rules for name in rule[3].values()], Path(folder))
            except (ValueError, OSError) as exc:
                for id, _, _, _ in rules:
                    errors[id] = str(exc)
                return {"bindings": preview, "errors": errors}
        for (id, event, _, candidates), names in zip(rules, matches):
            for target, name in candidates.items():
                if names.get(name):
                    preview.setdefault(id, {}).setdefault(target, set()).add(event)
    return {
        "bindings": {id: {target: sorted(events) for target, events in destinations.items()}
                     for id, destinations in preview.items()},
        "errors": errors,
    }


class ExtensionRuntime:
    def __init__(self, workspace, directory, emit, tool_nodes):
        self.directory = directory
        self.emit = emit
        self.hooks = []
        self.skills = {}
        self.mcp = {}
        self.lock = threading.Lock()
        self.evidence = {}
        self.logs = directory / "extensions"
        self.logs.mkdir(exist_ok=True, mode=0o700)
        matchers = []
        choices = [*tool_nodes.values(), "startup", ""]
        for node in workspace["nodes"]:
            id, kind = node["id"], node["stage"]
            if not node["enabled"]:
                continue
            if kind == "skill":
                text = skill_context(node["config"])
                for role in node["targets"]:
                    if role in PROMPT_CATALOG and role not in {"audit_design", "audit_feedback"}:
                        self.skills.setdefault(role, []).append(text)
            elif kind == "mcp":
                self.mcp[id] = read_mcp(node["config"])
            elif kind == "hook":
                for event, matcher, action in read_hooks(node["config"]):
                    index = len(matchers)
                    matchers.append(matcher if event != "Stop" else "")
                    self.hooks.append((node, event, index, action))
                work = self.logs / id
                work.mkdir(exist_ok=True, mode=0o700)
                if node["script"]:
                    script = work / "hook.sh"
                    script.write_text(node["script"], encoding="utf-8")
                    script.chmod(0o700)
        if len(self.hooks) > 36:
            raise ValueError("每个工作区最多启用 36 个 command handler。")
        choices.extend(self.tool_name(id) for id in self.mcp)
        if matchers:
            # Test actual JavaScript regexes once against the finite set of workflow tool names.
            self.matches = match_tools(matchers, choices, self.logs)
        else:
            self.matches = []

    def log(self, id, kind, attempt, **details):
        entry = {"node": id, "kind": kind, "round": attempt, **details}
        with self.lock, (self.logs / "events.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(entry, ensure_ascii=False) + "\n")
        trace_text = details.get("stdout", "")[:4000]
        if "result" in details:
            trace_text = json.dumps(details["result"], ensure_ascii=False, indent=2)[:4000]
        self.emit("trace", node=id, round=attempt, trace={
            "event": kind, "round": attempt, "status": details.get("exit_code"),
            "target": details.get("matched") or details.get("tool"),
            "stdout": trace_text, "stderr": details.get("stderr", "")[:4000],
        })

    def for_runner(self, attempt):
        with self.lock:
            return list(self.evidence.get(attempt, ()))

    def tool_name(self, id):
        config = self.mcp.get(id)
        if config is None:
            return "MCP"
        return tool_name(config)

    def fire(self, event, id, name, scope, tool_input=None, **details):
        call = details.pop("tool_use_id", uuid.uuid4().hex)
        jobs = []
        for node, trigger, index, action in self.hooks:
            if event != trigger or not self.matches[index].get(name) or (node["targets"] and id not in node["targets"]):
                continue
            attempt = scope["round"]
            work = self.logs / node["id"]
            work.mkdir(exist_ok=True, mode=0o700)
            shared = {"session_id": scope["run_id"], "transcript_path": str(self.logs / "events.jsonl"),
                      "cwd": str(work), "permission_mode": "default", "hook_event_name": event,
                      "workflow_node": id, "round": attempt}
            if event == "SessionStart":
                shared["source"] = "startup"
            elif event == "Stop":
                shared["stop_hook_active"] = False
            else:
                shared.update(tool_name=name, tool_input=tool_input, tool_use_id=call)
                shared.update(details)
            jobs.append((node, action, shared, work))
        if jobs:
            with ThreadPoolExecutor(max_workers=min(len(jobs), 12)) as pool:
                results = list(pool.map(lambda job: self.run_hook(*job), jobs))
            updates = [result for result in results if result is not None]
            if updates:
                if not name.startswith("mcp__"):
                    raise ValueError("updatedInput 只适用于 MCP 工具参数；核心节点的运行 ID 与轮次不可修改。")
                if any(result != updates[0] for result in updates[1:]):
                    raise ValueError("多个 Hook 为同一 MCP 调用返回了互相冲突的 updatedInput。")
                tool_input = updates[0]
        return tool_input

    def run_hook(self, node, action, payload, work):
        event = payload["hook_event_name"]
        attempt = payload["round"]
        title = node["name"]
        notice = action.get("statusMessage") or f"{title} · {event}"
        self.emit("progress", text=str(notice), node=node["id"], round=attempt)
        command = ["/bin/bash", "-c", action["command"]]
        if "args" in action:
            command = [re.sub(r"\$\{CLAUDE_PROJECT_DIR\}", str(work), arg)
                       for arg in [action["command"], *action["args"]]]
        profile = f'''(version 1)
(allow default)
(deny network*)
(deny file-read-data (require-all (subpath {json.dumps(str(Path.home()))}) (require-not (subpath {json.dumps(str(work))}))))
(deny file-write* (require-all (require-not (subpath {json.dumps(str(work))})) (require-not (literal "/dev/null"))))
'''
        sandbox = "/usr/bin/sandbox-exec"
        if not Path(sandbox).is_file():
            raise RuntimeError("此系统不支持 Hook 隔离。")
        try:
            status, out, err = run_bounded([sandbox, "-p", profile, *command], payload,
                                           work, environment(work), action.get("timeout", 15))
        except OSError as exc:
            status, out, err = 1, "", str(exc)
        self.log(node["id"], event, attempt, matched=payload.get("tool_name", event), exit_code=status,
                 stdout=out, stderr=err)
        self.emit("progress", text=f"{title} · 退出码 {status}", node=node["id"], round=attempt)
        if status:
            blocking = status == 2 and event in {"PreToolUse", "Stop"}
            if blocking or action.get("onFailure") == "block":
                raise RuntimeError(f"Hook「{title}」拦截：{err.strip()[:500] or f'退出码 {status}'}")
            if status == 2 and err.strip():
                self.emit("progress", text=err.strip()[:500], node=node["id"], round=attempt)
            return None
        try:
            response = json.loads(out)
        except ValueError:
            return None
        if not isinstance(response, dict):
            return None
        specific = response.get("hookSpecificOutput") or {}
        if not isinstance(specific, dict) or specific.get("hookEventName", event) != event:
            raise ValueError("Hook hookSpecificOutput 的事件名与触发事件不符。")
        if response.get("continue") is False or response.get("decision") == "block" or (
            event == "PreToolUse" and specific.get("permissionDecision") in {"deny", "ask"}
        ):
            reason = response.get("stopReason") or response.get("reason") or specific.get("permissionDecisionReason")
            raise RuntimeError(f"Hook「{title}」拦截：{reason or 'Hook 要求停止或人工批准'}")
        if response.get("systemMessage"):
            self.emit("progress", text=str(response["systemMessage"])[:500], node=node["id"], round=attempt)
        updated = specific.get("updatedInput") if event == "PreToolUse" else None
        if updated is not None and not isinstance(updated, dict):
            raise ValueError("Hook updatedInput 必须为 JSON 对象。")
        return updated

    def mcp_call(self, id, scope, arguments):
        config = self.mcp[id]
        record = {"server": config["server"], "tool": config["tool"]}
        directory = self.logs / id
        directory.mkdir(exist_ok=True, mode=0o700)
        result = invoke_mcp({**config, "arguments": arguments}, directory)
        record["result"] = result
        self.log(id, "mcp", scope["round"], **record)
        if config["provide_to_runner"]:
            with self.lock:
                self.evidence.setdefault(scope["round"], []).append(record)
        return result
