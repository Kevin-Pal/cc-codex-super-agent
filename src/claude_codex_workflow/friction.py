"""Local tool counts. Only fixed error labels and call metadata reach disk."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

DATABASE = "friction.sqlite3"
MONITOR = "friction-monitor.expires"
DAY_SECONDS = 86400
DEFAULT_DAYS = 30
MAX_RENEW_DAYS = 90
RECEIPT_DAYS = 3
TOP_N = 10
GUARD_REASONS = {"code-write", "retired-path", "state-unreadable"}
SHELL_TOOLS = {"Bash", "PowerShell", "commandExecution"}
EDIT_TOOLS = {"Edit", "MultiEdit", "NotebookEdit"}
AI_WORK = re.compile(r"(?:^|[;&|\n])\s*['\"]?(?:[\w~./-]*/)?ai-work(?:['\"])?(?:\s|$)")
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")
SANDBOX_ERRORS = ("operation not permitted", "read-only file system", "sandbox denied", "sandbox violation", "permission denied")
USAGE_ERRORS = ("unrecognized arguments", "invalid choice", "the following arguments are required", "expected one argument")
AI_WORK_PREFIXES = (
    "coordinator unavailable", "coordinator is stopping for restart", "native state unavailable",
    "router id missing", "unknown worker", "unknown task id", "different router owns this worker",
    "worker is inactive", "worker was released", "task already", "shared project knowledge changed",
    "no matching delivered observation", "no active turn", "unable to connect", "connection refused", "no such file or directory",
    "worker execution directory is missing", "native cwd changed", "tier mapping is unavailable",
    "a writer is running/dispatching", "another router already has an overlapping takeover",
)

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS daily (
    day INTEGER, side TEXT, project TEXT, router TEXT, worker TEXT, tool TEXT,
    category TEXT, summary TEXT, count INTEGER NOT NULL,
    PRIMARY KEY(day,side,project,router,worker,tool,category,summary)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS receipts (
    id BLOB PRIMARY KEY, day INTEGER, side TEXT, project TEXT, router TEXT,
    worker TEXT, tool TEXT, failed INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS receipt_day ON receipts(day);
PRAGMA user_version=1;
COMMIT;
"""


def monitor_expiry(root):
    try:
        with (Path(root) / MONITOR).open("rb") as file:
            value = int(file.read(32))
    except (OSError, ValueError):
        return 0
    return value if 0 < value <= 253402300799 else 0


def monitor_active(root):
    return monitor_expiry(root) > time.time()


def set_monitor(root, days=DEFAULT_DAYS, *, initial=False):
    from tempfile import NamedTemporaryFile

    if not 1 <= days <= MAX_RENEW_DAYS:
        raise ValueError(f"Renewal days must be 1..{MAX_RENEW_DAYS}")
    root = Path(root)
    path = root / MONITOR
    if initial and path.exists():
        return
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    expires = int(time.time()) + days * DAY_SECONDS
    with NamedTemporaryFile(dir=root, prefix=".friction-monitor-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(f"{expires}\n".encode())
            file.flush()
            if initial:
                # An install racing an explicit renewal must preserve the renewal.
                with suppress(FileExistsError):
                    os.link(temporary, path)
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def bounded_text(value):
    if not isinstance(value, str):
        return ""
    return value if len(value) <= 16384 else value[:8192] + "\n" + value[-8192:]


def ai_work_error(command, output):
    if not AI_WORK.search(bounded_text(command)) or '"ok"' not in output:
        return None
    for raw in output.splitlines():
        line = raw.strip()
        if line.startswith("{") and '"ok"' in line:
            with suppress(ValueError):
                value = json.loads(line)
                if isinstance(value, dict) and value.get("ok") is False:
                    return bounded_text(value.get("error"))
    return None


def classify_error(tool, error, command="", *, nonzero=False):
    text = bounded_text(error)
    logical = ai_work_error(command, text) if tool in SHELL_TOOLS else None
    message = (logical if logical is not None else text).lower()
    for marker in SANDBOX_ERRORS:
        if marker in message:
            return "sandbox", marker
    if tool in EDIT_TOOLS:
        if "old_string" in message or "string to replace" in message:
            if re.search(r"no match|not found|does not exist|could not find|did not match", message):
                return "edit-match", "old string not found"
            if re.search(r"not unique|multiple|more than one|matches|not a unique", message):
                return "edit-match", "old string not unique"
    if logical is not None:
        # Match known prefixes only. Arbitrary error prose can contain secrets,
        # even after removing paths, UUIDs and numbers.
        head = message.lstrip()
        summary = next((prefix for prefix in AI_WORK_PREFIXES if head.startswith(prefix)), "coordinator rejected request")
        return "ai-work", summary
    if tool in SHELL_TOOLS:
        if re.search(r"(?m)^\s*usage:", message) or any(marker in message for marker in USAGE_ERRORS):
            return "cli-usage", "command usage error"
        if nonzero or re.match(r"\s*exit code -?[1-9]\d*\b", message):
            return ("command-exit" if tool == "commandExecution" else "bash-exit"), "nonzero exit"
    return "other", "tool failure"


def increment(db, key, category="", summary=""):
    db.execute("""INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,1)
        ON CONFLICT DO UPDATE SET count=count+1""", (*key, category, summary))


def record(root, side, router, worker, project, tool, identity, error=None, *, timeout=.5):
    expires = monitor_expiry(root)
    now = time.time()
    if expires <= now or not all(isinstance(part, str) and part for part in identity):
        return
    tool = tool if isinstance(tool, str) and TOOL_NAME.fullmatch(tool) else "unknown"
    call_key = hashlib.sha256(json.dumps([side, *identity]).encode()).digest()
    day = int(now) // DAY_SECONDS
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    db_path = root / DATABASE
    os.close(os.open(db_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    with closing(sqlite3.connect(db_path, timeout=timeout)) as db, db:
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if expires <= time.time():
            return
        db.execute("DELETE FROM receipts WHERE day<?", (day - RECEIPT_DAYS + 1,))
        prior = db.execute("SELECT day,side,project,router,worker,tool,failed FROM receipts WHERE id=?", (call_key,)).fetchone()
        if prior is None:
            key = (day, side, project, router, worker, tool)
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?,?,?)", (call_key, *key, int(bool(error))))
            increment(db, key)
        elif error and not prior[-1]:
            key = prior[:-1]
            db.execute("UPDATE receipts SET failed=1 WHERE id=?", (call_key,))
        else:
            return
        if error:
            increment(db, key, *error)


def record_claude(root, data, guard_reason=None):
    router = data.get("session_id")
    identity = (router, data.get("tool_use_id"))
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("CCW_PROJECT_ROOT") or data.get("cwd") or ""
    tool = data.get("tool_name")
    event = data.get("hook_event_name")
    command = data.get("tool_input", {}).get("command", "") if tool in SHELL_TOOLS else ""
    error = None
    if guard_reason in GUARD_REASONS:
        error = "guard", guard_reason
    elif event == "PermissionDenied":
        error = "permission-denied", "auto mode denied tool use"
    elif event == "PostToolUseFailure":
        error = ("interrupted", "tool interrupted") if data.get("is_interrupt") is True else classify_error(tool, data.get("error"), command)
    elif event == "PostToolUse" and tool in SHELL_TOOLS:
        response = data.get("tool_response")
        if isinstance(response, dict):
            response = bounded_text(response.get("stdout")) + "\n" + bounded_text(response.get("stderr"))
        output = bounded_text(response)
        if ai_work_error(command, output) is None:
            return  # PreToolUse already counted the call.
        error = classify_error(tool, output, command)
    elif event != "PreToolUse":
        return
    record(root, "claude", router, "", project, tool, identity, error, timeout=.02 if guard_reason else .5)


def record_codex(root, worker, project, params):
    item = params["item"]
    tool, status = item["type"], item.get("status")
    code = item.get("exitCode")
    nonzero = type(code) is int and code != 0
    error = None
    if status == "declined":
        error = "permission-denied", "native tool declined"
    elif tool == "commandExecution" and (status == "failed" or nonzero):
        error = classify_error(tool, item.get("aggregatedOutput"), item.get("command"), nonzero=nonzero)
        if error[0] == "other":
            error = "command-failed", "native command failed"
    elif tool == "fileChange" and status == "failed":
        error = "file-change", "native file change failed"
    identity = (worker["id"], params.get("turnId"), item.get("id"))
    record(root, "codex", worker["router"], worker["id"], project, tool, identity, error, timeout=.02)


def stats(root, days=DEFAULT_DAYS, router=None, side=None, *, renew=False):
    if days < 1:
        raise ValueError("Days must be a positive integer")
    if renew:
        if router is not None or side is not None:
            raise ValueError("Renewal applies to the whole instance; omit --router and --side")
        set_monitor(root, days)
    now = int(time.time())
    today = now // DAY_SECONDS
    expires = monitor_expiry(root)
    results = {name: {"calls": 0, "errors": 0, "error_rate": 0.0, "by_category": {}, "top_errors": []}
               for name in ([side] if side else ("claude", "codex"))}
    path = Path(root) / DATABASE
    if path.is_file():
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                rows = db.execute("""SELECT side,category,summary,SUM(count) AS n FROM daily
                    WHERE day BETWEEN ? AND ? AND (? IS NULL OR router=?) AND (? IS NULL OR side=?)
                    GROUP BY side,category,summary ORDER BY n DESC,category,summary""",
                                  (max(0, today - days + 1), today, router, router, side, side))
                for name, category, summary, n in rows:
                    result = results[name]
                    if not category:
                        result["calls"] = n
                    else:
                        result["errors"] += n
                        categories = result["by_category"]
                        categories[category] = categories.get(category, 0) + n
                        if len(result["top_errors"]) < TOP_N:
                            result["top_errors"].append({"category": category, "summary": summary, "count": n})
    for result in results.values():
        result["by_category"] = dict(sorted(result["by_category"].items(), key=lambda item: (-item[1], item[0])))
        if result["calls"]:
            result["error_rate"] = result["errors"] / result["calls"]
    monitor = {"status": "active" if expires > now else "expired",
               "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires)) if expires else None,
               "remaining_days": max(0, (expires - now + DAY_SECONDS - 1) // DAY_SECONDS)}
    return {"days": days, "time_zone": "UTC", "router": router, "monitor": monitor, "sides": results}


if __name__ == "__main__":
    # A direct async hook needs only the standard library and must stay silent.
    with suppress(Exception):
        root = Path(os.environ.get("CCW_HOME", sys.argv[1])).expanduser()
        payload = sys.stdin.buffer.read()
        if monitor_active(root):
            record_claude(root, json.loads(payload))
