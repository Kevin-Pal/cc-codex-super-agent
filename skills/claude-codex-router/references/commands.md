# 按任务查命令

每次只运行一条 `ai-work`，让已有沙箱例外匹配；`--router` 默认当前会话。参数以 `ai-work <cmd> --help` 为准，以下用占位 ID、绝对路径和授权文字。命令只作用于已授权对象；读外部会话不授予控制权。

## 找到可复用工作线

```sh
ai-work list --query DIRECTION
ai-work open --stream STREAM --direction NAME
```

query 包含 inactive；open 自动恢复同 stream 的 inactive，返回原 ID、`reactivated` 和 sync token。另起方向用新 stream；一次性任务用 open 的 `--kind temp`，冲突时加 `--isolation worktree`。正式 Worker 默认 hard，简单批量可用 easy。

严重 debug 可直接 `open --kind temp --tier xhard`。正式 Worker 攻坚时可用 `send --tier xhard`，结束后显式用 `--tier hard`，选档会一直保持。

## 派发新任务

```sh
ai-work send WORKER_ID --file /absolute/task.txt --authorization "Approved scope"
```

同一 Router 的正式 Worker 默认同树并行，最多三轮。切分支、合并、集成提交、装依赖、迁移或长时间重写共享产物，用 `send --exclusive` 或由 Router 单独执行。Git 集成只指定一位执行者。`open --exclusive` 设置未来任务的默认值，单次可用 `send --no-exclusive` 覆盖。并行任务只改和暂存分配的路径。

Human settings lock a Worker's model/effort; change or unlock them only on explicit human instruction (`--override-human` or `control --unlock-model`, quoting it and its source in `--authorization`).

无需先 sync。程序与上次已送达视图比较；无变化则入队。有变化或尚无观察基线时拒绝，返回 `details.sync`：读人工输入、知识和 takeover 变化，必要时修改任务，再用返回令牌确认：

```sh
ai-work send WORKER_ID --sync-token TOKEN --file /absolute/task.txt --authorization "Approved scope"
```

拒绝不会推进观察位置；不要盲目重复。`sync` 可主动获取增量；显式旧令牌仍会被拒。CLI 在成功输出 open/sync/adopt/repair 的完整 sync 视图后自动确认送达，无需 Router 多发命令。

## 看进度、人工新输入或更多上下文

```sh
ai-work status THREAD_ID
ai-work unread THREAD_ID
ai-work history THREAD_ID --cursor CURSOR
```

status 是当前观察，unread 看尚未送达的公开消息；history 看分页历史，首屏省略 cursor。CLI 自动记录消息送达；cursor 非空时仍有后续页。`--details` 用于 status/history 的公开进度摘要和有限工具元数据，不包含隐藏推理。

## 立即纠偏活跃回合

```sh
ai-work steer WORKER_ID --expected-turn TURN_ID --text "Concrete correction" --authorization "Approved correction"
```

只匹配该活跃 turn；不能改模型/权限。manual、paused、inactive 拒绝派发和纠偏。

temp 也可 steer，用 `status` 的任务 turn ID，失败时查 `status` 或 `result`。

## 修改尚未运行的排队任务

```sh
ai-work cancel TASK_ID
ai-work sync WORKER_ID
ai-work send WORKER_ID --sync-token TOKEN --file /absolute/revised-task.txt --authorization "Approved revision"
```

先取消旧任务，读取 sync 增量，再发替代任务。cancel 对运行中任务只中断其准确 turn，不打断后来的人类回合。不要把旧队列和修订工作包一起留下。

## 取结果并验收

```sh
ai-work result TASK_ID
ai-work inbox
ai-work review TASK_ID --verdict accept --note "L2: inspected artifacts and checks"
```

按后果选 L1/L2/L3，用户指定优先；需要返工用 reject 并给具体缺口。READY、读结果和送达回执都不是接受。结果默认省略原任务，必要时 `--with-prompt`。

清理旧的 FAILED、BLOCKED、INCONCLUSIVE 用 `ai-work review TASK_ID --verdict reject --note "原因"`，INCONCLUSIVE 先核查可能的副作用。

## 检查保留的 temp 工作树

```sh
ai-work workspace
ai-work workspace WORKSPACE_ID --cleanup
```

正常 cleanup 要求任务已接受、提交已集成、工作树空闲。指定测试缓存和源 checkout 同路径的字节相同副本可自动移除，空 `.claude/.cc-writes` 的打开 FD 不算占用。取消 temp 后按 `workspace_retained` 检查并保留产物，再用 `ai-work workspace ID --discard --reason TEXT` 回收，未集成提交仍在保留分支上。手工移走后可用 `--forget --reason TEXT`，前提是路径和 Git 登记均已不存在。

## 用户点名已有 session

```sh
ai-work inspect THREAD_ID
ai-work adopt THREAD_ID
```

先只读核对身份、路径和归属。仅在用户明确交还/移交控制时 adopt；别的 Router 所属需协调并显式 `--from-router OLD_ROUTER_ID`。不按名称或最近会话猜 ID，不隐式 fork。

## 用户让 Claude 亲自做实质修改

```sh
ai-work takeover --scope /absolute/approved/path --reason "User assigned Claude this scope"
ai-work takeover --status
ai-work takeover --release --note "Artifacts and checks recorded"
```

限定授权范围；结束时把证据写回共同项目文件并释放。takeover 不自动交还 manual/paused，也不扩大外发或生产权限。

## 修复同一正式 Worker 的旧路径

```sh
ai-work repair WORKER_ID --reason "Approved original-thread path repair" --reload
```

只在空闲、控制权已交还且无待执行任务时操作；保留原 ID。inactive 先恢复，失败时检查真实环境，不新建同名替身。

## 管理 Router 生命周期与人工控制

```sh
ai-work control WORKER_ID inactive
ai-work control WORKER_ID automatic
ai-work control WORKER_ID manual
ai-work control WORKER_ID paused
ai-work control WORKER_ID --pin
ai-work control WORKER_ID released
```

阶段完成且近期不用的正式 Worker 设 inactive：自动取消 pin，后台和每轮摘要跳过，仍可查询和验收；活动 turn/任务、manual/paused 或未解决的旧资源拒绝停用。automatic 恢复原 ID，可同时 `--pin`；manual/paused 保留人的控制，归还需已有授权。released 是明确解除管理，恢复仍需 adopt。`list --all` 包含 inactive/released；Desktop 原生 archive/unarchive 与这些状态互不影响。deleted 尚未实现。

## 需要理解原因时再读

- [交互与观察边界](../../../docs/worker-interaction.md)
- [生命周期与两套视角](../../../docs/session-lifecycle.md)
- [项目路径与资源归属](../../../docs/project-paths.md)
- [Router 验收职责](../../../docs/router-accountability.md)
