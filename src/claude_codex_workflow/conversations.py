"""Bounded public conversation views; native history remains authoritative.

Only IDs, hashes, read offsets and expiring cursor/receipt metadata are stored.
Raw reasoning and tool-output streams never enter these views.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import Counter

from . import native_recovery
from .store import worker_view

ROUTER_INPUT_SOURCES = {"router_task", "router_steer"}
NON_EXTERNAL_INPUT_SOURCES = ROUTER_INPUT_SOURCES | {native_recovery.TRIGGER}


def router_preview(text):
    return text[:200] + ("… [" + str(len(text)) + " chars total]" if len(text) > 200 else "")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def event_seq(store, thread_id):
    row = store.one("""SELECT max(seq) AS n FROM events WHERE worker=?
        AND kind IN ('turn/started','turn/completed','external_turn','native_recovery_turn')""", (thread_id,))
    return row["n"] or 0


def read_state(store, router, thread_id):
    head = store.one("SELECT * FROM interaction_heads WHERE router=? AND thread=?", (router, thread_id))
    unread = store.one("SELECT count(*) AS n FROM interaction_reads WHERE router=? AND thread=? AND read_chars<total", (router, thread_id))["n"]
    refresh = bool(head and head["event_seq"] < event_seq(store, thread_id))
    state = "unread" if unread else "synced" if head and head["complete"] and not refresh else "unknown"
    return {"state": state, "observed_unread_messages": unread, "history_coverage_complete": bool(head and head["complete"]),
            "needs_refresh": refresh, "checked_at": head["checked"] if head else None, "freshness": "last_observation"}


def managed_inputs(store, thread_id):
    """Inputs this coordinator itself sent into each managed turn.

    input_digest is the original task text (NULL for pre-0.4 tasks); steer
    events record the Router's own authorized corrections, so those are not
    mistaken for human steering.
    """
    rows = {r["turn"]: {**r, "steer_digests": []} for r in store.rows(
        "SELECT id,turn,input_digest FROM tasks WHERE worker=? AND turn IS NOT NULL", (thread_id,))}
    tasks = {r["id"]: r for r in rows.values()}
    for recovery in native_recovery.receipts(store, thread_id).values():
        if recovery["disposition"] == "rebound" and recovery["task"] in tasks:
            old_turn = recovery["old_turn"]
            rows.setdefault(old_turn, {**tasks[recovery["task"]], "turn": old_turn, "steer_digests": []})
    for event in store.rows("SELECT payload FROM events WHERE worker=? AND kind='steer'", (thread_id,)):
        payload = json.loads(event["payload"])
        if payload.get("turn_id") in rows and payload.get("input_digest"):
            rows[payload["turn_id"]]["steer_digests"].append(payload["input_digest"])
    return rows


def input_sources(turn, managed=None):
    """Match each recorded outbound input at most once, including repeated steers."""
    sources = {}
    recovery = native_recovery.marker_index(turn)
    original_seen = False
    steers = Counter(managed.get("steer_digests", ())) if managed else Counter()
    for index, item in enumerate(turn.get("items", [])):
        if item.get("type") != "userMessage":
            continue
        content = item.get("content", [])
        text = content[0].get("text", "") if len(content) == 1 and content[0].get("type") == "text" else None
        source = "external_or_unknown"
        if index == recovery:
            source = native_recovery.TRIGGER
        elif managed:
            value = fingerprint(text) if text is not None else None
            if not original_seen and managed.get("input_digest") and value == managed["input_digest"]:
                source, original_seen = "router_task", True
            elif value is not None and steers[value]:
                source = "router_steer"
                steers[value] -= 1
            elif not managed.get("input_digest") and text is not None and text.startswith("[CCW task " + managed["id"] + "]"):
                source = "managed_turn_input"
        sources[index] = source
    return sources


def visible(turn, managed=None):
    items = turn.get("items", [])
    agents = [i for i in items if i.get("type") == "agentMessage"]
    finals = [i for i in agents if i.get("phase") == "final_answer"]
    # Legacy backends omit phase; never turn an explicit commentary into a final.
    final_ids = {id(i) for i in (finals or ([agents[-1]] if agents and agents[-1].get("phase") is None and turn.get("status") != "inProgress" else []))}
    output = []
    sources = input_sources(turn, managed)
    for index, item in enumerate(items):
        kind = item.get("type")
        if kind == "userMessage":
            content = item.get("content", [])
            parts = [x.get("text", "") if x.get("type") == "text" else "[attachment: " + str(x.get("type", "unknown")) + "]" for x in content]
            text = "\n".join(parts)
            source = sources[index]
            role = "input"
        elif id(item) in final_ids:
            text, source, role = item.get("text", ""), "worker", "agent"
        else:
            continue
        item_id = str(item.get("id") or "index-" + str(index))
        record = {"turn_id": turn["id"], "item_id": item_id, "role": role,
                  "source": source, "text": text, "turn_status": turn.get("status")}
        record["key"] = fingerprint([turn["id"], item_id])
        record["fingerprint"] = fingerprint([role, source, text])
        output.append(record)
    return output


def progress(turn):
    """Explicit public summaries and tool metadata, never reasoning.content."""
    output = []
    for item in turn.get("items", []):
        kind = item.get("type")
        row = {"item_id": item.get("id"), "type": kind}
        if kind == "reasoning":
            summary = item.get("summary") or []
            if not isinstance(summary, list):
                continue
            text = "\n".join(x if isinstance(x, str) else x.get("text", "") for x in summary if isinstance(x, (str, dict)))
            if not text:
                continue
            row.update(type="reasoning_summary", text=text[:1500])
        elif kind == "agentMessage" and item.get("phase") == "commentary":
            row["text"] = item.get("text", "")[:1500]
        elif kind == "commandExecution":
            row.update(command=str(item.get("command", ""))[:400], status=item.get("status"), exit_code=item.get("exitCode"))
        elif kind == "fileChange":
            row.update(paths=[str(c.get("path", ""))[:200] for c in item.get("changes", [])][:10], status=item.get("status"))
        elif kind == "plan":
            row["text"] = str(item.get("text", ""))[:1500]
        else:
            continue
        output.append(row)
    bounded, size = [], 0
    for row in reversed(output[-8:]):
        size += len(json.dumps(row, ensure_ascii=False))
        if size > 6000:
            break
        bounded.insert(0, row)
    return {"turn_id": turn.get("id"), "items": bounded,
            "truncated": len(bounded) < len(output), "raw_reasoning_included": False}


class Conversations:
    def __init__(self, manager):
        self.manager, self.store, self.client = manager, manager.store, manager.client

    def selected(self, thread_id, router):
        if not self.store.one("SELECT id FROM routers WHERE id=?", (router,)):
            raise ValueError("Register the requesting Router before reading a selected session")
        native = self.client.request("thread/read", {"threadId": thread_id})["thread"]
        if native.get("id") != thread_id:
            raise ValueError("Native thread identity mismatch")
        return native

    def event_seq(self, thread_id):
        return event_seq(self.store, thread_id)

    def token(self, router, thread_id, kind, payload):
        token = str(uuid.uuid4())
        self.store.execute("DELETE FROM interaction_tokens WHERE created<?", (time.time() - 86400,))
        self.store.execute("INSERT INTO interaction_tokens VALUES(?,?,?,?,?,?)", (token, router, thread_id, kind, json.dumps(payload), time.time()))
        return token

    def load(self, token, router, thread_id, kind):
        row = self.store.one("SELECT * FROM interaction_tokens WHERE id=? AND router=? AND thread=? AND kind=? AND created>?", (token, router, thread_id, kind, time.time() - 86400))
        if not row:
            raise ValueError("Unknown, expired or differently scoped conversation token; start a fresh read")
        return json.loads(row["payload"])

    def page(self, thread_id, turns, cursor):
        params = {"threadId": thread_id, "limit": turns, "sortDirection": "desc", "itemsView": "full"}
        if cursor:
            params["cursor"] = cursor
        response = self.client.request("thread/turns/list", params)
        data, next_cursor = response.get("data"), response.get("nextCursor")
        if not isinstance(data, list) or (next_cursor is not None and not isinstance(next_cursor, str)):
            raise ValueError("Unverified native history response; read state was not advanced")
        if next_cursor and (not data or next_cursor == cursor):
            raise ValueError("Native history pagination did not advance")
        return data, next_cursor

    def observe(self, router, thread_id, records):
        for row in records:
            if row["source"] in NON_EXTERNAL_INPUT_SOURCES:
                # Known Router-authored context is not unread content. Remove
                # older observations without claiming its hidden suffix was read.
                self.store.execute("DELETE FROM interaction_reads WHERE router=? AND thread=? AND item=?", (router, thread_id, row["key"]))
                continue
            self.store.execute("""INSERT INTO interaction_reads VALUES(?,?,?,?,?,0)
                ON CONFLICT(router,thread,item) DO UPDATE SET
                read_chars=CASE WHEN fingerprint=excluded.fingerprint THEN read_chars ELSE 0 END,
                fingerprint=excluded.fingerprint,total=excluded.total""",
                (router, thread_id, row["key"], row["fingerprint"], len(row["text"])))

    def summary(self, router, thread_id):
        return read_state(self.store, router, thread_id)

    def head(self, router, thread_id, seq, complete, anchor):
        self.store.execute("INSERT INTO interaction_heads VALUES(?,?,?,?,?,?) ON CONFLICT(router,thread) DO UPDATE SET checked=excluded.checked,event_seq=excluded.event_seq,complete=excluded.complete,anchor=excluded.anchor",
                           (router, thread_id, time.time(), seq, int(complete), anchor))

    def read(self, thread_id, router, turns=5, max_chars=16000, cursor=None, unread=False, details=False, message_budget=40):
        if type(turns) is not int or not 1 <= turns <= 20 or type(max_chars) is not int or not 256 <= max_chars <= 64000:
            raise ValueError("Use 1..20 turns and a 256..64000 character budget")
        native = self.selected(thread_id, router)
        if native.get("ephemeral"):
            raise ValueError("Ephemeral sessions have no durable paginated history; use result/inbox")
        state = self.load(cursor, router, thread_id, "cursor") if cursor else {}
        if state and (state["unread"] != unread or state["turns"] != turns):
            raise ValueError("Continue with the same history mode and turn page size")
        seq = self.event_seq(thread_id)
        data, older = self.page(thread_id, turns, state.get("native_cursor"))
        previous = self.store.one("SELECT * FROM interaction_heads WHERE router=? AND thread=?", (router, thread_id))
        anchor = state.get("anchor") if state else (data[0]["id"] if data else None)
        prior_anchor = state.get("prior_anchor") if state else (previous["anchor"] if previous else None)
        prior_complete = state.get("prior_complete", False) if state else bool(previous and previous["complete"])
        proven = bool(state.get("proven") or (prior_complete and prior_anchor in {t["id"] for t in data}))
        tasks = managed_inputs(self.store, thread_id)
        records = [r for turn in data for r in visible(turn, tasks.get(turn["id"]))]
        signature = fingerprint([[r["key"], r["fingerprint"]] for r in records])
        if state.get("signature") and signature != state["signature"]:
            raise ValueError("Conversation page changed; start a fresh read (acknowledged fragments remain saved)")
        self.observe(router, thread_id, records)
        start, offset = state.get("index", 0), state.get("offset", 0)
        rendered, receipts, budget, following = [], [], max_chars, None
        for index in range(start, len(records)):
            row = records[index]
            preview = row["source"] in NON_EXTERNAL_INPUT_SOURCES
            if unread and preview:
                continue
            text = router_preview(row["text"]) if preview else row["text"]
            seen = 0 if preview else self.store.one("SELECT read_chars FROM interaction_reads WHERE router=? AND thread=? AND item=?", (router, thread_id, row["key"]))["read_chars"]
            begin = max(seen if unread else 0, offset if index == start else 0)
            total = len(text)
            # A pre-preview history cursor can point beyond the shorter display.
            if preview and begin and begin >= total:
                continue
            if unread and begin >= total:
                continue
            if not budget or len(rendered) >= message_budget:
                following = {"native_cursor": state.get("native_cursor"), "signature": signature, "index": index, "offset": begin}
                break
            end = min(total, begin + budget)
            rendered.append({k: row[k] for k in ("turn_id", "item_id", "role", "source", "turn_status")})
            rendered[-1].update(text=text[begin:end], offset=begin, total_chars=len(row["text"]),
                                truncated=end < total or (preview and len(row["text"]) > 200))
            if preview:
                rendered[-1].update(preview=True, unread_tracked=False, display_total_chars=total)
            else:
                receipts.append({"key": row["key"], "fingerprint": row["fingerprint"], "start": begin, "end": end})
            budget -= end - begin
            if end < total:
                following = {"native_cursor": state.get("native_cursor"), "signature": signature, "index": index, "offset": end}
                break
        if following is None and older:
            following = {"native_cursor": older, "index": 0, "offset": 0}
        self.head(router, thread_id, seq, proven or not following, anchor)
        next_cursor = self.token(router, thread_id, "cursor", {**following, "turns": turns, "unread": unread,
            "anchor": anchor, "prior_anchor": prior_anchor, "prior_complete": prior_complete, "proven": proven}) if following else None
        view_token = self.token(router, thread_id, "receipt", receipts) if receipts else None
        result = {"thread_id": thread_id, "messages": rendered, "order": "newest_turn_first_messages_in_native_order",
                  "next_cursor": next_cursor, "view_token": view_token, "read_state": self.summary(router, thread_id),
                  "raw_reasoning_included": False, "control_changed": False}
        if details:
            summaries, size = [], 0
            for turn in data:
                row = progress(turn)
                if size + len(json.dumps(row)) > 12000:
                    break
                summaries.append(row)
                size += len(json.dumps(row))
            result["progress"] = summaries
            result["progress_truncated"] = len(summaries) < len(data)
        return result

    def acknowledge(self, thread_id, router, ack):
        entries = self.load(ack, router, thread_id, "receipt")
        with self.store.lock, self.store.db:
            offsets = {}
            for entry in entries:
                row = self.store.one("SELECT * FROM interaction_reads WHERE router=? AND thread=? AND item=?", (router, thread_id, entry["key"]))
                if not row or row["fingerprint"] != entry["fingerprint"]:
                    raise ValueError("Message changed since this receipt; read it again")
                position = offsets.get(entry["key"], row["read_chars"])
                if entry["start"] > position:
                    raise ValueError("Earlier message fragments have not been acknowledged")
                offsets[entry["key"]] = max(position, entry["end"])
            for entry in entries:
                self.store.db.execute("UPDATE interaction_reads SET read_chars=max(read_chars,?) WHERE router=? AND thread=? AND item=? AND fingerprint=?",
                                      (entry["end"], router, thread_id, entry["key"], entry["fingerprint"]))
        return {"thread_id": thread_id, "acknowledged": True, "read_state": self.summary(router, thread_id), "control_changed": False}

    def catch_up(self, thread_id, router, turns=5, max_chars=16000, cursor=None):
        """Skip native pagination mechanics inside one bounded model-facing read."""
        combined, receipts, remaining, pages = [], [], max_chars, 0
        while True:
            page = self.read(thread_id, router, turns, remaining, cursor, unread=True, message_budget=40-len(combined))
            pages += 1
            combined.extend(page["messages"])
            remaining -= sum(len(m["text"]) for m in page["messages"])
            if page["view_token"]:
                receipts.extend(self.load(page["view_token"], router, thread_id, "receipt"))
            cursor = page["next_cursor"]
            shown = {entry["key"]: entry["end"] for entry in receipts}
            unseen = self.store.rows("SELECT item,total,read_chars FROM interaction_reads WHERE router=? AND thread=? AND read_chars<total", (router, thread_id))
            remaining_known = sum(max(row["read_chars"], shown.get(row["item"], 0)) < row["total"] for row in unseen)
            if page["read_state"]["history_coverage_complete"] and not remaining_known:
                cursor = None
            if not cursor or remaining < 256 or len(combined) >= 40 or pages >= 16:
                break
        return {**page, "messages": combined, "next_cursor": cursor,
                "view_token": self.token(router, thread_id, "receipt", receipts) if receipts else None,
                "pages_scanned": pages, "scan_limited": bool(cursor and pages >= 16),
                "delivery_receipt": "CLI records returned fragments after successful stdout flush; API clients acknowledge programmatically"}

    def status(self, thread_id, router, details=False):
        native = self.selected(thread_id, router)
        registered = self.store.one("SELECT router,mode,kind,tier,inactive,active_turn,exclusive_default FROM workers WHERE id=?", (thread_id,))
        if registered:
            worker_view(registered)
        settings = None
        task = None
        if registered and registered['router'] == router:
            settings = self.manager.model_settings(self.store.worker(thread_id), native)
            task = self.store.one("""SELECT id,state,turn,exclusive FROM tasks WHERE worker=? AND router=?
                ORDER BY CASE WHEN turn=? THEN 0 WHEN state IN ('RUNNING','DISPATCHING') THEN 1 ELSE 2 END,
                created DESC,rowid DESC LIMIT 1""", (thread_id, router, registered["active_turn"]))
            if task:
                task["exclusive"] = bool(task["exclusive"])
        if registered:
            registered.pop("active_turn")
            registered["exclusive_default"] = bool(registered["exclusive_default"])
        if native.get("ephemeral"):
            if task:
                task["result"] = self.store.task(task["id"])["result"]
            return {"thread_id": thread_id, "status": native.get("status"), "task": task, "model_settings": settings, "history_available": False, "control_changed": False}
        seq = self.event_seq(thread_id)
        data, older = self.page(thread_id, 5, None)
        previous = self.store.one("SELECT * FROM interaction_heads WHERE router=? AND thread=?", (router, thread_id))
        tasks = managed_inputs(self.store, thread_id)
        records = [r for turn in data for r in visible(turn, tasks.get(turn["id"]))]
        self.observe(router, thread_id, records)
        complete = not older or bool(previous and previous["complete"] and previous["anchor"] in {t["id"] for t in data})
        self.head(router, thread_id, seq, complete, data[0]["id"] if data else None)
        last = next((r for r in records if r["role"] == "agent" and r["turn_status"] != "inProgress"), None)
        result = {"thread_id": thread_id, "status": native.get("status"), "registration": registered,
                  "model_settings": settings, "task": task,
                  "read_state": self.summary(router, thread_id), "last_result": None if not last else
                  {"turn_id": last["turn_id"], "text": last["text"][:2000], "truncated": len(last["text"]) > 2000},
                  "history_available": True, "older_history_available": bool(older), "control_changed": False}
        if details:
            result["progress"] = progress(next((t for t in data if t.get("status") == "inProgress"), data[0] if data else {}))
        return result
