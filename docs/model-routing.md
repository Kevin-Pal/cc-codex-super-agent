# 执行路径和模型分档

0.5.14 的三档按模型家族解析，表中版本仅为示例。外部 `codex-tier` 需提供与各档家族匹配的模型和可用强度。档位用于分配任务和审核，实际部署版本与可用映射由 doctor 核对。

## 先选择执行路径

| 路径 | 适用情形 | 要求 |
| --- | --- | --- |
| Router 本职 | 理解、讨论、设计、关键阅读、最终表达 | Claude 直接做 |
| 用户指定 Claude | 点名 Claude 亲自优化、美化、独立交叉核验或实现 | 尊重指定；只读直接做，实质写入用现有 takeover，见 [操作边界](claude-direct-work.md) |
| router-direct 微任务 | 意图/范围清楚、低风险、可逆、能立即核验，委派成本明显更大 | 简短记录理由和结果，不建完整工作包/独立审查会话 |
| 持续 Worker | 实质调查、实现、调试、实验或需多轮推进 | 优先续用该工作线的 thread，默认 hard |
| 批量 Worker | 可拆分的独立、规格清楚的简单项 | easy；按资源预算并发，各有清楚的任务/输出边界 |
| 独立审核 | 高风险结果、关键口径、对抗验证 | 独立 reviewer，默认 hard，必要时 xhard |

微任务不按代码行数或一个固定时间门槛判定。小改动也可能高风险；常规任务需要探索、反复试错或跨模块判断时，及时转 Worker。用户明确指定 Claude 的工作尊重该指令，不受默认分工反向阻挡。不能为了留在短路径而把大任务拆成一串“顺手修一下”。不要求所有委派都经过第二个模型审核；验证强度取决于后果和证据。

## Codex 档位

| 档位 | 家族 | effort | 默认用途 |
| --- | --- | --- | --- |
| easy | Luna（`gpt-6-luna`） | max | 批量、多并发、规格清楚的简单工作 |
| hard | Sol（`gpt-6.2-sol`） | xhigh | 日常默认 Worker、调查/实现/调试、重要审核 |
| xhard | Astra（`gpt-6.2-astra`） | xhigh | 严重 debug、正式 Worker 攻坚、关键判断 |

平常以 hard 为主。Router 可按任务判断自主选 xhard，严重 debug 可直接 `open --kind temp --tier xhard`，正式 Worker 进入攻坚可用 `send --tier xhard`，无需等待 hard 先失败。攻坚结束后用 `send --tier hard` 回到日常档。选定的档会持续生效，直到下一次明确选档；人工锁定和用户指定仍优先。权限、网络、依赖或规格错误不靠升模型解决。

额度充足时沿用现有强度。OpenAI 的公开指南按任务给出强度建议，没有为本项目的 6.2 档位规定统一 effort。用工作包限定范围、要求最小改动来控制过度推演和过度工程。按任务下调到 high/medium 的自适应 effort 留在 TBD。[GPT-6.2 Codex 指南](https://learn.chatgpt.com/guides/prompting-gpt-6-2-astra#match-reasoning-effort-to-the-task)

新建 Worker 或显式 `send --tier` 时，从实例映射与原生目录解析 model/effort。显式选档在原生确认后一起保存登记档位和选择值。执行档与审核档分开选择；独立审核使用另一条 reviewer thread。

### Worker 模型与强度

Router 选档后持续生效，直到再次选档。检测到 Desktop 修改或按用户要求代改时，协调器会锁定设置并跨重启保留。锁定期间每次调整都需要明确授权。人可要求解锁并指定新档，或保留当前设置交回 Router 管理。协调器在派发时执行这些检查。

`open --tier` 设置初始档；复用/恢复同 stream 的 inactive Worker 时不重选。router 表示 Router 管理，human 表示人工锁定，unknown 按 router 处理；不会因为两个值相同而隐式解锁。Router 代人覆盖须有 `--override-human` 与引用原话/来源的 `--authorization`，成功后仍是 human；锁定的普通派活省略 model/effort。

### 同家族版本跟随

Router 管理的正式 Worker 在下一次普通派发前，以最新可读的原生设置确认来源。程序只在当前所选模型和登记档位家族一致、`codex-tier` 映射给出可解析的更高同家族版本、目录确认它支持已选 effort 时升级。保留已选 effort，遵守实例 pin，不降版本、不跨家族。原生确认后，Router 基线、所选设置和 `model_version_followed` 事件一起提交。先前排队的普通任务继承已生效设置，避免把旧快照写回。

human 锁定时，sync/status 可以显示 `newer_version_available` 供 Router 和人讨论，提示本身不写事件、不改设置；它按人工当前模型家族查询映射。unknown、不可读和 temp 继续沿用原有派发逻辑。解锁附带 tier 时解析当前映射并于下次派发应用；无 tier 时保留原生值，后续有资格随同家族映射更新。

### 解除人工锁定

```sh
ai-work control WORKER_ID --unlock-model --authorization "人的原话及来源"
ai-work control WORKER_ID --unlock-model --authorization "人的原话及来源" --tier X
```

授权非空是必需条件。不带 tier 时，将来源显式改为 router，基线和所选设置取原生当前 model/effort，Worker 登记档位不变；带 tier 时保存 X 的所选值，下次派活真正写入原生参数。当前活动回合不切换，manual/paused 模式不改变也不阻止解锁；模型解锁与 mode/pin 变更分别执行。后续 Desktop 再改会重新锁定。

`human_model_unlocked` 记录之前的值、新目标值、当前原生基线和人的授权，标明是否下次派活应用；来源及事件同事务提交。未锁定时返回“未锁定”，不改选档、不写事件（即使附带 tier）；这时可按第 1 条用 send 选档。已锁定但原生当前字段不可读时，无法建立真实基线，会保留锁并报错，不用缓存冒充当前值。旧队列仍受新鲜度校验，解锁后续派应读取新视图。

### 来源识别与兼容边界

router 表示由 Router 管理（从未锁定或已由人明确解锁）；human 表示人工锁定；unknown 表示没有可证明的 Router 基线，按 router 处理，不冒称人工设置。sync/status 返回 `model_settings`，human 的具体值、时间及 hook 的 `human model: X/Y` 保留。来源是保护性推断，不是身份认证。

保留 `--override-human` 这个现有名称，不增加同义参数。程序验证标志、tier 与非空授权并记录原文；原话来源是否真实充分仍由 Router 负责。人工授权请求只在原生成功后更新选档缓存；取消排队请求或未取得原生确认不会制造一次成功覆盖，也不会借普通任务重新写入被取消的值。新的人工设置仍使旧排队任务失效；活跃回合不改档，manual/paused/inactive 语义和 temp 生命周期不变。Router 自适应调强度（不换模型）留在 TBD，本版不实现。

原生依据（Codex 0.167.0 的生成 schema 与 0.5.1 调研的只读临时线程探针）：`thread/read` 的 `thread.model` / `thread.reasoningEffort` 是已加载线程的当前配置，否则是最新持久化值；`reasoningEffort=null` 可以表示未设强度，保留它。`thread/resume` 的顶层 `model` / `reasoningEffort` 也有值，但 resume 可能加载/订阅线程，本功能不拿它当只读查询。`Turn` 不带 model/effort，不能宣称得到了每轮实际执行遥测；不读取私有 rollout 文件。

`thread/settings/update` 可在不发消息、不启动模型请求时更新后续配置，并发出 `thread/settings/updated.threadSettings.model` / `effort`。这是原生服务能力，不证明每个 Desktop 版本都在点击选择器时立即提交。如果选择仍只存在客户端本地，API 暂时看不到；提交到原生端后下一次读取才能识别。旧库优先从最近已确认的 Router turn 恢复基线；没有可证明基线时记为 unknown，不要求为不存在的人工操作取得授权。

**字段不可读时降级而非停工。** `model_settings.observable=false` 与 warning 在 send 返回和 sync/status 中明确表示“无法确认是否有人工设置”；source 只保留最后有依据的来源，不能据此声称当前配置已核实。普通发送和已排队的普通任务都省略 model/effort，继承原生设置，不因不可读而 BLOCKED。router/unknown 可自由显式 `--tier`；已有 human 锁定则仍须人工授权覆盖；入队或派发时记录 `model_tier_selected_unobservable`，含目标值、授权和提示，每任务只记一次。可读转不可读另记一次 `model_settings_unobservable`。任务保存是否显式选档，避免把旧的 model 快照误当新选择；如果派发时重新读到有效 human 设置，原有授权检查和新鲜度校验仍适用。其他 BLOCKED 条件、活跃回合和控制权限制不变，不读取私有 rollout 文件。

设置没有作者字段，因此 human 是保护性来源推断，不是身份认证；选了相同值或两次观察之间改回原值无法识别。原生协议没有设置版本的 compare-and-set：显式选档、已授权覆盖和自动版本跟随，在最后读取与原生执行之间有相同的竞态窗口。未触发写入的普通继承不发送 model/effort。避免在 Desktop 调档的同时触发 Router 改档。

来源：[官方 App Server 指南](https://learn.chatgpt.com/docs/app-server)、[0.167.0 读取实现](https://github.com/openai/codex/blob/rust-v0.167.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L3077)、[原生 settings-only 更新测试](https://github.com/openai/codex/blob/rust-v0.167.0/codex-rs/app-server/tests/suite/v2/thread_settings_update.rs#L230)。0.5.1 调研时的只读探针创建了独立 ephemeral/read-only 线程，读取值与创建请求一致，零模型回合，结束后解除订阅；未改正式 Worker。

### 安装后手工验证（8 步）

1. Router 验收、安装并安排空闲重启后，确认 doctor 为 0.5.14 且 daemon/current 一致；选专用测试 Worker。
2. `ai-work sync WORKER_ID` 记录起始 `model_settings`，等待该 Worker idle。
3. 在 Desktop 改模型/强度但不发送消息；运行 `ai-work status WORKER_ID`，记录该客户端是否立即提交变化。此步不预设结果。
4. 在 Desktop 发“只回复设置测试确认，不改文件”，等待完成；再 sync，确认 human 来源、模型/强度、检测时间及 hook 提示。
5. Router 用不带 `--tier` 的 send 派“只回复续派确认，不改文件”，附本次测试授权；完成后在 Desktop/status 确认人的模型/强度保持。
6. 尝试单独 `send --tier easy`，确认被拒且不入队；不要为了通过检查而自行添加 override。
7. 若人明确授权测试覆盖，使用 `--tier X --override-human` 并在 authorization 引原话来源；确认覆盖事件与 human 来源，再用不带 tier 的新任务验证 X 保持，并确认再次无授权 tier 被拒。
8. 人明确授权解锁后，用 control --unlock-model（可附 tier）确认来源 router、模式不变、事件完整且下次派发实际应用；随后无授权的 Router tier 可用，Desktop 再改会重新锁定，重复解锁未锁定对象无事件。


## Claude 模型

Router 模型和 effort 由用户在 Claude Code `/model` 中选择。框架不替用户建立或切换 Claude 分档，不自动降到小模型承担 Router。多任务跟踪、边界决策和反馈验收需要足够的判断能力；不能仅因 Router 少做工程执行就默认选择最小模型。

匿名、注明日期的作者使用偏好可作为设计经验记录，见 [Router harness 与模型选择依据](router-harness-rationale.md)。具体账户、配置与私有记录留在实例侧；型号/effort 示例不是通用能力排名或强制最低要求。
