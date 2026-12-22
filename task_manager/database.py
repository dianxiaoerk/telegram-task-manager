"""Schema and integrity checks used by runtime startup and offline snapshots."""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 2

_V1 = (
    """CREATE TABLE schema_version (
        id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL
    )""",
    """CREATE TABLE accounts (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        status TEXT NOT NULL CHECK (status IN ('online', 'offline', 'connecting', 'error')),
        revision INTEGER NOT NULL CHECK (revision > 0),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        mode TEXT NOT NULL CHECK (mode IN ('demo', 'live')), session_path TEXT
    )""",
    """CREATE TABLE tasks (
        id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)), config TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK (revision > 0),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE runs (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
        task_id TEXT NOT NULL, task_name TEXT NOT NULL,
        account_id TEXT NOT NULL, account_name TEXT NOT NULL,
        target TEXT NOT NULL, kind TEXT NOT NULL,
        trigger TEXT NOT NULL CHECK (trigger IN ('manual', 'schedule', 'event')),
        status TEXT NOT NULL CHECK (status IN
            ('queued', 'running', 'submitted', 'succeeded', 'failed', 'cancelled', 'unknown')),
        reason TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
        task_revision INTEGER NOT NULL, account_revision INTEGER NOT NULL,
        snapshot TEXT NOT NULL, event TEXT, dedup_key TEXT NOT NULL UNIQUE
    )""",
    """CREATE TABLE events (
        account_id TEXT NOT NULL, target TEXT NOT NULL, message_id INTEGER NOT NULL,
        task_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
        PRIMARY KEY (account_id, target, message_id, task_id)
    )""",
    """CREATE TABLE actions (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
        step_index INTEGER NOT NULL CHECK (step_index >= 0),
        type TEXT NOT NULL CHECK (type IN ('send', 'wait', 'click')),
        status TEXT NOT NULL CHECK (status IN
            ('sending', 'submitted', 'succeeded', 'failed', 'cancelled', 'unknown')),
        created_at TEXT NOT NULL, finished_at TEXT, message_id INTEGER, reason TEXT NOT NULL,
        UNIQUE (run_id, step_index)
    )""",
    """CREATE TABLE quotas (
        dedup_key TEXT PRIMARY KEY, task_id TEXT NOT NULL, account_id TEXT NOT NULL,
        day TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE retractions (
        id TEXT PRIMARY KEY, account_id TEXT NOT NULL, target TEXT NOT NULL,
        message_id INTEGER NOT NULL CHECK (message_id > 0), due_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'deleting', 'failed', 'done', 'unknown')),
        reason TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT,
        UNIQUE (account_id, target, message_id)
    )""",
    'CREATE INDEX tasks_account ON tasks(account_id)',
    'CREATE INDEX runs_task_sequence ON runs(task_id, sequence)',
    'CREATE INDEX runs_status_sequence ON runs(status, sequence)',
    'CREATE INDEX quotas_scope ON quotas(task_id, account_id, day)',
    'CREATE INDEX retractions_due ON retractions(status, due_at)',
)

_V2 = (
    """CREATE TABLE workspace (
        id INTEGER PRIMARY KEY CHECK (id = 1), mode TEXT CHECK (mode IN ('demo', 'live')),
        last_demo_message INTEGER NOT NULL CHECK (last_demo_message >= 0)
    )""",
    # Keep the operation key after deletion so a delayed retry cannot restore a task.
    """CREATE TABLE task_creations (
        request_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE
    )""",
    """CREATE TABLE account_revisions (
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK (revision > 0)
    )""",
    'CREATE INDEX runs_account_status ON runs(account_id, status)',
)


def _account_mode(conn):
    modes = [row[0] for row in conn.execute('SELECT DISTINCT mode FROM accounts')]
    if len(modes) > 1:
        raise ValueError('数据库混有正式和演示账号，请分开恢复')
    return modes[0] if modes else None


def validate_database(conn: sqlite3.Connection) -> int:
    """Read-only. Never recreate a missing ledger, even when SQLite is intact."""
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version not in (1, SCHEMA_VERSION):
        raise ValueError('数据库版本不受支持，请使用匹配的程序版本')
    # This application owns the DDL. Check the constraints and unique keys too.
    schema = {name: ' '.join(sql.split()) for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type IN ('table', 'index') AND sql IS NOT NULL")}
    for statement in _V1 + (_V2 if version == 2 else ()):
        name = statement.split()[2]
        if schema.get(name) != ' '.join(statement.split()):
            raise ValueError(f'数据库结构不完整或不匹配，缺失或异常的对象为 {name}')
    row = conn.execute('SELECT version FROM schema_version WHERE id = 1').fetchone()
    if not row or row[0] != version:
        raise ValueError('数据库版本记录不一致')
    if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or conn.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('数据库完整性检查失败')
    mode = _account_mode(conn)
    if version == 2:
        row = conn.execute('SELECT mode FROM workspace WHERE id = 1').fetchone()
        if not row or (mode and mode != row[0]):
            raise ValueError('工作区模式记录缺失或与账号不符')
    return version


def bind_mode(conn: sqlite3.Connection, mode: str):
    current = conn.execute('SELECT mode FROM workspace WHERE id = 1').fetchone()[0]
    if mode not in ('demo', 'live') or current and current != mode:
        raise ValueError('数据目录运行模式不匹配，演示与正式环境需要独立目录')
    if not current:
        conn.execute('UPDATE workspace SET mode = ? WHERE id = 1', (mode,))


def initialize_database(conn: sqlite3.Connection, *, fresh: bool, mode: str | None):
    """Called inside the opening write transaction. A failed binding rolls back migration."""
    if fresh:
        for statement in _V1:
            conn.execute(statement)
        conn.execute('INSERT INTO schema_version VALUES (1, 1)')
        version = 1
    else:
        version = validate_database(conn)
    if version == 1:
        for statement in _V2:
            conn.execute(statement)
        conn.execute("""INSERT INTO workspace SELECT 1, ?, MAX(
            COALESCE((SELECT MAX(message_id) FROM actions), 0),
            COALESCE((SELECT MAX(message_id) FROM retractions), 0))""", (_account_mode(conn),))
        conn.execute('INSERT INTO account_revisions SELECT id, revision FROM accounts')
        conn.execute('UPDATE schema_version SET version = ? WHERE id = 1', (SCHEMA_VERSION,))
        conn.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
    if mode is not None:
        bind_mode(conn, mode)
