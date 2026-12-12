"""Identify Codex recovery continuations without treating a root ID as a trigger."""
import json
import os
from functools import lru_cache
from pathlib import Path

TRIGGER = "daemon_recovery"
MARKER = '<codex_internal_context source="daemon_recovery">\n'
TAIL_BYTES = 2 * 1024 * 1024


def marker_index(turn):
    # Only the first input can be the server's recovery instruction.
    for index, item in enumerate(turn.get("items", [])):
        if item.get("type") != "userMessage":
            continue
        content = item.get("content", [])
        if len(content) == 1 and content[0].get("type") == "text":
            text = content[0].get("text")
            if isinstance(text, str):
                text = text.strip()
                if text.startswith(MARKER) and text.endswith("\n</codex_internal_context>"):
                    return index
        break
    return None


@lru_cache(maxsize=32)
def rollout_triggers(path, links, size, modified):
    """Read only turn-start attribution for the requested IDs. Cache one file snapshot."""
    wanted = {turn_id.encode(): root for turn_id, root in links}
    found = {}

    def scan(lines):
        for line in lines:
            if b'"task_started"' not in line or not any(turn in line for turn in wanted):
                continue
            try:
                record = json.loads(line)
                payload = record.get("payload", {})
                turn_id = payload.get("turn_id", "").encode()
                if (record.get("type") != "event_msg" or payload.get("type") != "task_started"
                        or turn_id not in wanted):
                    continue
                attribution = payload.get("turn_attribution") or {}
                claimed_id = attribution.get("turn_id")
                root = attribution.get("root_turn_id")
                found[turn_id.decode()] = (attribution.get("turn_trigger")
                                           if claimed_id == payload["turn_id"] and root == wanted[turn_id] else None)
                del wanted[turn_id]
                if not wanted:
                    break
            except (ValueError, TypeError, AttributeError):
                continue

    with path.open("rb") as handle:
        # Recent starts are usually near EOF. Older visible turns may require the prefix.
        offset = max(0, size - TAIL_BYTES)
        if offset:
            handle.seek(offset)
            handle.readline()
        scan(handle)
        if offset and wanted:
            handle.seek(0)
            def prefix():
                while handle.tell() <= offset:
                    line = handle.readline()
                    if not line:
                        break
                    yield line
            scan(prefix())
    return found


def identify(native, turns, *, pending=None):
    """Use actual native attribution, then a protocol-visible recovery marker."""
    links = {t["id"]: t["rootTurnId"] for t in turns
             if isinstance(t.get("rootTurnId"), str) and t["rootTurnId"] and t["rootTurnId"] != t["id"]}
    triggers = {}
    readable = False
    raw_path = native.get("path")
    if links and raw_path and native.get("id"):
        try:
            path = Path(raw_path).resolve(strict=True)
            home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
            if (path.name.startswith("rollout-") and path.name.endswith(f"-{native['id']}.jsonl")
                    and any(path.is_relative_to(home / folder) for folder in ("sessions", "archived_sessions"))
                    and path.is_file()):
                info = path.stat()
                triggers = rollout_triggers(path, tuple(sorted(links.items())), info.st_size, info.st_mtime_ns)
                readable = True
        except (OSError, RuntimeError, ValueError):
            pass
    recovered = {t["id"]: links.get(t["id"]) for t in turns
                 if triggers.get(t["id"]) == TRIGGER
                 or (t["id"] not in triggers and marker_index(t) is not None)}
    if pending is not None and readable and native.get("status", {}).get("type") == "active":
        # The start notification can precede the rollout writer's flush.
        pending.update({t["id"]: links[t["id"]] for t in turns if t["id"] in links
                        and t["id"] not in triggers and t["id"] not in recovered and t.get("status") == "inProgress"})
    return recovered


def receipts(store, worker):
    return {row["new_turn"]: row for row in (
        {**json.loads(event["payload"]), "task": event["task"]}
        for event in store.rows("SELECT task,payload FROM events WHERE worker=? AND kind='native_recovery_turn'",
                                (worker,))
    )}
