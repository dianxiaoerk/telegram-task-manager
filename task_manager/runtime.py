"""One owner for the database, clients, worker and scheduler."""
from __future__ import annotations

import asyncio
import fcntl
import logging

from .accounts.connections import AccountConnections
from .auth import Auth
from .engine import Engine
from .gateway import FakeGateway, TelethonGateway
from .accounts.qr import QrManager
from .store import Store

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self, settings, gateway=None):
        self.settings = settings
        self.ai = None
        self.ai_testing = False
        if settings.mode == 'live' and settings.ai_base and settings.ai_model and settings.ai_key:
            from .packets.ai import AIProvider
            self.ai = AIProvider(settings.ai_base, settings.ai_model, settings.ai_key,
                                 settings.ai_timeout, settings.ai_vision)
        self.store = None
        self.gateway = gateway
        self.engine = None
        self.qr = None
        self.auth = None
        self.control_bot = None
        self.previews = {}
        self._lock_file = None
        self._ticker = None
        self._retractor = None
        self._control_bot_task = None
        self.connections = None
        self._close_task = None
        self.inflight = 0

    @property
    def draining(self):
        return bool(self.settings.drain_file and self.settings.drain_file.exists())

    def health(self):
        accounts = self.store.list_accounts()
        connected = all(a['status'] == 'online' and self.gateway.is_connected(a['id'])
                        for a in accounts if a['enabled'])
        bot = not self.settings.control_bot_token or bool(self.control_bot and self.control_bot.online)
        return dict(ready=connected and bot, draining=self.draining,
                    idle=not self.inflight and self.engine.idle and not self.qr.busy)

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
            self.store = Store(settings.data_dir / 'app.sqlite3', mode=settings.mode)
            if settings.mode == 'demo' and settings.seed_demo:
                from .demo import seed
                seed(self.store)
            if self.gateway is None:
                if settings.mode == 'demo':
                    self.gateway = FakeGateway(next_message_id=self.store.next_demo_message_id)
                else:
                    self.gateway = TelethonGateway(settings.api_id, settings.api_hash, settings.data_dir / 'sessions')
            self.connections = AccountConnections(self.store, self.gateway, settings.data_dir / 'sessions')
            self.engine = Engine(self.store, self.gateway, timezone=settings.timezone, ai=self.ai)
            self.engine.draining = lambda: self.draining
            if hasattr(self.gateway, 'event_handler'):
                self.gateway.event_handler = self.engine.handle_event
            self.qr = QrManager(self.store, self.gateway, settings.data_dir / 'sessions', mode=settings.mode)
            self.auth = Auth(settings)
            self.qr.owner_valid = self.auth.is_active
            for account in self.store.list_accounts():
                self.store.set_account_status(account['id'], 'offline')
            # Reserve early events durably while the remaining clients connect.
            await self.engine.start(paused=True)
            await asyncio.gather(*(self.sync_account(a['id']) for a in self.store.list_accounts() if a['enabled']))
            self.engine.resume()
            self._ticker = asyncio.create_task(self._loop(), name='scheduler')
            self._retractor = asyncio.create_task(self._retract_loop(), name='retractions')
            if settings.mode == 'live' and settings.control_bot_token and settings.control_bot_admin_id:
                from .control_bot import ControlBot
                self.control_bot = ControlBot(self)
                self._control_bot_task = asyncio.create_task(self.control_bot.run(), name='control-bot')
        except BaseException:
            await self.close()
            raise

    async def sync_account(self, account_id):
        await self.connections.sync(account_id)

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
            if self.engine:
                self.engine.stop_accepting()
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
        background = [task for task in (self._ticker, self._retractor, self._control_bot_task) if task]
        for task in background:
            task.cancel()
        if self.engine:
            background.append(asyncio.create_task(self.engine.close(), name='stop-execution'))
        if background:
            results = await asyncio.gather(*background, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    log.error('Worker close failed: %s', type(result).__name__)
        self._ticker = self._retractor = self._control_bot_task = None
        try:
            for resource in (self.qr, self.gateway):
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
