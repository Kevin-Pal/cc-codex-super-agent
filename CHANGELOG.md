# Changelog

## 0.5.14 — Final 0.5.x snapshot

Changes since 0.4.2, grouped by the work they affect. Install from [SETUP.md](SETUP.md), then check `ai-work doctor` for a pending coordinator restart.

### Task recovery and handoff

- **0.5.14** — A successful late answer returns a deadline-blocked task to READY for review. Dismissed tasks stay closed. The queue checks again for human input during project verification, and a failed tier selection leaves unread messages visible. Model lookup now checks later catalog pages. Idle restarts tolerate brief startup delays and disconnected clients no longer produce spurious tracebacks.
- **0.5.13** — Verified Codex restart continuations stay with the original task. Explicit cancellations stay closed. The owning Router can review a natively interrupted task with a result or linked continuation and a note.
- **0.5.12** — An old turn still reported as running no longer hides the current task and stalls other Workers.
- **0.5.5** — Use `review --verdict reject --note TEXT` to dismiss BLOCKED or INCONCLUSIVE work after checking for side effects. Cancelling a finished task now explains how to close it.

### Parallel work and temporary worktrees

- **0.5.11** — A descriptor for a deleted Claude sandbox bookkeeping directory no longer prevents cleanup.
- **0.5.10** — Cleanup can remove known test caches and byte-identical files already saved at the same path in the source checkout. Empty sandbox bookkeeping directories no longer block removal. Errors identify remaining files, processes, branch mismatches and sandbox connection problems.
- **0.5.9** — Steer a temporary Worker using its active turn ID. After cancellation, inspect the worktree and save any needed files. Explicit discard can remove a clean, idle checkout while retaining unmerged commits on its branch. The result flags unavailable native background evidence.
- **0.5.4** — Up to three formal Workers under one Router can write in the same tree. Use `--exclusive` for integration or shared resources. Queued work can proceed when verified teammate patches explain the project changes.

### Notifications and local diagnostics

- **0.5.8** — `ai-work stats` shows local daily tool counts and error categories. Collection expires after 30 days unless renewed. Historical totals remain available.
- **0.5.7** — Renewal reminders list up to three task IDs and skip expired tasks or tasks missing deadlines.
- **0.5.6** — If a watch expires during work, run `ai-work inbox` once when prompted to renew it. Completion notifications take priority.

### Worker settings and everyday use

- **0.5.3** — Eligible Router-managed Workers follow newer models within the same family and keep their reasoning effort. Human locks receive an upgrade hint. Relative direct-work paths resolve from the calling directory. Cleanup records repeated deferrals only when the reason changes, and reconnect errors identify the socket and processing stage.
- **0.5.2** — A model change made on your instructions stays locked across restarts. Use `control --unlock-model` with explicit authorization to return control to the Router.
- **0.5.1** — Ordinary follow-ups inherit native settings. The Router can see detected Desktop changes and needs explicit human authorization to override them.
- **0.5.0** — Shorter Router instructions and automatic synchronization reduce repeated context. Mark idle Workers inactive and restore them by stream or ID. Upgrades preserve surrounding instructions. An offline comparison tool helps check installations against a clean environment.

## 0.4.2 — 2026-11-09

Final release of the 0.4 line. Changes since 0.3.0, grouped by what you will notice.

### See what a Worker is doing

- `ai-work status`, `ai-work history` (paginated) and `ai-work unread` show a Worker's current state, its recent public messages and what is new since the Router last looked. Reading never takes over a session or changes who controls it.
- Messages you type directly into a Worker in Codex Desktop are detected, including ones added in the middle of a Router-managed turn. A queued task written before your message is blocked instead of silently overriding you. To revise queued work, cancel it, sync and send the new version.

### Acceptance matched to risk

- The Router now picks a review depth per task: **L1** quick check, **L2** inspect the code and checks, **L3** deeper cross-verification. A Worker reporting READY is still not the same as the Router accepting the work.
- A FAILED task can be acknowledged once with `ai-work review TASK_ID --verdict reject --note TEXT`. It becomes DISMISSED: the error is kept, and the review reminders stop.

### Less noise in the Router's context

- `review` replies are compact. `result` and `inbox` no longer repeat the original task text unless you pass `--with-prompt`. The Router's own messages show as short previews and are not counted as unread.
- Delegated Workers no longer try Desktop-only "ask the user" tools. For new sessions those tools are switched off. Every task also tells the Worker to make a conservative choice or report BLOCKED with concrete questions.

### Safer installs

- The installer refuses to write if the begin/end markers around its own block in your global instruction files are broken, so it cannot mangle surrounding text.
- Reinstalling keeps the Python interpreter your launcher already uses. To change it, pass `install --python PATH`; the preview shows the change.
- `ai-work doctor` reports missing Claude sandbox exemptions for `ai-work` commands. It does not edit your settings, and it never suggests exempting the daemon, hooks or the installer.

### Documentation

- New design rationale: why the Router is a manager, not a relay ([router-harness-rationale.md](docs/router-harness-rationale.md)). README sections summarize it in English and Chinese.
- A docs index ([docs/README.md](docs/README.md)) separates the current contract, background and history.

### Upgrading

Install from a checkout or source archive with the usual preview, then `--apply` (see [SETUP.md](SETUP.md)). Let active Worker turns finish, then restart the coordinator with its idle restart; updated files do not change a daemon that is already running. Requirements: Python 3.11+ and an existing native Codex control endpoint. Already loaded native sessions may ignore new session configuration until they are reloaded.

Validation for this snapshot: 207 synthetic tests; publication file and history checks; a temporary-HOME install, doctor, hook and synthetic-task simulation; and a secret scan. It was used day to day with Claude Code 2.1.317 and Codex 0.167.0 on Linux. macOS was not re-validated for 0.4.2.

## Documentation — interaction and deterministic mechanics

- Keep the original workflow/context explanations, move the large graph to its chapter, and show both human–Router and human–Worker interaction with a small diagram.

- Simplify both README entry pages around purpose, setup and usage; keep the full architecture diagram in its dedicated guide.

- Explain current history/queue/steer behavior and explicitly separate the unshipped 0.4.0 API candidate.
- Document code-owned pagination/delivery/state rules versus Router-owned intent/guidance/acceptance, with primary-source references. No runtime/version/install changes in this documentation update.

## 0.3.0 — 2026-11-03

- Bind a Router-created formal team to one intentional project entry. Freeze the entry through hooks, validate creation/native cwd at dispatch, keep external inspection/adoption from rebinding the Router, and provide explicit idle same-ID path repair.
- Add opt-in temp worktrees under the project namespace, central-rule synchronization, registered-checkout conflict handling, accepted-result cleanup checks and retained dirty/unintegrated/process-active resources. Preserve current same-tree single-writer policy.
- Document components, installation changes, two human-visible chat types versus three Router relationships, ownership/visibility/knowledge insights and semantic source version maintenance. No automatic tags/releases or provider/auth changes.


## 0.2.3.post1 — first public source snapshot

- Independent Claude Code Router + native Codex Worker workflow, with architectural inspiration attributed to DeepSeek.
- Export persistent/temporary/personal session coordination, incremental sync, asynchronous Router wakeup, task review, pause/manual control, bounded direct/takeover coordination and reversible user installation.
- Include progressively loaded role skills, an optional explicit manual Pro-advisor skill, shared-memory guidance, synthetic tests and source-install documentation.
- Public adaptation removes personal legacy-section migrations and locale-specific global preferences and keeps updates to owned blocks/hooks. Runtime module/ai-work/state names remain compatible internal identifiers.
- MIT license, clean publication history, reviewed snapshot policy and local privacy checks. No automatic publication or private-history mirroring.

Automatic branch integration, finer write leases, structured interactive requests, configurable concurrency and measured context-efficiency benchmarks remain roadmap items.
