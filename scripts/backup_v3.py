"""Create, verify, restore and explicitly upload V3 snapshots."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task_manager.backup import BackupError, create_snapshot, restore_snapshot, verify_snapshot
from task_manager.backup_crypto import encryption_key_from_env
from task_manager.r2 import R2Error, R2Client, config_from_env


def main(argv=None):
    parser = argparse.ArgumentParser(description='Telegram Task Manager 新版备份快照工具')
    subparsers = parser.add_subparsers(dest='command', required=True)

    snapshot_parser = subparsers.add_parser(
        'snapshot', help='停止服务后创建本地一致快照',
        description='请先停止服务。快照工具会独占实例锁，目标必须是源目录以外的新目录。',
    )
    snapshot_parser.add_argument('source_dir')
    snapshot_parser.add_argument('snapshot_dir')

    verify_parser = subparsers.add_parser('verify', help='验证清单、校验和、数据库结构和正式账号会话')
    verify_parser.add_argument('snapshot_dir')

    restore_parser = subparsers.add_parser('restore', help='恢复到快照目录以外的新目录')
    restore_parser.add_argument('snapshot_dir')
    restore_parser.add_argument('destination_dir')

    upload_parser = subparsers.add_parser('upload', help='客户端加密后显式上传已验证快照到 R2')
    upload_parser.add_argument('snapshot_dir')

    download_parser = subparsers.add_parser('download', help='下载并验证客户端加密的 R2 快照')
    download_parser.add_argument('backup_prefix')
    download_parser.add_argument('snapshot_dir')

    args = parser.parse_args(argv)
    try:
        if args.command == 'snapshot':
            result = create_snapshot(args.source_dir, args.snapshot_dir)
        elif args.command == 'verify':
            result = verify_snapshot(args.snapshot_dir)
        elif args.command == 'restore':
            result = restore_snapshot(args.snapshot_dir, args.destination_dir)
        elif args.command == 'upload':
            result = R2Client(config_from_env()).upload_snapshot(
                args.snapshot_dir, encryption_key=encryption_key_from_env(),
            )
        elif args.command == 'download':
            result = R2Client(config_from_env()).download_snapshot(
                args.backup_prefix, args.snapshot_dir, encryption_key=encryption_key_from_env(),
            )
    except (BackupError, R2Error) as error:
        print(f'备份操作失败：{error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
