# 两类 Worker 与人的自建 session

> 0.3.0: formal Workers now stay at their Router project entry; only temps may request managed worktree isolation. Shared knowledge, explicit external control, same-ID legacy repair and checked cleanup are specified in [project paths](project-paths.md). Earlier observations/proposals below retain their historical scope; the new contract supersedes conflicting cwd/worktree suggestions.

这是协作契约与当前设计，不把某个原生客户端版本的所有界面行为视为永久保证。临时/正式/个人与 easy/hard/xhard 是两个独立维度；一次性困难调查也可以用高档 temp，持续简单工作也可以复用正式 Worker。

| 类别 | 谁创建/默认归属 | 人在 Desktop 的日常列表 | Router 如何使用 | 连续性与结束 |
| --- | --- | --- | --- | --- |
| 临时 Worker（temp） | Router 在任务授权内创建，一次性批量/独立短任务 | 正常历史列表隐藏；不等于无审计数据 | 交明确短任务，取结果并验收，不当长期方向使用 | 原生 ephemeral；保留任务交付/验收记录，不承诺跨协调重启恢复原生上下文 |
| 正式 Worker（worker） | Router 按用户指令或已授权工作流创建，登记所属 Router 与方向 | 可见，人可观察或直接交流 | 同一方向优先续用已登记原生 thread，不每次找新 Worker | 完成单个任务后保留；暂停、人工接管、归还或解除管理，均不等于删除聊天 |
| 自建 session（personal） | 人在 Desktop/CLI 自建，默认由人管理 | 可见，人自由交流 | 只有用户点名后才 adopt 指挥；不扫描后按“最近一个”擅自接管 | 保留原 thread/名称与历史；解除纳管后仍可由人继续 |

## 何时建正式 Worker，何时用 temp

2026-11-03 用户确认：

- **正式 Worker = 长期分工。** 用户指定，或 Router 判断某方向需要长期维护、值得复用记忆时建立；不必过度谨慎。多一个正式条目对 AI 影响很小，人不想看可以在 Desktop archive；归档只是人的视图偏好，Router 照常看见并续用，保留可复用的上下文。
- **temp = 临时小任务。** 改一张图、做一个小实验、独立实现一个片段、一次性审查。需要和其他写任务并行或有冲突风险时，用 `--isolation worktree` 隔离，完成后由单一执行者集成。
- **同树写入。** 正式 Worker 固定在 Router 的项目入口，靠划分文件/产出责任协作；同一 Router 的不同正式 Worker 默认同树并行，最多三个写者；同一 Worker 仍逐轮执行。跨 Router 重叠仍互斥。切分支、合并及其他共享状态变更使用 `--exclusive`，或由 Router 单独执行。

这与 Claude Code 中 agent teams（长期角色）和 subagents（一次性、独立上下文）的关系相似，但执行者都是 Codex 原生会话，不启用 Claude 原生 Teams。

## 默认保留与按需查找

任务验收后默认闲置保留，不需要手工设置 idle，也不按空闲时长清退。Router 管理正式 Worker 的生命周期。

| 生命周期 | 含义 | 操作与可见性 |
| --- | --- | --- |
| active | Router 当前跟踪的长期工作线；派发仍受 automatic/manual/paused 等控制约束 | 出现在默认 `list` 和 hook 优先摘要中；空闲不等于停用 |
| inactive | 阶段完成、近期用不上，保留登记、原生 ID 和上下文 | `control WORKER_ID inactive` 停用；默认名单和每轮摘要隐藏，后台不轮询、恢复或清理；一条 `control WORKER_ID automatic` 恢复 |
| deleted（仅 TBD） | 真正删除，只能由用户明确指示 | 本轮未实现；原生删除接口尚未核实，不把停用、解除管理或闲置当作删除授权 |

另有 `released`，只用于明确解除管理/移交，恢复仍需 `adopt`；已有 released 不迁移。它与 inactive 不同：inactive 仍属原 Router，可直接恢复。明确一次性任务用 temp；需要长期上下文的工作线用正式 Worker，阶段完成后由 Router 按近期需要决定是否停用，不自动把每次任务完成都设为 inactive。

新任务先用 `list --query TEXT` 按方向/stream/路径/ID 搜索当前 Router 的登记；查询包含 inactive，并以 `mode=inactive`、`inactive=true` 标记，但不会自动恢复。默认 `list` 隐藏 inactive；`list --all` 同时包含 inactive 和 released。hook 在过滤 inactive 后取前十条，并附所属 inactive 数量；历史任务仍可由 `result`、`inbox`、`review` 查询和验收，不重复触发每轮提醒。个人或其他 Router 的会话仍需用户指名与控制权协调，不因此扫描接管全部原生历史。

停用只允许本 Router 名下的正式 Worker。存在活动 turn、QUEUED/DISPATCHING/RUNNING 任务，或处于 manual/paused 时拒绝；原生状态读不到也不改变状态。有未解决的旧工作树登记或 path repair 时先处理，避免回滚后旧清理/恢复流程误碰该会话。停用会自动取消 pin，省去一次单独调用；inactive 期间不能 pin，恢复时可同时 `--pin`。停用不发送原生归档、删除或中断请求。

`send`/`steer` 对 inactive 直接拒绝，并给出恢复命令，不替 Router 自动恢复。`open --stream S` 在创建前检查自己的正式登记；同 stream 的 inactive 会恢复并复用原 ID，返回 `reactivated: true` 和 sync token，不另建、不改变原档位/权限。确需独立工作线用新的 stream，无额外 `--new` 参数；若旧版留下多个同 stream 登记，先处理歧义，不猜一个或继续新建。恢复会 resume 原生上下文；之后仍遵守同步、人工活跃回合及写入互斥检查。

用户钦点的主要 Worker 可用 `control THREAD --pin` 保留优先展示；`--unpin` 只撤销偏好，不释放、不删除、不解除 manual/paused。active 名单优先展示忙碌、待处理、置顶和近期工作线；hook 只取前十个正式/已纳管个人会话，其他按需查询，避免每次加载全部历史。

## 人的 Desktop 与 Router 的两套视角

人的原生视图与 Router 的生命周期互不影响。框架不设计、读取或跟随 Desktop 的 archive/unarchive 状态；它只复用原生会话。决定的理由与历史只读接口观察见 [设计决定](design-decisions.md#desktop-归档与-router-使用解耦2026-11-03-定案)，此处规定操作边界：

| 视角 | 谁操作 | 影响什么 | 不影响什么 |
| --- | --- | --- | --- |
| Desktop archive/unarchive | 人使用 Desktop 原生功能 | 人的会话列表与视图偏好 | Router 的 active/inactive、名单、hook、派发、mode 和 pin |
| Router active/inactive | Router 按任务需要操作 `control` 或复用 `open` | 自己的跟踪、摘要、后台轮询和派发准入 | 人的 Desktop 归档状态和会话历史 |

例如，人归档一个 active Worker，Router 照常发现和复用；Router 停用一个原本未归档的 Worker，Desktop 里仍照常可见。released 另表示解除管理，不删除原生会话；deleted 只能在用户明确指示后另行实施，当前仅 TBD。后台 active Worker 的闲置扫描降频仍 TBD，当前保留人工回合探测及写入互斥。

## Desktop 显示与生命周期分开

表中正式/个人会话“可见”指持久会话可供人发现与交流，不保证始终列在某个 Desktop Project 下。子目录、独立 worktree、原生来源过滤和应用层归属都可能影响列表；正式 Worker 完成任务不自动归档或删除，框架 pin 也不等于 Desktop pin。Project 为空先查 Recents、归档历史、登记 ID 和实际 cwd，不据此重建会话或重跑。详见 [显示与排查边界](desktop-session-visibility.md)。

## 正式 Worker 的名称和身份

默认可读标题 `Worker_<Router简称>_<方向名>`。Router 简称来自创建时的 Claude 会话名，可规范化分隔符并缩短；只有重名时才附短标识。人改过的标题应保留。标题不是唯一身份：登记原生 thread ID、所属 Router ID、项目入口/实际工作树与相关任务。

同一方向优先续用登记会话，用户直接向 Worker 提出的新决定要进入后续同步。不要用新的同名 thread 伪装成延续，也不以一段 memories 摘要替代原生上下文。确需新会话时说明原因并保留旧工作关系。

## 人工介入与接管

人可同时通过 Claude CLI 与 Router 对齐目标，通过 Desktop 观察/补充正式 Worker。两端看同一历史不等于可以无条件同时发送：Router 自动续派前刷新相关项目事实、人的新输入、活跃 turn 与同步位置；旧工作包已失效时修订，不能覆盖人的决定。

重大人工接管使用 manual/paused；保留暂停，直到人明确交还或当前维护者按已授权流程归还。普通补充信息也不能被后台事件当成没有发生。正在运行的回合需要按精确 turn 纠偏/取消，不能打断后来的人类回合。

用户可以指名一个自建 session 或外部正式 Worker 交给 Router。先用可定位的主机/用户/项目和原生 ID 确认目标，保留原名；有其他 Router 所属、活动 turn 或待处理任务时先协调移交，不抢占、不猜 ID、不暗中 fork。接管身份不自动扩展原任务的授权范围。

## 结束、结果和恢复

Worker 的任务可以 READY/BLOCKED/FAILED，但只有当前 Router/direct maintainer 核查实际产物与证据后才接受。正式 Worker 一个任务完成不等于关闭整个长期方向；temp 退出也不应丢掉可审查结果和来源。

未知派发、连接中断或超时不代表没有副作用，也不意味着原生 turn 已停止。先核查真实回合与文件，再决定恢复、重试或人工处理。临时会话缺少重连能力时，不把正式 Worker 的恢复承诺套过去；用户也不应仅因回传丢失就重跑昂贵任务。

同一个原生存储中的项目入口帮助发现会话，显示名可以不同；跨主机、用户、CODEX_HOME 或不同原生实例不能只凭路径同名推断共享。个人 session 未被纳管时不受协调器单写者锁完全覆盖，仍需现实中的写入协调。
