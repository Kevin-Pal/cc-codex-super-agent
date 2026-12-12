# Global memory entries

These entries establish the Router/Worker roles before a skill is loaded. They are
part of the public project, not a replacement for a user's global instructions.
The installer merges its own content; it does not own the rest of those files.
Runtime installation and hook setup are described in [runtime operations](runtime-operations.md).

## What the installer writes

The role selected by `install --role router|worker|both` determines which entries
are changed. The delimiter pair is `<!-- claude-codex-workflow:begin -->` and
`<!-- claude-codex-workflow:end -->`.

| Entry | Destination and condition | Copy-ready source |
| --- | --- | --- |
| Claude Router | Managed block in `~/.claude/CLAUDE.md`, for `router` or `both` | [claude-router.md](../rules/entries/claude-router.md) |
| Codex Worker | Managed block in `~/.codex/AGENTS.md`, for `worker` or `both`, unless a generated-source chain is detected | [codex-worker.md](../rules/entries/codex-worker.md) |
| Shared roles | Managed block in `~/.agents/global/shared.md`, when installing the Worker through the generated-source chain | [shared.md](../rules/entries/shared.md) |
| Shared project policy | Same managed block in the same shared source, under the same condition | [project-policy.md](../rules/entries/project-policy.md) |

The generated-source chain is detected only when both
`~/.agents/global/shared.md` and `~/.agents/global/codex.md` exist and
`~/.local/bin/agents-sync` is a file. In that case the Codex block goes into
`~/.agents/global/codex.md`; the installer runs that existing helper with
`AGENTS_SYNC_HOME` set to the installation HOME to regenerate `~/.codex/AGENTS.md`.
It does not create an `agents-sync` program or a shared-source chain.
The two shared sections use one marked block. Matching user headings outside it are preserved. A Router-only install does not rewrite shared or Codex sources.

Existing Claude imports, such as an import of a shared source, are preserved.
The installer does not add such an import or make a shared source visible to
Claude by itself. Without a generated-source chain, shared sections are not
injected separately: the two role entries remain the installed global entrypoints.

An existing managed block is replaced in place, preserving the text around it.
Provider, API,
authentication and model settings remain outside this package's ownership.

## Why these lines live in memory

In this workflow, Codex Workers replace Claude Code's built-in execution helpers:
a formal Worker fills the role of an agent-team member, and a temp Worker fills
the role of a one-off subagent. A skill description alone is an unreliable place
to establish that choice: Claude could start its usual execution helpers before
deciding to load the Router skill. The short resident entry names the role and
points to `/claude-codex-router` for delegation, continuation, inspection and review.
An independent Claude context remains appropriate for work that needs one, or
when the user requests it; that is distinct from ordinary Worker execution.

The Codex entry establishes direct-maintainer versus delegated-Worker authority,
human corrections and the shared project source of truth before the Worker skill
is consulted. The shared roles and project-policy sections keep the two harnesses
on one set of responsibilities and project facts when the user already maintains
that shared-source arrangement. They do not need a second copy in each role skill.

Hooks complement the entry: SessionStart supplies fixed runtime guidance and the
stable project entry, including after compaction; UserPromptSubmit supplies current
Worker markers, inactive counts, pending reviews and takeovers. Coordinator checks
enforce state and ownership at command boundaries. Injected text remains guidance,
not a guarantee of model behavior; see [instruction delivery](instruction-delivery.md)
and [Router accountability](router-accountability.md).

## Manual placement

Each source file in the table is ready to copy. Copy **all lines of the relevant
file, including its heading, verbatim** into your own memory. Keep the explanations
on this page out of the memory itself.

1. For Claude, copy `claude-router.md` into your global `~/.claude/CLAUDE.md`.
2. For Codex, copy `codex-worker.md` into `~/.codex/AGENTS.md`. If it is generated,
   edit its maintained source instead and run your existing generator; do not edit
   the generated output directly.
3. If you use a shared memory source, add
   the complete `shared.md` and `project-policy.md` sources, and retain your own
   import/generation arrangement. Otherwise no shared-source file is required.

Use one copy of each entry; preserve unrelated instructions. Delimiters are the
installer's ownership markers, not additional model instructions. A manual setup
does not gain installer rollback tracking merely by copying those markers.
Also make the corresponding [role skills](../skills/) discoverable and configure
the runtime and hooks: copying memory text alone does not install those components.

For use in one project only, place the relevant entry in that project's
`CLAUDE.md`/`AGENTS.md` and use project-local role skills instead of global ones.
This is an optional manual arrangement. **The current installer supports user-level
installation only**; a project-scoped installer and its hook/uninstall boundaries
are [TBD](design-decisions.md).

## Uninstall and preservation

`uninstall` previews rollback of the latest recorded installation; applying it
restores the saved pre-install state of each changed path. That can remove a newly
added entry, hook registration, launcher or skill link, or restore the previous
version of one. It is not a blanket deletion of every historical installation.
Generated Codex output is restored from its recorded snapshot when applicable.
If a tracked target was edited after installation, rollback refuses to overwrite
it; reconcile those changes manually.

Unrelated instructions and settings survive through their saved pre-install state.
Native conversations, Worker/task records, shared project knowledge, backups and
release directories are not deleted. Manually placed entries must be removed
manually, leaving the user's other instructions and imports intact.
