"""Back up the isolated live V3 workspace to the existing encrypted R2 repo."""
from __future__ import annotations

from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from task_manager.accounts.sessions import resolve_session
from task_manager.backup import _instance_lock, create_snapshot


HOST = 'oci-phoenix-arm'
TAG = 'tgm-v3-live'
SERVICE = 'tgm-v3-live.service'
DATA_DIR = Path('/var/lib/tgm-v3-live')
STATE_DIR = Path('/var/lib/tgm-v3-live-backup')
REPOSITORY_SUFFIX = '/abc1-phoenix'


def _run(command, runner):
    try:
        return runner(command, check=True, text=True,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'{Path(command[0]).name} failed with exit status {error.returncode}') from None


def _restic(arguments, runner):
    return _run(['/usr/bin/restic', '-o', 's3.region=auto', *arguments], runner)


def _stage(data_dir, scratch, snapshot, runner, offline=False):
    # Freeze only for the filesystem copy. SQLite recovery and all network
    # operations run after the live process resumes.
    workspace = scratch / 'workspace'
    if offline:
        with _instance_lock(data_dir):
            shutil.copytree(data_dir, workspace, symlinks=True)
    else:
        _run(['/usr/bin/systemctl', 'is-active', '--quiet', SERVICE], runner)
        try:
            _run(['/usr/bin/systemctl', 'freeze', SERVICE], runner)
            shutil.copytree(data_dir, workspace, symlinks=True)
        finally:
            _run(['/usr/bin/systemctl', 'thaw', SERVICE], runner)
    if any(path.is_symlink() for path in workspace.rglob('*')):
        raise ValueError('Unexpected symlink in live workspace')

    # A QR request can have a temporary login.session before an account is
    # bound. Only include committed bindings, consolidating their SQLite WAL.
    sessions = workspace / 'sessions'
    originals = scratch / 'sessions'
    if sessions.exists():
        sessions.rename(originals)
    with closing(sqlite3.connect(workspace / 'app.sqlite3')) as database:
        if database.execute('SELECT mode FROM workspace WHERE id=1').fetchone() != ('live',):
            raise ValueError('Expected a live workspace')
        database.row_factory = sqlite3.Row
        for account in database.execute('SELECT id, session_path FROM accounts'):
            source = resolve_session(originals, dict(account))
            target = sessions / source.relative_to(originals)
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
                if (copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]
                        or not copy.execute('SELECT 1 FROM sessions WHERE length(auth_key)>0').fetchone()):
                    raise ValueError('Invalid Telegram session in snapshot')
    create_snapshot(workspace, snapshot)


def backup(*, runner=subprocess.run, data_dir=DATA_DIR, state_dir=STATE_DIR, offline=False, tag=None):
    repository = os.environ.get('RESTIC_REPOSITORY', '')
    endpoint = urlsplit(repository.removeprefix('s3:'))
    if (not repository.startswith('s3:') or endpoint.scheme != 'https'
            or not (endpoint.hostname or '').endswith('.r2.cloudflarestorage.com')
            or not endpoint.path.rstrip('/').endswith(REPOSITORY_SUFFIX)):
        raise ValueError('RESTIC_REPOSITORY is not the approved ABC1 R2 repository')
    for name in ('RESTIC_PASSWORD', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'):
        if not os.environ.get(name):
            raise ValueError(f'{name} is required')
    data_dir = Path(data_dir)
    if data_dir.is_symlink() or not (data_dir / 'app.sqlite3').is_file():
        raise ValueError('live V3 database is missing')

    state_dir = Path(state_dir)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_dir.chmod(0o700)
    with (state_dir / 'backup.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        snapshot = state_dir / 'snapshot'
        if snapshot.exists():
            # Left by a previous interrupted upload. This path is reserved
            # for verified local staging under the exclusive backup lock.
            shutil.rmtree(snapshot)
        scope = ['--host', HOST, '--tag', TAG]
        try:
            with tempfile.TemporaryDirectory() as scratch:
                _stage(data_dir, Path(scratch), snapshot, runner, offline)
            version = ['--tag', tag] if tag else []
            result = _restic(['backup', '--json', *scope, *version, str(snapshot)], runner)
        finally:
            if snapshot.exists():
                shutil.rmtree(snapshot)

        summaries = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        summary = next((item for item in reversed(summaries)
                        if item.get('message_type') == 'summary'), None)
        if summary is None or not summary.get('snapshot_id'):
            raise RuntimeError('restic did not return a backup snapshot ID')

        # Check the stored snapshot by ID before applying retention.
        listed = _restic(['snapshots', '--json', *scope, summary['snapshot_id']], runner)
        entries = json.loads(listed.stdout)
        if not any(item['id'].startswith(summary['snapshot_id']) and str(snapshot) in item['paths']
                   and (not tag or tag in item['tags']) for item in entries):
            raise RuntimeError('restic snapshot readback failed')

        # The existing repository job takes care of repository-wide pruning.
        _restic(['forget', *scope, '--path', str(snapshot), '--keep-daily', '7',
                 '--keep-weekly', '4', '--keep-monthly', '6'], runner)
        return {'snapshot_id': summary['snapshot_id'], 'host': HOST, 'tag': TAG}


def main(*, offline=False, tag=None):
    os.umask(0o077)

    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        print(json.dumps(backup(offline=offline, tag=tag), sort_keys=True))
    except Exception as error:
        print(f'V3 live backup failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    # Direct maintenance calls also serialize with both applications.
    # The installed snapshot unit is called with the outer lock already held.
    with open(os.getenv('TGM_DEPLOY_LOCK', '/run/lock/oci-app-deploy.lock'), 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        raise SystemExit(main())
