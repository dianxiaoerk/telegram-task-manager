"""Safe, local backup snapshots for the rebuilt runtime.

The snapshot format is deliberately independent of an object store. A caller
must quiesce the runtime before copying account session files. SQLite itself is
copied with the online backup API, so a WAL database is captured consistently.
Snapshots are immutable directories containing a manifest, app.sqlite3 and the
optional sessions tree. Restore never overwrites an existing destination.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


FORMAT_VERSION = 1
MANIFEST_NAME = 'manifest.json'
DATABASE_NAME = 'app.sqlite3'


class BackupError(ValueError):
    """The snapshot is invalid, incomplete or unsafe to use."""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _resolved_directory(path: str | Path, label: str) -> Path:
    value = Path(path).expanduser()
    if value.exists() and not value.is_dir():
        raise BackupError(f'{label}必须是目录')
    return value.resolve()


def _safe_relative(path: str) -> Path:
    if not isinstance(path, str) or not path or Path(path).is_absolute():
        raise BackupError('备份文件路径无效')
    relative = Path(path)
    if any(part in ('', '.', '..') for part in relative.parts):
        raise BackupError('备份文件路径不能越出快照目录')
    if relative.parts[0] not in {'app.sqlite3', 'sessions'}:
        raise BackupError('备份包含不支持的文件路径')
    return relative


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
                size += len(block)
    except OSError as error:
        raise BackupError(f'无法读取备份文件 {path.name}') from error
    return digest.hexdigest(), size


def _write_bytes(path: Path, data: bytes):
    try:
        with path.open('wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as error:
        raise BackupError('无法写入备份文件') from error


def _fsync_directory(path: Path):
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        raise BackupError('无法持久化备份目录') from error


def _copy_session_files(source: Path, destination: Path) -> list[Path]:
    if not source.exists():
        return []
    if not source.is_dir() or source.is_symlink():
        raise BackupError('sessions 必须是普通目录')
    copied = []
    for root, directories, files in os.walk(source, followlinks=False):
        root_path = Path(root)
        for name in directories:
            item = root_path / name
            if item.is_symlink():
                raise BackupError('sessions 不允许包含符号链接')
        for name in files:
            item = root_path / name
            if item.is_symlink() or not item.is_file():
                raise BackupError('sessions 只能包含普通文件')
            relative = Path('sessions') / item.relative_to(source)
            target = destination / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                shutil.copy2(item, target)
            except OSError as error:
                raise BackupError('无法复制 Telegram 会话文件') from error
            copied.append(relative)
    return copied


def _backup_database(source: Path, destination: Path):
    database = source / DATABASE_NAME
    if database.is_symlink() or not database.is_file():
        raise BackupError('源目录缺少普通文件 app.sqlite3')
    target = destination / DATABASE_NAME
    try:
        source_connection = sqlite3.connect(str(database), uri=False)
        target_connection = sqlite3.connect(str(target), uri=False)
        try:
            source_connection.backup(target_connection)
            target_connection.commit()
        finally:
            target_connection.close()
            source_connection.close()
    except (OSError, sqlite3.Error) as error:
        raise BackupError('无法创建 SQLite 一致快照') from error
    return target


def _read_manifest(snapshot: Path) -> dict:
    path = snapshot / MANIFEST_NAME
    if path.is_symlink() or not path.is_file():
        raise BackupError('快照缺少 manifest.json')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BackupError('manifest.json 无效') from error
    if not isinstance(data, dict) or data.get('format_version') != FORMAT_VERSION:
        raise BackupError('不支持的快照格式')
    entries = data.get('files')
    if not isinstance(entries, list) or not entries:
        raise BackupError('快照文件清单无效')
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'path', 'sha256', 'size'}:
            raise BackupError('快照文件清单项无效')
        relative = _safe_relative(entry['path'])
        key = relative.as_posix()
        if key in seen or not isinstance(entry['sha256'], str) or len(entry['sha256']) != 64:
            raise BackupError('快照文件清单存在重复或无效校验和')
        if type(entry['size']) is not int or entry['size'] < 0:
            raise BackupError('快照文件大小无效')
        seen.add(key)
    if DATABASE_NAME not in seen:
        raise BackupError('快照缺少 app.sqlite3')
    return data


def verify_snapshot(snapshot_dir: str | Path) -> dict:
    """Verify a snapshot and return its manifest without exposing file data."""
    snapshot = _resolved_directory(snapshot_dir, '快照目录')
    if not snapshot.is_dir():
        raise BackupError('快照目录不存在')
    manifest = _read_manifest(snapshot)
    expected = {entry['path'] for entry in manifest['files']}
    actual = set()
    for root, directories, files in os.walk(snapshot, followlinks=False):
        root_path = Path(root)
        for name in directories:
            if (root_path / name).is_symlink():
                raise BackupError('快照目录不允许包含符号链接')
        for name in files:
            item = root_path / name
            if item.is_symlink():
                raise BackupError('快照文件不允许是符号链接')
            relative = item.relative_to(snapshot).as_posix()
            if relative != MANIFEST_NAME:
                actual.add(relative)
    if actual != expected:
        raise BackupError('快照文件与 manifest 清单不一致')
    for entry in manifest['files']:
        path = snapshot / _safe_relative(entry['path'])
        digest, size = _hash_file(path)
        if digest != entry['sha256'] or size != entry['size']:
            raise BackupError(f'快照校验失败：{entry["path"]}')
    try:
        connection = sqlite3.connect(str(snapshot / DATABASE_NAME))
        result = connection.execute('PRAGMA integrity_check').fetchone()[0]
        connection.close()
    except sqlite3.Error as error:
        raise BackupError('快照数据库无法读取') from error
    if result != 'ok':
        raise BackupError('快照数据库完整性检查失败')
    return dict(manifest)


def create_snapshot(source_dir: str | Path, snapshot_dir: str | Path) -> dict:
    """Create an immutable snapshot in a new directory.

    The caller must stop runtime writes before this operation. The destination
    must not already exist, which prevents accidental replacement of a backup.
    """
    source = _resolved_directory(source_dir, '源数据目录')
    destination = Path(snapshot_dir).expanduser()
    if not source.is_dir():
        raise BackupError('源数据目录不存在')
    if destination.exists():
        raise BackupError('备份目标已存在，不覆盖已有快照')
    destination = destination.resolve()
    if destination == source or source in destination.parents:
        raise BackupError('备份目标不能位于源数据目录内')
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = destination.parent / f'.{destination.name}.tmp-{secrets.token_hex(8)}'
    temporary.mkdir(mode=0o700)
    try:
        database = _backup_database(source, temporary)
        files = [Path(DATABASE_NAME)] + _copy_session_files(source / 'sessions', temporary)
        entries = []
        for relative in files:
            digest, size = _hash_file(temporary / relative)
            entries.append({'path': relative.as_posix(), 'sha256': digest, 'size': size})
        try:
            connection = sqlite3.connect(str(database))
            schema_version = connection.execute('PRAGMA user_version').fetchone()[0]
            connection.close()
        except sqlite3.Error as error:
            raise BackupError('无法读取快照数据库版本') from error
        manifest = {
            'format_version': FORMAT_VERSION,
            'created_at': _utcnow(),
            'schema_version': schema_version,
            'files': entries,
        }
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        _write_bytes(temporary / MANIFEST_NAME, encoded)
        _fsync_directory(temporary)
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return verify_snapshot(destination)


def restore_snapshot(snapshot_dir: str | Path, destination_dir: str | Path) -> dict:
    """Restore a verified snapshot into a new data directory."""
    snapshot = _resolved_directory(snapshot_dir, '快照目录')
    manifest = verify_snapshot(snapshot)
    destination = Path(destination_dir).expanduser()
    if destination.exists():
        raise BackupError('恢复目标已存在，不覆盖现有数据')
    destination = destination.resolve()
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = destination.parent / f'.{destination.name}.tmp-{secrets.token_hex(8)}'
    temporary.mkdir(mode=0o700)
    try:
        for entry in manifest['files']:
            relative = _safe_relative(entry['path'])
            target = temporary / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                shutil.copy2(snapshot / relative, target)
            except OSError as error:
                raise BackupError('无法写入恢复目录') from error
        _write_bytes(temporary / MANIFEST_NAME, (snapshot / MANIFEST_NAME).read_bytes())
        _fsync_directory(temporary)
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return verify_snapshot(destination)
