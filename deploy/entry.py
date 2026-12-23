"""Installed at /usr/local/lib/tgm-v3/deploy/entry.py, invoked with python3.12 -I -B."""
import argparse
import os
from pathlib import Path
import pwd
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy.host import CLEAN, Deployment, Host, SHARED
from deploy.release import require
from deploy.source import GitHub


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--rollback', metavar='X.Y.Z')
    mode.add_argument('--bootstrap', action='store_true')
    mode.add_argument('--retry-failed', metavar='X.Y.Z', help='仅重试已核准且提交未变的失败版本')
    mode.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == 'tgm-deploy')
    lock = Path(os.environ.get('TGM_DEPLOY_LOCK', str(SHARED)))
    require(lock.is_absolute())
    os.environ.clear()
    os.environ.update(CLEAN)
    os.umask(0o022)
    os.chdir('/')
    token = Path('/etc/tgm-deploy/github.token')
    if token.exists():
        require(not token.is_symlink() and token.stat().st_mode & 0o007 == 0)
    source = GitHub(token.read_text().strip() if token.exists() else '')
    try:
        result = Deployment(source, Host(), lock=lock).run(
            dry=args.dry_run, rollback=args.rollback, bootstrap=args.bootstrap, retry=args.retry_failed)
        print(result or 'recovered')
    except BlockingIOError:
        print('已有部署或备份，留待下次执行')
    except Exception as error:
        print('发布中止，请人工核对版本、配置、权限、数据兼容性和服务状态。', type(error).__name__,
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
