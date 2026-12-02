# 在 Agent 中使用 Workbench

插件把工作流放进宿主的工具列表：对话负责发起任务和交付文件，独立 worker 负责执行已保存的图。Windows 和 macOS 均可无界面运行。macOS 原有的 SwiftUI 编辑器和 n8n 路径仍可用于编辑和运行。Windows 版采用插件运行端。

## 安装

先安装 uv 和目标宿主 CLI。在本仓库根目录执行对应命令。安装器先验证 Python 运行环境，再用宿主自己的 marketplace 命令安装本地插件。首次 uv 启动需要下载依赖。安装后在宿主中重新打开会话。安装器只将清单列出的插件代码与技能复制到用户数据目录的 plugin-sources，再注册这份快照。构建可分发的干净 ZIP 使用 `python package_plugin.py paper-workbench-plugin.zip`。

| 宿主 | Windows PowerShell | macOS 终端 |
|---|---|---|
| Codex | `.\bootstrap.ps1 codex` | `uv run --no-project --python '>=3.11' install_plugin.py codex` |
| Claude Code | `.\bootstrap.ps1 claude` | `uv run --no-project --python '>=3.11' install_plugin.py claude` |
| 其他 stdio MCP 客户端 | `.\bootstrap.ps1 mcp` | `uv run --no-project --python '>=3.11' install_plugin.py mcp` |

第三行打印带绝对路径的 MCP JSON，将服务器条目加入客户端配置。使用已知位置的 uv 可执行文件时，可以把配置的 command 改为它的绝对路径。插件宿主还会发现 `skills/paper-reproduction/SKILL.md`。仅有 MCP 的宿主可以按工具描述使用同一功能，或把该技能作为工作说明。宿主必须支持 stdio MCP，或提供等效适配。

## 在聊天里运行

先试：“使用 paper-reproduction 运行合成演示，等待结束，给我最终 HTML 的路径。” 调用顺序为 `start_run(mode="demo")` → `run_status(run_id)` → `get_report(run_id)`。演示在本机完成，不需要模型账户。服务端只用 stdout 传 MCP 协议。任务在独立后台 worker 中运行，主持聊天断开后仍可凭运行 ID 查看结果。

真实项目使用 `stage_inputs` 提交 Markdown/LaTeX 主文档、配套图表和哈希绑定的独立验收计划。取得 input_id 后以 live 模式启动。原图只在揭盲后的报告中使用。有关执行器、独立 verifier、模型角色端点与持久/全新会话回执，见[原有协议](configuration.md)。启用真实运行须配置 `PAPER_ENABLE_LIVE=1` 及这些服务。接入聊天客户端本身不会自动创建独立审阅身份或提供远程算力。Windows 角色使用 API 或 Agent Bridge，依赖 Apple sandbox-exec 的原生 CLI 审阅留在支持其隔离机制的平台。插件控制入口运行已保存的图，延续 MCP 对可执行 Hook/扩展的授权边界；需要此类扩展的运行走原有受信流程。

## 数据和输出

插件默认在 Windows 的 `%LOCALAPPDATA%\PaperReproductionWorkbench` 或 macOS 的 `~/Library/Application Support/PaperReproductionWorkbench` 保存运行、SQLite 状态和工作区。可通过宿主的 MCP 环境配置设置绝对路径 `PAPER_WORKBENCH_HOME`，不要指向宿主插件缓存。插件的状态与独立桌面安装默认分开；可通过 get_workflow/apply_workflow 迁移已保存的图。Windows 的可选秘密配置文件位于该状态目录的 config.json，须为当前用户持有，ACL 仅允许当前用户、管理员组或 SYSTEM。macOS 沿用原先的 0600 配置文件。不要把 token 提交到仓库。

通过或达到科学停止条件后，最终节点自动写出 `report.html` 和 `report.json`。`get_report` 返回绝对路径。HTML 自包含，按同一量纲绘制原文目标、候选复算及独立复跑数据，展示逐样本比较、原图与有对应关系的复现图、方法、归档代码、限值和失败依据。需要指定图或 CSV 对应关系时，在运行结束后用 pair_report_plates 按 get_report 的图表清单配对；它只更新 HTML，保留 JSON 裁决。已有原图或输出缺失时保留缺口。执行器异常且已创建可归档运行时输出技术失败报告。输入未获接受或在 worker 启动前取消时只有控制状态。详见[图版契约](../skills/paper-reproduction/references/plates.md)。

## 开发验证

`uv run --script plugin_mcp.py --check` 检查实际清单入口。`python -m pip install "mcp==1.27.2" "PyYAML==6.0.3" "PyMuPDF==1.26.7"` 安装测试依赖；使用 `PYTHONUTF8=1`、`PAPER_HOST_ENGINE=portable` 运行 `python -m unittest discover -s tests -v`。CI 定义覆盖 Windows 与 macOS。演示和协议测试不调用收费模型，真实运行仍取决于实际配置的后端。

