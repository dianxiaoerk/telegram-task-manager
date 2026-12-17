"""Map account bindings to existing files inside this workspace only."""
from pathlib import Path
import re
import stat


def session_name(account: dict) -> Path:
    """V3 initially persisted absolute QR paths. Only reuse their local suffix."""
    value = account.get('session_path')
    if not value:
        account_id = str(account['id'])
        if not re.fullmatch(r'[A-Za-z0-9_-]+', account_id):
            raise ValueError('账号会话编号无效')
        return Path(account_id + '.session')

    stored = Path(value)
    if '..' in stored.parts:
        raise ValueError('账号会话路径无效')
    if stored.is_absolute():
        if stored.parent.parent.name != 'sessions':
            raise ValueError('不是工作区管理的扫码会话')
        stored = Path(stored.parent.name) / stored.name
    if (len(stored.parts) != 2 or not re.fullmatch(r'qr-[A-Za-z0-9_-]+', stored.parent.name)
            or stored.name != 'login.session'):
        raise ValueError('不是工作区管理的扫码会话')
    return stored


def resolve_session(session_dir: Path, account: dict) -> Path:
    """Never open an old workspace or let Telethon recreate a missing session."""
    relative = session_name(account)
    path = session_dir / relative
    if (session_dir.is_symlink() or path.parent.is_symlink() or path.is_symlink()
            or not path.is_file() or path.stat().st_size == 0):
        raise ValueError('本工作区内的账号会话缺失或无效，请检查恢复数据')
    return path


def _session_files(session_dir: Path, account: dict):
    relative = session_name(account)
    root = Path(session_dir)
    try:
        root_info = root.lstat()
    except FileNotFoundError:
        return root, root, []
    if not stat.S_ISDIR(root_info.st_mode):
        raise ValueError('账号会话目录不是普通目录')

    parent = root / relative.parent
    if parent != root:
        try:
            parent_info = parent.lstat()
        except FileNotFoundError:
            return root, parent, []
        if not stat.S_ISDIR(parent_info.st_mode):
            raise ValueError('账号会话子目录不是普通目录')

    base = root / relative
    files = []
    for suffix in ('', '-wal', '-shm', '-journal'):
        path = Path(str(base) + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('账号会话文件不是普通文件')
        files.append(path)
    return root, parent, files


def validate_session_removal(session_dir: Path, account: dict):
    """Check that deletion will only touch the account's regular session files."""
    _session_files(session_dir, account)


def remove_session(session_dir: Path, account: dict):
    """Remove a disconnected account's SQLite session and its sidecars."""
    root, parent, files = _session_files(session_dir, account)
    for path in files:
        # Re-check each entry immediately before unlinking it. The runtime lock
        # excludes another application instance, and lstat prevents symlink use.
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError('账号会话文件不是普通文件')
        path.unlink()
    if parent != root:
        try:
            parent.rmdir()
        except OSError:
            # Preserve unrelated files that happen to share this QR directory.
            if parent.exists() and any(parent.iterdir()):
                return
            raise
