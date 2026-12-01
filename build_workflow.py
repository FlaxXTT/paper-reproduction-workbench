"""Build an importable n8n workflow from its named nodes and connections."""

import json
import uuid
from pathlib import Path

WORKFLOW_ID = "paper-repro-local"
BASE = "http://127.0.0.1:5689"
nodes = []
connections = {}


def node(name, kind, position, parameters=None, version=1, **attributes):
    nodes.append({
        "name": name, "type": "n8n-nodes-base." + kind, "position": list(position),
        "parameters": parameters or {}, "typeVersion": version,
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, WORKFLOW_ID + "/" + name)), **attributes,
    })
    return name


def connect(source, target, output=0):
    paths = connections.setdefault(source, {"main": []})["main"]
    while len(paths) <= output:
        paths.append([])
    paths[output].append({"node": target, "type": "main", "index": 0})


def http(name, path, x, y=220):
    return node(name, "httpRequest", (x, y), {
        "method": "POST", "url": BASE + path,
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify($json) }}",
        "options": {"timeout": 420000},
    }, version=4.2)


def yesno(name, field, x, y=220):
    return node(name, "if", (x, y), {
        "conditions": {"boolean": [
            {"value1": "={{ $json." + field + " }}", "operation": "equal", "value2": True}
        ]}
    })


def note(name, x, y, width, height, content, color):
    node(name, "stickyNote", (x, y),
         {"content": content, "width": width, "height": height, "color": color})


manual = node("运行合成演示", "manualTrigger", (0, 100))
sample = node("载入合成 PDF", "code", (200, 100),
              {"jsCode": 'return [{json: {mode: "demo"}}];'}, version=2)
webhook = node("接收论文 PDF", "webhook", (0, 350),
               {"httpMethod": "POST", "path": "paper-reproduction-v1",
                "responseMode": "onReceived", "options": {}}, version=2,
               webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, WORKFLOW_ID + "/upload")))
upload = node("读取 PDF 与运行模式", "code", (200, 350), {"jsCode": """
const item = $input.first();
const body = item.json.body ?? {};
if (body.mode === 'demo') return [{ json: { mode: 'demo' } }];
 if (body.mode !== 'live' || !body.acceptance_plan) throw new Error('真实运行须提交 mode=live 和 acceptance_plan');
if (typeof body.pdf_base64 === 'string') {
   return [{ json: { mode: 'live', pdf_base64: body.pdf_base64, acceptance_plan: body.acceptance_plan } }];
}
const key = Object.keys(item.binary ?? {})[0];
if (!key) throw new Error('请以 paper 文件字段上传 PDF，或提供 pdf_base64');
const pdf = await this.helpers.getBinaryDataBuffer(0, key);
 return [{ json: { mode: 'live', pdf_base64: pdf.toString('base64'), acceptance_plan: body.acceptance_plan } }];
""".strip()}, version=2)

stage = http("登记运行与归档 PDF", "/intake", 420)
parse = http("PDF → Markdown 与图表", "/parse", 620)
search = http("检索官方及相关仓库", "/search", 820)
goals = http("提取论文目标与容差", "/goals", 1020)
runner = http("投递长上下文复现", "/runner", 1280)
audit_a = http("投递审计 A · 方法", "/audit/method", 1490)
audit_b = http("投递审计 B · 实验", "/audit/experiment", 1690)
audit_c = http("投递审计 C · 结果", "/audit/result", 1890)
poll = http("查收候选与三份意见", "/poll", 2150)
ready = yesno("本轮回执已收齐？", "ready", 2350)
pause = node("等待后再检查", "wait", (2260, 440),
             {"resume": "timeInterval", "amount": 2, "unit": "seconds"},
             version=1.1, webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, WORKFLOW_ID + "/wait")))
healthy = yesno("有任务失败？", "failed", 2550)
error = node("标记失败并保留证据", "stopAndError", (2720, 470),
             {"errorMessage": "={{ JSON.stringify($json.failures) }}"})
adversarial = http("对抗审阅 · 刻薄审阅 → 去除牛角尖", "/adversarial", 2760, 150)
judge = http("证据仲裁 · 无对话历史", "/judge", 2885, 150)
compare = http("确定性对比指标", "/compare", 2970, 150)
final = http("全证据独立终审", "/final", 3180, 150)
approved = yesno("达到验收目标？", "approved", 3400, 150)
retry = yesno("还有可用轮次？", "retry", 3620, 420)
feedback = http("三路重新讨论 → 修订项", "/feedback", 3180, 650)
report = http("保存复现报告", "/report", 3880, 150)
for chain in [
    [manual, sample, stage], [webhook, upload, stage],
    [stage, parse, search, goals, runner, audit_a, audit_b, audit_c, poll, ready],
    [ready, healthy], [pause, poll], [healthy, error], [adversarial, judge, compare, final, approved, report],
    [retry, feedback, runner],
]:
    for source, target in zip(chain, chain[1:]):
        connect(source, target)
connect(ready, pause, 1)
connect(healthy, adversarial, 1)
connect(approved, retry, 1)
connect(retry, report, 1)

note("入口说明", -70, -100, 420, 520,
     "## 1 · 论文入口\n上方手动运行使用合成 PDF。真实入口接收 PDF，默认未启用。", 7)
note("预处理说明", 360, 20, 820, 350,
     "## 2 · 预处理与检索\n归档原件 → 文档解析 → 搜索参考仓库 → 提取复现目标", 7)
note("并发说明", 1210, 20, 830, 350,
     "## 3 · 复现与并发审计\n四个投递节点立即返回。协调服务异步运行，三路审计分别读取同一轮候选。", 7)
note("汇合说明", 2080, 20, 580, 570,
     "## 4 · 等待与汇合\n按运行 ID、轮次和角色收齐证据。任务失败进入失败分支。", 7)
note("终审说明", 2690, -45, 1350, 805,
     "## 5 · 验收与反馈\n刻薄审阅先挑差异，去除牛角尖再独立筛选；只有保留项进入仲裁。退回后回到同一执行工作区重跑，最多三轮。", 7)

workflow = {"name": "论文复现 · 并发审计与闭环", "id": WORKFLOW_ID,
            "active": False, "nodes": nodes, "connections": connections,
            "settings": {"executionOrder": "v1", "saveManualExecutions": True,
                         "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all",
                         "executionTimeout": 3600}}
Path(__file__).with_name("paper-reproduction.n8n.json").write_text(
    json.dumps(workflow, ensure_ascii=False, indent=2) + "\n"
)
