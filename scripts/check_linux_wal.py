"""Linux mount proof. Use ONLY with a new empty writable directory and its read-only bind."""
import errno
import fcntl
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from unittest.mock import patch

from deploy.check import check
from task_manager.config import Settings
from task_manager.database import initialize_database, validate_database

DB = 'app.sqlite3'


def writer(root):
    lock = (root / '.instance.lock').open('a+')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    conn = sqlite3.connect(root / DB, isolation_level=None)
    if conn.execute('PRAGMA user_version').fetchone() == (0,):
        initialize_database(conn, fresh=True, mode='live')
    assert conn.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
    conn.execute('PRAGMA wal_autocheckpoint=0')
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    print('ready', flush=True)
    for command in sys.stdin:
        command = command.strip()
        if command == 'crash':
            os._exit(17)
        if command == 'close':
            conn.close()
            return
        if command == 'write':
            conn.execute('UPDATE workspace SET last_demo_message=last_demo_message+1')
        elif command in ('live', 'demo'):
            conn.execute('UPDATE workspace SET mode=?', (command,))
        elif command == 'invalid':
            conn.execute('PRAGMA user_version=99')
        else:
            raise ValueError(command)
        print('committed', flush=True)


def rejected(settings, reason):
    try:
        check(settings)
    except ValueError as error:
        assert reason in str(error), str(error)
    else:
        raise AssertionError('unsafe workspace accepted')


def exercise(writable, readonly):
    assert platform.system() == 'Linux' and os.geteuid() != 0 and __debug__
    assert writable.samefile(readonly) and not list(writable.iterdir())
    assert os.statvfs(readonly).f_flag & os.ST_RDONLY
    try:
        (readonly / 'probe').touch()
    except OSError as error:
        assert error.errno == errno.EROFS
    else:
        raise AssertionError('reader mount is writable')
    print(platform.machine(), platform.python_version(), 'SQLite', sqlite3.sqlite_version,
          'uid', os.geteuid(), 'reader EROFS', flush=True)
    settings = Settings(data_dir=readonly, mode='live')

    def command(value):
        print(value, file=process.stdin, flush=True)
        assert process.stdout.readline().strip() == 'committed'

    def snapshot(conn):
        assert conn.in_transaction
        before = conn.execute('SELECT last_demo_message FROM workspace').fetchone()[0]
        assert before == index
        # Force a commit between the first SELECT and all integrity/binding checks.
        command('write')
        version = validate_database(conn)
        assert conn.execute('SELECT last_demo_message FROM workspace').fetchone()[0] == before
        return version

    for exit_mode in ('close', 'crash'):
        with subprocess.Popen([sys.executable, '-B', '-m', 'scripts.check_linux_wal', 'writer', str(writable)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
            try:
                assert process.stdout.readline().strip() == 'ready'
                command('demo')
                rejected(settings, '迁移')
                command('live')
                check(settings)
                if exit_mode == 'close':
                    with patch('deploy.check.validate_database', side_effect=snapshot):
                        for index in range(25):
                            check(settings)
                else:
                    command('invalid')
                    rejected(settings, '数据库版本')
                print(exit_mode, file=process.stdin, flush=True)
                assert process.wait(timeout=10) == (0 if exit_mode == 'close' else 17)
            finally:
                if process.poll() is None:
                    process.kill()
        if exit_mode == 'close':
            check(settings)
            print('live WAL, 25 concurrent commits, consistent reads and clean shutdown passed')
        else:
            wal = writable / (DB + '-wal')
            shm = writable / (DB + '-shm')
            assert wal.stat().st_size > 0 and shm.is_file()
            rejected(settings, '停机')
            shm.unlink()
            rejected(settings, '停机')
            with (writable / '.instance.lock').open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                rejected(settings, '活动数据库')
            print('incompatible WAL, crash residue and missing SHM rejected')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    if sys.argv[1] == 'writer':
        writer(Path(sys.argv[2]))
    else:
        exercise(*map(Path, sys.argv[1:]))
