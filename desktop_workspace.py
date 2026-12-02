"""The editable desktop workspace and its translation to an n8n workflow."""

import json
import re
import uuid
from collections import defaultdict
from pathlib import Path

from desktop_extensions import MAX_TEXT
from agent_routes import validate_routes
from live_adapters import PROMPT_CATALOG


ROOT = Path(__file__).resolve().parent
from portable_runtime import state_path

SAVED_WORKSPACE = state_path(ROOT / "state" / "desktop") / "workspace.json"
N8N_FILE = ROOT / "paper-reproduction.n8n.json"
COORDINATOR = "http://127.0.0.1:5689"
INTAKE_NODES = ("运行合成演示", "载入合成 PDF", "接收论文 PDF", "读取 PDF 与运行模式", "登记运行与归档 PDF")
EXPORT_INTAKE = ("运行合成演示", "载入 Markdown 样本", "接收论文材料", "读取材料文件列表", "归档论文材料")
SCOPE_NODE = "__运行上下文"


def stage(id, template, title, group, icon, detail, x, y, ports=("继续",), prompts=()):
    return {
        "id": id, "template": template, "title": title, "group": group, "icon": icon,
        "detail": detail, "x": x, "y": y, "ports": list(ports), "prompts": list(prompts),
    }


STAGES = [
    stage("start", "运行合成演示", "论文入口", "准备", "tray.and.arrow.down",
          "提交 Markdown 或 LaTeX 正文，可附图表、参考文献。原件和规范化 Markdown 在这里归档。", 40, 90),
    stage("parse", "PDF → Markdown 与图表", "材料检查点", "准备", "doc.richtext",
          "旧工作区留下的材料检查点。新入口已归档材料，这个节点只转发运行状态。", 260, 90),
    stage("search", "检索官方及相关仓库", "全网代码检索", "准备", "magnifyingglass",
          "盲态流程在候选归档后才检索；作者代码和相似实现只供审阅，不送回复现方。", 480, 90, prompts=("search",)),
    stage("goals", "提取论文目标与容差", "锁定验收目标", "准备", "scope",
          "读取论文生成 limits，与独立验收计划一起锁定。所有数值检查通过后启动评审。", 700, 90, prompts=("goals",)),
    stage("runner", "投递长上下文复现", "长上下文复现", "复现与审计", "cloud",
          "在独立工作区只看方法和预先固定的执行协议；重跑收到不含结果的复验指令。", 920, 90, prompts=("runner",)),
    stage("method", "投递审计 A · 方法", "审计 · 方法", "复现与审计", "point.3.connected.trianglepath.dotted",
          "独立检查方法、实现与论文协议的一致性。", 1140, 90, prompts=("method", "audit_feedback")),
    stage("experiment", "投递审计 B · 实验", "审计 · 实验", "复现与审计", "flask",
          "独立检查环境、数据划分、种子、对照实验。", 1140, 250,
          prompts=("experiment", "audit_feedback")),
    stage("result", "投递审计 C · 结果", "审计 · 结果", "复现与审计", "chart.bar.xaxis",
          "独立检查数值、图表与原始证据来源。", 920, 250, prompts=("result", "audit_feedback")),
    stage("poll", "查收候选与三份意见", "汇合并发证据", "复现与审计", "arrow.triangle.merge",
          "按运行 ID 和轮次确认候选与三份审计结果；三项审计请求不共享历史。", 700, 250),
    stage("ready", "本轮回执已收齐？", "回执齐备？", "判断", "diamond",
          "按 ready 字段判定。未就绪时走等待回边。", 480, 250, ("就绪", "仍在运行")),
    stage("wait", "等待后再检查", "等待回执", "判断", "clock",
          "等待指定秒数，再检查任务状态。", 700, 390),
    stage("healthy", "有任务失败？", "任务出错？", "判断", "diamond",
          "按 failed 字段判定；出错时进入异常分支。", 260, 250, ("出错", "正常")),
    stage("error", "标记失败并保留证据", "保留失败记录", "输出", "exclamationmark.octagon",
          "停止此轮执行，保留已有的日志与证据。", 260, 390, ()),
    stage("adversarial", "对抗审阅 · 刻薄审阅 → 去除牛角尖", "对抗审阅", "终审", "arrow.left.arrow.right",
          "两位模型分别新开无状态请求。刻薄审阅的原始清单只交给去除牛角尖；仅保留有证据、可复验的修订项进入主链路。",
          1140, 290, prompts=("skeptic", "triage")),
    stage("judge", "证据仲裁 · 无对话历史", "证据仲裁", "终审", "scale.3d",
          "只接收目标、汇总意见、处理后的图表及证据。", 40, 250, prompts=("judge",)),
    stage("compare", "确定性对比指标", "实测指标对比", "终审", "number",
          "查看根据逐样本原始产物复算的指标和独立复跑断言；不采信单独上报的数字。", 40, 540),
    stage("final", "全证据独立终审", "独立终审", "终审", "checkmark.seal",
          "独立查看证据、上轮差异和逐项复验；复跑断言通过且没有未关闭的问题才验收。", 260, 540, prompts=("final",)),
    stage("approved", "达到验收目标？", "达到验收目标？", "判断", "diamond",
          "按 approved 字段决定交付或判断能否再跑。", 480, 540, ("通过", "退回")),
    stage("retry", "还有可用轮次？", "还有可用轮次？", "判断", "diamond",
          "继续时发起讨论；轮次用尽时将报告标为待人工复核。", 700, 540, ("重跑", "轮次用尽")),
    stage("feedback", "三路重新讨论 → 修订项", "退回讨论", "终审", "arrow.clockwise",
          "将终审意见分别发回三路审计，经仲裁后交给同一个复现工作区。", 920, 540,
          prompts=("audit_feedback", "method", "experiment", "result", "judge")),
    stage("report", "保存复现报告", "报告与证据", "输出", "shippingbox",
          "生成离线 report.html 原文/复现图表对照，以及 report.json 裁决与证据索引。", 1140, 540, ()),
    stage("skill", "", "Skill", "扩展", "book.closed",
          "读取标准 SKILL.md，将正文追加到绑定角色的提示词。", 260, 705, ()),
    stage("hook", "", "Hook", "扩展", "bolt",
          "按 Claude Code command Hook 格式，在节点或会话事件触发时执行脚本。", 480, 705, ()),
    stage("mcp", "", "MCP 工具", "扩展", "powerplug",
          "用标准 MCP 协议在此步骤调用工具。结果保存在运行证据中，可提供给复现执行器。", 700, 705),
]
BY_STAGE = {item["id"]: item for item in STAGES}
ATTACHMENTS = {"skill", "hook"}
EXTENSIONS = ATTACHMENTS | {"mcp"}
STARTER_FILES = {
    "skill": "---\nname: verification-checklist\ndescription: Apply a reproducibility evidence checklist.\n---\n\n"
             "For each target, record the dataset version, metric definition, seed and source evidence.\n",
    "hook": json.dumps({"hooks": {"PreToolUse": [{"matcher": "final", "hooks": [
        {"type": "command", "command": "/bin/bash", "args": ["./hook.sh"], "timeout": 15}
    ]}]}}, indent=2),
    "mcp": json.dumps({"mcpServers": {"local": {"type": "http", "url": "http://127.0.0.1:8765/mcp"}},
                       "server": "local", "tool": "example_tool", "arguments": {}, "provide_to_runner": False}, indent=2),
    "script": '#!/bin/bash\n/usr/bin/jq -c \'{systemMessage: ("Hook before " + .tool_name)}\'\n',
}


def default_workspace():
    source = json.loads(N8N_FILE.read_text(encoding="utf-8"))
    ids = {item["template"]: item["id"] for item in STAGES if item["template"]}
    links = [{"source": "start", "port": 0, "target": "search"}]
    for name, connection in source["connections"].items():
        if name in ids and ids[name] not in {"start", "parse"}:
            for port, outputs in enumerate(connection["main"]):
                links.extend({"source": ids[name], "port": port, "target": ids[item["node"]]}
                             for item in outputs if item["node"] in ids)
    rows = [
        ("01  论文材料、代码与复现", 90, ["start", "search", "goals", "runner", "method"]),
        ("02  并发审计与对抗审阅", 290, ["experiment", "result", "poll", "ready", "healthy", "adversarial"]),
        ("03  仲裁、验收与交付", 580, ["judge", "compare", "final", "approved", "retry", "feedback", "report"]),
    ]
    positions = {id: (40 + index * 220, y) for _, y, ids in rows for index, id in enumerate(ids)}
    positions.update(wait=(700, 430), error=(920, 430))
    return {
        "version": 1,
        "nodes": [{"id": item["id"], "stage": item["id"], "name": item["title"],
                   "x": positions[item["id"]][0], "y": positions[item["id"]][1], "delay": 2, "enabled": True,
                    "config": "", "script": "", "targets": []} for item in STAGES if item["id"] in positions],
        "links": links,
        "groups": [{"id": f"section-{index}", "name": name,
                    "nodes": ids + (["wait", "error"] if index == 1 else [])}
                   for index, (name, _, ids) in enumerate(rows)],
        "prompts": {key: item["text"] for key, item in PROMPT_CATALOG.items()},
        "agent_routes": {},
    }


def validate_workspace(workspace, *, runnable=False):
    if not isinstance(workspace, dict) or type(workspace.get("version")) is not int or workspace["version"] != 1:
        raise ValueError("无法读取工作区：支持工作区 JSON 版本 1。")
    nodes = workspace.get("nodes")
    links = workspace.get("links")
    prompts = workspace.get("prompts")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 60 or not isinstance(links, list) or len(links) > 120:
        raise ValueError("工作区支持 1–60 个节点和最多 120 根连线。")
    if not isinstance(prompts, dict) or any(
        key not in PROMPT_CATALOG or not isinstance(text, str) or not text.strip() or len(text) > 20000
        for key, text in prompts.items()
    ):
        raise ValueError("提示词须为受支持角色的非空文本，每项限 20,000 字符。")
    clean = {"version": 1, "nodes": [], "links": [], "groups": [],
             "agent_routes": validate_routes(workspace.get("agent_routes", {})),
             "prompts": {key: prompts.get(key, item["text"]) for key, item in PROMPT_CATALOG.items()}}
    names = set(INTAKE_NODES) | set(EXPORT_INTAKE)
    by_id = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("节点格式无效。")
        id, kind, name = (node.get(key) for key in ("id", "stage", "name"))
        if not isinstance(id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", id) or id in by_id:
            raise ValueError("节点 ID 无效或重复。")
        if not isinstance(kind, str) or kind not in BY_STAGE:
            raise ValueError("包含未知节点类型。")
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or name != name.strip()
                or name in names or name.startswith("__") or any(ord(char) < 32 for char in name)):
            raise ValueError(f"节点名称无效或重复：{name}。")
        if any(type(node.get(key)) is not int or not 0 <= node[key] <= 4000 for key in ("x", "y")):
            raise ValueError(f"节点超出画布范围：{name}。")
        delay = node.get("delay", 2)
        if type(delay) is not int or not 1 <= delay <= 30:
            raise ValueError("等待秒数须在 1–30 之间。")
        config, script = node.get("config", ""), node.get("script", "")
        enabled, targets = node.get("enabled", True), node.get("targets", [])
        if (not isinstance(config, str) or not isinstance(script, str) or max(len(config), len(script)) > MAX_TEXT
                or type(enabled) is not bool or not isinstance(targets, list) or len(targets) > 60
                or any(not isinstance(target, str) for target in targets)):
            raise ValueError(f"节点「{name}」的扩展配置无效。")
        clean["nodes"].append({"id": id, "stage": kind, "name": name, "x": node["x"], "y": node["y"], "delay": delay,
                               "config": config if kind in EXTENSIONS else "", "script": script if kind == "hook" else "",
                               "enabled": enabled, "targets": list(dict.fromkeys(targets)) if kind in ATTACHMENTS else []})
        by_id[id] = node
        names.add(name)
    starts = [node["id"] for node in clean["nodes"] if node["stage"] == "start"]
    if len(starts) != 1:
        raise ValueError("流程必须有一个论文入口。")
    for node in clean["nodes"]:
        available = set(PROMPT_CATALOG) - {"audit_design", "audit_feedback"}
        if node["stage"] == "hook":
            available = {id for id, item in by_id.items() if item["stage"] not in ATTACHMENTS}
        if set(node["targets"]) - available:
            raise ValueError(f"「{node['name']}」的扩展绑定引用了不存在的目标。")
    groups = workspace.get("groups", [])
    if not isinstance(groups, list) or len(groups) > 20:
        raise ValueError("工作区支持最多 20 个分组。")
    grouped = set()
    group_ids = set()
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("分组格式无效。")
        key, name, members = (group.get(field) for field in ("id", "name", "nodes"))
        if (not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key) or key in group_ids
                or not isinstance(name, str) or not 1 <= len(name.strip()) <= 50
                or any(ord(char) < 32 for char in name)
                or not isinstance(members, list) or not 1 <= len(members) <= len(nodes)
                or any(not isinstance(item, str) or item not in by_id or item in grouped for item in members)
                or len(set(members)) != len(members)):
            raise ValueError("分组有重复或无效的 ID、名称或成员。")
        group_ids.add(key)
        grouped.update(members)
        clean["groups"].append({"id": key, "name": name.strip(), "nodes": members})
    routes = defaultdict(dict)
    for link in links:
        if not isinstance(link, dict):
            raise ValueError("连线格式无效。")
        source, port, target = (link.get(key) for key in ("source", "port", "target"))
        if (not isinstance(source, str) or not isinstance(target, str) or source not in by_id or target not in by_id
                or source == target or target in starts or by_id[target]["stage"] in ATTACHMENTS or type(port) is not int
                or not 0 <= port < len(BY_STAGE[by_id[source]["stage"]]["ports"]) or port in routes[source]):
            raise ValueError("连线无效：每个输出口只能接一个有效目标。")
        routes[source][port] = target
        clean["links"].append({"source": source, "port": port, "target": target})

    upgrade_legacy_intake(clean, starts[0])
    if runnable:
        by_id = {node["id"]: node for node in clean["nodes"]}
        routes = defaultdict(dict)
        for link in clean["links"]:
            routes[link["source"]][link["port"]] = link["target"]
        root = starts[0]
        if 0 not in routes[root]:
            raise ValueError("请将论文入口连接到工作流的第一步。")
        visited, pending = set(), [root]
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            node = by_id[current]
            if len(routes[current]) != len(BY_STAGE[node["stage"]]["ports"]):
                raise ValueError(f"请连接「{node['name']}」的全部输出口。")
            pending.extend(routes[current].values())
        if not any(by_id[id]["stage"] == "report" for id in visited):
            raise ValueError("请将流程接到可达的报告节点。")
        # Removing the two bounded back-edges must leave an acyclic execution graph.
        # A wait→poll loop is budgeted by the execution timeout; feedback advances the round.
        active, checked = set(), set()

        def check_cycles(id):
            if id in active:
                raise ValueError("发现无界循环。回边请使用「等待回执 → 汇合并发证据」或「退回讨论 → 长上下文复现」。")
            if id in checked:
                return
            active.add(id)
            for destination in routes[id].values():
                kinds = by_id[id]["stage"], by_id[destination]["stage"]
                if kinds not in {("wait", "poll"), ("feedback", "runner")}:
                    check_cycles(destination)
            active.remove(id)
            checked.add(id)

        for id in visited:
            check_cycles(id)
    return clean


def upgrade_legacy_intake(workspace, start):
    nodes, links = workspace["nodes"], workspace["links"]
    incoming = [link for link in links if link["target"] == "parse"]
    outgoing = [link for link in links if link["source"] == "parse"]
    original = next((node for node in nodes if node["id"] == "parse" and node["stage"] == "parse"), None)
    stock = (original and original["name"] == "PDF 转换" and len(incoming) == len(outgoing) == 1
             and incoming[0]["source"] == start and outgoing[0]["target"] != start)
    # A Hook might refer to the old node via its binding or a matcher. Preserve that checkpoint.
    if stock and not any(node["stage"] == "hook" for node in nodes):
        incoming[0]["target"] = outgoing[0]["target"]
        links.remove(outgoing[0])
        nodes.remove(original)
        for group in workspace["groups"]:
            group["nodes"] = [id for id in group["nodes"] if id != "parse"]
        workspace["groups"] = [group for group in workspace["groups"] if group["nodes"]]
    for node in nodes:
        if node["stage"] == "goals" and node["name"] == "提取复现目标":
            if not any(other["name"] == "锁定验收目标" for other in nodes):
                node["name"] = "锁定验收目标"
        if node["stage"] == "parse" and node["name"] == "PDF 转换":
            title = "材料检查点"
            names = {other["name"] for other in nodes if other is not node}
            index = 2
            while title in names:
                title = f"材料检查点 {index}"
                index += 1
            node["name"] = title


def load_workspace():
    return validate_workspace(json.loads(SAVED_WORKSPACE.read_text(encoding="utf-8"))) if SAVED_WORKSPACE.exists() else default_workspace()


def compile_workflow(workspace, *, endpoint=COORDINATOR, scope=None):
    """Use n8n's real stage templates and compile the currently edited links."""
    if scope is None and workspace.get("agent_routes"):
        raise ValueError("外部 Agent 来源绑定须使用桌面工作区或本机 MCP 运行；n8n 节点图不能保留这些绑定。")
    workflow = json.loads(N8N_FILE.read_text(encoding="utf-8"))
    templates = {node["name"]: node for node in workflow["nodes"]}
    by_id = {node["id"]: node["name"] for node in workspace["nodes"]}
    root = next(node["id"] for node in workspace["nodes"] if node["stage"] == "start")
    nodes = []
    connections = {}
    for item in workspace["nodes"]:
        if item["stage"] in ATTACHMENTS or (scope is None and item["id"] == root):
            continue
        if item["stage"] == "mcp" and scope is None:
            raise ValueError("含 MCP 步骤的工作区请导出完整工作区 JSON；独立 n8n 画布不包含扩展运行器。")
        if item["stage"] == "mcp":
            node = templates["查收候选与三份意见"].copy()
            node["parameters"] = {**node["parameters"], "url": COORDINATOR + "/mcp"}
        else:
            node = templates[BY_STAGE[item["stage"]]["template"]].copy()
        node["parameters"] = node["parameters"].copy()
        node.update({"name": item["name"], "position": [item["x"], item["y"]],
                     "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"paper-desktop/{item['id']}"))})
        if node["type"] == "n8n-nodes-base.httpRequest":
            directory = f"{endpoint}/{item['id']}" if scope is not None else endpoint
            node["parameters"]["url"] = directory + node["parameters"]["url"].removeprefix(COORDINATOR)
        if item["stage"] == "wait":
            node["parameters"]["amount"] = item["delay"]
            node["webhookId"] = node["id"]
        nodes.append(node)
    workflow.update({"name": "论文复现 · 自定义流程", "id": "paper-repro-studio", "nodes": nodes,
                     "connections": connections, "active": False})
    for link in workspace["links"]:
        is_entry = link["source"] == root
        name = by_id[link["source"]]
        if is_entry:
            name = EXPORT_INTAKE[-1] if scope is None else SCOPE_NODE
        outputs = connections.setdefault(name, {"main": []})["main"]
        while len(outputs) <= link["port"]:
            outputs.append([])
        target = by_id[link["target"]]
        outputs[link["port"]].append({"node": target, "type": "main", "index": 0})
    if scope is None:
        entry = dict(zip(EXPORT_INTAKE, ({**templates[old], "name": name} for old, name in zip(INTAKE_NODES, EXPORT_INTAKE))))
        sample, webhook, upload = (entry[name] for name in EXPORT_INTAKE[1:4])
        sample["parameters"] = {"jsCode": 'return [{json:{mode:"demo",profile:"desktop"}}];'}
        webhook["parameters"] = {**webhook["parameters"], "path": "paper-reproduction-materials"}
        upload["parameters"] = {"jsCode": """\
const body = $input.first().json.body ?? {};
if (body.mode === "demo") return [{json:{mode:"demo",profile:"desktop"}}];
if (body.mode !== "live" || !Array.isArray(body.materials) || !body.acceptance_plan) {
  throw new Error("提交 mode=live、acceptance_plan 和 materials（每项包含 name 与 base64）");
}
return [{json:{mode:"live",profile:"desktop",materials:body.materials,acceptance_plan:body.acceptance_plan}}];"""}
        nodes.extend(entry.values())
        single_link(connections, EXPORT_INTAKE[0], sample["name"])
        single_link(connections, sample["name"], EXPORT_INTAKE[-1])
        single_link(connections, webhook["name"], upload["name"])
        single_link(connections, upload["name"], EXPORT_INTAKE[-1])
    else:
        trigger = next(node for node in nodes if node["name"] == by_id[root])
        nodes.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "paper-desktop/scope")), "name": SCOPE_NODE,
            "type": "n8n-nodes-base.set", "typeVersion": 3.4,
            "position": [trigger["position"][0] + 100, trigger["position"][1]], "parameters": {
                "mode": "raw", "jsonOutput": json.dumps(scope), "options": {},
            },
        })
        single_link(connections, by_id[root], SCOPE_NODE)
    return workflow


def single_link(connections, source, target):
    connections[source] = {"main": [[{"node": target, "type": "main", "index": 0}]]}
