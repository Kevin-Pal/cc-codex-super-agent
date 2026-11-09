# Design lessons

- Reduce the person's coordination burden: a Router should translate intent into useful constraints, review real artifacts and provide concrete repair guidance.
- Preserve explicit human assignments and a cheap direct path; delegation percentage is not the success metric.
- Reuse native session identity for continuing work. Shared multi-client visibility helps intervention but is not a concurrency lock.
- Use structured task/state/event interfaces and bounded text transfer. Final-answer-first results reduce noise; they do not eliminate independent evidence inspection or prove measured token savings.
- Prefer deterministic identity, admission, freshness and recovery checks at mutation boundaries; keep semantic judgment in the Router. Unknown outcomes are not replay instructions.
- Maintain one logical project authority. Worktree documents are snapshots and need accepted-change synchronization, not three competing memory stores.
- Review native versions and capabilities; separate framework source, installed content, running daemon and access GUI versions.
- Publish reviewed generic snapshots with clean provenance boundaries. Private provider/account experience, host configuration and conversations do not belong in public examples.

The 0.4.x refinements make these boundaries more explicit: review depth follows L1/L2/L3 risk tiers; interactive questions are disabled for newly configured delegated Workers; compact Router echoes do not remove external inputs or Worker evidence. Unread receipts apply to returned fragments; recorded Router inputs are excluded from unread delivery. See [interaction semantics](worker-interaction.md) and the [Router rationale](router-harness-rationale.md).

Future integration and communication improvements are tracked in [roadmap](roadmap.md), [parallel design](parallel-workers-design.md) and [communication](communication-and-sandbox.md).
