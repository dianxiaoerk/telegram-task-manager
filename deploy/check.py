"""Run under the application uid, with the live data directory mounted read-only."""
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import sqlite3
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from task_manager.accounts.sessions import resolve_session
from task_manager.config import Settings
from task_manager.database import validate_database

ROOT = Path('/var/lib/tgm-v3-live')


def owned_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise ValueError('工作区文件类型或权限异常')


@contextmanager
def read_snapshot(root):
    db = root / 'app.sqlite3'
    owned_file(db.lstat())
    lock = root / '.instance.lock'
    with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
        identity = os.fstat(handle.fileno())
        owned_file(identity)
        try:
            # A shared lock prevents the application's exclusive startup lock
            # until the last read on a clean, stopped workspace completes.
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            active = False
        except BlockingIOError:
            active = True
        sidecars = set()
        for suffix in ('wal', 'shm', 'journal'):
            try:
                info = (root / f'app.sqlite3-{suffix}').lstat()
            except FileNotFoundError:
                continue
            owned_file(info)
            sidecars.add(suffix)
        if active:
            if sidecars != {'wal', 'shm'}:
                raise ValueError('活动数据库缺少有效 WAL 或 SHM，请人工检查')
            mode = '?mode=ro'
        else:
            if sidecars:
                raise ValueError('停机后仍有日志或共享内存，请先人工核对恢复')
            mode = '?mode=ro&immutable=1'
        with closing(sqlite3.connect(db.as_uri() + mode, uri=True)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
            if active and conn.execute('PRAGMA journal_mode').fetchone() != ('wal',):
                raise ValueError('活动数据库必须使用 WAL')
            yield conn
        if not os.path.samestat(identity, lock.lstat()):
            raise ValueError('预检期间实例锁被替换')
        if active:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise ValueError('预检期间实例退出')


def check(settings):
    root = settings.data_dir
    with read_snapshot(root) as conn:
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
