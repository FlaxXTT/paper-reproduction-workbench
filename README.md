# 论文复现工作台 · Paper Reproduction Workbench

**先用方法复现，再揭盲看结果。** 一个 macOS 桌面工作台，用 n8n 编排论文复现、独立复跑和对抗审阅，并把结论绑定到可追溯的证据。

[下载 v1.5.0](https://github.com/FlaxXTT/paper-reproduction-workbench/releases/tag/v1.5.0) · [安装与配置](docs/configuration.md) · [DeepCode 对照](#与-deepcode-的对照)

![论文复现工作台：节点画布和对抗审阅提示词编辑器](docs/images/workbench.png)

## 为什么这样做

生成代码只是起点。一个有说服力的复现，应能回答：**当作者报告的分数被遮住时，独立实现还能否在约定的条件下得到同一结论？** 如果只让执行器上报一个数字，只改报告、不改实验也可能看起来「通过」。为此，工作台把实现、证据核验和裁决分开：

1. **先锁验收标准。** 选定论文中的具体主张、数据划分、指标、环境、命令和容差。先记录依据，再看执行结果。
2. **方法盲态实现。** 从 Markdown/LaTeX 正文取允许的方法章节。摘要、结果、讨论、图表和目标数值不发给执行器；代码检索在归档揭盲后进行，找到的实现也不送回执行器。
3. **先归档，再揭盲。** 锁定代码快照、日志和逐样本产物；独立复跑服务用新工作区重跑，协调器从两份原始输出复算。终审随后才能看到全文。
4. **用新会话反驳。** 三路分别审计方法、实验和结果。「刻薄审阅」尽量找出差异，「去除牛角尖」逐条核对证据。原始挑刺不进入主链路，只有第二位保留的可复验问题进入仲裁。
5. **修订必须能复验。** 执行器收到不泄露目标值的修订动作；下一轮再次提交新证据。独立复算失败时，即使终审模型同意，也不能通过。三轮后仍不通过则留作人工复核。

## 流程图

```mermaid
flowchart TD
    A["论文源文件 + 独立验收计划"] --> M["锁定协议 · 只提取方法章节"]
    M --> R["盲态执行 · 同一复现工作区"]
    R --> V["归档代码与原始产物 · 独立复跑"]
    V --> E["揭盲 · 对照完整论文"]
    E --> T["三路独立审计"]
    T --> S["刻薄审阅 · 新会话"]
    S --> F["去除牛角尖 · 另开新会话"]
    F -->|"仅保留可复验问题"| J["证据仲裁与独立终审"]
    V -->|"硬性验收断言"| J
    J -->|"通过"| P["报告已验收的具体主张"]
    J -->|"退回且有剩余轮次"| B["转成不含结果的修订动作"]
    B --> R
    J -->|"轮次用尽"| N["待人工复核"]
```

## 软件结构

```mermaid
flowchart LR
    A["Codex / Claude Code / Antigravity / OpenCode"] -->|"stdio MCP：编辑、提交、运行、报告"| W["SwiftUI 工作台 / 本机控制接口"]
    W --> N["n8n 节点图与 CLI"]
    N --> C["Python 协调器"]
    C -->|"固定盲态材料"| R["有状态执行器"]
    C -->|"固定代码与协议"| V["独立复跑服务"]
    C -->|"无状态节点"| P["模型 API / 桌面 Agent / Bridge"]
    C --> D["本地证据、问题、复验与报告"]
```

![合成试跑：首轮均值 3 未过，第二轮修正后复算为 4](docs/images/demo-report.png)

画布支持拖拽连线、节点搜索、分组和小地图。选中节点可以在同一画布编辑提示词、切换模型来源；运行进度和报告在右侧展开。外部 Agent 也可通过本机 MCP 控制工作流，节点内调用使用各客户端自己的凭据。

## 与 DeepCode 的对照

下图来自此前对 [DeepCode v2.4.0 源码快照（`508ce71`）](https://github.com/HKUDS/DeepCode/tree/508ce71cf4287265e3be41fbe31735ca998eba2b) 与本项目早期 **n8n 方案**的对照。它比较的是流程设计和验收口径，不是性能、成本或复现率基准。

![历史对照图：DeepCode v2.4.0 与早期 n8n 方案的验收边界](docs/images/deepcode-comparison.png)

图中的 n8n 方案后来演进成该工作台：真实材料走 Markdown/LaTeX 入口；检索和全文在归档后揭盲；验收增加独立复跑、原始产物复算和逐项复验。DeepCode 在当时源码快照中的 Paper2Code 路线则将规划、实现和代码测试集成到同一套工具里。

## 安装与试跑

**Apple Silicon、macOS 14+、Python 3.11+、Xcode 或 Command Line Tools。** 首次安装需要网络下载锁定的依赖及若干 GB 磁盘空间；试跑本身不需要 API Key。

```sh
git clone https://github.com/FlaxXTT/paper-reproduction-workbench.git
cd paper-reproduction-workbench
sh bootstrap.sh
open "$HOME/Applications/论文复现.app"
```

也可下载 [Release 源码包](https://github.com/FlaxXTT/paper-reproduction-workbench/releases/tag/v1.5.0)，解压到固定目录后运行 `sh bootstrap.sh`。安装器从上游安装固定版本的 Node.js 和 n8n，编译并本机签名 macOS 应用；运行时、配置文件和运行记录不随包发布。移动仓库后，从新路径运行 `sh desktop/install.sh`。

- **运行演示：** 点「试跑」，查看从均值 3 被退回到均值 4 通过复算的两轮证据。
- **真实项目：** 提交论文源文件、锁定的验收计划，并配置真实执行器与独立复跑服务；模型可走 API 或已支持的桌面 Agent。见[配置与接口](docs/configuration.md)。
- **开发验证：** 安装后执行 `.venv/bin/python3 -m unittest discover -s tests -v`。

## 验证范围

- 已覆盖正常闭环、伪造上报指标被拦下、掩码隔离、审阅会话回执，以及一项已发表数值主张的本机执行与独立复跑（模型判定使用测试替身）。
- 真实云端执行器和复跑服务需要单独部署。当前验收器支持有限的数值主张；通过一项具体主张不等于整篇论文、定性结论或全部图表均已复现。
- 自动遮挡不能保证识别所有混写在方法里的结论。提交前可预览复现方实际收到的材料。独立复跑方也必须真正彼此隔离，两个不同 URL 本身不能证明这一点。
- 已在本机验证 Codex 和 OpenCode 的模型注入；Claude Code 与 Antigravity 的 MCP 控制入口已接入，模型注入仍取决于客户端登录与隔离运行。通用 Bridge 协议见配置文档。
