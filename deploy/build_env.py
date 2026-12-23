"""Fixed systemd build job, separate uid with no application data or credentials."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path('/var/lib/tgm-v3-venvs')
LOCK = Path('/opt/tgm-v3/candidate/requirements-ubuntu.lock')


def main():
    if os.geteuid() == 0 or sys.version_info[:2] != (3, 12):
        raise RuntimeError('依赖构建需非特权用户与 Python 3.12')
    key = sha256(LOCK.read_bytes()).hexdigest()
    env = ROOT / key
    python = str(env / 'bin/python')
    ready = env / '.complete'
    clean = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'PIP_CONFIG_FILE': '/dev/null'}

    def run(*args):
        subprocess.run(args, cwd='/', env=clean, check=True)

    if not ready.exists():
        if env.exists():
            shutil.rmtree(env)
        run(sys.executable, '-I', '-m', 'venv', str(env))
        run(python, '-I', '-m', 'pip', '--isolated', 'install', '--no-cache-dir', '--require-hashes',
            '--only-binary=:all:', '--no-binary=pyaes', '-r', str(LOCK))
        ready.write_text(key)
    if ready.read_text() != key:
        raise RuntimeError('依赖环境不一致')
    run(python, '-I', '-m', 'pip', '--isolated', 'check')


if __name__ == '__main__':
    main()
