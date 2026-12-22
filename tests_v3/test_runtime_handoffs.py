"""Integration tests for startup recovery, connection replacement and shutdown."""
import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from task_manager.config import Settings
from task_manager.gateway import FakeGateway, GatewayUncertain
from task_manager.models import DomainError
from task_manager.runtime import Runtime
from task_manager.store import Store


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(data_dir=self.root, seed_demo=False)

    def runtime(self, gateway=None):
        rt = Runtime(self.settings, gateway)
        self.addAsyncCleanup(rt.close)
        return rt

    async def test_first_connected_account_can_receive_while_other_clients_start(self):
        release, received = asyncio.Event(), asyncio.Event()

        class EarlyEvents(FakeGateway):
            event_handler = None

            async def connect(self, account):
                if account['id'] == 'slow':
                    await release.wait()
                await super().connect(account)
                if account['id'] == 'fast':
                    await self.event_handler('fast', dict(target='777', message_id=1, text='early', buttons=[]))
                    received.set()

        with closing(Store(self.root / 'app.sqlite3')) as store:
            store.create_account('快', account_id='fast')
            store.create_account('慢', account_id='slow')
            task = store.create_task(dict(name='监听', account_id='fast', kind='monitor', target='777',
                                          steps=[dict(type='send', text='received')]))
        rt = self.runtime(EarlyEvents(0))
        startup = asyncio.create_task(rt.start())
        try:
            await asyncio.wait_for(received.wait(), 1)
        finally:
            release.set()
            await startup
        await rt.engine.handle_event('fast', dict(target='777', message_id=2, text='late', buttons=[]))
        async with asyncio.timeout(2):
            while any(r['status'] in ('queued', 'running') for r in rt.store.list_runs()):
                await asyncio.sleep(.01)
        runs = rt.store.list_runs(task_id=task['id'])
        self.assertEqual([r['event']['message_id'] for r in runs], [2, 1])
        self.assertEqual(len(rt.gateway.calls), 2)

    async def test_failed_old_connection_cannot_disconnect_or_mark_a_replacement_offline(self):
        entered, release = asyncio.Event(), asyncio.Event()
        rt = self.runtime(FakeGateway(0))
        await rt.start()
        first = rt.store.create_account('初次绑定', account_id='one')
        connect = rt.gateway.connect

        async def failing(account):
            entered.set()
            await release.wait()
            raise OSError('stale connection')

        rt.gateway.connect = failing
        old = asyncio.create_task(rt.sync_account(first['id']))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            rt.store.delete_account('one', 1)
            replacement = rt.store.create_account('新绑定', account_id='one')
            await connect(replacement)
            rt.store.set_account_status('one', 'online')
        finally:
            release.set()
            await old
        self.assertTrue(rt.gateway.is_connected('one'))
        self.assertEqual(rt.store.get_account('one')['status'], 'online')

    async def test_demo_replies_do_not_reuse_retracted_message_ids_after_restart(self):
        async def send(rt, number):
            run, = await rt.engine.handle_event('one', dict(target='777', message_id=number, text='hi', buttons=[]))
            async with asyncio.timeout(1):
                while rt.store.get_run(run['id'])['status'] in ('queued', 'running'):
                    await asyncio.sleep(.01)
            await rt.engine.retract_due()
            return [call['message_id'] for call in rt.gateway.calls if call['type'] == 'delete']

        first = self.runtime()
        await first.start()
        first.store.create_account('账号', account_id='one')
        await first.sync_account('one')
        first.store.create_task(dict(name='回复', kind='reply', account_id='one', target='777',
                                     reply=dict(text='收到', daily_limit=2, retract_after=0)))
        before = await send(first, 100)
        await first.close()
        second = self.runtime()
        await second.start()
        after = await send(second, 101)
        self.assertEqual((len(before), len(after)), (1, 1))
        self.assertNotEqual(before, after)

    async def test_shutdown_rejects_intake_before_awaiting_inflight_retraction(self):
        rt = self.runtime(FakeGateway(0))
        await rt.start()
        entered, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        rt.store.create_account('账号', account_id='one')
        await rt.sync_account('one')
        task = rt.store.create_task(dict(name='监听', kind='monitor', account_id='one', target='777',
                                         steps=[dict(type='send', text='never')]))

        async def delayed_delete(*args):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as error:
                draining.set()
                await release.wait()
                raise GatewayUncertain() from error

        rt.gateway.delete = delayed_delete
        rt.store.add_retraction('one', '777', 88, '2000-01-01T00:00:00Z')
        await asyncio.wait_for(entered.wait(), 2)
        shutdown = asyncio.create_task(rt.close())
        try:
            await asyncio.wait_for(draining.wait(), 1)
            with self.assertRaises(DomainError):
                await rt.engine.enqueue(task['id'], 1, 'late', 'manual')
            self.assertEqual(await rt.engine.handle_event('one', dict(target='777', message_id=3)), [])
        finally:
            release.set()
            await asyncio.wait_for(shutdown, 2)
        self.assertEqual(rt.gateway.calls, [])
        with closing(Store(self.root / 'app.sqlite3')) as store:
            self.assertEqual(store._conn.execute('SELECT status FROM retractions').fetchone()[0], 'unknown')

    async def test_disabled_account_skips_retraction_even_if_disconnect_is_delayed(self):
        rt = self.runtime(FakeGateway(0))
        await rt.start()
        rt.store.create_account('账号', account_id='one')
        await rt.sync_account('one')
        rt.store.update_account('one', 1, {'enabled': False})
        rt.store.add_retraction('one', '777', 91, '2000-01-01T00:00:00Z')
        await rt.engine.retract_due()
        self.assertEqual(rt.gateway.calls, [])
        self.assertEqual(len(rt.store.due_retractions('2100-01-01T00:00:00Z')), 1)
