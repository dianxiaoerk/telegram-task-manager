"""Single-host deployment. Invoke through the flock wrapper installed by systemd."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen

from .release import LOCK, number, require
from .source import GitHub

ROOT = Path('/opt/tgm-v3-test')
APP = ROOT / 'app'
VERSIONS = ROOT / 'versions'
BACKUPS = Path('/var/backups/tgm-v3')
DATA = Path('/var/lib/tgm-v3-live')
SERVICE = 'tgm-v3-live.service'


def health():
    with urlopen('http://127.0.0.1:20228/api/health', timeout=3) as response:
        return json.load(response)


def stage(version, sha, source):
    files = source.fetch(version, sha)
    require(files[LOCK] == (APP / LOCK).read_bytes(), '依赖变更需要先更新虚拟环境')
    VERSIONS.mkdir(exist_ok=True)
    target = VERSIONS / version
    with tempfile.TemporaryDirectory(dir=VERSIONS) as tmp:
        candidate = Path(tmp) / 'app'
        for name, content in files.items():
            path = candidate / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        if target.exists():
            require(target != APP.resolve())
            shutil.rmtree(target)
        candidate.rename(target)
    return target


def backup():
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    path = BACKUPS / f'live-{time.time_ns()}.tar'
    subprocess.run(['systemctl', 'stop', SERVICE], check=True)
    try:
        with path.open('xb') as out:
            subprocess.run(['tar', '-C', str(DATA), '-cf', '-', '.'], stdout=out, check=True)
            out.flush()
            os.fsync(out.fileno())
        subprocess.run(['tar', '-tf', path, './app.sqlite3', './control-bot.session'],
                       check=True, stdout=subprocess.DEVNULL)
    except BaseException:
        subprocess.run(['systemctl', 'start', SERVICE], check=True)
        raise


def switch(target):
    link = ROOT / 'app.next'
    link.unlink(missing_ok=True)
    link.symlink_to(target)
    link.replace(APP)
    subprocess.run(['systemctl', 'restart', SERVICE], check=True, timeout=120)
    record = target / 'task_manager/build.json'
    expected = json.loads(record.read_bytes()) if record.exists() else dict(commit='local')
    for _ in range(45):
        try:
            state = health()
            if (state['ready'] and state['mode'] == 'live' and state['status'] == 'ok'
                    and all(state[k] == v for k, v in expected.items())):
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(2)
    raise RuntimeError('服务未就绪')


def activate(target):
    old = APP.resolve(strict=True)
    require(APP.is_symlink() and target.is_dir())
    if old == target:
        return
    state = health()
    require(state['ready'] and state['idle'], '等待服务就绪且空闲')
    backup()
    try:
        switch(target)
    except BaseException:
        switch(old)
        raise
    for directory in (VERSIONS, BACKUPS):
        items = directory.glob('live-*.tar') if directory == BACKUPS else directory.iterdir()
        for path in sorted(items, key=lambda p: p.stat().st_mtime, reverse=True)[5:]:
            if path not in (target, old):
                shutil.rmtree(path) if path.is_dir() else path.unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--rollback')
    options = parser.parse_args()
    os.umask(0o022)
    if options.rollback:
        if options.rollback != 'initial':
            number(options.rollback)
        target = VERSIONS / options.rollback
    else:
        source = GitHub('')
        latest = source.request('releases/latest')['tag_name']
        if APP.resolve().name == latest.removeprefix('v'):
            return
        version, sha = source.head()
        require(latest == 'v' + version)
        target = stage(version, sha, source)
    os.umask(0o077)
    activate(target)
    print('已切换并通过健康检查', target.name)


if __name__ == '__main__':
    main()
