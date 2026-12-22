"""Reconcile the current account binding with its owned gateway connection."""
import asyncio
import logging
from pathlib import Path
from weakref import WeakValueDictionary

from .binding import find_account, same_binding, same_revision
from .sessions import remove_session, session_name, validate_session_removal
from ..models import DomainError

log = logging.getLogger(__name__)


class AccountConnections:
    def __init__(self, store, gateway, session_dir: Path):
        self.store = store
        self.gateway = gateway
        self.session_dir = Path(session_dir)
        self._locks = WeakValueDictionary()

    def _current(self, expected):
        current = find_account(self.store, expected['id'])
        return current if same_binding(current, expected) else None

    async def _disconnect(self, expected, *, failed=False):
        account_id = expected['id']
        if not self._current(expected):
            return
        await self.gateway.disconnect(account_id)
        current = self._current(expected)
        if current:
            status = 'error' if failed and current['enabled'] else 'offline'
            self.store.set_account_status(account_id, status)

    async def sync(self, account_id):
        lock = self._locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            account = self.store.get_account(account_id)
            if not account['enabled']:
                await self._disconnect(account)
                return
            if self.gateway.is_connected(account_id):
                if account['status'] != 'online':
                    self.store.set_account_status(account_id, 'online')
                return
            self.store.set_account_status(account_id, 'connecting')
            try:
                async with asyncio.timeout(30):
                    await self.gateway.connect(account)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                # A later generation may have won while this connect was blocked.
                current = self._current(account)
                if current and not self.gateway.is_connected(account_id):
                    self.store.set_account_status(account_id, 'error' if current['enabled'] else 'offline')
                return
            except Exception as error:
                if self._current(account):
                    await self._disconnect(account, failed=True)
                    log.warning('Account connection stopped: %s', type(error).__name__)
                return
            current = self._current(account)
            if current is None:
                return
            if not current['enabled'] or not same_revision(current, account):
                await self._disconnect(account)
            else:
                self.store.set_account_status(account_id, 'online')

    async def delete(self, account_id, revision):
        lock = self._locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            account = self.store.get_account(account_id)
            self.store.assert_account_deletable(account_id, revision)
            remove_local_session = account['mode'] == 'live' or bool(account.get('session_path'))
            if remove_local_session:
                try:
                    relative = session_name(account)
                    validate_session_removal(self.session_dir, account)
                except (OSError, ValueError) as error:
                    raise DomainError('session_path_invalid', '无法安全检查本机账号会话，请先修复数据目录', 409) from error
                for other in self.store.list_accounts():
                    if other['id'] == account_id:
                        continue
                    try:
                        shared = session_name(other) == relative
                    except ValueError:
                        continue
                    if shared:
                        raise DomainError('session_in_use', '本机账号会话仍被另一个账号引用', 409)

            await self.gateway.disconnect(account_id)
            current = find_account(self.store, account_id)
            if not same_revision(current, account):
                if same_binding(current, account):
                    self.store.set_account_status(account_id, 'offline')
                raise DomainError('conflict', '账号已更新，请刷新后核对状态', 409)
            self.store.set_account_status(account_id, 'offline')
            self.store.delete_account(account_id, revision)
            if remove_local_session:
                try:
                    remove_session(self.session_dir, account)
                except (OSError, ValueError) as error:
                    log.error('Account session cleanup failed: %s', type(error).__name__)
                    raise DomainError('session_cleanup_failed',
                                      '账号已删除，但本机授权会话清理失败，请检查数据目录', 500) from error
