# Changelog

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
