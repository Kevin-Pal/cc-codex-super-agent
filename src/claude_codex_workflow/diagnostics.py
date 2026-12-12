"""Read-only checks of instance configuration; never apply suggested changes."""
from __future__ import annotations

import json
from pathlib import Path


def sandbox_exemptions(home=None):
    # Import at call time: cli itself imports service, which calls this check.
    from .cli import ROUTER_COMMANDS

    home = Path(home) if home is not None else Path.home()
    path = home / ".claude/settings.json"
    result = {"sandbox_exemptions_settings": str(path)}
    try:
        settings = json.loads(path.read_text())
        if not isinstance(settings, dict) or not isinstance(settings.get("sandbox", {}), dict):
            raise ValueError("Expected settings and sandbox objects")
        entries = settings.get("sandbox", {}).get("excludedCommands", [])
        if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
            raise ValueError("Expected sandbox.excludedCommands to be a string list")
    except (OSError, ValueError) as error:
        return {**result, "sandbox_exemptions_status": "unknown", "sandbox_exemptions_missing": None,
                "sandbox_exemptions_inspection_error": str(error)}

    def covered(base, command):
        for entry in entries:
            if command in {"doctor", "stats"}:
                if entry == base:
                    return True
                if command == "stats":
                    continue  # A prefix exemption would also cover --renew.
            # A plain entry is exact; a literal prefix ending in ' *' covers
            # arbitrary arguments (and its bare command). Do not infer complete
            # coverage from argument-specific or more complex wildcard rules.
            if entry.endswith(" *"):
                prefix = entry[:-2]
                if base == prefix or base.startswith(prefix + " "):
                    return True
        return False

    missing = []
    for executable in ("ai-work", str(home / ".local/bin/ai-work")):
        for command in sorted(("doctor", *ROUTER_COMMANDS)):
            base = executable + " " + command
            if not covered(base, command):
                missing.append(base + ("" if command in {"doctor", "stats"} else " *"))
    result.update(sandbox_exemptions_status="missing" if missing else "ok", sandbox_exemptions_missing=missing)
    if missing:
        result["sandbox_exemptions_recommendation"] = (
            "Review and append sandbox_exemptions_missing to sandbox.excludedCommands, preserving existing settings. "
            "No configuration was changed. Do not exempt ai-work daemon, hook, install or uninstall."
        )
    return result
