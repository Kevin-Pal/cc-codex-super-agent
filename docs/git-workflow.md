# Public contribution and snapshot workflow

This repository maintains one public stable line. Generic fixes may be reviewed here; an operator's private development branches, release history and machine configuration are not merged into it. The complete [snapshot procedure](snapshot-workflow.md) governs reviewed exports.

Before editing, read AGENTS.md, check Git status/recent commits and preserve unrelated changes. Coordinate one writer per checkout; use an isolated worktree for an explicitly separate responsibility. Do not reset or stash another person's work as an automatic synchronization step.

Work on a scoped topic branch, inspect exact staged paths and run the relevant tests plus `python3 tools/check_publication.py --history`. Review every outgoing commit identity and the final archive. Keep real sessions, provider/auth settings, project memories and operator receipts out of tracked files. Source publication, installation, daemon restart, tags and GitHub Releases are distinct actions requiring their own scope.

When a maintainer promotes a new minor line in their working source, the previous line's final tested patch may be prepared as a public snapshot. Security/privacy fixes can be exported sooner. An export is not pushed until the maintainer confirms; the public repository does not mirror private branch structure.

A source pull does not load new instructions into an existing model context, install a bundle or restart a coordinator. Refresh the relevant shared project facts before continuing work and use the documented source installation/idle-restart process when an upgrade is actually authorized.
