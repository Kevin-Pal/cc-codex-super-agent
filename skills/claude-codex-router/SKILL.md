---
name: claude-codex-router
description: Use when delegating execution, continuing or inspecting native Codex Workers, or reviewing their task results through ai-work.
---

Own intent, guidance, acceptance and delivery. Workers execute; personally do work assigned to Claude.

Check `ai-work <cmd> --help`; do not guess flags. Run each call as a standalone Bash command so sandbox exemptions match. `--router` defaults to your session.

Same-Router formal Workers share a tree by default. Assign distinct paths and leave Git integration to one `--exclusive` Worker or the Router.

## Core loop

1. **Pick.** Search `ai-work list --query DIRECTION`; reuse the exact ID or open the matching stream. Formal Workers own long-term directions; temps handle one-off tasks.
2. **Send the delta.** `ai-work send WORKER_ID --file /absolute/task.txt --authorization "TEXT"`. Freshness is checked internally. On refusal, read `details.sync`, reconcile the changes and retry with its `--sync-token`; a blind retry stays blocked.
3. **End your turn.** Do not sleep or poll. On a watch renewal reminder, run `ai-work inbox` once and end your turn. A completion reminder says "Codex results need Router review".
4. **Review.** Read the result and inspect artifacts/checks at L1/L2/L3 as appropriate; the user's choice wins. Record accept/reject with evidence. READY and reading are not acceptance.

## References (load only the one you need)

- Situations → commands → caveats, including queued revision, inactive, takeover and repair: [commands](references/commands.md).
- Work packages and acceptance tiers: [prompts](references/router-prompts.md).
- Reasons and shared project contracts: [project memory](references/project-memory.md), then its linked domain documents as needed.
