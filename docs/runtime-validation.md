# Validation evidence and limits

## Public 0.5.14 snapshot

All 410 tests passed on Linux. The export checks use synthetic Workers and a temporary installation. They cover task recovery, concurrent dispatch, model locks, cleanup and preservation of user-owned settings. The simulation exercises hook context, doctor and a task reaching READY using a fake backend. Real accounts, native Desktop interactions and macOS require separate checks.

## Public 0.4.2 snapshot — 2026-11-09

This is the final 0.4.x source snapshot. The maintainer reports the 0.4.2 line has completed routine use with Claude Code 2.1.317 and native Codex 0.167.0, including human corrections and recovery after a native-backend upgrade. That dated observation is not an exhaustive compatibility matrix or a fresh real-model trial of every public file.

The public export is checked independently: full synthetic regression tests, owned-block/rollback behavior, materialized skill references, source archives, file/history publication checks and temporary-HOME publication-parity simulation. This export passed 207 synthetic regression tests and file/history publication checks. A temporary-HOME installation produced matching doctor capabilities, SessionStart/UserPromptSubmit context and a READY synthetic task without model calls. Its 43 differences from the maintainer installation were reviewed and registered in a private instance-adaptation manifest; no unknown or unregistered difference remained. Those differences cover instruction-source layout, optional helpers/advisor links, interpreter choice, scoped sandbox settings, relative/materialized references and the presence of an existing daemon. This is bounded configuration evidence, not a live-model or Desktop trial. No dedicated secret scanner was available or installed; the built-in file/history audit and reviewed text searches do not guarantee complete secret detection. Real account/provider settings, native conversations and operator deployment receipts are not included.

## Earlier evidence

The 0.3.0 implementation had isolated macOS/Linux regressions, a real isolated read-only ephemeral task with checked worktree cleanup, and same-ID project-entry/policy reload probes against Codex 0.166.0. Earlier source-install tests covered preservation of unrelated settings, idempotency, rollback and operation after the checkout was absent. These remain evidence for their original versions, not a new macOS 0.4.2 run.

The 0.4.0 interaction work was probed read-only against Codex 0.166.0: selected-thread metadata, paged public history, status/details and unread receipts worked without creating or resuming a native conversation. Synthetic regressions cover stale queued work after human input, recorded steering attribution, fragment receipts, output failures, and per-reader positions.

The 0.4.1/0.4.2 regressions add question-tool policy, compact Router echo, FAILED acknowledgement, malformed marker rejection, interpreter preservation and sandbox advice. Native question-tool configuration was checked against the 0.166.0 schema/source; loaded subscribed threads can ignore resume overrides, so every delegated packet also carries the noninteractive reporting rule.

## Native and platform limits

- The adapter expects an existing native control endpoint. A CLI version string alone does not establish endpoint/API availability. GUI build, CLI version and backend userAgent are different observations.
- Ephemeral threads do not promise restart recovery: earlier probes could read active summaries but could not resume or recover durable turn history/completion events after coordinator reconnection. Unknown dispatches are not replayed.
- Hooks enforce workflow roles for covered tools; arbitrary Bash writes and same-user OS access are not isolated. Native human turns and external resources still require explicit coordination.
- Synthetic doctor/task/hook output uses an in-process fake native catalog and isolated state. It does not validate a new model, subscription, provider or Desktop UI interaction.
- macOS 0.4.2 native acceptance and newer untested backend combinations remain unverified. No performance, token-saving or cost percentage has been established. When a live task outlasts a watch, run `ai-work inbox` once on the renewal reminder. If the client stops delivering hooks, check the inbox manually.

See [compatibility](harness-compatibility.md), [operations](runtime-operations.md), [interaction](worker-interaction.md) and [platform boundaries](platforms.md).
