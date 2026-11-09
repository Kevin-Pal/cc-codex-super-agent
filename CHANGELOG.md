# Changelog

## 0.4.2 — 2026-11-09

Changes since 0.3.0:

- Read selected-thread `status`, bounded/paginated public `history` and per-Router `unread` messages. The CLI records delivery after successful output; hidden message suffixes remain unread. Reading does not adopt a session or change its control.
- Keep human input fresh across follow-ups: detect additions inside a managed turn, distinguish recorded Router steering, and block an outdated queued task. Cancel queued work before syncing and sending its revision.
- Make acceptance proportionate with L1 simple checks, L2 code review and L3 deeper cross-verification. The Router checks artifacts and guides repairs; READY remains separate from acceptance.
- Reduce repeated task echo: compact review replies, prompt-free result/inbox by default (`--with-prompt` restores it), and short Router input previews. Proven Router-authored inputs are excluded from unread receipts; human/unknown inputs and Worker output retain fragment-based delivery.
- Keep delegated Workers out of Desktop-only interactive questions. Disable the two native question tools when session configuration takes effect; continued loaded sessions also receive a conservative-choice/BLOCKED reporting rule.
- Acknowledge a FAILED task once with `review --verdict reject --note TEXT`, entering DISMISSED while preserving the error/result and removing review reminders.
- Refuse malformed owned instruction markers before installation writes. Preserve the launcher's interpreter on reinstall; offer explicit `install --python PATH` and preview interpreter changes.
- Have doctor report missing scoped Claude sandbox exemptions without modifying settings or suggesting daemon/hook/install/uninstall exemptions.

Upgrade from source with preview/apply, then restart an older coordinator through its idle-restart protocol. Python 3.11+ and an existing native Codex control endpoint remain prerequisites. Loaded native sessions may ignore resume configuration overrides; see SETUP and the interaction guide. Private account settings and operator migrations are not part of this snapshot.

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
