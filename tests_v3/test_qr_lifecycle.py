"""QR lifecycle regressions using temporary SQLite data and a virtual Telegram SDK."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from task_manager.gateway import TelethonGateway
from task_manager.qr import QrManager
from task_manager.store import Store
from tests_v3.test_gateway import TelethonHarness, VirtualClient


class QrLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / 'app.sqlite3')
        self.addCleanup(self.store.close)
        self.harness = TelethonHarness()
        self.gateway = TelethonGateway(1, 'virtual', root / 'sessions', event_handler=self.ignore_event)
        self.enterContext(patch.object(self.gateway, '_telethon', return_value=self.harness.module))
        self.addAsyncCleanup(self.gateway.close)
        self.manager = QrManager(self.store, self.gateway, root / 'sessions', mode='live')
        self.addAsyncCleanup(self.manager.close)

    async def ignore_event(self, account_id, event):
        pass

    async def test_same_owner_replacement_before_waiter_starts_releases_both_requests(self):
        # Queue both requests before the first login.wait task gets a turn.
        first, second = [asyncio.create_task(self.manager.create('owner')) for _ in range(2)]
        try:
            _, pending = await asyncio.wait((first, second), timeout=1)
            self.assertFalse(pending, 'a replaced QR request never returned')
            old, new = first.result(), second.result()
            self.assertEqual(old['status'], 'cancelled')
            self.assertNotIn('url', old)
            self.assertEqual(new['status'], 'waiting')
            self.assertIn('url', new)
            previous, current = self.harness.clients
            self.assertFalse(previous.session.path.parent.exists())
            self.assertTrue(current.login.started.is_set())
            self.assertTrue(current.connected)
        finally:
            for task in (first, second):
                task.cancel()
            await asyncio.gather(first, second, return_exceptions=True)

    async def assert_setup_expires(self):
        self.manager.LIFETIME = .04
        self.manager.MAX_ACTIVE_CHALLENGES = 1
        request = asyncio.create_task(self.manager.create('owner'))
        try:
            done, _ = await asyncio.wait([request], timeout=.5)
            self.assertTrue(done, 'initialization held the QR slot past its deadline')
            result = request.result()
            self.assertEqual(result['status'], 'expired')
            self.assertNotIn('url', result)
            client = self.harness.clients[0]
            self.assertEqual((client.disconnects, client.session.closes), (1, 1))
            self.assertFalse(client.session.path.parent.exists())
            self.assertFalse(self.store.list_accounts())
        finally:
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)

    async def test_connect_is_bounded_and_frees_capacity_without_polling(self):
        self.harness.plans.append({'connect_gate': asyncio.Event()})
        await self.assert_setup_expires()
        self.assertEqual((await self.manager.create('next'))['status'], 'waiting')

    async def test_qr_login_is_bounded_and_frees_capacity_without_polling(self):
        async def stalled_login(client):
            await asyncio.Event().wait()

        with patch.object(VirtualClient, 'qr_login', stalled_login):
            await self.assert_setup_expires()
        self.assertEqual((await self.manager.create('next'))['status'], 'waiting')

    def gate(self):
        release = asyncio.Event()
        self.addCleanup(release.set)
        return release

    async def scan(self, owner, **plan):
        self.harness.plans.append(dict(authorized=False, **plan))
        view = await self.manager.create(owner)
        client = self.harness.clients[-1]
        client.login.finish()
        return view['id'], client

    async def terminal(self, owner, challenge_id):
        async with asyncio.timeout(1):
            while (view := await self.manager.get(owner, challenge_id))['status'] == 'waiting':
                await asyncio.sleep(0)
            return view

    async def test_failed_client_close_cannot_disconnect_or_delete_new_login(self):
        release = self.gate()
        old, first = await self.scan('old', handler_error=True, disconnect_gate=release)
        self.assertEqual((await self.terminal('old', old))['status'], 'error')
        async with asyncio.timeout(1):
            while not first.disconnects:
                await asyncio.sleep(0)
        self.store.delete_account('tg_123', 1)
        await self.gateway.disconnect('tg_123')
        new, second = await self.scan('new')
        self.assertEqual((await self.terminal('new', new))['status'], 'connected')
        expected = self.store.get_account('tg_123')
        self.assertEqual(expected['session_path'], str(second.session.path))
        release.set()
        await self.manager.cancel('old', old)
        self.assertTrue(self.gateway.is_connected('tg_123'))
        self.assertEqual(self.store.list_accounts(), [expected])
        self.assertTrue(second.session.path.exists())
        self.assertFalse(first.session.path.parent.exists())

    async def test_rollback_rechecks_binding_after_gateway_disconnect(self):
        release = self.gate()
        # Adoption succeeded, but the status write failed. The gateway now
        # owns the client and blocks in disconnect while the row is replaced.
        with patch.object(self.store, 'set_account_status', side_effect=OSError('synthetic write failure')):
            challenge, client = await self.scan('owner', disconnect_gate=release)
            async with asyncio.timeout(1):
                while not client.disconnects:
                    await asyncio.sleep(0)
        self.store.delete_account('tg_123', 1)
        replacement = self.store.create_account('replacement', mode='live', account_id='tg_123',
                                                session_path=str(client.session.path))
        release.set()
        await self.manager.cancel('owner', challenge)
        self.assertEqual(self.store.list_accounts(), [replacement])
        self.assertTrue(client.session.path.exists())

    async def test_rollback_must_not_use_a_new_revision_after_disconnect(self):
        release = self.gate()
        with patch.object(self.store, 'set_account_status', side_effect=OSError('synthetic write failure')):
            challenge, client = await self.scan('owner', disconnect_gate=release)
            async with asyncio.timeout(1):
                while not client.disconnects:
                    await asyncio.sleep(0)
        changed = self.store.update_account('tg_123', 1, {'name': 'edited'})
        release.set()
        await self.manager.cancel('owner', challenge)
        self.assertEqual(self.store.list_accounts(), [changed])
        self.assertTrue(client.session.path.exists())

    async def assert_stale_adoption_rejected(self, change):
        entered, release = asyncio.Event(), self.gate()
        adopt = self.gateway._adopt_client

        async def delayed_adopt(account, client, *, guard):
            entered.set()
            await release.wait()
            await adopt(account, client, guard=guard)

        with patch.object(self.gateway, '_adopt_client', delayed_adopt):
            challenge, client = await self.scan('owner')
            await asyncio.wait_for(entered.wait(), 1)
            expected = change()
            release.set()
            result = await self.terminal('owner', challenge)
        self.assertIn(result['status'], ('cancelled', 'error'))
        await self.manager.cancel('owner', challenge)
        self.assertNotIn('account_id', result)
        self.assertFalse(self.gateway.is_connected('tg_123'))
        self.assertFalse(client.handlers)
        self.assertEqual((client.disconnects, client.session.closes), (1, 1))
        self.assertEqual(self.store.list_accounts(), [expected])
        self.assertEqual(client.session.path.exists(), expected['session_path'] == str(client.session.path))

    async def test_adoption_rejects_replaced_binding_with_same_revision(self):
        def replace():
            self.store.delete_account('tg_123', 1)
            return self.store.create_account('replacement', mode='live', account_id='tg_123',
                                             session_path=str(self.manager.session_dir / 'new.session'))

        await self.assert_stale_adoption_rejected(replace)

    async def test_adoption_rejects_disabled_account(self):
        await self.assert_stale_adoption_rejected(
            lambda: self.store.update_account('tg_123', 1, {'enabled': False}))

    async def test_adoption_rejects_edited_account_even_if_still_enabled(self):
        await self.assert_stale_adoption_rejected(
            lambda: self.store.update_account('tg_123', 1, {'name': 'edited'}))
