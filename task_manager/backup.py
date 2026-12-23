"""Safe, local backup snapshots for the rebuilt runtime.

Stop the runtime first. Its instance lock covers both the SQLite backup and
the session tree. Only verified staging directories are published.
"""
from __future__ import annotations

import ctypes
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .accounts.sessions import resolve_session
from .database import validate_database


FORMAT_VERSION = 1
MANIFEST_NAME = 'manifest.json'
DATABASE_NAME = 'app.sqlite3'
LOCK_NAME = '.instance.lock'
DIRECTORY_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY


class BackupError(ValueError):
    """The snapshot is invalid, incomplete or unsafe to use."""


@contextmanager
def _parent_fd(root: Path, relative: Path, *, create=False):
    """Walk each component beneath root without following replaced parents."""
    directory = os.open(root, DIRECTORY_FLAGS)
    try:
        for component in relative.parts[:-1]:
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _open_regular(root: Path, relative: Path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with _parent_fd(root, relative) as directory:
            fd = os.open(relative.name, flags, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise BackupError('快照只能包含普通文件')
            yield stream
    except OSError as error:
        raise BackupError(f'无法安全读取备份文件 {relative}') from error


@contextmanager
def _output_file(root: Path, relative: Path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        with _parent_fd(root, relative, create=True) as directory:
            fd = os.open(relative.name, flags, 0o600, dir_fd=directory)
            with os.fdopen(fd, 'wb') as stream:
                yield stream
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
    except OSError as error:
        raise BackupError(f'无法安全写入备份文件 {relative}') from error


@dataclass(frozen=True)
class VerifiedSnapshot:
    root: Path
    manifest: dict
    manifest_bytes: bytes

    def check_files(self):
        expected = {entry['path'] for entry in self.manifest['files']}
        actual = {relative.as_posix() for relative in _regular_files(self.root)}
        if actual != expected | {MANIFEST_NAME}:
            raise BackupError('快照文件与 manifest 清单不一致')
        for entry in self.manifest['files']:
            if _file_entry(self.root, _safe_relative(entry['path'])) != entry:
                raise BackupError(f'快照校验失败：{entry["path"]}')

    def read_payload(self, entry: dict) -> bytes:
        payload = io.BytesIO()
        self.copy_payload(entry, payload)
        return payload.getvalue()

    def copy_payload(self, entry: dict, target):
        for block in self.iter_payload(entry):
            written = target.write(block)
            if written != len(block):
                raise BackupError(f'写入快照文件失败：{entry["path"]}')

    def iter_payload(self, entry: dict):
        digest = hashlib.sha256()
        size = 0
        relative = _safe_relative(entry['path'])
        with _open_regular(self.root, relative) as source:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(block)
                size += len(block)
                yield block
        if size != entry['size'] or digest.hexdigest() != entry['sha256']:
            raise BackupError(f'快照文件在校验后变化：{entry["path"]}')

    def checked_manifest(self) -> bytes:
        with _open_regular(self.root, Path(MANIFEST_NAME)) as stream:
            if stream.read(len(self.manifest_bytes) + 1) != self.manifest_bytes:
                raise BackupError('快照清单在校验后变化')
        return self.manifest_bytes


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _resolved_directory(path: str | Path, label: str) -> Path:
    try:
        value = Path(path).expanduser()
        if not stat.S_ISDIR(value.lstat().st_mode):
            raise BackupError(f'{label}必须是普通目录')
        return value.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise BackupError(f'{label}不存在或不可访问') from error


def _safe_relative(path: str) -> Path:
    if not isinstance(path, str) or not path or '\\' in path or not path.isprintable():
        raise BackupError('备份文件路径无效')
    relative = Path(path)
    if not relative.parts or relative.as_posix() != path or '..' in relative.parts:
        raise BackupError('备份文件路径不能越出快照目录')
    if path not in (DATABASE_NAME, 'control-bot.session') and (len(relative.parts) < 2 or relative.parts[0] != 'sessions'):
        raise BackupError('备份包含不支持的文件路径')
    return relative


def _file_entry(root: Path, relative: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    with _open_regular(root, relative) as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
            size += len(block)
    return {'path': relative.as_posix(), 'sha256': digest.hexdigest(), 'size': size}


def _fsync_directory(path: Path):
    descriptor = os.open(path, DIRECTORY_FLAGS)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _instance_lock(source: Path):
    """Use Runtime's lock file without truncating or unlinking it."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(source / LOCK_NAME, flags, 0o600)
    except OSError as error:
        raise BackupError('无法安全打开实例锁') from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise BackupError('实例锁必须是普通文件')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise BackupError('无法取得实例锁，请先停止服务并确认没有其他备份任务') from error
        yield fd
    finally:
        os.close(fd)


def _regular_files(root: Path):
    """Refuse partial walks, links and non-regular files, including FIFOs."""
    def fail(error):
        raise error

    try:
        for directory, children, files in os.walk(root, onerror=fail, followlinks=False):
            current = Path(directory)
            for name in children:
                if not stat.S_ISDIR((current / name).lstat().st_mode):
                    raise BackupError('快照目录不允许包含符号链接')
            for name in files:
                path = current / name
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise BackupError('快照只能包含普通文件')
                yield path.relative_to(root)
    except OSError as error:
        raise BackupError('无法完整读取备份目录') from error


def _copy_file(source: Path, destination: Path, relative: Path):
    with _open_regular(source, relative) as stream, _output_file(destination, relative) as target:
        shutil.copyfileobj(stream, target)


def _copy_session_files(source: Path, destination: Path) -> list[Path]:
    try:
        info = source.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(info.st_mode):
        raise BackupError('sessions 必须是普通目录')
    copied = []
    for path in _regular_files(source):
        relative = _safe_relative('sessions/' + path.as_posix())
        _copy_file(source.parent, destination, relative)
        copied.append(relative)
    return sorted(copied)


def _backup_database(source: Path, destination: Path) -> int:
    database = source / DATABASE_NAME
    try:
        info = database.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise BackupError('源数据库必须是非空普通文件')
        # A clean, stopped WAL database needs no new -wal/-shm files.
        # If a journal remains, let SQLite read committed pages normally.
        journals = False
        for suffix in ('-wal', '-shm', '-journal'):
            try:
                sidecar = (source / (DATABASE_NAME + suffix)).lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(sidecar.st_mode):
                raise BackupError('数据库配套文件必须是普通文件')
            journals = True
        uri = database.as_uri() + ('?mode=ro' if journals else '?mode=ro&immutable=1')
        target_path = destination / DATABASE_NAME
        target_path.touch(mode=0o600, exist_ok=False)
        with (
            closing(sqlite3.connect(uri, uri=True)) as original,
            closing(sqlite3.connect(target_path.as_uri() + '?mode=rw', uri=True)) as target,
        ):
            original.backup(target)
            return target.execute('PRAGMA user_version').fetchone()[0]
    except (OSError, sqlite3.Error) as error:
        raise BackupError('无法创建 SQLite 一致快照') from error


def _validate_workspace(snapshot: Path, schema_version: int):
    # Snapshots contain a standalone database. Never initialize, migrate, or
    # create WAL sidecars while verifying untrusted input.
    uri = (snapshot / DATABASE_NAME).as_uri() + '?mode=ro&immutable=1'
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            if validate_database(conn) != schema_version:
                raise BackupError('快照数据库版本与清单不一致')
            conn.row_factory = sqlite3.Row
            for account in conn.execute("SELECT id, mode, session_path FROM accounts WHERE mode='live'"):
                try:
                    resolve_session(snapshot / 'sessions', dict(account))
                except (ValueError, OSError, TypeError) as error:
                    raise BackupError('快照中的正式账号会话缺失或不安全') from error
    except BackupError:
        raise
    except (sqlite3.Error, ValueError) as error:
        raise BackupError('快照数据库版本、结构或完整性检查失败') from error


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise BackupError('快照清单含有重复字段')
    return obj


def _read_manifest(content: bytes) -> dict:
    try:
        data = json.loads(content.decode('utf-8'), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError) as error:
        raise BackupError('manifest.json 无效') from error
    if not isinstance(data, dict) or set(data) != {'format_version', 'schema_version', 'created_at', 'files'}:
        raise BackupError('快照清单字段无效')
    if type(data['format_version']) is not int or data['format_version'] != FORMAT_VERSION:
        raise BackupError('不支持的快照格式')
    if type(data['schema_version']) is not int or data['schema_version'] < 1:
        raise BackupError('快照数据库版本无效')
    try:
        created = datetime.fromisoformat(data['created_at'])
    except (TypeError, ValueError) as error:
        raise BackupError('快照生成时间无效') from error
    if created.tzinfo is None:
        raise BackupError('快照生成时间缺少时区')
    entries = data['files']
    if not isinstance(entries, list) or not entries:
        raise BackupError('快照文件清单无效')
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'path', 'sha256', 'size'}:
            raise BackupError('快照文件清单项无效')
        key = _safe_relative(entry['path']).as_posix()
        digest = entry['sha256']
        if key in seen or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise BackupError('快照文件清单存在重复或无效校验和')
        if type(entry['size']) is not int or entry['size'] <= 0:
            raise BackupError('快照文件为空或大小无效')
        seen.add(key)
    if DATABASE_NAME not in seen:
        raise BackupError('快照缺少 app.sqlite3')
    return data


def load_verified_snapshot(snapshot_dir: str | Path) -> VerifiedSnapshot:
    snapshot = _resolved_directory(snapshot_dir, '快照目录')
    with _open_regular(snapshot, Path(MANIFEST_NAME)) as stream:
        manifest_bytes = stream.read()
    manifest = _read_manifest(manifest_bytes)
    verified = VerifiedSnapshot(snapshot, manifest, manifest_bytes)
    verified.check_files()
    _validate_workspace(snapshot, manifest['schema_version'])
    verified.checked_manifest()
    return verified


def verify_snapshot(snapshot_dir: str | Path) -> dict:
    """Verify a snapshot and return its manifest without exposing file data."""
    return load_verified_snapshot(snapshot_dir).manifest


def _new_destination(source: Path, path: str | Path) -> Path:
    """Check existing ancestors before creating even the first missing parent."""
    try:
        target = Path(path).expanduser().absolute()
        ancestor = target
        while True:
            try:
                ancestor.lstat()
                break
            except FileNotFoundError:
                ancestor = ancestor.parent
        if ancestor == target:
            raise BackupError('目标已存在，不覆盖已有数据')
        parent = ancestor.resolve(strict=True)
        remaining = target.relative_to(ancestor)
        if not parent.is_dir() or '..' in remaining.parts:
            raise BackupError('目标路径无效')
        # samefile also catches differently cased names on macOS.
        if parent.samefile(source) or any(p.samefile(source) for p in parent.parents):
            raise BackupError('目标不能位于源目录内')
        return parent / remaining
    except (OSError, RuntimeError) as error:
        raise BackupError('无法安全访问目标路径') from error


def _publish(parent_fd: int, temporary: str, name: str):
    """Atomically reject even an empty directory created during verification."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename, exclusive = libc.renameatx_np, 0x4  # RENAME_EXCL
    elif hasattr(libc, 'renameat2'):
        rename, exclusive = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise BackupError('当前系统不支持防覆盖的目录发布')
    if rename(parent_fd, os.fsencode(temporary), parent_fd, os.fsencode(name), exclusive):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@contextmanager
def _staging(destination: Path):
    parent = destination.parent
    temporary = parent / f'.{destination.name}.tmp-{secrets.token_hex(8)}'
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(parent, DIRECTORY_FLAGS)
        try:
            os.mkdir(temporary.name, mode=0o700, dir_fd=fd)
            try:
                yield temporary
                _fsync_directory(temporary)
                _publish(fd, temporary.name, destination.name)
            except BaseException:
                shutil.rmtree(temporary.name, dir_fd=fd, ignore_errors=True)
                raise
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileExistsError as error:
        raise BackupError('目标已存在，不覆盖已有数据') from error
    except OSError as error:
        raise BackupError('无法读写备份或恢复目录') from error


def _finish_snapshot(temporary: Path, content: bytes) -> dict:
    with _output_file(temporary, Path(MANIFEST_NAME)) as stream:
        stream.write(content)
    verified = load_verified_snapshot(temporary)
    if verified.manifest_bytes != content:
        raise BackupError('写入的快照清单与原始清单不一致')
    return verified.manifest


def _copy_bot(source, destination, relative):
    path = source / relative
    for suffix in ('', '-wal', '-shm', '-journal'):
        item = Path(str(path) + suffix)
        if item.is_symlink() or (item.exists() and not item.is_file()):
            raise BackupError('管理 Bot 会话路径不安全')
    (destination / relative).touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as original, \
            closing(sqlite3.connect(destination / relative)) as copy:
        original.backup(copy)
        if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or not copy.execute(
                'SELECT 1 FROM sessions WHERE length(auth_key)>0').fetchone():
            raise BackupError('管理 Bot 会话无效')


def create_snapshot(source_dir: str | Path, snapshot_dir: str | Path) -> dict:
    """Copy a stopped workspace under its exclusive runtime lock."""
    source = _resolved_directory(source_dir, '源数据目录')
    destination = _new_destination(source, snapshot_dir)
    with _instance_lock(source) as lock_fd, _staging(destination) as temporary:
        schema_version = _backup_database(source, temporary)
        files = [Path(DATABASE_NAME)] + _copy_session_files(source / 'sessions', temporary)
        bot = Path('control-bot.session')
        if (source / bot).is_symlink() or (source / bot).exists():
            # Consolidate a stopped Bot session, including committed WAL pages.
            _copy_bot(source, temporary, bot)
            files.append(bot)
        manifest = {
            'format_version': FORMAT_VERSION,
            'created_at': _utcnow(),
            'schema_version': schema_version,
            'files': [_file_entry(temporary, relative) for relative in files],
        }
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        verified = _finish_snapshot(temporary, encoded)
        if not os.path.samestat(os.fstat(lock_fd), (source / LOCK_NAME).lstat()):
            raise BackupError('备份期间实例锁已被替换，请确认服务已停止后重试')
        return verified


def restore_snapshot(snapshot_dir: str | Path, destination_dir: str | Path) -> dict:
    """Stream into a private directory and verify it against the original manifest."""
    snapshot = load_verified_snapshot(snapshot_dir)
    destination = _new_destination(snapshot.root, destination_dir)
    with _staging(destination) as temporary:
        for entry in snapshot.manifest['files']:
            _copy_file(snapshot.root, temporary, _safe_relative(entry['path']))
        snapshot.check_files()
        return _finish_snapshot(temporary, snapshot.checked_manifest())
