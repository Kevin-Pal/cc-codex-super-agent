# Router 为什么是经理：Claude Code 管理，Codex 执行

记录于 2026-11-02，2026-11-09 补充核心论证。本文说明本项目的分工动机，供开发者讨论，并区分官方能力、作者体验和待验证的推断。本文不安装或启用任何上游功能，也不改变已有的 Router/Worker 契约。

## 核心论证：中间层要接走人的工作，而不是传话

有一种对 Super-agent 式架构的解读：Router 不负责实际干活，只在中间层对接多个 Worker，所以用弱模型就够了，也不必负责验证。DeepSeek 原型的主会话提示确实把职责限定在路由，见 [研究记录](deepseek-superagent-study.md)。“弱模型即可”是这种解读推出来的，我们没有在原文中核实到这个结论。我们不同意这种解读，理由有三点。

**1. 只传话的 Router 不会让人更轻松。** 汇总和转述对模型几乎没有成本。对人来说，问 Router 一句“各个 Worker 怎么样了”，和切到各个 Worker 看一眼，花的精力差不多。如果 Router 只是在两边之间转话，人该做的判断一件也没少，加这个中间层就没有收益。

**2. Router 的价值来自接走人原来要做的三类工作。** 人直接对接 Worker 时，主要的负担是：

| 人的工作 | 什么时候出现 | Router 要替人做到 | 因此需要的能力 |
| --- | --- | --- | --- |
| 决策 | Worker 遇到不确定，要人拍板 | 在已经对齐的目标内自己判断大部分问题，只把真正属于人的决定交回 | 听得懂人话，理解隐含需求 |
| 验收 | Worker 做完了，但还要迭代几轮才能让人满意 | 看真实产物，提出具体返工，推进到接近满意 | 判断力不低于 Worker |
| 指导 | Worker 卡住了 | 诊断原因，给出更具体的方案或约束 | 在这个问题上比 Worker 看得更远 |

所以 Router 要“像人”。它要替人做决策、验收和指导，就必须足够理解需求，也必须比它监督的 Worker 更强。现实中也是这样：替老板分忧的经理通常比下属更有能力，所以才能做决策、做验收、做指导。经理没有理由比员工弱。

当然分工不同，能力侧重也不同。管理岗负责对接需求、把要求讲清楚；技术岗偏重执行。Router 的动手执行能力可以弱一些，只要它表达到位，让 Worker 能理解并做对。

**3. 因此我们这样搭配两个 harness。**

| 角色 | 需要的 harness | 对应 |
| --- | --- | --- |
| Router | 经理型：能长程推进任务，更好理解人的需求，替人写复杂的工作包 | Claude Code |
| Worker | 执行型：会写代码，执行力强，指令遵循准确，要做什么就做什么 | Codex |

另一个现实动机是：按作者当前的判断，这是最好用、按订阅计算也最划算的两套 harness，把两者结合起来可以都用上。我们受 Super-agent 启发，但不完全认同它对 Router 的定位。

这样分工后，人的工作在三处减少了：

- **决策**：Claude 擅长理解需求，能直接处理大部分不确定点，并把结论写成给 Codex 的更详细的指导。
- **验收**：两套不同的 harness 配上不同厂商的模型，本身就形成很强的交叉检验。Router 和 Worker 之间的自动迭代能在人看到之前消掉大部分错误，人要参与的交互也就少了。
- **指导**：两边各自思考、互相补充。Opus 的智能通常被认为更高，适合在 Worker 卡住时指出方向。

**边界**：这是作者根据使用经验做出的设计论证，不是对照实验的结论。交叉检验要起作用，前提是 Router 真的去检查产物；两个模型意见一致不能代替证据，见 [Router 责任](router-accountability.md)。评价仍然看交付质量、返工、人的介入次数和总消耗。下面几节是这个论证在 harness 能力和模型选择上的展开。

## 编排能力也是选择依据

选择 Claude Code 不只因为作者偏好的对话风格，还因为它已有任务拆解、独立上下文委派、进度跟踪、结果汇总和人工纠偏的设计。Router 理解意图、写约束、维护多条工作线并验收结果，与这种 harness 的使用方式相符。把实质执行交给 Codex，让人继续通过熟悉的 Claude 入口管理全局，是本项目希望发挥的组合优势。

Claude Code 官方将 harness 描述为管理工具和模型所见上下文的外围层，并介绍 Claude 模型在其中执行推理与任务分解。这支持把模型与 harness 分开讨论，不能仅凭更换模型名称推断工作流体验相同。[官方工作原理](https://code.claude.com/docs/en/how-claude-code-works)。

## 原生设计与本项目的对应关系

以下是设计类比，不是相同协议、生命周期或兼容性的承诺。

| 原生设计/作者观察 | 对本项目的启发 | 需要保留的区别 |
| --- | --- | --- |
| Subagents：独立上下文承担聚焦工作，再向主会话回报 | temp Worker 承担一次性任务，Router 主要接收关键结果 | 本项目 temp 使用 Codex ephemeral；可见性、结果留存和重启恢复由自身适配决定，不继承 Claude subagent 的全部行为 |
| Agent Teams：lead 协调多条工作线、成员通信与任务管理 | Router 维护工作线和依赖，汇总并核验交付 | 当前官方允许人直接与 teammate 交流；不能把 Teams 统一归类为不可人工介入的 temp |
| 作者近期称为 nested sessions 的体验：主会话维护可继续交流的子工作线 | 类似正式 Worker 的持续上下文、命名和人工介入目标 | 本轮未复现该特定入口，也未确认其准确名称、版本和客户端范围；不把“仅 Desktop 提供”写成事实，正式 Worker 仍以登记的 Codex thread 为准 |
| Dynamic workflows / Ultracode：把复杂任务组织为可跟踪的多阶段执行 | Router 需要的不只是转发，还包括编排、汇总和判断 | 官方流程使用其自身 agent 原语；本项目未验证或接入其直接调度 Codex 的能力，不能因此默认启用另一套 Claude 执行团队 |

官方资料： [Subagents](https://code.claude.com/docs/en/sub-agents)、[Agent Teams](https://code.claude.com/docs/en/agent-teams)、[Dynamic workflows](https://code.claude.com/docs/en/workflows)。核查日期同上。Teams 仍标为实验功能；具体交互以当前版本为准。当前 subagent/fork 也有查看与续发消息的入口，因此“不允许人干预子 agent”只能描述特定旧体验，不能作为整个原生体系的固定限制。

用户提到的“ultra”在这里保留为对较强编排能力的关注；具体采用已核查的 Dynamic workflows / Ultracode 名称。`ultrathink` 则是单轮深思考提示，不能与工作流编排混为一谈。[官方模型与 effort 说明](https://code.claude.com/docs/en/model-config)。

本项目继续使用既定的两类 Worker 和人的自建 session，见 [会话生命周期](session-lifecycle.md)。原生功能是设计参考，不重新引入已经退出默认流程的手工多 Claude nested recipe，也不要求用户改用 Claude Desktop。实际派发仍走现有 ai-work 与登记的 Codex 会话。

## 会话、运行实例与客户端

2026-11-04 澄清。理解多端同步和资源开销时，两种 harness 都需要区分以下三层，不能简单概括为“Claude 的 session 与 agent 分离，Codex 的两者绑定”。

| 层次 | 含义 | 对本项目的意义 |
| --- | --- | --- |
| 持久会话 session/thread | 保存的历史、原生 ID 与可恢复状态 | 正式 Worker 身份可以延续，不要求始终打开一个独立终端 |
| 运行实例 | 加载上下文、执行模型回合及工具的运行状态 | 会话已保存、已加载、正在执行是不同状态 |
| 客户端 | CLI、Desktop、Remote 等输入与观察入口 | 多个入口可以访问同一工作线；是否共享运行实例取决于实际连接方式 |

### 原生能力的边界

Claude Code 能恢复保存的会话，也能 attach 仍在运行的 background session。官方还说明，两个终端不 fork 而 resume 同一会话时，消息会交错写进同一 transcript；显式 `/branch` 或 `--fork-session` 用于有意创建新会话分支。过去观察到的上下文分歧，不能仅凭体验就认定产生了新 session ID；共享 transcript 也不等于两个独立运行实例的上下文实时一致。[官方会话说明](https://code.claude.com/docs/en/sessions)

Claude Code 的跨会话通信由 harness 的发现、投递和唤醒机制提供。本机可发现的运行会话需要绑定 inbox socket；接收端在工具调用之间处理消息，空闲时可以由消息启动新回合。仅在磁盘上保留一份会话历史，不等于存在可接收消息的本机运行端。该能力仍受版本、平台和 provider 等可用条件约束，不能从会话/实例的区分直接推导通信能力。[官方跨会话通信说明](https://code.claude.com/docs/en/cross-session-messaging)

Codex 同样区分持久 thread 和已加载的运行状态：App Server 提供 `thread/read`、`thread/resume`、`thread/loaded/list`，也支持用 `thread/fork` 主动分支。因此，不把“每个 thread 都是一个永远常驻的 agent”当作前提。人和协调器访问同一原生后端、同一 thread 时可以延续共同工作线；仅有相同 ID，不能保证任意独立进程都共享运行上下文。[官方 App Server 文档](https://learn.chatgpt.com/docs/app-server)

Codex 也有原生 subagent 编排能力；本项目解决的是跨 harness 的长期 Worker 管理、人工介入、同步与验收，不能用“Codex 没有 agent 通信”解释这套架构的必要性。[官方 Subagents 文档](https://learn.chatgpt.com/docs/agent-configuration/subagents)

以上是本日官方文档的能力说明，不代表每个已安装版本均已验证。多客户端行为请结合 [Harness 兼容记录](harness-compatibility.md)和实际运行结果核对。

### 本项目保留的设计 insight

一个 Claude Router 负责理解意图、协调与验收，多条持久 Codex thread 承载执行上下文。人通过 Desktop 直接参与同一条 Worker 工作线，`ai-work` 协调器处理登记、派发、同步与通知。因此，无需为每条长期工作线分别维持一个 Claude 运行实例，也能保留团队协作和人工介入入口。

这里的分工是 Router 承担语义判断、协调器处理确定性状态与接口；当前并非由 Claude 原生 Teams 直接管理 Codex。持久身份、运行生命周期、客户端可见性和项目共享知识各有边界；共同视图不能代替活跃回合检查、人工接管、新输入同步与写冲突处理。交互边界见 [Router–Worker API](worker-interaction.md)。

减少额外常驻 Claude 进程是合理的资源收益预期，整体内存或 token 是否更低则需要实测：Codex 已加载 thread、MCP 和后台命令也可能占资源，进程空闲占内存不等于持续消耗模型 token。目前未做同等任务下的对照测量，不承诺固定节省比例，也不据此新增自动卸载或回收策略。

## Router 模型应按判断负担选择

Router 虽不承担大部分工程执行，仍要同时维护多任务状态、识别人的意图变化、决定委派边界、为 Worker 写足约束、判断返工和验收证据，并完成最终交付。这些是关键判断工作，不能因为 Router 调用工具较少就默认用最小模型。

作者截至本日的实践偏好如下；这是有日期的使用经验，没有在本轮进行对照评测，也不是全体用户的最低硬件式门槛：

| 模型/effort 示例 | 作者在 Router 场景的判断 |
| --- | --- |
| Haiku 5.5 max | 当前体验不足以稳定承担完整 Router；可能适合小任务，但小任务未必值得增加一次委派 |
| Sonnet 5.5 high | 当前兼顾理解、调度与预算的优先起点 |
| Opus 5.5 medium / high | 多任务、复杂方案与重要验收时偏好的更强选择；medium 已是作者考虑的起点 |
| Opus 5.5 max | 作者认为上限很强，但日常代价偏高，按需要手动选择 |

型号与 effort 是作者报告的使用组合，不构成每个供应商、版本或账户均可用的保证；实际选项以当前 `/model` 为准。框架不自动切 Claude 模型、effort、供应商或订阅，也不把这张表做成新的 Claude easy/hard/xhard 分档。公开前应复核版本，并随真实使用更新经验。

使用 Claude 原生模型作为 Router 是合理的默认起点。作者推测，同厂模型与 harness 的配合可能更充分；本轮没有独立证据证明这种配合带来多少额外收益，也没有验证“Claude 所有编排都优于 Codex”。第三方模型不因这个推断被排除，仍可按实际指令遵循、工具兼容和验收质量评估。

## 后续如何验证这条 insight

在真实试用中比较多任务漏跟踪、错误派发、无效返工、验收遗漏、人的介入次数及双方总消耗。将 Router 的模型选择与 Worker 档位、任务复杂度和委派规则分开记录，避免把一次好结果全部归因于模型或 harness。

上游编排适配、额外自动化和正式对照评测先 TBD；当前只补充设计依据与经验，不扩张运行范围。
