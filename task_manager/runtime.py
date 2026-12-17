"""One owner for the database, clients, worker and scheduler."""
from __future__ import annotations

import asyncio
import fcntl
import logging
from pathlib import Path

from .auth import Auth
from .engine import Engine
from .gateway import FakeGateway, TelethonGateway
from .models import DomainError
from .qr import QrManager
from .store import Store

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self, settings, gateway=None):
        self.settings = settings
        self.store = None
        self.gateway = gateway
        self.engine = None
        self.qr = None
        self.auth = None
        self.previews = {}
        self._lock_file = None
        self._ticker = None
        self._retractor = None
        self._account_locks = {}
        self._close_task = None

    async def start(self):
        if self.store is not None:
            return
        settings = self.settings
        settings.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock_file = (settings.data_dir / '.instance.lock').open('a+')
        try:
            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self._lock_file.close()
            self._lock_file = None
            raise RuntimeError('该数据目录已有运行实例') from error
        try:
            self.store = Store(settings.data_dir / 'app.sqlite3')
            if settings.mode == 'demo' and settings.seed_demo:
                from .demo import seed
                seed(self.store)
            if self.gateway is None:
                self.gateway = FakeGateway() if settings.mode == 'demo' else TelethonGateway(
                    settings.api_id, settings.api_hash, settings.data_dir / 'sessions')
            self.engine = Engine(self.store, self.gateway)
            if hasattr(self.gateway, 'event_handler'):
                self.gateway.event_handler = self.engine.handle_event
            self.qr = QrManager(self.store, self.gateway, settings.data_dir / 'sessions', mode=settings.mode)
            self.auth = Auth(settings)
            self.qr.owner_valid = self.auth.is_active
            for account in self.store.list_accounts():
                self.store.set_account_status(account['id'], 'offline')
            # Connection failures are isolated per account; they never rewrite a snapshot.
            await asyncio.gather(*(self.sync_account(a['id']) for a in self.store.list_accounts() if a['enabled']))
            await self.engine.start()
            self._ticker = asyncio.create_task(self._loop(), name='scheduler')
            self._retractor = asyncio.create_task(self._retract_loop(), name='retractions')
        except BaseException:
            await self.close()
            raise

    async def sync_account(self, account_id):
        lock = self._account_locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            account = self.store.get_account(account_id)
            if not account['enabled']:
                await self.gateway.disconnect(account_id)
                self.store.set_account_status(account_id, 'offline')
                return
            if self.gateway.is_connected(account_id):
                self.store.set_account_status(account_id, 'online')
                return
            self.store.set_account_status(account_id, 'connecting')
            try:
                await asyncio.wait_for(self.gateway.connect(account), timeout=30)
                current = self.store.get_account(account_id)
                if not current['enabled'] or current['revision'] != account['revision']:
                    await self.gateway.disconnect(account_id)
                    self.store.set_account_status(account_id, 'offline')
                else:
                    self.store.set_account_status(account_id, 'online')
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                current = self.store.get_account(account_id)
                self.store.set_account_status(account_id, 'offline' if not current['enabled'] else 'error')
            except Exception as error:
                await self.gateway.disconnect(account_id)
                self.store.set_account_status(account_id, 'error')
                log.warning('Account connection stopped: %s', type(error).__name__)

    async def _loop(self):
        try:
            while True:
                try:
                    for account in self.store.list_accounts():
                        if account['status'] == 'online' and not self.gateway.is_connected(account['id']):
                            self.store.set_account_status(account['id'], 'offline')
                    await self.engine.tick()
                except Exception as error:
                    log.error('Scheduler tick failed: %s', type(error).__name__)
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            return

    async def _retract_loop(self):
        try:
            while True:
                try:
                    await self.engine.retract_due()
                except Exception as error:
                    log.error('Retraction worker failed: %s', type(error).__name__)
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            return

    async def close(self):
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close_all(), name='runtime-close')
        cancelled = False
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError:
                cancelled = True
        self._close_task.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _close_all(self):
        background = [task for task in (self._ticker, self._retractor) if task]
        for task in background:
            task.cancel()
        if background:
            await asyncio.gather(*background, return_exceptions=True)
        self._ticker = self._retractor = None
        try:
            for resource in (self.engine, self.qr, self.gateway):
                if resource:
                    try:
                        await resource.close()
                    except (Exception, asyncio.CancelledError) as error:
                        log.error('Resource close failed: %s', type(error).__name__)
        finally:
            try:
                if self.store:
                    self.store.close()
                    self.store = None
            finally:
                if self._lock_file:
                    fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
                    self._lock_file.close()
                    self._lock_file = None
