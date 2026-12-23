"""Isolated system Python. No sys.path entries from current, candidate or their venv."""
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.backup_v3_live_restic import main


def release_tag():
    # Only read the symlink text, never open files under this target as root.
    link = os.readlink('/opt/tgm-v3/current')
    match = re.fullmatch(r'/opt/tgm-v3/releases/(3\.[0-9]+\.[0-9]+)', link)
    if not match:
        raise ValueError('current 目标异常')
    return 'tgm-v' + match[1]


if __name__ == '__main__':
    offline = sys.argv[1:] == ['--offline']
    raise SystemExit(main(offline=offline, tag='before-bootstrap' if offline else release_tag()))
