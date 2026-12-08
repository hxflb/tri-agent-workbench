"""SQLite persistence for sessions, timeline events and provider usage."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .orchestrator.usage import UsageRecord, normalize_usage, usage_model_id, usage_provider_id


DEFAULT_ORCHESTRATION_LIMITS = {
    'max_orchestration_rounds': 8,
    'max_tasks_per_round': 8,
    'max_parallel_tasks': 4,
    'max_dispatches': 32,
    'max_discussion_rounds': 3,
}
HISTORY_EVENT_LIMIT = 200
HISTORY_PAYLOAD_LIMIT = 512 * 1024


def _now():
    return datetime.now(timezone.utc).isoformat()


class WorkbenchStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, task TEXT NOT NULL,
                    topology TEXT NOT NULL, high_order_mode TEXT NOT NULL, level TEXT NOT NULL,
                    orchestration_limits_json TEXT NOT NULL DEFAULT '{}',
                    runtime_snapshot_json TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, archived_at TEXT);
                CREATE TABLE IF NOT EXISTS timeline_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    slot TEXT NOT NULL, kind TEXT NOT NULL, payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS timeline_session ON timeline_events(session_id, seq);
                CREATE INDEX IF NOT EXISTS timeline_user_turn ON timeline_events(session_id, seq) WHERE kind = 'user_message' AND slot = 'User';
                CREATE INDEX IF NOT EXISTS timeline_usage_time ON timeline_events(REPLACE(created_at, '+00:00', '')) WHERE kind = 'usage';
                CREATE TABLE IF NOT EXISTS provider_usage (
                    session_id TEXT NOT NULL, provider_id TEXT NOT NULL, harness_id TEXT NOT NULL,
                    slot TEXT NOT NULL, worker_id TEXT NOT NULL, calls INTEGER NOT NULL,
                    values_json TEXT NOT NULL,
                    PRIMARY KEY(session_id, provider_id, harness_id, slot, worker_id));
                CREATE TABLE IF NOT EXISTS session_attachments (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, name TEXT NOT NULL,
                    media_type TEXT NOT NULL, size INTEGER NOT NULL, internal_path TEXT NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS attachments_session ON session_attachments(session_id);
                CREATE TABLE IF NOT EXISTS slot_settings (
                    slot TEXT PRIMARY KEY, runtime_json TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS workbench_settings (
                    name TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            self.db.execute('''CREATE TABLE IF NOT EXISTS workspace_changes (
                session_id TEXT NOT NULL, round INTEGER NOT NULL, report TEXT NOT NULL,
                PRIMARY KEY(session_id, round))''')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(sessions)')}
            if 'orchestration_limits_json' not in columns:
                self.db.execute("ALTER TABLE sessions ADD COLUMN orchestration_limits_json TEXT NOT NULL DEFAULT '{}'")
            if 'runtime_snapshot_json' not in columns:
                self.db.execute("ALTER TABLE sessions ADD COLUMN runtime_snapshot_json TEXT NOT NULL DEFAULT ''")
            if 'archived_at' not in columns:
                self.db.execute('ALTER TABLE sessions ADD COLUMN archived_at TEXT')

    def panel_registered(self, harness):
        with self.lock:
            row=self.db.execute('SELECT value FROM workbench_settings WHERE name=?',('panel-mcp:'+harness,)).fetchone()
        return not row or row['value']=='enabled'

    def register_panel(self, harness, enabled):
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO workbench_settings(name,value) VALUES (?,?)',
                            ('panel-mcp:'+harness,'enabled' if enabled else 'disabled'))

    def slot_runtimes(self):
        with self.lock:
            rows = self.db.execute('SELECT slot, runtime_json FROM slot_settings').fetchall()
        return {row['slot']: json.loads(row['runtime_json']) for row in rows}

    def default_workspace(self):
        with self.lock:
            row = self.db.execute("SELECT value FROM workbench_settings WHERE name = 'default_workspace'").fetchone()
        return row['value'] if row else ''

    def handoff_prompts(self):
        with self.lock:
            row = self.db.execute("SELECT value FROM workbench_settings WHERE name = 'handoff_prompts'").fetchone()
        return json.loads(row['value']) if row else {}

    def save_handoff_prompt(self, slot, stage, prompt):
        with self.lock, self.db:
            prompts = self.handoff_prompts()
            prompts.setdefault(slot, {})[stage] = prompt
            self.db.execute("INSERT OR REPLACE INTO workbench_settings (name,value) VALUES ('handoff_prompts', ?)",
                            (json.dumps(prompts, ensure_ascii=False),))

    def local_configuration(self):
        with self.lock:
            row = self.db.execute("SELECT value FROM workbench_settings WHERE name='local_configuration'").fetchone()
        return json.loads(row['value']) if row else None

    def save_local_configuration(self, bindings, accounts, default_workspace):
        values = [('local_configuration', json.dumps({'accounts': accounts, 'bindings': bindings}, ensure_ascii=False))]
        if default_workspace is not None:
            values.append(('default_workspace', default_workspace))
        with self.lock, self.db:
            self.db.executemany('INSERT OR REPLACE INTO workbench_settings (name,value) VALUES (?,?)', values)

    def model_accounts(self):
        with self.lock:
            row = self.db.execute("SELECT value FROM workbench_settings WHERE name = 'model_accounts'").fetchone()
        return json.loads(row['value']) if row else None

    def save_slot_runtimes(self, runtimes, *, default_workspace=None, accounts=None):
        now = _now()
        with self.lock, self.db:
            for slot, runtime in runtimes.items():
                self.db.execute("""INSERT INTO slot_settings (slot, runtime_json, updated_at)
                    VALUES (?, ?, ?) ON CONFLICT(slot)
                    DO UPDATE SET runtime_json = excluded.runtime_json, updated_at = excluded.updated_at""",
                    (slot, json.dumps(runtime, ensure_ascii=False), now))
            if default_workspace is not None:
                self.db.execute("INSERT INTO workbench_settings (name, value) VALUES ('default_workspace', ?) "
                                "ON CONFLICT(name) DO UPDATE SET value = excluded.value", (default_workspace,))
            if accounts is not None:
                self.db.execute("INSERT INTO workbench_settings (name, value) VALUES ('model_accounts', ?) "
                                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                                (json.dumps(accounts, ensure_ascii=False),))

    def close(self):
        with self.lock:
            self.db.close()

    def create_session(self, *, workspace, task, topology, high_order_mode, level, state,
                       session_id=None, attachments=(), orchestration_limits=None, runtime_snapshot=None):
        session_id = session_id or uuid.uuid4().hex
        now = _now()
        with self.lock, self.db:
            self.db.execute("""INSERT INTO sessions
                (id, workspace, task, topology, high_order_mode, level, orchestration_limits_json,
                 runtime_snapshot_json, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, workspace, task, topology, high_order_mode, level,
                 json.dumps(orchestration_limits or {}, ensure_ascii=False),
                 json.dumps(runtime_snapshot, ensure_ascii=False) if runtime_snapshot else '', state, now, now))
            self._add_attachments(session_id, attachments, now)
        return session_id

    def _add_attachments(self, session_id, attachments, now):
        for attachment in attachments:
            self.db.execute("""INSERT INTO session_attachments
                (id, session_id, name, media_type, size, internal_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (attachment['id'], session_id, attachment['name'], attachment['media_type'],
                 attachment['size'], attachment['internal_path'], now))

    def add_attachments(self, session_id, attachments):
        with self.lock, self.db:
            self._add_attachments(session_id, attachments, _now())

    def update_session(self, session_id, *, state, result=None, error=None):
        assignments = ['state = ?', 'updated_at = ?']
        values = [state, _now()]
        if result is not None:
            assignments.append('result = ?')
            values.append(result)
        if error is not None:
            assignments.append('error = ?')
            values.append(error)
        values.append(session_id)
        with self.lock, self.db:
            self.db.execute(f"UPDATE sessions SET {', '.join(assignments)} WHERE id = ?", values)

    def append_event(self, session_id, slot, kind, payload, *, created_at=None):
        with self.lock, self.db:
            cursor = self.db.execute(
                'INSERT INTO timeline_events (session_id, slot, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?)',
                (session_id, slot, kind, json.dumps(payload, ensure_ascii=False, default=str), created_at or _now()))
            return cursor.lastrowid

    @staticmethod
    def _historical_usage_runtime(snapshot, slot, seq):
        prior = next((item['runtime'] for item in snapshot.get('previous_slots', {}).get(slot, ())
                      if seq <= item['through_seq']), None)
        return prior or next((item for item in snapshot.get('runtimes', ()) if item['slot'] == slot), {})

    def provider_usage_since(self, since=None, *, session_id=None):
        return self._usage_since(since, 'provider_id', session_id=session_id)

    def model_usage_since(self, since=None, *, session_id=None, provider_id=None):
        return self._usage_since(since, 'model_id', session_id=session_id, provider_id=provider_id)

    def _usage_rows(self, since, session_id, before=None):
        query = "SELECT seq, session_id, slot, created_at, payload_json FROM timeline_events WHERE kind = 'usage'"
        params = ()
        if since is not None:
            query += " AND REPLACE(created_at, '+00:00', '') >= ?"
            params = (since.astimezone(timezone.utc).replace(tzinfo=None).isoformat(),)
        if session_id is not None:
            query += ' AND session_id = ?'
            params += (session_id,)
        if before is not None:
            query += ' AND seq < ?'
            params += (before,)
        return self.db.execute(query + ' ORDER BY seq DESC', params)

    def _usage_group(self, row, payload, field, snapshots):
        group = payload.get(field)
        if field == 'model_id':
            if field in payload:
                return usage_model_id(group)
            if 'model_override' in payload:
                return usage_model_id(payload['model_override'])
        elif group:
            return group
        owner = row['session_id']
        if owner not in snapshots:
            snapshots[owner] = self.runtime_snapshot(owner) or {}
        runtime = self._historical_usage_runtime(snapshots[owner], row['slot'], row['seq'])
        route = runtime.get('route') or {}
        if field == 'model_id':
            return usage_model_id((runtime.get('model_config') or {}).get('model'), route.get('model'))
        return usage_provider_id(route.get('provider_id') or route.get('route_id') or runtime.get('harness_id') or '', route)

    def _usage_since(self, since, group_field, *, session_id=None, provider_id=None):
        totals, snapshots = {}, {}
        with self.lock:
            for row in self._usage_rows(since, session_id):
                payload = json.loads(row['payload_json'])
                if provider_id is not None and self._usage_group(row, payload, 'provider_id', snapshots) != provider_id:
                    continue
                group = self._usage_group(row, payload, group_field, snapshots)
                if group not in totals:
                    totals[group] = UsageRecord('', group)
                totals[group].add(normalize_usage(payload))
        return [{group_field: group, 'calls': totals[group].calls, **totals[group].values}
                for group in sorted(totals, key=lambda value: (not value, value.casefold(), value))]

    def usage_records(self, since, *, provider_id, model_id, session_id=None, before=None, limit=25):
        records, snapshots = [], {}
        with self.lock:
            for row in self._usage_rows(since, session_id, before):
                payload = json.loads(row['payload_json'])
                if (self._usage_group(row, payload, 'provider_id', snapshots) != provider_id or
                        self._usage_group(row, payload, 'model_id', snapshots) != model_id):
                    continue
                if len(records) == limit:
                    return {'records': records, 'next_before': records[-1]['seq']}
                records.append({'seq': row['seq'], 'slot': row['slot'], 'created_at': row['created_at'], **normalize_usage(payload)})
        return {'records': records, 'next_before': None}

    @staticmethod
    def _session(row):
        if not row:
            return None
        session = dict(row)
        saved = json.loads(session.pop('orchestration_limits_json') or '{}')
        session.pop('runtime_snapshot_json', None)
        session['orchestration_limits'] = {**DEFAULT_ORCHESTRATION_LIMITS, **saved}
        return session

    def get_session(self, session_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM sessions WHERE id = ?', (session_id,)).fetchone()
        return self._session(row)

    def list_sessions(self, limit=100):
        with self.lock:
            rows = self.db.execute('SELECT * FROM sessions WHERE archived_at IS NULL ORDER BY updated_at DESC, id LIMIT ?', (limit,)).fetchall()
        return [self._session(row) for row in rows]

    def archived_sessions(self):
        with self.lock:
            rows = self.db.execute('''SELECT id, workspace, task, topology, level, state, created_at, updated_at, archived_at
                FROM sessions WHERE archived_at IS NOT NULL ORDER BY archived_at DESC, id''').fetchall()
        return [dict(row) for row in rows]

    def set_session_archived(self, session_id, archived):
        with self.lock, self.db:
            now = _now()
            self.db.execute('UPDATE sessions SET archived_at = ?, updated_at = ? WHERE id = ? AND (archived_at IS NULL) = ?',
                            (now if archived else None, now, session_id, int(archived)))

    def delete_session(self, session_id):
        with self.lock, self.db:
            for query in (
                'DELETE FROM timeline_events WHERE session_id = ?',
                'DELETE FROM provider_usage WHERE session_id = ?',
                'DELETE FROM session_attachments WHERE session_id = ?',
                'DELETE FROM workspace_changes WHERE session_id = ?',
                'DELETE FROM sessions WHERE id = ?',
            ):
                self.db.execute(query, (session_id,))

    def runtime_snapshot(self, session_id):
        with self.lock:
            row = self.db.execute('SELECT runtime_snapshot_json FROM sessions WHERE id = ?', (session_id,)).fetchone()
        return json.loads(row['runtime_snapshot_json']) if row and row['runtime_snapshot_json'] else None

    def save_run_settings(self, session_id, topology, mode, level, limits, snapshot):
        with self.lock, self.db:
            self.db.execute('''UPDATE sessions SET topology=?, high_order_mode=?, level=?,
                orchestration_limits_json=?, runtime_snapshot_json=? WHERE id=?''',
                (topology, mode, level, json.dumps(limits), json.dumps(snapshot), session_id))

    def save_plan_approval(self, session_id, mode):
        with self.lock, self.db:
            snapshot = self.runtime_snapshot(session_id)
            if not snapshot:
                raise ValueError('旧会话未保存运行时快照，请新建会话。')
            snapshot['plan_approval_mode'] = mode
            self.db.execute('UPDATE sessions SET runtime_snapshot_json=? WHERE id=?', (json.dumps(snapshot), session_id))

    def replace_slot_runtime(self, session_id, snapshot, slot, runtime):
        with self.lock, self.db:
            previous = next(item for item in snapshot['runtimes'] if item['slot'] == slot)
            cutoff = self.db.execute(
                'SELECT COALESCE(MAX(seq), 0) FROM timeline_events WHERE session_id = ?', (session_id,)
            ).fetchone()[0]
            snapshot.setdefault('previous_slots', {}).setdefault(slot, []).append({'runtime': previous, 'through_seq': cutoff})
            snapshot.setdefault('native_resume_after', {})[slot] = cutoff
            snapshot.get('slot_turn_options', {}).pop(slot, None)
            snapshot['runtimes'] = [runtime if item['slot'] == slot else item for item in snapshot['runtimes']]
            self.db.execute('UPDATE sessions SET runtime_snapshot_json=? WHERE id=?', (json.dumps(snapshot), session_id))

    def save_slot_turn_options(self, session_id, snapshot, slot, options):
        with self.lock, self.db:
            snapshot.setdefault('slot_turn_options', {})[slot] = options
            self.db.execute('UPDATE sessions SET runtime_snapshot_json=? WHERE id=?', (json.dumps(snapshot), session_id))

    def save_panel_grant(self, session_id, site, web_only, *, on_demand=False):
        with self.lock, self.db:
            snapshot = self.runtime_snapshot(session_id)
            if not snapshot:
                raise ValueError('旧会话没有运行时快照，请新建会话。')
            snapshot.update(shared_panel=True, browser_site=site, panel_web_only=web_only, panel_on_demand=on_demand)
            self.db.execute('UPDATE sessions SET runtime_snapshot_json=? WHERE id=?', (json.dumps(snapshot),session_id))

    def events(self, session_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT seq, slot, kind, payload_json, created_at FROM timeline_events WHERE session_id = ? ORDER BY seq',
                (session_id,)).fetchall()
        return self._timeline_events(rows)

    def history_page(self, session_id, before=None, rounds=5):
        upper_bound = '' if before is None else ' AND seq < ?'
        args = (session_id,) if before is None else (session_id, before)
        with self.lock:
            sizes = self.db.execute('SELECT seq, length(CAST(payload_json AS BLOB)) AS size'
                f' FROM timeline_events WHERE session_id = ?{upper_bound} ORDER BY seq DESC LIMIT ?',
                (*args, HISTORY_EVENT_LIMIT + 1))
            payload_size = 0
            overflow_seq = None
            try:
                for count, entry in enumerate(sizes, 1):
                    payload_size += entry['size']
                    if count > HISTORY_EVENT_LIMIT or payload_size > HISTORY_PAYLOAD_LIMIT:
                        overflow_seq = entry['seq']
                        break
            finally:
                sizes.close()
            cursor = None
            if overflow_seq is not None:
                boundaries = self.db.execute(
                    "SELECT seq FROM timeline_events WHERE session_id = ? AND kind = 'user_message' AND slot = 'User'"
                    f'{upper_bound} ORDER BY seq DESC LIMIT ?', (*args, rounds)).fetchall()
                if boundaries:
                    cursor = next((entry['seq'] for entry in reversed(boundaries) if entry['seq'] > overflow_seq), boundaries[0]['seq'])
            lower_bound = '' if cursor is None else ' AND seq >= ?'
            rows = self.db.execute(
                'SELECT seq, slot, kind, payload_json, created_at FROM timeline_events WHERE session_id = ?'
                f'{upper_bound}{lower_bound} ORDER BY seq', args if cursor is None else (*args, cursor)).fetchall()
        return {'events': self._timeline_events(rows), 'history_before': cursor}

    @staticmethod
    def _timeline_events(rows):
        return [{'seq': row['seq'], 'slot': row['slot'], 'kind': row['kind'],
                 'payload': json.loads(row['payload_json']), 'created_at': row['created_at']} for row in rows]

    def save_changes(self, session_id, report):
        with self.lock, self.db:
            self.db.execute('''INSERT INTO workspace_changes SELECT ?, COALESCE(MAX(round), 0)+1, ?
                FROM workspace_changes WHERE session_id=?''', (session_id, json.dumps(report, ensure_ascii=False), session_id))

    def changes(self, session_id, number=0):
        with self.lock:
            total = self.db.execute('SELECT COUNT(*) FROM workspace_changes WHERE session_id=?', (session_id,)).fetchone()[0]
            selected = number or total
            row = self.db.execute('SELECT report FROM workspace_changes WHERE session_id=? AND round=?', (session_id, selected)).fetchone()
        return {'total': total, 'round': selected, 'report': json.loads(row[0]) if row else None}

    def attachments(self, session_id):
        with self.lock:
            rows = self.db.execute(
                'SELECT id, name, media_type, size FROM session_attachments WHERE session_id = ? ORDER BY created_at, id',
                (session_id,)).fetchall()
        return [dict(row) for row in rows]

    def attachment_path(self, session_id, attachment_id):
        with self.lock:
            row = self.db.execute('SELECT internal_path FROM session_attachments WHERE session_id = ? AND id = ?',
                                  (session_id, attachment_id)).fetchone()
        return row[0] if row else None

    def save_usage(self, session_id, records):
        with self.lock, self.db:
            for record in records:
                values = {key: record.get(key) for key in
                          ('input_tokens', 'output_tokens', 'cached_tokens', 'total_tokens', 'credits', 'cost_usd')}
                self.db.execute("""INSERT INTO provider_usage
                    (session_id, provider_id, harness_id, slot, worker_id, calls, values_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id, provider_id, harness_id, slot, worker_id)
                    DO UPDATE SET calls = excluded.calls, values_json = excluded.values_json""",
                    (session_id, record['provider_id'], record.get('harness_id', ''),
                     record.get('slot', ''), record.get('worker_id', ''), record['calls'],
                     json.dumps(values, ensure_ascii=False)))

    def usage(self, session_id):
        with self.lock:
            rows = self.db.execute('SELECT * FROM provider_usage WHERE session_id = ?', (session_id,)).fetchall()
        return [{'session_id': row['session_id'], 'provider_id': row['provider_id'],
                 'harness_id': row['harness_id'], 'slot': row['slot'], 'worker_id': row['worker_id'],
                 'calls': row['calls'], **json.loads(row['values_json'])} for row in rows]
