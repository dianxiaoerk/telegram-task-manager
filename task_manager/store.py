"""SQLite persistence, with one connection protected by an RLock.

All operations use explicit, short transactions; no network work belongs here.
Runtime owns the process flock before constructing Store. Historical task and
account IDs deliberately have no foreign key to live configuration: deleting a
task must retain runs, quota reservations and retraction obligations. Quota is
conservative: cancellation, failure and unknown outcomes never release a slot.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from threading import RLock

from .database import SCHEMA_VERSION, bind_mode, initialize_database
from .models import (
    DomainError, STEP_TYPES, TASK_FIELDS, _integer, _invalid, _object, _string,
    _target, new_id, utcnow, validate_task,
)

RUN_STATUSES = frozenset({'queued', 'running', 'submitted', 'succeeded', 'failed', 'cancelled', 'unknown'})
TERMINAL = RUN_STATUSES - {'queued', 'running'}
ACTION_STATUSES = frozenset({'sending', 'submitted', 'succeeded', 'failed', 'cancelled', 'unknown'})
RETRACTION_STATUSES = frozenset({'pending', 'deleting', 'failed', 'done', 'unknown'})
ACCOUNT_STATUSES = frozenset({'online', 'offline', 'connecting', 'error'})

def _json(value, field: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, OverflowError):
        _invalid(field, '必须是有效 JSON，不能包含 NaN 或 Infinity')


def _timestamp(value, field: str) -> str:
    value = _string(value, field)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError('missing timezone')
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, OverflowError):
        _invalid(field, '必须是含时区的 ISO8601 时间')


def _choice(value, field: str, choices: set | frozenset) -> str:
    value = _string(value, field)
    if value not in choices:
        _invalid(field, '不支持的取值')
    return value


def _conflict(message: str):
    raise DomainError('conflict', message, 409)


def _not_found(label: str):
    raise DomainError('not_found', f'{label}不存在', 404)


class Store:
    schema_version = SCHEMA_VERSION

    def __init__(self, path: str | Path, *, mode: str | None = None):
        self.path = path
        fresh = str(path) == ':memory:' or not Path(path).exists()
        if not fresh and Path(path).stat().st_size == 0:
            _conflict('数据库为空，请从完整快照恢复，不能覆盖已有数据库')
        self._lock = RLock()
        self._closed = False
        self._conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=5)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute('PRAGMA foreign_keys = ON')
            self._conn.execute('PRAGMA synchronous = FULL')
            with self._transaction(write=True) as conn:
                try:
                    initialize_database(conn, fresh=fresh, mode=mode)
                except ValueError as error:
                    _conflict(str(error))
            self._conn.execute('PRAGMA journal_mode = WAL')
        except BaseException:
            self._conn.close()
            self._closed = True
            raise

    @contextmanager
    def _transaction(self, *, write: bool = False):
        with self._lock:
            if self._closed:
                raise DomainError('store_closed', '数据库已关闭', 503)
            conn = self._conn
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def close(self):
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    @staticmethod
    def _account(conn, id) -> dict:
        row = conn.execute('SELECT * FROM accounts WHERE id = ?', (id,)).fetchone()
        if row is None:
            _not_found('账号')
        result = dict(row)
        result['enabled'] = bool(result['enabled'])
        return result

    @staticmethod
    def _task_row(row) -> dict:
        result = json.loads(row['config'])
        result.update({key: row[key] for key in ('id', 'revision', 'created_at', 'updated_at')})
        return result

    @classmethod
    def _task(cls, conn, id) -> dict:
        row = conn.execute('SELECT * FROM tasks WHERE id = ?', (id,)).fetchone()
        if row is None:
            _not_found('任务')
        return cls._task_row(row)

    @staticmethod
    def _run_row(row) -> dict:
        result = dict(row)
        result.pop('sequence')
        result['snapshot'] = json.loads(result['snapshot'])
        result['event'] = json.loads(result['event']) if result['event'] is not None else None
        return result

    @classmethod
    def _run(cls, conn, id) -> dict:
        row = conn.execute('SELECT * FROM runs WHERE id = ?', (id,)).fetchone()
        if row is None:
            _not_found('执行记录')
        return cls._run_row(row)

    @staticmethod
    def _action(conn, id) -> dict:
        row = conn.execute('SELECT * FROM actions WHERE id = ?', (id,)).fetchone()
        if row is None:
            _not_found('动作')
        return dict(row)

    @staticmethod
    def _retraction(conn, id) -> dict:
        row = conn.execute('SELECT * FROM retractions WHERE id = ?', (id,)).fetchone()
        if row is None:
            _not_found('撤回义务')
        return dict(row)

    @staticmethod
    def _check_revision(current: dict, revision: int):
        if current['revision'] != revision:
            _conflict('配置已被修改，请刷新后重试')

    def create_account(self, name, username='', mode='demo', account_id=None, session_path=None) -> dict:
        name = _string(name, 'name', strip=True, maximum=80)
        username = _string(username, 'username', empty=True)
        mode = _choice(mode, 'mode', {'demo', 'live'})
        account_id = new_id() if account_id is None else _string(account_id, 'account_id', strip=True, maximum=80)
        if session_path is not None:
            if isinstance(session_path, Path):
                session_path = str(session_path)
            session_path = _string(session_path, 'session_path')
        now = utcnow()
        with self._transaction(write=True) as conn:
            try:
                bind_mode(conn, mode)
            except ValueError as error:
                _conflict(str(error))
            if conn.execute('SELECT 1 FROM accounts WHERE id = ?', (account_id,)).fetchone():
                _conflict('账号 ID 已存在')
            # An old browser request must never target a later login of this Telegram ID.
            row = conn.execute("""INSERT INTO account_revisions VALUES (?, 1)
                ON CONFLICT(id) DO UPDATE SET revision = revision + 1 RETURNING revision""",
                               (account_id,)).fetchone()
            conn.execute(
                "INSERT INTO accounts VALUES (?, ?, ?, 1, 'offline', ?, ?, ?, ?, ?)",
                (account_id, name, username, row[0], now, now, mode, session_path),
            )
            return self._account(conn, account_id)

    def next_demo_message_id(self) -> int:
        with self._transaction(write=True) as conn:
            row = conn.execute("""UPDATE workspace SET last_demo_message = last_demo_message + 1
                                  WHERE mode = 'demo' RETURNING last_demo_message""").fetchone()
            if row is None:
                _conflict('只有演示工作区可以生成虚拟消息')
            return row[0]

    def list_accounts(self) -> list[dict]:
        with self._transaction() as conn:
            rows = conn.execute('SELECT * FROM accounts ORDER BY created_at, id').fetchall()
            return [dict(row, enabled=bool(row['enabled'])) for row in rows]

    def get_account(self, id) -> dict:
        with self._transaction() as conn:
            return self._account(conn, id)

    def update_account(self, id, revision: int, patch: dict) -> dict:
        revision = _integer(revision, 'revision', 1)
        patch = _object(patch, '', {'name', 'enabled'})
        clean = {}
        if 'name' in patch:
            clean['name'] = _string(patch['name'], 'name', strip=True, maximum=80)
        if 'enabled' in patch:
            if type(patch['enabled']) is not bool:
                _invalid('enabled', '必须是布尔值')
            clean['enabled'] = patch['enabled']
        with self._transaction(write=True) as conn:
            account = self._account(conn, id)
            self._check_revision(account, revision)
            if all(account[key] == value for key, value in clean.items()):
                return account
            conn.execute('UPDATE accounts SET name = ?, enabled = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
                         (clean.get('name', account['name']), int(clean.get('enabled', account['enabled'])), utcnow(), id))
            conn.execute('UPDATE account_revisions SET revision = ? WHERE id = ?', (revision + 1, id))
            return self._account(conn, id)

    def set_account_status(self, id, status: str) -> dict:
        status = _choice(status, 'status', ACCOUNT_STATUSES)
        with self._transaction(write=True) as conn:
            self._account(conn, id)
            conn.execute('UPDATE accounts SET status = ?, updated_at = ? WHERE id = ?', (status, utcnow(), id))
            return self._account(conn, id)

    def delete_account(self, id, revision: int):
        revision = _integer(revision, 'revision', 1)
        with self._transaction(write=True) as conn:
            self._check_revision(self._account(conn, id), revision)
            self._check_account_deletable(conn, id)
            conn.execute('DELETE FROM accounts WHERE id = ?', (id,))

    def assert_account_deletable(self, id, revision: int):
        """Preflight a destructive account operation before disconnecting it."""
        revision = _integer(revision, 'revision', 1)
        with self._transaction() as conn:
            self._check_revision(self._account(conn, id), revision)
            self._check_account_deletable(conn, id)

    @staticmethod
    def _check_account_deletable(conn, id):
        if conn.execute('SELECT 1 FROM tasks WHERE account_id = ? LIMIT 1', (id,)).fetchone():
            _conflict('账号仍有关联任务，请先处理这些任务')
        if conn.execute("""SELECT 1 FROM runs r WHERE r.account_id = ? AND (
                r.status IN ('queued', 'running') OR EXISTS (
                    SELECT 1 FROM actions a WHERE a.run_id = r.id AND a.status = 'sending'))
                LIMIT 1""", (id,)).fetchone():
            _conflict('账号仍有正在执行或保存结果的动作，请稍后再删除')
        if conn.execute(
            "SELECT 1 FROM retractions WHERE account_id = ? AND status != 'done' LIMIT 1", (id,)
        ).fetchone():
            _conflict('账号仍有未完成或结果未知的撤回义务')

    @classmethod
    def _created_task(cls, conn, request):
        key, fingerprint = request
        prior = conn.execute('SELECT task_id, fingerprint FROM task_creations WHERE request_key = ?',
                             (key,)).fetchone()
        if prior is None:
            return None
        if prior['fingerprint'] != fingerprint:
            raise DomainError('idempotency_mismatch', '此创建请求已用于其他内容，请重新预览', 409)
        row = conn.execute('SELECT * FROM tasks WHERE id = ?', (prior['task_id'],)).fetchone()
        if row is None:
            raise DomainError('task_deleted', '该请求创建的任务已被删除，请核对后重新创建', 410)
        return cls._task_row(row)

    def created_task(self, request) -> dict | None:
        with self._transaction() as conn:
            return self._created_task(conn, request)

    def create_task(self, payload: dict, *, request: tuple[str, str] | None = None) -> dict:
        draft = validate_task(payload)
        id, now = new_id(), utcnow()
        with self._transaction(write=True) as conn:
            if request:
                existing = self._created_task(conn, request)
                if existing:
                    return existing
            if conn.execute('SELECT 1 FROM accounts WHERE id = ?', (draft['account_id'],)).fetchone() is None:
                _invalid('account_id', '引用的账号不存在')
            conn.execute('INSERT INTO tasks VALUES (?, ?, ?, ?, 1, ?, ?)',
                         (id, draft['account_id'], int(draft['enabled']), _json(draft, 'task'), now, now))
            if request:
                conn.execute('INSERT INTO task_creations VALUES (?, ?, ?)', (*request, id))
            return self._task(conn, id)

    def list_tasks(self) -> list[dict]:
        with self._transaction() as conn:
            return [self._task_row(row) for row in conn.execute('SELECT * FROM tasks ORDER BY created_at, id').fetchall()]

    def task_names(self, ids) -> dict[str, str]:
        ids = tuple(ids)
        if not ids:
            return {}
        placeholders = ','.join('?' for _ in ids)
        with self._transaction() as conn:
            return dict(conn.execute(
                f"SELECT id, json_extract(config, '$.name') FROM tasks WHERE id IN ({placeholders})", ids,
            ).fetchall())

    def get_task(self, id) -> dict:
        with self._transaction() as conn:
            return self._task(conn, id)

    def update_task(self, id, revision: int, patch: dict) -> dict:
        revision = _integer(revision, 'revision', 1)
        patch = _object(patch, '', TASK_FIELDS)
        with self._transaction(write=True) as conn:
            task = self._task(conn, id)
            self._check_revision(task, revision)
            old = {key: task[key] for key in TASK_FIELDS}
            draft = validate_task({**old, **patch})
            if conn.execute('SELECT 1 FROM accounts WHERE id = ?', (draft['account_id'],)).fetchone() is None:
                _invalid('account_id', '引用的账号不存在')
            if old == draft:
                return task
            conn.execute(
                'UPDATE tasks SET account_id = ?, enabled = ?, config = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
                (draft['account_id'], int(draft['enabled']), _json(draft, 'task'), utcnow(), id),
            )
            return self._task(conn, id)

    def delete_task(self, id, revision: int):
        revision = _integer(revision, 'revision', 1)
        with self._transaction(write=True) as conn:
            self._check_revision(self._task(conn, id), revision)
            conn.execute('DELETE FROM tasks WHERE id = ?', (id,))

    def reserve_run(self, task_id, task_revision: int, key: str, trigger: str, event: dict | None = None,
                    *, queue_full=False) -> tuple[dict, bool]:
        task_id = _string(task_id, 'task_id')
        task_revision = _integer(task_revision, 'task_revision', 1)
        key = _string(key, 'key')
        trigger = _choice(trigger, 'trigger', {'manual', 'schedule', 'event'})
        if event is not None and not isinstance(event, dict):
            _invalid('event', '必须是对象或 null')
        event_json = _json(event, 'event') if event is not None else None
        event_target = None
        event_message_id = None
        if trigger == 'event':
            if event is None:
                _invalid('event', '事件触发必须包含原消息')
            event_message_id = _integer(event.get('message_id'), 'event.message_id', 1)
            if 'target' in event:
                event_target = _target(event['target'], 'event.target')
        with self._transaction(write=True) as conn:
            existing = conn.execute('SELECT * FROM runs WHERE dedup_key = ?', (key,)).fetchone()
            if existing is not None:
                return self._run_row(existing), False
            task = self._task(conn, task_id)
            account = self._account(conn, task['account_id'])
            if trigger == 'event':
                event_target = event_target or task['target']
                prior = conn.execute(
                    'SELECT r.* FROM events e JOIN runs r ON r.id = e.run_id '
                    'WHERE e.account_id = ? AND e.target = ? AND e.message_id = ? '
                    "AND (e.task_id = ? OR (r.kind = 'monitor' AND ? = 'monitor'))",
                    (account['id'], event_target, event_message_id, task_id, task['kind']),
                ).fetchone()
                if prior is not None:
                    return self._run_row(prior), False
            self._check_revision(task, task_revision)
            if not task['enabled']:
                raise DomainError('task_disabled', '任务已停用', 409)
            if not account['enabled']:
                raise DomainError('account_disabled', '账号已停用', 409)
            if queue_full and trigger != 'event':
                raise DomainError('queue_full', '执行队列已满，请稍后重试', 429)
            id = new_id()
            draft = {field: task[field] for field in TASK_FIELDS}
            conn.execute(
                """INSERT INTO runs (id, task_id, task_name, account_id, account_name, target, kind, trigger, status,
                    reason, created_at, task_revision, account_revision, snapshot, event, dedup_key)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', '', ?, ?, ?, ?, ?, ?)""",
                (id, task_id, task['name'], account['id'], account['name'], task['target'], task['kind'],
                 trigger, utcnow(), task_revision, account['revision'], _json(draft, 'snapshot'), event_json, key),
            )
            if trigger == 'event':
                conn.execute('INSERT INTO events VALUES (?, ?, ?, ?, ?)',
                             (account['id'], event_target, event_message_id, task_id, id))
                if queue_full:
                    conn.execute("""UPDATE runs SET status='cancelled', reason=?, finished_at=?
                                    WHERE id = ?""", ('执行队列已满，未提交动作', utcnow(), id))
            return self._run(conn, id), True

    def get_run(self, id) -> dict:
        with self._transaction() as conn:
            return self._run(conn, id)

    def run_by_key(self, key) -> dict | None:
        with self._transaction() as conn:
            row = conn.execute('SELECT * FROM runs WHERE dedup_key = ?', (key,)).fetchone()
            return self._run_row(row) if row is not None else None

    def reserve_packet_reply(self, run_id, bot_id, message_id):
        """Share event ownership with monitor tasks without storing private text."""
        with self._transaction(write=True) as conn:
            run = self._run(conn, run_id)
            if run['status'] != 'running' or run['kind'] != 'monitor':
                return False
            self._check_run_configuration(conn, run)
            key = (run['account_id'], bot_id, message_id)
            previous = conn.execute(
                'SELECT e.run_id FROM events e JOIN runs r ON r.id=e.run_id '
                "WHERE e.account_id=? AND e.target=? AND e.message_id=? AND r.kind='monitor'", key,
            ).fetchone()
            if previous:
                return previous['run_id'] == run_id
            conn.execute('INSERT INTO events VALUES (?, ?, ?, ?, ?)', (*key, run['task_id'], run_id))
            return True

    def update_pending_event(self, id, event: dict) -> bool:
        """Persist the newest source message used by queued or running work."""
        if not isinstance(event, dict):
            _invalid('event', '必须是对象')
        message_id = _integer(event.get('message_id'), 'event.message_id', 1)
        event_json = _json(event, 'event')
        with self._transaction(write=True) as conn:
            run = self._run(conn, id)
            if run['status'] not in {'queued', 'running'} or run['event'] is None:
                return False
            previous = run['event']
            previous_target = str(previous.get('target', run['target'])).casefold()
            updated_target = str(event.get('target', run['target'])).casefold()
            if (previous['message_id'] != message_id or previous_target != updated_target):
                _conflict('更新事件必须属于同一条消息与对话')
            conn.execute('UPDATE runs SET event = ? WHERE id = ? AND status IN (?, ?)',
                         (event_json, id, 'queued', 'running'))
            return True

    def reserved_sign_keys(self, keys) -> set[str]:
        keys = list(keys)
        reserved = set()
        with self._transaction() as conn:
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                placeholders = ','.join('?' for _ in batch)
                rows = conn.execute(f'SELECT dedup_key FROM runs WHERE dedup_key IN ({placeholders})', batch)
                reserved.update(row[0] for row in rows)
        return reserved

    def latest_runs_by_task(self) -> dict[str, dict]:
        """Return each task's latest Run by sequence; omit tasks without runs."""
        with self._transaction() as conn:
            rows = conn.execute(
                """SELECT r.* FROM runs AS r
                   JOIN (SELECT task_id, MAX(sequence) AS sequence FROM runs GROUP BY task_id) AS latest
                     ON r.task_id = latest.task_id AND r.sequence = latest.sequence"""
            ).fetchall()
            return {row['task_id']: self._run_row(row) for row in rows}

    def bridge_runs(self, limit, offset):
        with self._transaction() as conn:
            total = conn.execute('SELECT COUNT(*) FROM runs').fetchone()[0]
            rows = conn.execute(
                """SELECT id, task_name, status, created_at, finished_at FROM runs
                   ORDER BY sequence DESC LIMIT ? OFFSET ?""", (limit, offset))
            return total, [dict(row) for row in rows]

    def list_runs(self, task_id=None, status=None, limit=50, before=None) -> list[dict]:
        limit = _integer(limit, 'limit', 1)
        if limit > 100:
            _invalid('limit', '最多返回 100 条记录')
        if status is not None:
            status = _choice(status, 'status', RUN_STATUSES)
        if task_id is not None:
            task_id = _string(task_id, 'task_id')
        if before is not None:
            before = _string(before, 'before')
        with self._transaction() as conn:
            clauses, params = [], []
            if task_id is not None:
                clauses.append('task_id = ?')
                params.append(task_id)
            if status is not None:
                clauses.append('status = ?')
                params.append(status)
            if before is not None:
                cursor = conn.execute('SELECT sequence FROM runs WHERE id = ?', (before,)).fetchone()
                if cursor is None:
                    _invalid('before', '执行游标不存在')
                clauses.append('sequence < ?')
                params.append(cursor['sequence'])
            query = 'SELECT * FROM runs'
            if clauses:
                query += ' WHERE ' + ' AND '.join(clauses)
            query += ' ORDER BY sequence DESC LIMIT ?'
            params.append(limit)
            return [self._run_row(row) for row in conn.execute(query, params).fetchall()]

    def set_run_status(self, id, status, reason='') -> dict:
        status = _choice(status, 'status', RUN_STATUSES)
        reason = _string(reason, 'reason', empty=True)
        with self._transaction(write=True) as conn:
            run = self._run(conn, id)
            if run['status'] == status:
                return run
            if run['status'] in TERMINAL and not (run['status'] == 'submitted' and status == 'succeeded'):
                return run
            if run['status'] == 'running' and status == 'queued':
                _conflict('运行中的执行不能重新排队')
            now = utcnow()
            started_at = run['started_at'] or (now if status == 'running' else None)
            finished_at = now if status in TERMINAL else None
            conn.execute('UPDATE runs SET status = ?, reason = ?, started_at = ?, finished_at = ? WHERE id = ?',
                         (status, reason, started_at, finished_at, id))
            return self._run(conn, id)

    def run_progress(self, id, reason):
        """Update the visible stage without reopening a terminal run."""
        with self._transaction(write=True) as conn:
            conn.execute("UPDATE runs SET reason=? WHERE id=? AND status='running'", (reason, id))

    def _check_run_configuration(self, conn, run):
        try:
            task = self._task(conn, run['task_id'])
            account = self._account(conn, run['account_id'])
        except DomainError as error:
            raise DomainError('configuration_changed', '任务或账号已删除', 409) from error
        if not task['enabled'] or task['revision'] != run['task_revision']:
            raise DomainError('configuration_changed', '任务已停用或修改', 409)
        if not account['enabled'] or account['revision'] != run['account_revision']:
            raise DomainError('account_changed', '账号已停用或修改', 409)

    def begin_action(self, run_id, step_index: int, type: str, *, reason='') -> dict:
        step_index = _integer(step_index, 'step_index')
        type = _choice(type, 'type', STEP_TYPES)
        with self._transaction(write=True) as conn:
            run = self._run(conn, run_id)
            row = conn.execute('SELECT * FROM actions WHERE run_id = ? AND step_index = ?', (run_id, step_index)).fetchone()
            if row is not None:
                if row['type'] != type:
                    _conflict('同一步骤已有不同类型的动作意图')
                return dict(row, created=False)
            if run['status'] in TERMINAL:
                _conflict('执行已经结束，不能再写入动作意图')
            self._check_run_configuration(conn, run)
            id = new_id()
            conn.execute(
                """INSERT INTO actions (id, run_id, step_index, type, status, created_at, reason)
                   VALUES (?, ?, ?, ?, 'sending', ?, ?)""",
                (id, run_id, step_index, type, utcnow(), reason),
            )
            return dict(self._action(conn, id), created=True)

    @staticmethod
    def _retraction_input(value: dict) -> dict:
        value = _object(value, 'retraction', {'account_id', 'target', 'message_id', 'due_at'})
        return {
            'account_id': _string(value.get('account_id'), 'retraction.account_id'),
            'target': _target(value.get('target'), 'retraction.target'),
            'message_id': _integer(value.get('message_id'), 'retraction.message_id', 1),
            'due_at': _timestamp(value.get('due_at'), 'retraction.due_at'),
        }

    def _insert_retraction(self, conn, value: dict) -> dict:
        row = conn.execute('SELECT * FROM retractions WHERE account_id = ? AND target = ? AND message_id = ?',
                           (value['account_id'], value['target'], value['message_id'])).fetchone()
        if row is not None:
            return dict(row)
        self._account(conn, value['account_id'])
        id = new_id()
        conn.execute(
            """INSERT INTO retractions (id, account_id, target, message_id, due_at, status, reason, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', '', ?)""",
            (id, value['account_id'], value['target'], value['message_id'], value['due_at'], utcnow()),
        )
        return self._retraction(conn, id)

    def finish_action(self, id, status, reason='', message_id=None, retraction: dict | None = None) -> dict:
        """Commit completion and any withdrawal obligation together, or neither."""
        status = _choice(status, 'status', ACTION_STATUSES - {'sending'})
        reason = _string(reason, 'reason', empty=True)
        if message_id is not None:
            message_id = _integer(message_id, 'message_id', 1)
        withdrawal = self._retraction_input(retraction) if retraction is not None else None
        with self._transaction(write=True) as conn:
            action = self._action(conn, id)
            if (action['status'] != 'sending' and message_id is not None
                    and action['message_id'] is not None and message_id != action['message_id']):
                _conflict('已记录的消息 ID 不能被旧动作结果覆盖')
            if action['status'] == 'sending' or (action['status'] == 'submitted' and status == 'succeeded'):
                conn.execute('UPDATE actions SET status = ?, reason = ?, message_id = ?, finished_at = ? WHERE id = ?',
                             (status, reason, message_id if message_id is not None else action['message_id'], utcnow(), id))
                action = self._action(conn, id)
            if withdrawal is not None:
                run = self._run(conn, action['run_id'])
                if (action['type'] != 'send' or action['status'] not in {'submitted', 'succeeded'}
                        or withdrawal['account_id'] != run['account_id'] or withdrawal['target'] != run['target']
                        or withdrawal['message_id'] != action['message_id']):
                    _invalid('retraction', '撤回义务必须引用本账号实际发送的消息')
                self._insert_retraction(conn, withdrawal)
            return action

    def list_actions(self, run_id) -> list[dict]:
        with self._transaction() as conn:
            self._run(conn, run_id)
            return [dict(row) for row in conn.execute('SELECT * FROM actions WHERE run_id = ? ORDER BY step_index', (run_id,)).fetchall()]

    def run_retractions(self, run_id) -> list[dict]:
        with self._transaction() as conn:
            rows = conn.execute("""SELECT w.status, w.reason, w.message_id, w.due_at, w.finished_at
                FROM runs r JOIN actions a ON a.run_id = r.id
                JOIN retractions w ON w.account_id = r.account_id AND w.target = r.target
                    AND w.message_id = a.message_id
                WHERE r.id = ? AND r.kind = 'reply' AND a.type = 'send'
                ORDER BY a.step_index""", (run_id,))
            return [dict(row) for row in rows]

    def recover_runs(self) -> dict:
        with self._transaction(write=True) as conn:
            now = utcnow()
            uncertain = conn.execute(
                """SELECT id FROM runs WHERE status = 'running'
                   OR EXISTS (SELECT 1 FROM actions WHERE actions.run_id = runs.id AND actions.status = 'sending')
                   ORDER BY sequence""",
            ).fetchall()
            unknown = [row['id'] for row in uncertain]
            conn.executemany(
                "UPDATE runs SET status = 'unknown', reason = ?, finished_at = ? WHERE id = ?",
                [('服务重启，执行结果不确定；不会自动重试', now, id) for id in unknown],
            )
            conn.execute(
                "UPDATE actions SET status = 'unknown', reason = ?, finished_at = ? WHERE status = 'sending'",
                ('服务重启，动作结果不确定；不会自动重试', now),
            )
            deleting = [row['id'] for row in conn.execute(
                "SELECT id FROM retractions WHERE status = 'deleting' ORDER BY due_at, id"
            ).fetchall()]
            conn.execute(
                "UPDATE retractions SET status = 'unknown', reason = ?, finished_at = ? WHERE status = 'deleting'",
                ('服务重启，撤回结果不确定；不会自动重试', now),
            )
            queued = [row['id'] for row in conn.execute(
                """SELECT id FROM runs WHERE status = 'queued'
                   AND NOT EXISTS (SELECT 1 FROM actions WHERE actions.run_id = runs.id) ORDER BY sequence"""
            ).fetchall()]
            return {'queued': queued, 'unknown': unknown, 'retractions_unknown': deleting}

    def reserve_quota(self, task_id, account_id, day: str, limit: int, key: str) -> bool:
        task_id = _string(task_id, 'task_id')
        account_id = _string(account_id, 'account_id')
        limit = _integer(limit, 'limit', 1)
        key = _string(key, 'key')
        day = _string(day, 'day')
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError('noncanonical date')
        except ValueError:
            _invalid('day', '日期格式必须为 YYYY-MM-DD')
        with self._transaction(write=True) as conn:
            existing = conn.execute('SELECT * FROM quotas WHERE dedup_key = ?', (key,)).fetchone()
            if existing is not None:
                if (existing['task_id'], existing['account_id'], existing['day']) != (task_id, account_id, day):
                    _conflict('额度键已用于另一项预占')
                return True
            task = self._task(conn, task_id)
            self._account(conn, account_id)
            if task['account_id'] != account_id:
                _conflict('额度账号与任务账号不一致')
            count = conn.execute('SELECT COUNT(*) FROM quotas WHERE task_id = ? AND account_id = ? AND day = ?',
                                 (task_id, account_id, day)).fetchone()[0]
            if count >= limit:
                return False
            conn.execute('INSERT INTO quotas VALUES (?, ?, ?, ?, ?)', (key, task_id, account_id, day, utcnow()))
            return True

    def add_retraction(self, account_id, target, message_id: int, due_at: str) -> dict:
        value = self._retraction_input({'account_id': account_id, 'target': target, 'message_id': message_id, 'due_at': due_at})
        with self._transaction(write=True) as conn:
            return self._insert_retraction(conn, value)

    def due_retractions(self, now: str) -> list[dict]:
        now = _timestamp(now, 'now')
        with self._transaction() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM retractions WHERE status IN ('pending', 'failed') AND due_at <= ? ORDER BY due_at, id",
                (now,),
            ).fetchall()]

    def claim_retraction(self, id) -> bool:
        """A stale scan must not reclaim a completed or in-flight deletion."""
        with self._transaction(write=True) as conn:
            result = conn.execute("""UPDATE retractions SET status='deleting', reason='', finished_at=NULL
                WHERE id=? AND status IN ('pending', 'failed') AND due_at <= ?
                  AND EXISTS (SELECT 1 FROM accounts WHERE id=retractions.account_id AND enabled=1)""",
                                  (id, utcnow()))
            return result.rowcount == 1

    def finish_retraction(self, id, status, reason='') -> dict:
        status = _choice(status, 'status', RETRACTION_STATUSES)
        reason = _string(reason, 'reason', empty=True)
        with self._transaction(write=True) as conn:
            item = self._retraction(conn, id)
            if item['status'] in {'done', 'unknown'} or item['status'] == status:
                return item
            conn.execute('UPDATE retractions SET status = ?, reason = ?, finished_at = ? WHERE id = ?',
                         (status, reason, utcnow() if status in {'done', 'unknown', 'failed'} else None, id))
            return self._retraction(conn, id)

    def stats(self, day_start: str) -> dict:
        day_start = _timestamp(day_start, 'day_start')
        with self._transaction() as conn:
            tasks = conn.execute('SELECT COUNT(*) AS total, COALESCE(SUM(enabled), 0) AS enabled FROM tasks').fetchone()
            online = conn.execute("SELECT COUNT(*) FROM accounts WHERE enabled = 1 AND status = 'online'").fetchone()[0]
            runs = conn.execute(
                """SELECT COUNT(*) AS total, COALESCE(SUM(status = 'succeeded'), 0) AS success,
                   COALESCE(SUM(status IN ('failed', 'unknown')), 0) AS attention FROM runs WHERE created_at >= ?""",
                (day_start,),
            ).fetchone()
            return {'total_tasks': tasks['total'], 'enabled_tasks': tasks['enabled'], 'online_accounts': online,
                    'today_runs': runs['total'], 'success_runs': runs['success'], 'attention_runs': runs['attention']}
