"""Single pull transaction. Runs as tgm-deploy, never imports a release."""
from contextlib import contextmanager
import fcntl
import grp
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

from .release import LOCK, digest, encode, number, require, verify_files

ROOT = Path('/opt/tgm-v3')
SHARED = Path('/run/lock/oci-app-deploy.lock')
LIVE = 'tgm-v3-live.service'
BUILD = 'tgm-v3-build.service'
CHECK = 'tgm-v3-check.service'
BACKUP = 'tgm-v3-snapshot.service'
OFFLINE = 'tgm-v3-offline.service'
CLEAN = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/nonexistent'}
CONTRACT = ('config.py', 'database.py', 'accounts/sessions.py', 'backup.py')


def shared_owner(info):
    require(info.st_uid == 0 and info.st_gid == grp.getgrnam('oci-app-deploy').gr_gid
            and stat.S_IMODE(info.st_mode) == 0o660, '共享锁需要 root:oci-app-deploy 0660')


@contextmanager
def exclusive(path):
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        shared_owner(info)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(info, os.lstat(path)), '共享锁已被替换')
        yield
    finally:
        os.close(fd)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def link(path, target):
    tmp = path.with_name('.new-' + path.name)
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, path)
    sync_dir(path.parent)


def systemctl(action, unit):
    require((action, unit) in {('stop', LIVE), ('start', LIVE), ('start', BUILD), ('start', CHECK),
                               ('start', BACKUP), ('start', OFFLINE), ('is-active', LIVE)})
    subprocess.run(['/usr/bin/systemctl', '--no-ask-password', action, unit], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=CLEAN, cwd='/')


def get(path):
    connection = HTTPConnection('127.0.0.1', 20228, timeout=5)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        require(response.status == 200)
        return response.read(32 * 1024 * 1024)
    finally:
        connection.close()


def notify(event, version):
    # Trusted scheduler collects only these fixed fields from stdout/journald.
    payload = json.dumps(dict(application='telegram-task-manager', event=event, version=version))
    print(payload, flush=True)
    # Optional local relay. Never block a recovery or execute a notification command.
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as relay:
            relay.setblocking(False)
            relay.sendto(payload.encode(), '/run/tgm-notify/events.sock')
    except FileNotFoundError:
        pass
    except OSError:
        print('本机通知转发不可用，请核对部署日志', file=sys.stderr)


class Host:
    def __init__(self, root=ROOT):
        self.root = root

    def prepare(self, path, files):
        require(sys.version_info[:2] == (3, 12) and platform.system() == 'Linux'
                and platform.machine() in ('aarch64', 'arm64'), '需要 Linux ARM64 和 Python 3.12')
        for name in CONTRACT:
            require(files['task_manager/' + name] == (Path(__file__).resolve().parents[1]
                    / 'task_manager' / name).read_bytes(), '兼容性约定有变，需人工升级')
        link(self.root / 'candidate', path)
        systemctl('start', BUILD)
        systemctl('start', CHECK)

    def backup(self):
        systemctl('start', BACKUP)

    def offline_backup(self):
        systemctl('start', OFFLINE)

    def stop(self):
        systemctl('stop', LIVE)

    def start(self):
        systemctl('start', LIVE)

    def wait(self, version, record, *, draining=False, seconds=120):
        deadline = time.monotonic() + seconds
        while True:
            try:
                systemctl('is-active', LIVE)
                report = json.loads(get('/api/health'))
                require(report['mode'] == 'live' and report['status'] == 'ok' and report['ready'] is True)
                require(report['version'] == version and report['commit'] == record['commit'])
                require(report['draining'] is draining and (not draining or report['idle'] is True))
                for name, expected in record['files'].items():
                    if name.startswith('web/dist/'):
                        path = name.removeprefix('web/dist')
                        require(digest(get(path)) == expected)
                        if path == '/index.html':
                            for bookmark in ('/', '/tasks/bookmark?mode=edit', '/runs/bookmark', '/settings'):
                                require(digest(get(bookmark)) == expected)
                return
            except (ValueError, OSError, KeyError, subprocess.SubprocessError):
                if time.monotonic() >= deadline:
                    raise RuntimeError('版本、会话、静态资源或排空验收失败') from None
                time.sleep(2)


class Deployment:
    def __init__(self, source, host, *, root=ROOT, lock=SHARED, report=notify):
        self.source, self.host, self.root, self.lock, self.report = source, host, root, lock, report
        self.releases = root / 'releases'
        self.current = root / 'current'
        self.drain = root / 'drain'
        self.state_file = root / 'state.json'

    def save(self):
        path = self.root / '.state.tmp'
        with path.open('wb') as stream:
            stream.write(encode(self.state))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, self.state_file)
        sync_dir(self.root)

    def path(self, version):
        number(version)
        return self.releases / version

    def stage(self, version, sha, files):
        verify_files(files, version, sha)
        path = self.path(version)
        record = dict(commit=sha, files={k: digest(v) for k, v in files.items()})
        if path.exists():
            require(self.state['known'].get(version) == record)
            self.read(version)
            return
        tmp = Path(tempfile.mkdtemp(dir=self.releases))
        try:
            tmp.chmod(0o755)
            for name, data in files.items():
                target = tmp / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            (tmp / 'venv').symlink_to('/var/lib/tgm-v3-venvs/' + digest(files[LOCK]))
            tmp.rename(path)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp)
        self.state['known'][version] = record
        self.save()

    def read(self, version):
        path = self.path(version)
        require(path.is_dir() and not path.is_symlink())
        record = self.state['known'][version]
        files = {}
        for item in path.rglob('*'):
            if item == path / 'venv':
                continue
            require(not item.is_symlink())
            if not item.is_dir():
                name = item.relative_to(path).as_posix()
                require(name in record['files'] and item.is_file())
                files[name] = item.read_bytes()
        require({k: digest(v) for k, v in files.items()} == record['files'])
        require(os.readlink(path / 'venv') == '/var/lib/tgm-v3-venvs/' + digest(files[LOCK]))
        verify_files(files, version, record['commit'])
        return files

    def accept(self, version, draining=False):
        self.host.wait(version, self.state['known'][version], draining=draining)

    def rollback_pending(self):
        pending = self.state['pending']
        old, target = pending['old'], pending['target']
        if target not in self.state['failed']:
            self.state['failed'].append(target)
        self.save()
        self.drain.touch()
        self.host.stop()
        if old:
            self.read(old)
            link(self.current, self.path(old))
            self.host.start()
            try:
                self.accept(old, True)
                self.host.backup()
            finally:
                # Never strand the restored service in maintenance if R2 is down.
                self.drain.unlink(missing_ok=True)
            self.accept(old)
        else:
            self.current.unlink(missing_ok=True)
            self.drain.unlink(missing_ok=True)
        self.state.pop('pending')
        self.save()
        self.report('rolled_back' if old else 'bootstrap_failed', target)

    def prune(self):
        self.state['good'] = self.state['good'][:6]
        for version in list(self.state['known']):
            if version not in self.state['good']:
                path = self.path(version)
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                del self.state['known'][version]
        self.save()

    def run(self, *, dry=False, rollback=None, bootstrap=False, retry=None):
        version = None
        with exclusive(self.lock):
            try:
                self.state = (json.loads(self.state_file.read_bytes()) if self.state_file.exists()
                              else dict(known={}, good=[], failed=[], highest=None))
                state = self.state
                if retry is not None:
                    number(retry)
                    require(not (dry or rollback or bootstrap) and retry in state['failed']
                            and retry in state['known'] and 'pending' not in state, '无可重试的失败记录')
                if 'pending' in state:
                    require(not dry, '发现未完成切换，请先恢复')
                    self.rollback_pending()
                    return
                if not dry:
                    self.drain.unlink(missing_ok=True)
                old = next(iter(state['good']), None)
                if old:
                    require(self.current.is_symlink() and self.current.readlink() == self.path(old))
                    self.read(old)
                else:
                    require((dry or bootstrap or retry) and not os.path.lexists(self.current), '首发需人工接管')
                if rollback:
                    number(rollback)
                    require(rollback in state['good'][1:], '回退版本不在已验收集合')
                    version = rollback
                    files = self.read(version)
                else:
                    target = self.source.head()
                    if not target:
                        return 'skip'
                    version, sha = target
                    if retry is not None:
                        require(version == retry and state['known'][version]['commit'] == sha,
                                '失败版本已不是同一主线提交')
                    if ((version in state['failed'] and retry is None)
                            or (state['highest'] and number(version) <= number(state['highest']))):
                        return 'skip'
                    files = self.source.fetch(version, sha)
                if dry:
                    return 'verified'
                if not rollback:
                    self.stage(version, sha, files)
                self.host.prepare(self.path(version), files)
                if old:
                    self.accept(old)
                self.drain.touch()
                try:
                    if old:
                        self.accept(old, True)
                        self.host.backup()
                        self.accept(old, True)
                    else:
                        self.host.offline_backup()
                    if not rollback and self.source.head() != target:
                        return 'stale'
                    state['pending'] = dict(old=old, target=version)
                    self.save()
                    try:
                        self.host.stop()
                        link(self.current, self.path(version))
                        self.host.start()
                        self.accept(version, True)
                        self.host.backup()
                        self.drain.unlink()
                        self.accept(version)
                    except Exception:
                        self.drain.touch()
                        self.rollback_pending()
                        raise
                    state['good'] = [version] + [v for v in state['good'] if v != version]
                    if not rollback:
                        state['highest'] = version
                    if retry is not None:
                        state['failed'].remove(retry)
                    state.pop('pending')
                    self.save()
                finally:
                    if 'pending' not in state:
                        self.drain.unlink(missing_ok=True)
                self.prune()
                self.report('manual_rollback' if rollback else 'deployed', version)
                return 'deployed'
            except Exception:
                if not dry:
                    self.report('failed', version or 'unknown')
                raise
