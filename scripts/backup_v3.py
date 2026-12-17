"""Create, verify, restore and explicitly upload V3 snapshots."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task_manager.backup import BackupError, create_snapshot, restore_snapshot, verify_snapshot
from task_manager.r2 import R2Error, R2Client, config_from_env


def main(argv=None):
    parser = argparse.ArgumentParser(description='Telegram Task Manager 新版备份快照工具')
    subparsers = parser.add_subparsers(dest='command', required=True)

    snapshot_parser = subparsers.add_parser('snapshot', help='创建新的本地一致快照')
    snapshot_parser.add_argument('source_dir')
    snapshot_parser.add_argument('snapshot_dir')

    verify_parser = subparsers.add_parser('verify', help='验证快照清单、校验和与 SQLite 完整性')
    verify_parser.add_argument('snapshot_dir')

    restore_parser = subparsers.add_parser('restore', help='恢复到不存在的新目录')
    restore_parser.add_argument('snapshot_dir')
    restore_parser.add_argument('destination_dir')

    upload_parser = subparsers.add_parser('upload', help='显式上传已验证快照到 R2')
    upload_parser.add_argument('snapshot_dir')

    args = parser.parse_args(argv)
    try:
        if args.command == 'snapshot':
            result = create_snapshot(args.source_dir, args.snapshot_dir)
        elif args.command == 'verify':
            result = verify_snapshot(args.snapshot_dir)
        elif args.command == 'restore':
            result = restore_snapshot(args.snapshot_dir, args.destination_dir)
        elif args.command == 'upload':
            result = R2Client(config_from_env()).upload_snapshot(args.snapshot_dir)
    except (BackupError, R2Error) as error:
        print(f'备份操作失败：{error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
