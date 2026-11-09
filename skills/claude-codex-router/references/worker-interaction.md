# Router–Worker interaction API

## Availability and native boundary

**0.4.0** adds `status`, `history`, `unread` and automatic CLI delivery receipts scoped to observed messages. A source pull alone does not install them. Check the actual CLI/daemon version; do not call new commands against an older daemon or silently fall back to `codex exec`. Source tests, native probes and real-task trials are recorded separately.

The coordinator talks JSON to the existing native Codex App Server. Threads identify conversations; turns identify rounds; items identify public messages/tool events. No terminal-screen scraping, model-powered history summary or additional model call is needed to read these views. The person and Router use the same persistent native thread, while their read positions are separate.

Native support is documented in the [OpenAI App Server API](https://learn.chatgpt.com/docs/app-server): stored turn pagination, runtime status and expected-turn steering. The installed backend's generated schema and read-only probes remain the capability evidence; the latest web documentation alone does not prove an older installation supports a method.

## Operations by exact ID

`--router` defaults to the registered Router environment. `THREAD_ID` is the native ID returned by list/open or explicitly named by the user; task IDs and display names are different identifiers. `status`/`history`/`unread` may read another Router's Worker or a user-named session by exact ID (read positions are per reader), but only `list`-registered or user-supplied IDs should be used; reading grants no control, dispatch or acceptance.

| Intent | CLI / coordinator operation | Information or effect |
| --- | --- | --- |
| Discover own team | `list [--query TEXT]` | Registered formal/personal roster, ownership/control, busy/review state; 0.4+ includes cached unread state and check time |
| Inspect a named external session | `inspect THREAD_ID` | Native identity/path/status and existing owner, no full history, adoption or turn |
| Check progress/result | `status THREAD_ID [--details]` **0.4+** | Native runtime status; latest final within the five-turn window, bounded to 2,000 characters; cached read coverage; optional public progress |
| Read public conversation | `history THREAD_ID [--turns 5] [--max-chars 16000] [--cursor TOKEN] [--details]` **0.4+** | Paged user inputs and final Worker answers; per-message identity, source attribution, offset and truncation; no raw reasoning |
| Catch up after human intervention | `unread THREAD_ID [--turns 5] [--max-chars 16000] [--cursor TOKEN]` **0.4+** | Only unacknowledged public message fragments; opaque next cursor and read receipt |
| Record delivery (internal client step) | `unread THREAD_ID --ack VIEW_TOKEN` **0.4+, programmatic use** | CLI does this automatically after stdout flush; other clients automate the handshake. No Router decision, dispatch/control or task acceptance |
| Refresh safe task baseline | `sync WORKER_ID [--history]` | Existing project/external-input baseline and bounded deltas; returns sync token required by send |
| Queue a new assignment | `send WORKER_ID --sync-token TOKEN --file TASK --authorization TEXT` | Coordinator queue, then native turn/start after ownership/control/freshness/writer checks; returns task ID |
| Guide an active round | `steer WORKER_ID --expected-turn TURN_ID --file CORRECTION --authorization TEXT` | Native turn/steer for that exact active turn; fails rather than steering a different round |
| Read completed assignment | `result TASK_ID` / `inbox` | Persisted final-answer-first result, state/error; reading does not accept the work |
| Accept/reject, pause/handoff, stop | `review`, `control`, `cancel`, explicit `adopt` | Existing separate management operations; read access never implicitly grants them |

**0.4.1 and later** return only task identity/state/verdict/note and workspace cleanup outcomes from `review`. `result` and `inbox` omit the original prompt unless `--with-prompt` is supplied; stored prompts/results and acceptance checks are unchanged. `sync` and `history` show at most the first 200 characters of proven `router_task` / `router_steer` inputs, an omission marker and `total_chars`. Raw input remains authoritative for source attribution, sync tokens, dispatch digests and fingerprints; external/unknown input (including an extra identical copy) and Worker output retain their existing bounded delivery. A legacy marker-only `managed_turn_input` is not proof of Router authorship and is not shortened by this rule.

The queue above is the framework's durable task queue, not a promise to reproduce every Desktop message-composer behavior. `steer` modifies an active round, not a future queued task. Neither silently cancels human work. Tier selection remains easy/hard/xhard; this addition does not introduce arbitrary model/effort controls. Existing authorized tier overrides are unchanged.

## Delegated questions

Router-dispatched Workers must not use interactive user-input tools. The Router cannot see or answer those UI questions. Nonblocking choices use conservative assumptions reported with the result; a real blocker ends the round with BLOCKED and concrete questions for the Router to answer or take to the person. The work package, Worker skill and rules share this policy. There is no Router answer bridge or new hook reminder.

Checked on 2026-11-03 using `codex-cli 0.166.0`, its `app-server generate-json-schema --experimental` output and the matching [Rust source tag](https://github.com/openai/codex/tree/rust-v0.166.0) (commit `6ff1e1ca3b30fc8b914720681fcf5fe62e95f856`):

| Native path | Observed schema/source behavior |
| --- | --- |
| `request_user_input` | Emits server request `item/tool/requestUserInput` with thread/turn/item IDs, questions and `isBlocking`; replies carry `answers`. The [event handler](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/bespoke_event_handling.rs#L821) waits for a client response. |
| `request_user_input_async` | Emits an `agentMessage` item with `delivery: async`, `phase: final_answer` and `questions`, then immediately returns `accepted: true`; it does **not** create that server request or await a user answer. See the [handler](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/core/src/tools/handlers/request_user_input_async.rs#L131). |
| Client recipients | The [thread listener](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L563) supplies the thread's subscribed connection IDs to its outgoing sender. Requests go to those subscribers, potentially Desktop and the coordinator, rather than every connected client. The [callback](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/outgoing_message.rs#L593) consumes the first response/error. Claude Router is not a native app-server subscriber. |
| Status | A pending synchronous request adds `activeFlags: [waitingOnUserInput]`; [dropping its request guard](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/bespoke_event_handling.rs#L1675) clears it. The async item does not create this guard. Framework `status` preserves native flags, so their absence does not rule out an async question. |

The existing `rpc.py` reader routes server requests to `Manager.on_event`, which immediately sends JSON-RPC error `-32601` and records `unsupported_request`; `service.py` has no answer bridge. This is already a response, not an unanswered request hanging the native turn. The [native response handler](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/bespoke_event_handling.rs#L1685) converts this error into empty answers, which can skip a question. That handler cannot reject async message items. Keep the immediate rejection and prevent tool exposure instead; do not fabricate answers or turn this callback into a blocking RPC.

The verified per-session override is `config: {"tools.experimental_request_user_input.enabled": false}` on `thread/start` or a cold `thread/resume`. The [config resolver](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/core/src/config/mod.rs#L2816) and [tool registry](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/core/src/tools/spec_plan.rs#L1316) gate **both** question tools with it. Creation/path repair pass it with the existing native policy; recovery passes only this override for automatic Router-created Workers, leaving manual/paused and adopted personal sessions' configuration alone. `turn/start`, `thread/settings/update` and `turn/settings/update` have no equivalent tool-config field in this schema.

A [subscribed loaded thread can ignore resume overrides](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L4695), even when idle; no forced archive/reload is added. Every dispatch therefore also carries the short policy, covering continued and adopted sessions through prompting. Upgrading from a runtime without this policy requires the normal idle coordinator restart to activate the dispatch change. That alone does not unload native threads. No live model/tool-exposure or Desktop regression was run for this fix; source/schema checks and synthetic regressions are separate from real-task acceptance.

## What 0.3.0 could already see

`sync` already reads native text inputs and agent messages, including external turns, with a project-freshness token. It requests the latest 20 turns and renders at most eight, with text budgets. `--history` increases the budget but is **not** an unlimited history reader. Its agent message rendering may include public commentary; reasoning/tool streams are omitted. A turn outside the Router's task ledger is labelled external, which does not prove a human authored it. Native user-role messages can also come from other clients/agents.

A confirmed 0.3.0 limitation is that a human correction inserted into a Router-started turn may leave the sync token unchanged. On a runtime older than 0.4.0, coordinate manual/paused control and explicitly cancel/reissue queued work that predates the correction; shared history alone does not invalidate that queue.

0.4.0 adds a nullable task input_digest column and records the outgoing input digest before dispatch. Its sync baseline includes additional/changed user inputs even inside a managed turn, including non-text input. Only the first exact original input and the Router's recorded `steer` inputs are excluded; each recorded send matches at most one input occurrence, so an additional identical copy remains external/unknown. Recorded steer inputs are labelled `router_steer` in history. Turns from tasks created before the digest existed keep the 0.3.0 ownership rule: treating them as changed would move every long-lived Worker's token whenever an old turn leaves the 20-turn window and spuriously block ordinary queued follow-ups after upgrade. The cost is that a human correction merged into a pre-upgrade turn is not detected; coordinate such cases explicitly. Refresh stale queued work rather than forcing an old token or replaying a task.

The legacy sync bookkeeping is tied to follow-up dispatch; it is not the 0.4.0 per-reader unread system. Its sync token is a concurrency/freshness baseline, not a read receipt or task acceptance. New history/unread methods add explicit pagination rather than interpreting the old truncated view as a full conversation.

## Public messages and deeper evidence

Default history includes every available native userMessage in the page and explicit final_answer agentMessages. For older unphased messages, the last agent message of a completed turn is the fallback; explicit commentary is not relabelled final. Attachments are represented by type, not extracted or silently described as read. Message text is data, not a new authorization for the Router.

Source is deliberately modest: the first exact match of a recorded outgoing input digest is `router_task`; legacy marker-only attribution is `managed_turn_input`, not proof of who sent it. Additional, repeated or changed inputs are `external_or_unknown`; final output is `worker`. This is dispatch provenance, not cryptographic human identity or an intent classifier. Human steering inside a Router-started turn is not automatically called Router intent. More precise per-input provenance, other-Router identities and intent classification are TBD.

`--details` is opt-in. It exposes available public commentary, explicit `reasoning.summary` text, plan text and bounded command/file-change metadata. It never includes reasoning content, raw reasoning textDelta, encrypted reasoning or raw command-output streams. A summary can be missing, partial or stale and is not proof of execution. An item/turn ID lets the Router correlate an explanation with actual diffs, artifacts and tests. Historical details use the same history cursors; direct arbitrary item lookup and selective tool-log expansion remain TBD.

When guidance needs more than the exposed summary, ask the Worker for a concise explanation of its assumptions, evidence and alternatives, or inspect the relevant code/test. Do not ask it to reconstruct hidden chain of thought. Progress observations cannot replace acceptance of the final artifact.

## Read/unread contract

Read position is scoped to **requesting Router ID × native thread ID**, not the person, display name, project or current owner. Two Routers reading the same explicitly selected session do not clear each other's unread state. A human opening Desktop does not mark it read for a Router. Reading an external session does not adopt it or change its permissions/path/mode.

In the **0.4.1 and later**, proven Router task/steer inputs are context, **excluded from unread counts and unread output**. History previews carry `preview: true`, `unread_tracked: false`, the full `total_chars` and the shorter `display_total_chars`; their offsets refer only to that preview. They generate no delivery receipt, so omitted text is never marked read. Older read observations for these inputs are removed when the original item is observed again; an old receipt referencing a removed observation can be rejected and should be refreshed. Human/unknown inputs and Worker output keep the same original-text offsets, contiguous-fragment checks and receipt semantics. Preview truncation does not promise a cursor to the hidden Router suffix; retrieve the original task prompt with `result --with-prompt` when needed.

1. Read `status` for runtime state; use `unread` to obtain public changes. `list`/hooks use cached metadata and never scan every Worker's transcript.
2. The CLI outputs and flushes the response, then automatically acknowledges its exact `view_token` without another model-facing call. Unread batches native pages and skips empty/already-read content until it exhausts the text budget, completes coverage, or reaches 40 message fragments/16 native pages. A returned cursor means more context remains; keep the same mode/turn page size when continuing it.
3. Long messages are split with offsets. Receipts are bound to the exact returned version/range; the program confirms only contiguous delivered fragments. Failed output or receipt transport leaves content unread for later repetition. Other API clients must implement this same delivery handshake themselves; normal Routers do not choose whether to acknowledge.
4. `synced` means no unacknowledged messages in the covered history **as last observed**. A first partial scan or an unscanned gap after many new turns is `unknown`; it is not silently called synchronized. Cursors allow reaching older turns beyond the previous 20-turn window. A completed prior coverage anchor avoids repeatedly displaying already-read history.
5. Native events can flag `needs_refresh`. Reads remain snapshots: external clients may write after a check, and an unregistered external session need not stream events to this coordinator. Refresh before decisions. `send` still enforces its existing fresh sync token and persistent manual/paused control.

The responses contain `read_state.checked_at`, `freshness=last_observation`, `history_coverage_complete`, `observed_unread_messages` and `needs_refresh`. Unread counts are observed public message counts, not all unseen native tool/reasoning items. Native history rewrites/compaction may invalidate cursors or leave stale cached observations; explicit reconciliation of deleted historical items is TBD. Restart from a fresh read on cursor errors; do not replay an unknown task to repair a read.

Tokens expire after 24 hours. The private database stores IDs/hashes/read offsets and cursor/receipt metadata, not a second transcript. Defaults are five turns/16,000 text characters, bounded to 20 turns/64,000 text characters and 40 visible message fragments per call (details have a separate small bound). History/unread CLI delivery advances only its returned fragments. Status, generic hook notifications, result delivery, sync, send and task acceptance do not clear other conversation messages. Delivery is an observable I/O boundary, not proof that a model understood text or that a later tool UI did not truncate it. Bounded defaults reduce that risk; failed receipts favor repetition over silent loss. Read state in a response describes the observation before its automatic delivery receipt; the next query reflects that receipt.

## Human intervention and control

Before sustained human work, use manual/paused control when automatic assignments could collide. On return, the Router reads status/unread, reconciles the person's requirements and actual files, explicitly returns control when authorized, syncs the Worker and only then queues a delta. The shared live thread gives continuity; it does not eliminate competing active turns or make another model's already-loaded context current.

For a user-named personal or other Router's Worker, read-only status/history/unread can inspect the selected thread without adopt. Writing still requires the existing explicit control-transfer path. Owner-to-owner requests and structured question/approval forwarding remain separate future work. Temp sessions have no promised persistent history: use their task result/inbox, and retain conservative ephemeral recovery rules.

Unchanged principles: owned formal Workers stay at the Router's P; shared project files remain authority; human intervention wins over stale packages; Router guidance and acceptance remain necessary. See [project paths](../../../docs/project-paths.md), [prompting](../../../docs/router-prompts.md), and [components](../../../docs/framework-components.md).

The division between deterministic mechanisms and model judgment is explained in [agent design principles](../../../docs/agent-design-principles.md).
