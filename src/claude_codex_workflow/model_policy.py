"""Configured model provenance, not per-turn execution telemetry.

Native settings have no author identity. A difference from our last acknowledged
write is conservatively treated as human/external, including uncertain writes.
Without a proven Router baseline the source remains unknown.
"""
from __future__ import annotations

import json
import re
import time

UNOBSERVABLE_WARNING = ('Model/effort fields unavailable; cannot confirm whether human settings exist. '
                        'Ordinary sends inherit native settings; an existing human lock still requires authorization for --tier.')


def family_version(model):
    match = re.fullmatch(r'gpt-([0-9]+)(?:\.([0-9]+))?-([a-z]+)', model or '')
    if match:
        return match[3], (int(match[1]), int(match[2] or 0))


def stored(store, worker):
    row = store.one("SELECT * FROM worker_models WHERE worker=?", (worker,))
    if not row:
        return None
    return {**row, 'observable': bool(row['observable']),
            **({'warning': UNOBSERVABLE_WARNING} if not row['observable'] else {})}


def router_applied(store, worker, model, effort, task=None, observable=True):
    with store.lock, store.db:
        _router_applied(store, worker, model, effort, task, observable)


def _router_applied(store, worker, model, effort, task=None, observable=True):
    previous = stored(store, worker)
    human_instruction = bool(task and task.get('override_human'))
    source = 'human' if human_instruction else 'router'
    detected = time.time() if human_instruction else None
    store.db.execute("""INSERT INTO worker_models
        (worker,source,model,effort,router_model,router_effort,selected_model,selected_effort,observable,detected_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(worker) DO UPDATE SET source=excluded.source,model=excluded.model,effort=excluded.effort,
        router_model=excluded.router_model,router_effort=excluded.router_effort,
        selected_model=CASE WHEN excluded.source='human' THEN excluded.selected_model ELSE worker_models.selected_model END,
        selected_effort=CASE WHEN excluded.source='human' THEN excluded.selected_effort ELSE worker_models.selected_effort END,
        detected_at=excluded.detected_at,observable=excluded.observable""",
        (worker, source, model, effort, model, effort, model, effort, int(observable), detected))
    if task and task.get('requested_tier'):
        store.db.execute('UPDATE workers SET tier=? WHERE id=?', (task['requested_tier'], worker))
        store.db.execute('UPDATE worker_models SET selected_model=?,selected_effort=? WHERE worker=?',
                         (model, effort, worker))
    if task and (human_instruction or previous and previous['source'] == 'human'):
        _event(store, 'human_model_overridden', worker, task['id'], {
            'previous': {key: (previous or {}).get(key) for key in ('source', 'model', 'effort')},
            'source': source, 'model': model, 'effort': effort,
            'authorization': task['authorization'], 'observable': observable})


def version_followed(store, worker, task_id, previous, model):
    worker_id = worker['id']
    previous_model, effort = previous
    with store.lock, store.db:
        _router_applied(store, worker_id, model, effort)
        store.db.execute('UPDATE worker_models SET selected_model=?,selected_effort=? WHERE worker=?',
                         (model, effort, worker_id))
        store.db.execute('UPDATE tasks SET model=?,effort=? WHERE id=?', (model, effort, task_id))
        _event(store, 'model_version_followed', worker_id, task_id, {
            'previous': {'model': previous_model, 'effort': effort},
            'new': {'model': model, 'effort': effort}, 'tier': worker['tier']})


def observe(store, worker, native):
    with store.lock, store.db:
        return _observe(store, worker, native)


def observe_for_unlock(store, worker, native):
    """Read fresh settings without making a no-op unlock write observations/events."""
    with store.lock, store.db:
        store.db.execute('SAVEPOINT unlock_observation')
        settings = _observe(store, worker, native)
        if settings['source'] != 'human':
            store.db.execute('ROLLBACK TO unlock_observation')
        store.db.execute('RELEASE unlock_observation')
        return settings


def unlock(store, worker, current, selected, tier, authorization):
    with store.lock, store.db:
        previous = stored(store, worker)
        if not previous or previous['source'] != 'human':
            return False, previous
        store.db.execute("""UPDATE worker_models SET source='router',model=?,effort=?,
            router_model=?,router_effort=?,selected_model=?,selected_effort=?,detected_at=NULL,observable=1
            WHERE worker=?""", (current['model'], current['effort'], current['model'], current['effort'],
                                  selected[0], selected[1], worker))
        if tier is not None:
            store.db.execute('UPDATE workers SET tier=? WHERE id=?', (tier, worker))
        _event(store, 'human_model_unlocked', worker, None, {
            'previous': {key: previous[key] for key in ('source', 'model', 'effort')},
            'new': {'source': 'router', 'model': selected[0], 'effort': selected[1]},
            'native_current': {key: current[key] for key in ('model', 'effort')},
            'apply_on_next_dispatch': tier is not None, 'tier': tier, 'authorization': authorization})
        return True, stored(store, worker)


def _observe(store, worker, native):
    row = stored(store, worker['id'])
    if not row:
        # Older registries did not record thread/start settings. Only an
        # acknowledged native Router turn is evidence of a Router baseline.
        prior = store.one("SELECT model,effort FROM tasks WHERE worker=? AND turn IS NOT NULL AND model IS NOT NULL AND model_source='router' ORDER BY created DESC,rowid DESC LIMIT 1", (worker['id'],))
        if prior:
            _router_applied(store, worker['id'], prior['model'], prior['effort'])
        else:
            store.db.execute("INSERT INTO worker_models(worker,source,observable) VALUES(?,'unknown',1)", (worker['id'],))
        row = stored(store, worker['id'])
    available = isinstance(native.get('model'), str) and bool(native['model']) and 'reasoningEffort' in native
    if not available:
        if row['observable']:
            store.db.execute('UPDATE worker_models SET observable=0 WHERE worker=?', (worker['id'],))
            _event(store, 'model_settings_unobservable', worker['id'], None, {'warning': UNOBSERVABLE_WARNING})
        return stored(store, worker['id'])
    model, effort = native['model'], native['reasoningEffort']
    changed = (model, effort) != (row['model'], row['effort'])
    has_baseline = row['router_model'] is not None
    external = has_baseline and (row['source'] == 'human' or (model, effort) != (row['router_model'], row['router_effort']))
    detected = row['detected_at'] if has_baseline else None
    if external and (row['source'] != 'human' or changed or detected is None):
        detected = time.time()
        _event(store, 'human_model_detected', worker['id'], None, {
            'model': model, 'effort': effort, 'detected_at': detected,
            'basis': 'native configured settings differ from proven Router baseline; author unknown'})
    source = 'unknown' if not has_baseline else 'human' if external else 'router'
    if changed or row['source'] != source or row['detected_at'] != detected or not row['observable']:
        store.db.execute("UPDATE worker_models SET source=?,model=?,effort=?,detected_at=?,observable=1 WHERE worker=?",
                      (source, model, effort, detected, worker['id']))
    return stored(store, worker['id'])


def _event(store, kind, worker, task, payload):
    # The setting marker and its audit event must commit or roll back together.
    store.db.execute("INSERT INTO events(worker,task,kind,payload,created) VALUES(?,?,?,?,?)",
                     (worker, task, kind, json.dumps(payload, ensure_ascii=False), time.time()))
