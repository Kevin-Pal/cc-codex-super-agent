"""Private transactional registry. Native conversation history stays in Codex."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

TERMINAL = {"READY", "BLOCKED", "FAILED", "CANCELLED", "INCONCLUSIVE", "ACCEPTED", "REJECTED", "DISMISSED"}
UNRESOLVED = {"BLOCKED", "INCONCLUSIVE"}
DISMISSIBLE = UNRESOLVED | {"FAILED"}
ROUTER_CANCEL_ERROR = "Cancelled by assigned Router"
RUN_DEADLINE_ERROR = "Deadline reached; active native turn was preserved for explicit inspection/cancel"


def worker_view(row):
    """Present inactive without storing a mode that 0.4.0 would still poll."""
    row["inactive"] = row["mode"] in {"released", "inactive"} and bool(row.get("inactive"))
    if row["inactive"]:
        row["mode"] = "inactive"
    return row


class Store:
    def __init__(self, root, *, initialize=True):
        self.root = Path(root).expanduser()
        self.lock = threading.RLock()
        database = self.root / "state.sqlite3"
        if initialize:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.root, 0o700)
        target = database if initialize else database.absolute().as_uri() + "?mode=rw"
        self.db = sqlite3.connect(target, uri=not initialize, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if not initialize:
            return
        # SQLite's Unix VFS gives new WAL/SHM files the main database's mode.
        # Set it before enabling WAL, without changing the process-wide umask.
        database.chmod(0o600)
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(database) + suffix).chmod(0o600)
            except FileNotFoundError:
                pass  # Sidecars may be absent or removed by the last connection.
        self.db.execute("PRAGMA journal_mode=WAL")
        # Fail on corruption; never recreate a database that failed to open.
        if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Registry integrity failure; preserve it for recovery")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);
        INSERT OR IGNORE INTO meta VALUES ('schema','1');
        CREATE TABLE IF NOT EXISTS routers (
          id TEXT PRIMARY KEY,name TEXT NOT NULL,cwd TEXT NOT NULL,updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS workers (
          id TEXT PRIMARY KEY,kind TEXT NOT NULL,origin TEXT NOT NULL,router TEXT NOT NULL,
          name TEXT NOT NULL,stream TEXT,cwd TEXT NOT NULL,tier TEXT NOT NULL,
          permission TEXT NOT NULL,mode TEXT NOT NULL DEFAULT 'automatic',
          active_turn TEXT,created REAL NOT NULL,updated REAL NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS stream_owner ON workers(router,cwd,stream)
          WHERE stream IS NOT NULL AND kind='worker' AND mode!='released';
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY,worker TEXT NOT NULL,router TEXT NOT NULL,key TEXT NOT NULL,
          state TEXT NOT NULL,prompt TEXT NOT NULL,authorization TEXT NOT NULL,
          model TEXT,effort TEXT,turn TEXT,result TEXT,error TEXT,baseline TEXT,
          created REAL NOT NULL,updated REAL NOT NULL,deadline REAL NOT NULL,
          notified REAL,UNIQUE(router,key));
        CREATE UNIQUE INDEX IF NOT EXISTS native_turn ON tasks(worker,turn) WHERE turn IS NOT NULL;
        CREATE TABLE IF NOT EXISTS events (
          seq INTEGER PRIMARY KEY AUTOINCREMENT,worker TEXT,task TEXT,kind TEXT NOT NULL,
          payload TEXT NOT NULL,created REAL NOT NULL,event_key TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS leases (
          router TEXT NOT NULL,path TEXT NOT NULL,expires REAL NOT NULL,reason TEXT NOT NULL,
          PRIMARY KEY(router,path));
        """)
        version = self.db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0]
        if version not in {"1", "2"}:
            raise RuntimeError("Unsupported registry schema; no automatic destructive migration")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("""CREATE TABLE IF NOT EXISTS takeovers (
                id TEXT PRIMARY KEY,router TEXT NOT NULL,scope TEXT NOT NULL,reason TEXT NOT NULL,
                created REAL NOT NULL,expires REAL NOT NULL,released REAL,note TEXT)""")
            # Additive extensions stay readable by 0.2.0; normalize the earlier schema-2 label.
            self.db.execute("UPDATE meta SET value='1' WHERE key='schema'")
            worker_columns = {row[1] for row in self.db.execute("PRAGMA table_info(workers)")}
            if "pinned" not in worker_columns:
                self.db.execute("ALTER TABLE workers ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
            if "inactive" not in worker_columns:
                self.db.execute("ALTER TABLE workers ADD COLUMN inactive INTEGER NOT NULL DEFAULT 0")
            if "exclusive_default" not in worker_columns:
                self.db.execute("ALTER TABLE workers ADD COLUMN exclusive_default INTEGER NOT NULL DEFAULT 0")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
            for column in ("run_seconds", "queue_deadline", "started"):
                if column not in columns:
                    self.db.execute("ALTER TABLE tasks ADD COLUMN " + column + " REAL")
            if "input_digest" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN input_digest TEXT")
            if "model_source" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN model_source TEXT NOT NULL DEFAULT 'router'")
            if "override_human" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN override_human INTEGER NOT NULL DEFAULT 0")
            if "requested_tier" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN requested_tier TEXT")
            if "exclusive" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN exclusive INTEGER NOT NULL DEFAULT 0")
            if "queue_context" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN queue_context TEXT")
            self.db.execute("UPDATE tasks SET run_seconds=MAX(60,deadline-created) WHERE run_seconds IS NULL")
            self.db.execute("UPDATE tasks SET queue_deadline=deadline WHERE queue_deadline IS NULL")
            self.db.execute("UPDATE tasks SET started=updated,deadline=updated+run_seconds WHERE state='RUNNING' AND started IS NULL")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS worker_models (
                worker TEXT PRIMARY KEY,source TEXT NOT NULL,model TEXT,effort TEXT,
                router_model TEXT,router_effort TEXT,selected_model TEXT,selected_effort TEXT,
                detected_at REAL,observable INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS worker_projects (
                worker TEXT PRIMARY KEY,project_root TEXT NOT NULL,workspace TEXT);
            CREATE TABLE IF NOT EXISTS workspaces (
                id TEXT PRIMARY KEY,router TEXT NOT NULL,project_root TEXT NOT NULL,
                repo TEXT NOT NULL,path TEXT NOT NULL,branch TEXT NOT NULL,base TEXT NOT NULL,
                state TEXT NOT NULL,worker TEXT,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS interaction_reads (
                router TEXT NOT NULL,thread TEXT NOT NULL,item TEXT NOT NULL,
                fingerprint TEXT NOT NULL,total INTEGER NOT NULL,read_chars INTEGER NOT NULL,
                PRIMARY KEY(router,thread,item));
            CREATE TABLE IF NOT EXISTS interaction_heads (
                router TEXT NOT NULL,thread TEXT NOT NULL,checked REAL NOT NULL,
                event_seq INTEGER NOT NULL,complete INTEGER NOT NULL,anchor TEXT,
                PRIMARY KEY(router,thread));
            CREATE TABLE IF NOT EXISTS interaction_tokens (
                id TEXT PRIMARY KEY,router TEXT NOT NULL,thread TEXT NOT NULL,
                kind TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
            """)

    def close(self):
        with self.lock:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def rows(self, query, args=()):
        with self.lock:
            return [dict(row) for row in self.db.execute(query, args)]

    def one(self, query, args=()):
        rows = self.rows(query, args)
        return rows[0] if rows else None

    def execute(self, query, args=()):
        with self.lock, self.db:
            return self.db.execute(query, args).rowcount

    def worker(self, worker_id):
        row = self.one("SELECT * FROM workers WHERE id=?", (worker_id,))
        if not row:
            raise ValueError("Unknown Worker: use its exact registered thread ID")
        return worker_view(row)

    def task(self, task_id):
        row = self.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not row:
            raise ValueError("Unknown task ID")
        return row

    def roster(self, router, query=None, limit=None, include_released=False, summary=False):
        """Find only this Router's registered persistent sessions, without loading history."""
        if query is not None and (not isinstance(query, str) or not query.strip()):
            raise ValueError("Roster query must be nonempty text")
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 1000):
            raise ValueError("Roster limit must be 1..1000")
        if type(include_released) is not bool:
            raise ValueError("include_released must be boolean")
        if type(summary) is not bool:
            raise ValueError("summary must be boolean")
        where = "w.router=? AND w.kind!='temp'"
        params = [router]
        if not include_released:
            where += " AND (w.mode!='released' OR w.inactive=1)" if query is not None else " AND w.mode!='released'"
        if query is not None:
            where += " AND (instr(lower(w.name),lower(?)) OR instr(lower(coalesce(w.stream,'')),lower(?)) OR instr(w.id,?) OR instr(lower(w.cwd),lower(?)))"
            params.extend([query.strip()] * 4)
        rows = self.rows("""SELECT w.*,
            (w.active_turn IS NOT NULL OR EXISTS(SELECT 1 FROM tasks t WHERE t.worker=w.id AND t.state IN ('QUEUED','DISPATCHING','RUNNING'))) AS busy,
            EXISTS(SELECT 1 FROM tasks t WHERE t.worker=w.id AND t.state IN ('READY','BLOCKED','FAILED','INCONCLUSIVE')) AS pending_review,
            max(w.updated,coalesce((SELECT max(t.updated) FROM tasks t WHERE t.worker=w.id),w.created)) AS last_activity
            FROM workers w WHERE """ + where + """
            ORDER BY (w.mode='released'),(w.mode='released' AND w.inactive=0),busy DESC,pending_review DESC,w.pinned DESC,last_activity DESC,w.id""", params)
        for row in rows:
            worker_view(row)
            row["activity"] = "busy" if row.pop("busy") else "needs_review" if row["pending_review"] else "idle"
            row["pinned"] = bool(row["pinned"])
            row["pending_review"] = bool(row["pending_review"])
            project = self.one("SELECT project_root FROM worker_projects WHERE worker=?", (row["id"],))
            row["project_root"] = project["project_root"] if project else row["cwd"]
            row["needs_repair"] = row["kind"] == "worker" and row["origin"] == "worker" and str(Path(row["cwd"]).resolve()) != row["project_root"]
            from .conversations import read_state
            row["unread"] = read_state(self, router, row["id"])
            from .model_policy import stored
            row["model_settings"] = stored(self, row['id'])
        rows = rows if limit is None else rows[:limit]
        if summary:
            count = self.one("SELECT count(*) AS n FROM workers WHERE router=? AND kind='worker' AND mode='released' AND inactive=1", (router,))["n"]
            return {"workers": rows, "inactive_count": count}
        return rows

    def event(self, kind, worker=None, task=None, payload=None, key=None):
        self.execute("INSERT OR IGNORE INTO events(worker,task,kind,payload,created,event_key) VALUES(?,?,?,?,?,?)",
                     (worker, task, kind, json.dumps(payload or {}, ensure_ascii=False), time.time(), key))

    def defer_cleanup(self, resource, reason):
        key = "cleanup-deferred-reason:" + resource["id"]
        with self.lock, self.db:
            changed = self.db.execute("""INSERT INTO meta VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE meta.value!=excluded.value""",
                (key, reason)).rowcount
            if changed:
                self.db.execute("INSERT INTO events(worker,kind,payload,created) VALUES(?,?,?,?)",
                                (resource["worker"], "workspace_cleanup_deferred",
                                 json.dumps({"resource": resource["id"], "reason": reason}, ensure_ascii=False), time.time()))

    def _takeover_event(self, kind, takeover, absolute_scope, key=None):
        # Caller owns the transaction so the lease and its audit event commit together.
        payload = {**takeover, "label": "Router direct work", "absolute_scope": absolute_scope}
        self.db.execute("INSERT INTO events(kind,payload,created,event_key) VALUES(?,?,?,?)",
                        (kind, json.dumps(payload, ensure_ascii=False), time.time(), key))

    def start_takeover(self, router, scope, reason, hours):
        now = time.time()
        takeover = {"id": str(uuid.uuid4()), "router": router, "scope": scope, "reason": reason,
                    "created": now, "expires": now + hours * 3600, "released": None, "note": None}
        with self.lock, self.db:
            self.db.execute("INSERT INTO takeovers VALUES(?,?,?,?,?,?,NULL,NULL)",
                            (takeover["id"], router, json.dumps(scope), reason, now, takeover["expires"]))
            self._takeover_event("takeover_started", takeover, True, "absolute-scope:" + takeover["id"])
        return takeover

    def _end_takeover(self, row, note, ended):
        takeover = {**dict(row), "scope": json.loads(row["scope"]), "released": ended, "note": note}
        changed = self.db.execute("UPDATE takeovers SET released=?,note=? WHERE id=? AND released IS NULL",
                                  (ended, note, row["id"])).rowcount
        if changed:
            # Preserve scope provenance through expiry/release and daemon restarts.
            verified = self.one("SELECT 1 FROM events WHERE event_key=?", ("absolute-scope:" + row["id"],))
            self._takeover_event("takeover_released", takeover, bool(verified))
        return takeover

    def active_takeovers(self, router=None):
        now = time.time()
        with self.lock, self.db:
            # Expiry never requires a running scheduler; the next read records its end once.
            for row in self.db.execute("SELECT * FROM takeovers WHERE released IS NULL AND expires<=?", (now,)).fetchall():
                self._end_takeover(row, "expired", row["expires"])
            query = "SELECT * FROM takeovers WHERE released IS NULL AND expires>?"
            args = (now,)
            if router is not None:
                query += " AND router=?"
                args += (router,)
            return [{**dict(row), "scope": json.loads(row["scope"]), "remaining_seconds": max(0, row["expires"] - now)}
                    for row in self.db.execute(query + " ORDER BY created,id", args)]

    def release_takeovers(self, router, note=None):
        self.active_takeovers()  # Record already-expired leases as expired, not explicitly released.
        with self.lock, self.db:
            rows = self.db.execute("SELECT * FROM takeovers WHERE router=? AND released IS NULL", (router,)).fetchall()
            return [self._end_takeover(row, note, time.time()) for row in rows]

    def register(self, thread_id, kind, router, name, cwd, tier="hard", permission="trusted-worker", stream=None, origin=None, project_root=None, workspace=None, exclusive_default=False):
        if kind not in {"worker", "personal", "temp"}:
            raise ValueError("Invalid session kind")
        now = time.time()
        with self.lock, self.db:
            self.db.execute("INSERT INTO workers(id,kind,origin,router,name,stream,cwd,tier,permission,created,updated,exclusive_default) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (thread_id, kind, origin or kind, router, name, stream, cwd, tier, permission, now, now, int(exclusive_default)))
            if project_root:
                self.db.execute("INSERT INTO worker_projects VALUES(?,?,?)", (thread_id, project_root, workspace))
            if workspace:
                self.db.execute("UPDATE workspaces SET worker=?,state='IN_USE' WHERE id=?", (thread_id, workspace))
            self.db.execute("INSERT INTO events(worker,kind,payload,created) VALUES(?,?,?,?)",
                            (thread_id, "registered", json.dumps({"kind": kind, "router": router}), now))
        return self.worker(thread_id)

    def enqueue(self, worker, router, key, prompt, authorization, model, effort, minutes=45, baseline=None, queue_minutes=45,
                model_source='router', override_human=False, selected_tier=None, model_observable=True,
                exclusive=False, queue_context=None):
        if not prompt.strip() or not authorization.strip():
            raise ValueError("A goal and authorization reference are required")
        if not 1 <= minutes <= 1440:
            raise ValueError("Deadline must be 1..1440 minutes")
        if not 1 <= queue_minutes <= 1440:
            raise ValueError("Queue deadline must be 1..1440 minutes")
        with self.lock, self.db:
            prior = self.one("SELECT * FROM tasks WHERE router=? AND key=?", (router, key))
            if prior:
                if (prior["worker"], prior["prompt"], prior["authorization"]) != (worker, prompt, authorization):
                    raise ValueError("Idempotency key reused for different work")
                inheriting = (selected_tier is None and prior['requested_tier'] is None
                              and not override_human and not prior['override_human'])
                if not inheriting and (prior['model'], prior['effort'], prior['model_source'], bool(prior['override_human'])) != (model, effort, model_source, override_human):
                    raise ValueError("Idempotency key reused for different model selection")
                if prior['requested_tier'] != selected_tier:
                    raise ValueError("Idempotency key reused for different explicit tier selection")
                if bool(prior['exclusive']) != exclusive:
                    raise ValueError("Idempotency key reused for different --exclusive setting")
                return prior
            task_id = str(uuid.uuid4())
            now = time.time()
            # Keep deadline readable by old code; reset it from run_seconds on RUNNING.
            self.db.execute("INSERT INTO tasks(id,worker,router,key,state,prompt,authorization,model,effort,created,updated,deadline,baseline,run_seconds,queue_deadline) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (task_id, worker, router, key, "QUEUED", prompt, authorization, model, effort, now, now, now + minutes * 60, baseline, minutes * 60, now + queue_minutes * 60))
            self.db.execute('UPDATE tasks SET model_source=?,override_human=?,requested_tier=?,exclusive=?,queue_context=? WHERE id=?',
                            (model_source, int(override_human), selected_tier, int(exclusive), queue_context, task_id))
            if selected_tier is not None and not model_observable:
                from .model_policy import UNOBSERVABLE_WARNING
                self.db.execute('INSERT INTO events(worker,task,kind,payload,created,event_key) VALUES(?,?,?,?,?,?)',
                    (worker, task_id, 'model_tier_selected_unobservable', json.dumps({
                        'model': model, 'effort': effort, 'authorization': authorization,
                        'warning': UNOBSERVABLE_WARNING}), now, 'model-tier-unobservable:' + task_id))
            self.event("queued", worker=worker, task=task_id)
        return self.task(task_id)

    def finish(self, task_id, state, result=None, error=None):
        if state not in TERMINAL:
            raise ValueError("Invalid terminal state")
        with self.lock, self.db:
            task = self.task(task_id)
            if task["state"] in TERMINAL:
                return task
            self.db.execute("UPDATE tasks SET state=?,result=?,error=?,updated=? WHERE id=?",
                            (state, result, error, time.time(), task_id))
            key = "result:" + task_id
            if self.one("SELECT 1 FROM events WHERE event_key=?", (key,)):
                # A native recovery may restore an interrupted task to RUNNING.
                key += ":" + str(task["turn"])
            self.event("result", worker=task["worker"], task=task_id, payload={"state": state}, key=key)
        return self.task(task_id)

    def late_result(self, task_id, turn_id, result, status, complete):
        """A deadline stops waiting, not the native turn. Never undo a review."""
        with self.lock, self.db:
            task = self.task(task_id)
            if not turn_id or task["turn"] != turn_id or not result or not self.was_unresolved(task):
                return
            ready = (complete and status == "completed" and task["state"] == "BLOCKED"
                     and task["error"] == RUN_DEADLINE_ERROR)
            now = time.time()
            if ready:
                self.db.execute("""UPDATE tasks SET state='READY',result=?,error=NULL,notified=NULL,updated=?
                                   WHERE id=?""", (result, now, task_id))
            elif task["result"] != result:
                self.db.execute("UPDATE tasks SET result=?,updated=? WHERE id=?", (result, now, task_id))
            else:
                return
            self.db.execute("""INSERT OR IGNORE INTO events(worker,task,kind,payload,created,event_key)
                               VALUES(?,?,'late_result',?,?,?)""",
                            (task["worker"], task_id, json.dumps({"native_status": status}), now, "late:" + task_id))
            if ready:
                self.db.execute("""INSERT INTO events(worker,task,kind,payload,created,event_key)
                                   VALUES(?,?,'result',?,?,?)""",
                                (task["worker"], task_id, json.dumps({"state": "READY", "after_deadline": True}),
                                 now, "deadline-ready:" + task_id))

    def native_interruption(self, task):
        # Older result events lack a native status. The two cancellation paths
        # both emit a result, but explicit Router cancels always store this error.
        if task["state"] != "CANCELLED" or not task["turn"] or task["error"] == ROUTER_CANCEL_ERROR:
            return False
        result = self.one("SELECT payload FROM events WHERE task=? AND kind='result' ORDER BY seq DESC LIMIT 1",
                          (task["id"],))
        return bool(result and json.loads(result["payload"]).get("state") == "CANCELLED")

    def record_native_recovery(self, worker, root, new_turn, previous_task=None):
        key = "native-recovery:" + new_turn
        with self.lock, self.db:
            if self.one("SELECT 1 FROM events WHERE event_key=?", (key,)):
                return
            task = self.one("SELECT * FROM tasks WHERE worker=? AND turn=?", (worker["id"], root))
            if not task and previous_task:
                task = self.one("SELECT * FROM tasks WHERE worker=? AND id=?", (worker["id"], previous_task))
            disposition = "unmatched"
            old_turn = task["turn"] if task else root
            if task and task["router"] != worker["router"]:
                disposition = "owner_changed"
            elif task and task["state"] == "CANCELLED" and task["error"] == ROUTER_CANCEL_ERROR:
                disposition = "router_cancelled"
            elif worker["kind"] == "temp" or worker["permission"] == "independent-review":
                disposition = "unsupported_worker"
            elif task and task["state"] not in {"RUNNING", "DISPATCHING"} and not self.native_interruption(task):
                disposition = "terminal"
            elif task and new_turn > old_turn and not self.one(
                """SELECT 1 FROM tasks WHERE worker=? AND id!=?
                   AND (turn=? OR state IN ('RUNNING','DISPATCHING'))""",
                (worker["id"], task["id"], new_turn),
            ):
                self.db.execute("""UPDATE tasks SET turn=?,state='RUNNING',result=NULL,error=NULL,notified=NULL,updated=?
                    WHERE id=?""", (new_turn, time.time(), task["id"]))
                disposition = "rebound"
            elif task:
                disposition = "conflict"
            payload = {"old_turn": old_turn, "new_turn": new_turn, "root_turn_id": root,
                       "trigger": "daemon_recovery", "disposition": disposition}
            self.db.execute("INSERT INTO events(worker,task,kind,payload,created,event_key) VALUES(?,?,?,?,?,?)",
                            (worker["id"], task["id"] if task else None, "native_recovery_turn",
                             json.dumps(payload), time.time(), key))
            return {**payload, "task": task["id"] if task else None}

    def decide(self, task_id, router, accepted, note, recovery_turn=None):
        with self.lock, self.db:
            task = self.task(task_id)
            if task["router"] != router:
                raise ValueError("Only the assigned Router may record acceptance")
            previous = task["state"]
            if self.native_interruption(task) and (task["result"] or recovery_turn):
                if not isinstance(note, str) or not note.strip():
                    raise ValueError("Reviewing a native cancellation requires a nonempty note")
                state = "ACCEPTED" if accepted else "DISMISSED"
            elif previous == "CANCELLED":
                raise ValueError("CANCELLED review requires a native interruption with a recorded result or linked continuation")
            elif previous in DISMISSIBLE:
                if accepted:
                    raise ValueError(f"A {previous} task can only be acknowledged with verdict reject")
                if not isinstance(note, str) or not note.strip():
                    raise ValueError(f"Acknowledging a {previous} task requires a nonempty note")
                state = "DISMISSED"
            elif previous not in {"READY", "REJECTED", "ACCEPTED"}:
                raise ValueError("Only a completed READY task can be accepted/rejected")
            else:
                state = "ACCEPTED" if accepted else "REJECTED"
            previous_state = {"previous_state": previous} if state == "DISMISSED" or previous == "CANCELLED" else {}
            review_evidence = {}
            if previous == "CANCELLED":
                review_evidence = {"native_continuation_turn": recovery_turn} if recovery_turn else {"stored_result": True}
            now = time.time()
            self.db.execute("UPDATE tasks SET state=?,updated=? WHERE id=?", (state, now, task_id))
            self.db.execute("INSERT INTO events(worker,task,kind,payload,created) VALUES(?,?,'review',?,?)",
                            (task["worker"], task_id, json.dumps({"state": state, "note": note, **previous_state, **review_evidence},
                                                                 ensure_ascii=False), now))
            return {**task, "state": state, "updated": now, **previous_state}

    def was_unresolved(self, task):
        """Dismissal clears review attention but preserves unfinished native work."""
        if task["state"] != "DISMISSED":
            return task["state"] in UNRESOLVED
        review = self.one("SELECT payload FROM events WHERE task=? AND kind='review' ORDER BY seq DESC LIMIT 1",
                          (task["id"],))
        return bool(review and json.loads(review["payload"]).get("previous_state") in UNRESOLVED)
