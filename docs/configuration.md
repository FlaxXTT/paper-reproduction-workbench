# 工作台配置与接口

## macOS 桌面应用（n8n 执行引擎）

- 打开 `~/Applications/论文复现.app`。点击「试跑」可运行离线演示；真实复现先在「论文入口」添加正文、附件和独立验收计划 JSON，再从试跑按钮旁的菜单选择「复现所选论文」。无需账号，也无需手动启动 n8n。
- 正文收 Markdown（`.md`、`.markdown`）或 LaTeX（`.tex`、`.latex`）；附件收 `.bib`、`.csv`、`.tsv`、`.txt`、PNG/JPEG/WebP。至少有一份正文；两者同时提供时以第一份 Markdown 为主文档。入口保留附件原件与 SHA‑256，将文本组合成 `paper.md`（LaTeX 按原文保留，支持数学表达式，不编译或自动读取 `\input` 所引用的磁盘文件）；图片作为独立证据。最多 32 个文件、单文件 2 MiB、合计 10 MiB、最多 8 张图。将 LaTeX 子文件和所需图片一并添加。
- **流程画布**：参考 [ComfyUI 的画布与节点库](https://docs.comfy.org/interface/overview)，双击空白处搜索节点，也可从左侧节点库拖入。把输出口拖到输入口即可连线；拖到空白处可选择节点并接上，已有连线则在原连线中插入节点。点击连线或单根连线的插口可选择它，按 Delete 断开。判断的各个输出口独立配置。等待和退回分支使用回环，最多三轮。
- **画布导航与编辑**：空格＋拖动或中键平移；触控板双指平移、捏合缩放，鼠标滚轮缩放。右下工具栏可切换选择/抓手、适配画布、小地图、隐藏连线及网格吸附。框选或 Shift＋点击可多选，⌘G 建立可移动、可命名的分组（右键分组标题）；⌘C／⌘V 复制节点与内部连线，⌘Z／⇧⌘Z 撤销和重做，`.` 适配所选或全部。分组随工作区保存，只影响布局。
- **一页工作台**：⌘↵ 试跑当前图（含未保存修改）。画布显示运行过的节点；左下可展开日志并定位最新节点。右侧「报告」可折叠，包含最终指标、历次结论和完整证据入口。
- **画布提示词**：点模型节点上的提示词图标，在同一张画布下方打开或关闭编辑器；也可以用 ⌘⇧P 或工具栏的「提示词」切换。逐角色修改模型指令，预览设计审计、候选审计、退回讨论的实际组合词。确定性节点使用代码，模型输出契约由编排层保留。
- 工作区用可读 JSON 保存：包含节点 ID、类型、名称、坐标、输出端口连线、提示词与扩展源码。支持导入、导出、另存和恢复模板。独立 n8n JSON 只包含内置节点与执行连线，仍依赖协调器；使用 Skill、Hook 或 MCP 时请分享完整工作区 JSON。带 MCP 节点的工作区仅支持完整工作区导出。
- 运行时以 `paper-reproduction.n8n.json` 的 n8n 节点作为模板，把当前工作区编译后交由 n8n CLI 执行。报告、论文 Markdown、逐轮证据与实际运行的工作区快照在 `state/desktop/<run_id>/`。桌面应用指向构建它的仓库；如移动仓库，从新路径重新执行 `sh desktop/install.sh`。
- 真实模式需要设置 `PAPER_ENABLE_LIVE=1`，以及下方的模型与执行器配置。全网搜索可设 `PAPER_SEARCH_MODEL` 为支持 Responses `web_search` 的模型（可单独设 `PAPER_SEARCH_MODEL_BASE_URL` 和 `PAPER_SEARCH_MODEL_API_KEY`）；也可提供 `PAPER_SEARCH_URL`，接受 `{run_id,round,paper}`，返回 `{repositories:[...]}`。仓库条目应包含 `url`、相关性分类、证据 URL 和匹配理由。`PAPER_RUNNER_MODEL` 可将请求的模型 ID 作为 `model` 传给执行器；实际选择由执行器实现。
- 目标提取节点执行时，配置好的 goals 模型或 Agent 读取正文和独立验收目标，生成带原文引句的 `limits.json`，随后协调器锁定其摘要。自定义 `PAPER_GOALS_URL` 返回 `{"limits":[{"target":"目标 ID","measure":"metric","min":0.90,"max":0.92,"quote":"论文原文"}]}`。上下界均包含端点，可将一侧设为 null。支持复算指标、样本数及均值目标的输入极值。
- 每轮先执行固定验收计划和全部 limits。任一失败，协调器直接记录失败断言并生成修订项。全部通过后才调用方法、实验、结果、质疑、筛选、仲裁及终审模型。每次调用独立，终审复验旧问题时只收到 ID 和短结论。自定义审阅服务也须为每个请求创建新会话。
- 目标节点逐张检查上传的结果图。每个图中硬门禁写明 `figure` 文件名、`panel` 和 `why`。两项可比锁定指标的差值使用 `measure=metric_gap` 和 `baseline`，计算方向为当前目标减基线。其余图中要点写入 `figure_notes`，标记为 `secondary` 或 `needs_evidence`。报告保留两类记录。
- 第一次 CI 失败直接打回。连续两轮失败后，协调器封存运行，复用终审模型路由发起一次独立诊断（`phase=ci_diagnosis`）。自定义服务返回 `cause` 与 `next_check` 两段各至多 400 字的说明。诊断只接收最近两轮各最多八条失败摘要，内置聊天 API 将本次输出上限设为 1024 token。超时、回复无效及重投均不追加诊断调用；报告保留失败断言供人工核查。
- **对抗审阅**：三路审计汇合后，`skeptic`（刻薄审阅，GPT‑6.2 Astra）检查论文与候选的细小及重大差异，包括与代码无关的问题；`triage`（去除牛角尖，GPT‑6.2 Sol）从独立请求重新核对每条挑刺。两者都没有历史消息。只有第二位保留并写成可执行动作的条目进入仲裁、终审、报告和下一轮修订。原始挑刺和被排除的点评只在本地留档。两位角色都不能豁免复算或替代终审。
- 点击「模型配置」可打开本机的 `~/.config/paper-reproduction/config.json`，新建时权限为 `0600`。JSON 的 `PAPER_*` 值都是字符串（包括 `"PAPER_ENABLE_LIVE": "1"`）。
- 「工作区 → 打开源码文件夹」可以直接修改源码：`desktop/*.swift` 是原生界面，`desktop_workspace.py` 定义节点及编译规则，`desktop_extensions.py` 处理扩展，`live_adapters.py` 维护默认提示词和模型调用。用 `/bin/sh desktop/install.sh` 重新编译并安装。
- 桌面导出的 n8n 图使用 `paper-reproduction-materials` Webhook，接受 JSON `{ "mode": "live", "materials": [{"name": "paper.md", "base64": "..."}], "acceptance_plan": { ... } }`。旧 n8n 工程的 PDF Webhook 仍是独立入口，不属于桌面工作台。

### 桌面 Agent：控制工作流或作为模型来源

工作台「工作区 → 连接外部 Agent」提供通用 MCP stdio 配置。支持本机 Agent 启动 MCP 进程，不开公网端口。可查看并修改已保存的节点、连线、提示词和模型来源，上传材料与验收计划、启动运行、查看进度、取消本机流程及读取报告。取消后不再由本机投递后续工作；已经投递的云端任务可能继续。Agent 编辑的是已保存工作区；桌面上尚未保存的更改只在桌面实例中有效。MCP 不允许安装或修改可执行扩展，也不会启用现有扩展。

```sh
root="$(pwd -P)"  # 在本项目根目录运行
node="$root/runtime/node24/bin/node"
server="$root/desktop/agent-mcp.mjs"
codex mcp add paper-reproduction -- "$node" "$server"
claude mcp add --scope user paper-reproduction -- "$node" "$server"
agy mcp add paper-reproduction "$node" "$server"
opencode mcp add paper-reproduction --global -- "$node" "$server"
```

无 MCP 的客户端可用 `agent_control.py`，例如 `printf '%s' '{"mode":"demo"}' | python3 agent_control.py start_run`；其他命令为 `get_workflow`、`apply_workflow`、`stage_inputs`、`run_status`、`cancel_run`、`get_report`。除明确上传的论文材料外，不让控制接口读取任意路径。

点击模型节点的提示词，在「来源」中选择 API、Codex、Claude Code、Antigravity、OpenCode 或通用 Agent Bridge。内置桌面调用使用客户端自己的凭据；需要先登录对应 CLI。审阅角色固定每次新会话，没有恢复对话的选项；OpenCode 使用 V2 的一次性文本生成接口，Codex 使用临时新会话。内置图证支持 Codex 附件；其他桌面文本入口遇到图证会明确报错，可改用 API 或能接收图证的 Bridge。全网检索仍需要有来源的搜索 API 或 Bridge；实际长期执行可用既有执行器，亦可用能够维持工作区的 Bridge。审核节点的模型来源编辑不会改变该节点的上下文模式。

其他桌面 Agent 可实现 HTTPS 或本机 HTTP JSON POST 的通用 Bridge。在本机配置 `PAPER_AGENT_BRIDGE_URL`，也可为角色单独设置 `PAPER_<ROLE>_AGENT_BRIDGE_URL`；Token 同理用 `*_AGENT_BRIDGE_TOKEN`。请求形如：

```json
{"version":1,"role":"skeptic","model":null,
 "context":{"mode":"fresh","request_id":"<每次独立>"},
 "instructions":"<该角色指令>","input":{"run_id":"<...>","round":1}}
```

Bridge 必须实际新开会话并关闭客户端自带记忆、工具与项目指令加载。回复是 `{"context":{"mode":"fresh","fresh":true,"request_id":"<原值>","session_id":"<新的>"},"output":{...}}`。相同运行内重复使用会话 ID 会被拒绝。只有 `runner` 用 `persistent`，上下文另带 `workspace_id`、`previous_session_id`，回执也必须带相同 `workspace_id` 和续用的 `session_id`。工作台核对回执，远端是否按合同隔离仍由其运营方负责。含 Agent 来源绑定的画布须通过桌面工作区、MCP 或 CLI 运行；普通 n8n 导出会拒绝这类配置，避免静默换回 API。

### 方法盲态与揭盲审阅

- 真实运行前从主文档选择 `Methods` / `Methodology` / `研究方法` 等允许的章节及其子节；不能安全识别时停止。摘要、结果、讨论、附图、附表、附件、链接和已知目标值不进入盲态材料。全文只在首份候选及独立复跑证据归档后进入审阅；归档 `methods-only.json`、`reveal-N.json` 与结果摘要。自动遮挡对混写、术语或含蓄结果不是语义保证；提交前应检查方法段确实不含结果。
- 执行方只收到方法内容、锁定的执行条件和不透明的 `claim_01` 等指标 ID。`metrics` 和 `artifacts.rows` 必须用这些 ID；协调器在本地映射回原主张。首轮与重跑都不传预期值、容差、参考标签、研究标题、相似仓库或揭盲文本。真实执行计划的数据和环境引用应使用不透明资源标识，不能指向结果资料。
- 三路实证审计与对抗审阅揭盲后各自新开请求；第二位只收到当轮第一位的挑刺作为核对材料。只有它有证据的保留项流入仲裁、终审和修订。重跑执行方收到从这些问题提炼的中性复验动作和不透明问题 ID（在 `addressed_issue_ids` 回传），不收到揭盲意见原文、预计数值或旧对话。外部执行器需禁止查询原论文、结果、参考标签及不属于盲态的数据资源。

### 在画布上接入扩展

**Skill**：粘贴或导入 [Agent Skills 格式](https://agentskills.io/specification)的 `SKILL.md`，然后绑定需要它的模型角色。扩展区的虚线显示绑定。只将该 Skill 的说明与正文加入绑定角色的指令；`scripts/` 等资源不自动执行。含 Hook 的 Skill 可将 Hook 单独导入画布。

**MCP**：导入或粘贴含 `mcpServers` 的 `.mcp.json`，支持 stdio 和 Streamable HTTP。用「连接并列出工具」查看服务端工具名称及参数结构。在 JSON 里填 `server`、`tool` 和 `arguments`，启用节点并将它接进执行连线：

```json
{
  "mcpServers": {"local": {"type": "http", "url": "http://127.0.0.1:8765/mcp"}},
  "server": "local",
  "tool": "lookup",
  "arguments": {"query": "example"},
  "provide_to_runner": false
}
```

启用 `provide_to_runner` 且将节点接在复现执行器之前，可将同轮结果作为 `mcp_evidence` 传给复现执行器。MCP 凭据从本机设置引用，例如 `"Authorization": "Bearer ${PAPER_MCP_TOKEN}"`。不将模型 API key 写入工作区。当前不提供 OAuth 登录或旧式 SSE 传输。

**Hook**：采用 [Claude Code 同步 command Hook](https://code.claude.com/docs/en/hooks) 的事件、matcher、触发 JSON 和 stdin/stdout 约定。添加 Hook 后，在右侧分别粘贴或导入触发 JSON 和脚本。示例节点可直接用于测试：

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "final",
      "hooks": [{"type": "command", "command": "/bin/bash", "args": ["./hook.sh"], "timeout": 15}]
    }]
  }
}
```

```bash
#!/bin/bash
/usr/bin/jq -c '{systemMessage: ("即将运行：" + .tool_name)}'
```

- 支持 `SessionStart`、`PreToolUse`、`PostToolUse`、`PostToolUseFailure`、`Stop`。普通节点用检查器里显示的触发名，如 `final`；MCP 使用 `mcp__<server>__<tool>`。`SessionStart` 在立项后执行，`Stop` 在报告交付前执行。可以用 matcher 正则，也可以额外限定画布节点。触发预览使用同一个正则规则，粉色虚线标出匹配目标。
- 同一事件的匹配命令并行执行。脚本从 stdin 读事件 JSON；`PreToolUse` 可用退出码 `2` 或 `hookSpecificOutput.permissionDecision: "deny"` 拦截。可用 `updatedInput` 改写 MCP 参数。工具完成或失败后的退出码 `2` 会显示告警；`Stop` 的退出码 `2` 会拦截交付。其他输出看节点的触发记录或 `extensions/events.jsonl`。外层 n8n 节点可以触发 Hook；云执行器内部的工具调用由云端运行时负责。
- 本机 command Hook 在独立目录执行，不继承 API key，默认禁止联网；不支持 Claude Code 的异步 Hook、HTTP / agent handler 或 `if` 过滤。试跑默认跳过扩展，选中「试跑时启用扩展」可单独授权测试。真实运行启用扩展前也会在窗口确认。

## n8n 本机演示

- 工作流文件为 `paper-reproduction.n8n.json`。可用 n8n 的 Import from File 导入。
- 如果另外启动旧版 n8n GUI，它默认监听 `http://127.0.0.1:5678/workflow/paper-repro-local`；独立协调服务默认监听 `http://127.0.0.1:5689`。桌面版不要求预先启动这两个服务。
- 在编辑器执行「运行合成演示」。首轮遗漏一个输入，均值为 3.0，脚本判定不通过。审计讨论后再次执行，均值为 4.0。候选、原始证据、每轮判定和最终报告在 `state/coordinator/<run_id>/`。
- 工作区安装的 n8n 可用 `./n8n-local.sh start` 重新启动。协调服务可用 `python3 coordinator.py` 重新启动。两者在各自的终端运行。GUI 使用此实例的本地账号 `operator@paper-repro.example`，随机初始密码保存在权限为 0600 的 `state/owner-password`。
- 修改画布结构后可用 `python3 build_workflow.py` 重新生成可导入 JSON。

## 接入真实复现

默认 `PAPER_ENABLE_LIVE` 关闭，手动演示只使用合成数据。正式启用时通过协调服务的进程环境提供以下设置。

| 变量 | 用途 |
| --- | --- |
| `PAPER_ENABLE_LIVE=1` | 允许真实验收 |
| `PAPER_MODEL_BASE_URL` | 支持 JSON 输出和图像输入的 OpenAI 兼容 API，包含版本路径 |
| `PAPER_MODEL_API_KEY` | 模型凭据 |
| `PAPER_MODEL` | 默认模型，也可按角色设置 `PAPER_METHOD_MODEL`、`PAPER_EXPERIMENT_MODEL`、`PAPER_RESULT_MODEL`、`PAPER_JUDGE_MODEL`、`PAPER_FINAL_MODEL`；通过条件来自人工锁定的验收计划 |
| `PAPER_SKEPTIC_MODEL` / `PAPER_TRIAGE_MODEL` | 对抗审阅的两位独立模型；可在「对抗审阅」节点分别编辑提示词 |
| `PAPER_RUNNER_URL` | 隔离的长上下文复现执行器 HTTP 入口 |
| `PAPER_VERIFIER_URL` / `PAPER_VERIFIER_TOKEN` | 独立复跑服务 HTTP 入口及可选 Token；必须与执行器使用不同主机或端口，由执行器之外的可信服务运营 |
| `PAPER_GITHUB_TOKEN` | 可选，提供 GitHub 仓库搜索配额 |
| `PAPER_<ROLE>_URL` / `PAPER_<ROLE>_TOKEN` | 可选，覆盖 `PARSE`、`SEARCH`、`GOALS`、三路审计角色、仲裁或终审的后端 |

内置 PDF 解析需要 PyMuPDF。内置搜索扫描论文内的 GitHub 链接并调用 GitHub 仓库搜索。更广的论文与代码检索可使用 `PAPER_SEARCH_URL`。扫描型 PDF 需要接入 OCR 解析服务。模型审计和终审采用无会话调用。

### 独立验收计划与复跑协议

为每项要验收的论文主张引用确切表格/图/页，提前确定数据集、划分、环境、种子、命令、逐样本参考值和容差依据。计划在起跑时归档并锁定摘要。真实运行不会由模型自行改写验收阈值。

```json
{
  "version": 1,
  "paper_sha256": "<主文档原始字节的 SHA-256>",
  "dataset_ref": "<只读数据包标识>",
  "dataset_sha256": "<数据包的 SHA-256>",
  "environment_ref": "<环境或依赖锁文件标识>",
  "environment_sha256": "<环境或依赖锁文件的 SHA-256>",
  "split": "<预先锁定的划分标识>",
  "seeds": [],
  "command": ["python", "experiment.py"],
  "targets": [{
    "id": "table1_mean",
    "metric": "mean",
    "source": "第 3 页，表 1",
    "protocol": "使用指定划分逐条输出数值，再对完整样本取算术平均。",
    "expected": 4,
    "tolerance": 0.001,
    "tolerance_basis": "论文报告三位小数；该阈值在运行前固定。",
    "replay_tolerance": 0,
    "samples": {"row-1": 2, "row-2": 4, "row-3": 6}
  }]
}
```

目前计算器支持 `mean`、`accuracy`（0–1）、`mae` 和 `rmse`。`samples` 的键是完整评估样本 ID；`mean` 的值可以是用于核对的已知输入，或用 `null` 表示只锁定该 ID。其余指标使用参考标签或数值。`replay_tolerance` 是两次执行逐样本的数值绝对差上限，默认 0；准确率按标签一致性检查。所有指标共用一个锁定的运行协议。定性结论、趋势和显著性检验不由这套计算器验收。

- **执行器**与**独立复跑服务**都用 JSON POST。执行器收到方法材料、锁定执行条件 `execution_plan`、稳定 `workspace_id`、当轮 `execution_token` 和 `feedback.actions` / `feedback.issue_ids`。复跑服务收到新 `workspace_id` 和独立 `execution_token`、完整候选源代码快照与同一执行条件，**不会收到候选上报的指标或旧输出**。两个服务应在其各自的沙箱执行锁定命令；复跑服务须独立解析数据、依赖和代码摘要，且每轮新建环境。每次服务调用超时 900 秒。
- 两个响应均须回传 `run_id`、`round`、各自的 `workspace_id`、`execution_token`、新的 `execution_id`、`provenance` 及 `artifacts`。`provenance` 包含 `dataset_sha256`、`environment_sha256`、`split`、`seeds`、`command`、`sandbox_id`、`code_ref`、`code_sha256`、`exit_code` 和真实进程 `log`（最多 16,000 字符）；复跑服务还须给出 `clean_environment: true`。`artifacts.code` 为相对文件名到源码文本的映射（合计最多 48,000 UTF-8 字节），`code_sha256` 使用 `reproduction_evidence.json_digest` 对该映射计算。`artifacts.rows` 为 `目标 ID → {样本 ID: 逐样本实测值}`。执行器另须返回 `metrics` 和重跑对应的 `addressed_issue_ids`；确认 ID 不能替代逐项复验。
- 本地从双方原始逐样本产物重新计算，不使用执行器上报指标作为实际值。归档代码、日志、逐样本输出、执行回执和本地生成的代码差异。候选审计的阻塞意见须给出目标 ID、具体位置、修改动作、论文或验收计划出处和当轮归档证据的 JSON Pointer。终审收到上一轮待关闭问题和本轮复验；已知断言由代码判定，其他问题需要同一 ID 的复验说明及当轮证据。只有全部通过的锁定主张会列入 `verified_claims`；三轮未过保存 `needs_review`。
- 工作台能核对服务响应和归档产物，不能从回执本身证明远端真的清理了环境或诚实执行了命令。两个 URL 不等于两个独立执行方；独立复跑服务的信任和实际云端隔离仍需部署并验收。

旧 n8n PDF 入口只供合成演示。真实盲态运行请使用桌面入口或导出的 `paper-reproduction-materials` Webhook；验收计划摘要绑定 Markdown/LaTeX 原始字节。
