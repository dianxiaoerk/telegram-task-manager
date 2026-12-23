"""Run under the application uid, with the live data directory mounted read-only."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from task_manager.accounts.sessions import resolve_session
from task_manager.config import Settings
from task_manager.database import validate_database

ROOT = Path('/var/lib/tgm-v3-live')


def check(settings):
    root = settings.data_dir
    db = root / 'app.sqlite3'
    if not db.is_file() or db.is_symlink() or db.stat().st_uid != os.geteuid():
        raise ValueError('数据库不存在或权限异常')
    # After clean shutdown there may be no WAL sidecars on a read-only mount.
    mode = '?mode=ro' if (root / 'app.sqlite3-wal').exists() else '?mode=ro&immutable=1'
    with closing(sqlite3.connect(db.as_uri() + mode, uri=True)) as conn:
        if validate_database(conn) != 2 or conn.execute('SELECT mode FROM workspace').fetchall() != [('live',)]:
            raise ValueError('需人工处理数据迁移')
        conn.row_factory = sqlite3.Row
        for account in conn.execute('SELECT id, session_path FROM accounts'):
            path = resolve_session(root / 'sessions', dict(account))
            if path.stat().st_uid != os.geteuid() or not os.access(path, os.R_OK):
                raise ValueError('账号会话权限异常')
    bot = root / 'control-bot.session'
    if (bot.is_symlink() or bool(settings.control_bot_token) != bot.is_file()
            or (bot.is_file() and (not bot.stat().st_size or bot.stat().st_uid != os.geteuid()))):
        raise ValueError('管理 Bot 会话或配置已变化')


if __name__ == '__main__':
    settings = Settings.from_env(data_dir=ROOT, host='127.0.0.1', port=20228)
    check(settings)
    # Import only as the live user, without access to deployment credentials.
    import aiohttp, cryptg, cryptography, telethon
