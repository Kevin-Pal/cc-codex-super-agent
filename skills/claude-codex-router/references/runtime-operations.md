# Runtime 操作

See [Router–Worker interaction APIs](../../../docs/worker-interaction.md): status, public history and automatic unread receipts. Confirm the installed/daemon release with doctor before using new commands; source updates do not upgrade an installed runtime.

入口 `ai-work` 使用 Python 3.11+ 标准库，无额外模型 API key；接入当前用户已运行的 Codex 原生 Unix control socket。协调进程在首次操作时启动，不另起模型执行器、不监听公网。

## 调用

Claude 的 SessionStart hook 提供 `CCW_ROUTER_ID` / `CCW_ROUTER_NAME`；CLI 在缺少 `CCW_ROUTER_ID` 时回退到 `CLAUDE_CODE_SESSION_ID`，也可明确指定 `--router` / `--router-name`。UserPromptSubmit 会补登记旧会话并刷新名称/cwd。推荐先 `/rename` 一个简短方向名。显示名 `Worker_<Router简称>_<方向名>` 默认沿 CC 标题，分隔字符规范化、过长部分缩短，重名才追加短 ID；稳定 thread ID 不受改名影响。

- `doctor`：查看原生服务、版本、运行中 daemon 的 release、`current` 及二者是否一致，以及实际 easy/hard/xhard 映射。不可用时先恢复已配好的原生服务，不自动退回独立 headless runtime。

日常命令的“情境 → 命令 → 要点”统一维护在 [Router 命令速查](commands.md)，参数以 `ai-work <cmd> --help` 为准。本页保留运行与恢复原因，避免维护第二份命令清单。

正式 Worker 复用长期上下文，temp 承担一次性任务和隔离写入；inactive 暂停跟踪但仍属当前 Router，released 才是解除管理，见 [生命周期](../../../docs/session-lifecycle.md)。同 stream 的 inactive 会由 open 恢复原 ID，不改原档位/权限。查询和只读观察不授予控制权；外部 session 的移交需要明确授权。

temp 可用 `status` 中的任务 turn ID 执行 `steer --expected-turn`，最终由 Codex 核对活跃回合，失败时查 `status` 或 `result`。[原生 steer 协议](https://learn.chatgpt.com/docs/app-server#steer-an-active-turn)。

`send` 在省略同步令牌时内部核对已送达的观察基线；变化时返回 delta 和新令牌，读过再确认，显式令牌路径保持原有检查。排队到执行仍重新核对新鲜度、人的回合及写入互斥；不因节省 Router 调用而省略检查。完整的观察/送达边界见 [交互协议](../../../docs/worker-interaction.md#automatic-send-observations)。

主机调度总上限为六轮（每棵工作树最多三位写者），同一 Router 的不同正式 Worker 可在固定项目入口同树写入。独占任务要等重叠写者结束，运行期间保留写入位置。独立只读审核继续按原准入规则，仍占总名额。任务的 `exclusive` 在 status/result 可见。takeover、微任务租约与隔离 temp 规则继续适用。

排队期间若只有已索引的知识文件发生变化，协调器要求同一 Router 的其他正式 Worker 有已登记 turn 和已完成的原生 `fileChange`，且补丁组成覆盖旧哈希到当前哈希的完整链。原生 turn 必须只含已识别的 Router 输入。通过时提示开工前重读。HEAD、会话输入、租约或其他基线变化仍按原规则拦截。普通 shell 写入、缺失原生证据、旧队列无结构化基线或补丁无法精确反演时，重新 sync/send。

- `daemon --stop`：只停止本框架协调进程，保留原生 Codex 和历史；有待执行/运行中的 temp 或超时后仍活跃的原生回合时拒绝停止。
- `daemon --restart --when-idle [--timeout S]`：默认最多等 300 秒，跨所有 Router 等待 temp 的 QUEUED/RUNNING/DISPATCHING 排空及超时原生回合结束；超时报告阻塞原因并保持原 daemon。最终检查、关闭新任务入口和停止共用调度锁，确认旧 daemon 释放实例锁后才启动替代进程。

通信格式、临时/正式会话的 token 取舍、Linux 沙箱定向出口和原生问答边界见 [通信与沙箱](../../../docs/communication-and-sandbox.md)。

## 回传与恢复

取消隔离 temp 后按 `workspace_retained` 检查并保存所需产物，再用 `ai-work workspace ID --discard --reason TEXT` 回收工作树，返回保留分支和相对源 checkout `HEAD` 的未集成提交数。回收通过守卫后，可删除未跟踪或忽略的 `__pycache__`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache` 内文件，以及与源 checkout 同路径、同字节的常规文件副本。结果和事件记录删除数量。Linux 上指向空 `.claude/.cc-writes` 目录的 FD 不阻塞。其他占用、跟踪改动和无法证明可丢弃的文件仍会拦截。

Claude 沙箱若拒绝连接协调器 socket，单独执行 `ai-work`，避免把命令放进管道、命令串接或命令替换。

取消返回后，协调器在后台最多用 10 秒确认原生线程空闲，并按线程清理、复查后台终端。只有取得清空凭据才退订。旧 temp 已卸载且无凭据时，显式 discard 可在本机进程与打开文件检查通过后回收，结果与事件标记 `native_background_unverified: true`。普通 cleanup 和自动回收仍要求原生空闲证据。[中断协议](https://learn.chatgpt.com/docs/app-server#interrupt-a-turn) · [后台终端](https://learn.chatgpt.com/docs/app-server#clean-background-terminals)。

任务有独立 QUEUED / DISPATCHING / RUNNING / READY、BLOCKED / FAILED / INCONCLUSIVE / CANCELLED，以及 ACCEPTED / REJECTED。断连接或不确定派发不重放副作用，按真实 thread/turn 和结果恢复。超时标明需要检查，不误杀人的后一个回合。BLOCKED/INCONCLUSIVE 不代表原生 turn 已停止：仍活跃时继续占用写入位置并阻止空闲重启，直到完成或显式取消；晚到结果保存在原任务中。仅因运行超时进入 BLOCKED 的任务，如果原回合随后正常完成并返回最终答复，任务会恢复为 READY，重新等待 Router 验收。已确认的 DISMISSED 任务不会重新打开。

所属 Router 可用 `review TASK --verdict reject --note TEXT` 确认 FAILED、BLOCKED 或 INCONCLUSIVE，note 必须非空。INCONCLUSIVE 先核查可能的副作用。确认只写本地状态，即使 Worker 已释放或原生不可加载也可用。任务进入 **DISMISSED**，从 inbox 和 Pending review 移除，原 result/error 保留，review 事件记录原状态与 note。未完成的原生回合继续占用写入位置并保留迟到结果。对已结束且没有对应活动回合的任务执行 cancel 时会收到错误，属于上述三种状态时附确认方法。

确认 Codex 的 `daemon_recovery` 归因后，符合条件的持久 Worker 任务使用恢复回合继续执行，保留原期限。`native_recovery_turn` 事件记录新旧回合及处置。Router 显式取消后若仍出现恢复回合，保留取消并记录事件。因原生中断而 CANCELLED 的任务若有已存结果或原生关联的续跑回合，所属 Router 可带非空 note 验收或确认关闭。

Claude 的 PostToolUse（Bash）和 Stop `asyncRewake` hook 每个 Router 最多挂一个 watch，最长 45 分钟，hook 超时为 50 分钟。未通知的结果优先唤醒 Router。watch 只等待仍在期限内的任务，QUEUED 看 `queue_deadline`，DISPATCHING 和 RUNNING 看 `deadline`。期限缺失或过期的任务交给 daemon 处理。watch 到期仍有合格任务时退出 2，发一次续期提示并附最多三个任务 ID。Router 只运行一次 `ai-work inbox` 挂起新的 watch，然后结束本轮，无需轮询或 sleep。暂停、人工控制或已释放的 Worker 不触发续期。无未通知结果且没有符合等待条件的任务时立即退出。未验收结果持续留在 inbox，下一次用户输入仍会显示。

协调状态在 `~/.local/state/claude-codex-workflow/`（0700，数据库/日志0600）。native chat 留在 Codex 存储；temp 不承诺跨协调进程恢复完整上下文。运行状态损坏要保留诊断，不当空库重建。

状态扩展保持 schema `1`：takeovers 为附加表，任务计时和 Worker pinned 为附加列，0.2.0/0.2.1 可继续打开；此前标为 `2` 的库在事务中归一为 `1`，不丢弃既有数据。升级前仍保留状态备份；旧版会忽略 pin 或 takeover 等新行为，回滚前先结束临时执行并处理活跃任务。

inactive 的回滚兼容采用附加列 `workers.inactive INTEGER NOT NULL DEFAULT 0`，不迁移已有 released。停用时原子写入 `mode='released', inactive=1, pinned=0`；新版 API 将这对值呈现为 `mode=inactive`。0.4.0 的原始 Store 仍读到 released，默认名单、恢复、扫描、派发和唤回因此安全跳过，不会把新 mode 当作可用 Worker；正常旧版写入采用列默认值，schema 仍为 1。禁止停用尚有关联工作树或恢复标记的旧 Worker，避免旧版 released 清理/恢复路径处理它。

回滚期间旧版不能用 automatic 恢复 inactive，仍需按旧版 released 的流程对原 ID 显式 adopt；旧版 open 没有 inactive 复用语义，可能另建同 stream，回到新版会报告歧义，不能自动猜选。旧版显式 adopt 写回 automatic 后，新版尊重该控制决定，不再把遗留 inactive 标记解释为停用。兼容测试使用冻结的实际 0.4.0 Store，覆盖旧库升级、旧版读写新库和回到新版；这不表示已进行现场安装/回滚。

## 本地工具调用计数

`ai-work stats [--days N] [--router R] [--side claude|codex]` 只读查询，无需启动 daemon。默认看最近 30 个 UTC 日期（含当天）和本机所有 Router，按侧显示调用数、报错数、报错率（0 到 1）、错误类别和前十个摘要。Claude 统计 hook 可见的调用尝试与可归类的失败。Codex 统计已登记、受跟踪 Worker 的 `commandExecution` 和 `fileChange` 完成事件。分类以可见事件为准，权限与沙箱类按错误特征匹配。[事件覆盖](../../../docs/harness-compatibility.md)。

计数只写实例私有 `friction.sqlite3`，保留 UTC 日聚合。用于去重的调用指纹保留三个 UTC 日期，在下一次计数时清理。错误摘要采用固定词组及识别到的 `ai-work` 错误前缀，命令、文件内容、输出和原始错误文本均不落盘。计数失败时静默继续。

首次安装开启 30 天租期，重装沿用已有到期时间。`stats` 的 `monitor` 给出 `active` / `expired`、UTC 到期时间和剩余天数。到期时 hook 和 daemon 静默停表，历史聚合可继续查询。确认继续观察后执行 `ai-work stats --renew [--days N]`，从执行时重新起算，默认 30 天、上限 90 天。沙箱检查只建议裸 `ai-work stats` 的精确条目。带过滤器的读取仍可走常规沙箱，续期不属于只读豁免。[沙箱匹配规则](https://code.claude.com/docs/en/sandboxing#run-commands-outside-the-sandbox-with-excludedcommands)。

## 安装与生效

从本仓库源码 checkout 运行 `PYTHONPATH=src python3 -m claude_codex_workflow.cli install` 预览，追加 `--apply` 安装当前用户。Linux Router 端用 `--role both`；仅本地 Codex 维护端用 `--role worker`。安装器固定内容版本，合并自己的入口/hooks、保留 provider/隐私设置、备份并使用既有 agents-sync 源链。`git pull` 不自动升级安装版。

重装时保留已有本包启动器中的绝对 Python 路径，首次安装默认 `/usr/bin/python3`。可用 `install --python /absolute/python3` 明确选择或更换解释器；不会再因运行安装器的 conda/venv 而自动切换。预览/回执显示 `previous_launcher_interpreter`、`launcher_interpreter`、`launcher_interpreter_source` 和 `launcher_interpreter_changed`，应用前核准。所选解释器须可执行并确认为 Python3.11+；系统 Python 太旧或现有启动器无法解析时明确拒绝并提示 --python，不猜测替代环境。现有解释器已切到 conda 的实例仍会保留它，恢复系统路径需后续明确选择；安装器不会在未应用时修写真实启动器。

已运行的 daemon 不会自动加载新 release。安装回执的 `daemon_restart_needed` 和 `recommended_daemon_command` 会提示是否需要 `ai-work daemon --restart --when-idle --timeout 300`；随后用 `doctor` 核对运行 release 与 `current`，同版本号的不同内容也会被识别。尚不支持原子空闲重启的旧 daemon 会得到明确拒绝，不退回先查询再直接 stop；首次升级需 Router 协调所有使用者安排受控空窗。

本机 Codex 0.166.0 的隔离实验显示：ephemeral 在重连后虽可读取活跃摘要，但不能 resume、读取 turn 历史或重新接收完成结果，因此本实现仍保留 temp 的保守恢复策略，安全重启必须等待其排空。证据见[验证范围](../../../docs/runtime-validation.md#ephemeral-重连调查)。

短入口正文以 `rules/entries/` 为单一源；角色技能在 `skills/`，详尽指导在 `docs/`，程序只做适配与校验。参考文件在安装包中由同源文档生成并修正链接，不手工维护两份内容。

安装器会在应用前拒绝本包不成对、顺序颠倒或嵌套的 begin/end 标记，不猜测孤立标记附近哪些文字可删。先备份并按获授权范围修复源文件，再预览安装；由 agents-sync 管理的 Codex 指令仍只改源后生成。其他工具的标记不由本包修复。

全局表示当前主机/当前用户的所有项目，不表示其他机器或其他 Linux 用户。技能只在相关任务加载。安装后先保存工作，再正常退出唯一的 Claude 进程，`claude --resume SESSION_ID` 恢复最稳妥；不要在两个 tmux 同时恢复同一 Claude 会话。部分技能/hooks可热加载，但旧上下文不因此自动清除旧规则。

旧 nested 会话保留。选一个作为 Router，恢复后明确按新规创建/复用 Codex Worker；不批量关闭、合并、重命名旧会话。回滚用 `uninstall` 先预览、再 `--apply`，仅在文件仍匹配安装后快照时恢复上次版本，后续改动存在则拒绝覆盖并要求合并。
