"""Concurrency, edit and overload checks at the execution boundary."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import patch

from task_manager.engine import Engine
from task_manager.models import DomainError
from tests_v3.test_engine import EngineCase


class DispatchTests(EngineCase):
    async def test_wait_holds_its_target_only_and_the_next_target_job_keeps_order(self):
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway, concurrency=1)
        await self.engine.start()
        waiting = self.task(steps=[dict(type='wait', seconds=60), dict(type='send', text='ignore')])
        same = self.task(steps=[dict(type='send', text='second')])
        other = self.task(target='999', steps=[dict(type='send', text='other')])
        first = await self.engine.enqueue(waiting['id'], 1, 'wait', 'manual')
        next_run = await self.engine.enqueue(same['id'], 1, 'same', 'manual')
        last = await self.engine.enqueue(other['id'], 1, 'other', 'manual')
        async with asyncio.timeout(.7):
            self.assertEqual((await self.settle(last['id']))['status'], 'submitted')
        self.assertEqual(self.store.get_run(next_run['id'])['status'], 'queued')
        self.assertEqual([call['text'] for call in self.gateway.calls], ['other'])
        await self.engine.cancel(first['id'])
        self.assertEqual((await self.settle(next_run['id']))['status'], 'submitted')
        self.assertEqual([call['text'] for call in self.gateway.calls], ['other', 'second'])

    async def test_capacity_is_bounded_and_does_not_consume_unaccepted_manual_keys(self):
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway, max_pending=2)
        await self.engine.start()
        task = self.task(steps=[dict(type='wait', seconds=60), dict(type='send', text='never')])
        first = await self.engine.enqueue(task['id'], 1, 'first', 'manual')
        second = await self.engine.enqueue(task['id'], 1, 'second', 'manual')
        retry = await self.engine.enqueue(task['id'], 1, 'first', 'manual')
        self.assertEqual(retry['id'], first['id'])
        with self.assertRaises(DomainError) as error:
            await self.engine.enqueue(task['id'], 1, 'third', 'manual')
        self.assertEqual(error.exception.code, 'queue_full')
        self.assertEqual(len(self.store.list_runs()), 2)
        await self.engine.cancel(second['id'])
        third = await self.engine.enqueue(task['id'], 1, 'third', 'manual')
        self.assertEqual(third['status'], 'queued')
        await self.engine.close()
        self.assertEqual({r['status'] for r in self.store.list_runs()}, {'cancelled'})

    async def test_event_overload_visible_and_no_late_submission(self):
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway, max_pending=1)
        await self.engine.start()
        task = self.task(kind='monitor', steps=[dict(type='wait', seconds=60), dict(type='send', text='never')])
        first, = await self.engine.handle_event(self.account['id'], dict(target=task['target'], message_id=1))
        second, = await self.engine.handle_event(self.account['id'], dict(target=task['target'], message_id=2))
        self.assertEqual(second['status'], 'cancelled')
        self.assertIn('队列', second['reason'])
        await self.engine.cancel(first['id'])
        duplicate, = await self.engine.handle_event(self.account['id'], dict(target=task['target'], message_id=2))
        self.assertEqual(duplicate['id'], second['id'])
        self.assertEqual(self.gateway.calls, [])

    async def test_edited_message_no_longer_matches_during_wait(self):
        task = self.task(kind='monitor', match={'include': ['活动'], 'exclude': ['结束']},
                         steps=[dict(type='wait', seconds=.03), dict(type='click', text='领取')])
        event = dict(target=task['target'], message_id=51, text='活动开始', buttons=['领取'], sender='1001')
        run, = await self.engine.handle_event(self.account['id'], event)
        await asyncio.sleep(0)
        await self.engine.handle_event(self.account['id'], dict(event, text='活动结束', edited=True))
        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(self.store.get_run(run['id'])['event']['text'], '活动结束')

    async def test_edited_queued_reply_survives_restart_without_sending_or_using_quota(self):
        task = self.task(kind='reply', steps=[], match={'include': ['你好']},
                         reply={'text': '旧回复', 'daily_limit': 3, 'retract_after': None})
        event = dict(target=task['target'], message_id=52, text='你好', buttons=[],
                     sender='1001', edited=False)
        self.engine._queue.paused = True
        run, = await self.engine.handle_event(self.account['id'], event)

        edited = dict(event, text='已撤回的内容', edited=True)
        await self.engine.handle_event(self.account['id'], edited)
        self.assertEqual(self.store.get_run(run['id'])['event']['text'], '已撤回的内容')

        # Drop paused in-memory work to simulate process memory being lost.
        self.engine.stop_accepting()
        self.engine._queue.entries.clear()
        self.engine._queue._targets.clear()
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()

        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(self.store._conn.execute('SELECT COUNT(*) FROM quotas').fetchone()[0], 0)

    async def test_event_edit_storage_failure_cancels_pending_work(self):
        task = self.task(kind='reply', steps=[], match={'include': ['你好']},
                         reply={'text': '旧回复', 'daily_limit': 3, 'retract_after': None})
        event = dict(target=task['target'], message_id=53, text='你好', buttons=[],
                     sender='1001', edited=False)
        self.engine._queue.paused = True
        run, = await self.engine.handle_event(self.account['id'], event)

        def fail_write(*args, **kwargs):
            raise OSError('synthetic full disk')

        self.store.update_pending_event = fail_write
        await self.engine.handle_event(self.account['id'], dict(event, text='已结束', edited=True))

        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(self.store._conn.execute('SELECT COUNT(*) FROM quotas').fetchone()[0], 0)

    async def test_event_must_have_a_unique_real_button_at_submission(self):
        task = self.task(kind='monitor', steps=[dict(type='click', text='领取')])
        for number, buttons in enumerate(([], ['领取', '领取']), start=1):
            event = dict(target=task['target'], message_id=number, text='活动开始', buttons=buttons)
            run, = await self.engine.handle_event(self.account['id'], event)
            self.assertEqual((await self.settle(run['id']))['status'], 'failed')
        self.assertEqual(self.gateway.calls, [])

    async def test_edit_during_rpc_preparation_preserves_known_non_submission(self):
        task = self.task(kind='monitor', match={'exclude': ['过期']})
        event = dict(target=task['target'], message_id=5, text='开始', buttons=[])
        original = self.gateway._before_action
        async def edit(account_id):
            await self.engine.handle_event(account_id, dict(event, edited=True, text='过期'))
            await original(account_id)
        with patch.object(self.gateway, '_before_action', side_effect=edit):
            run, = await self.engine.handle_event(self.account['id'], event)
            self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.store.list_actions(run['id'])[0]['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])

    async def test_tick_uses_local_day_and_repeated_minute_is_one_reservation(self):
        task = self.task(schedule={'time': '01:30', 'timezone': 'America/New_York'})
        self.store._conn.execute("UPDATE tasks SET updated_at='2026-01-01T00:00:00Z' WHERE id=?", (task['id'],))
        for hour in (5, 6):
            await self.engine.tick(datetime(2026, 11, 1, hour, 30, tzinfo=timezone.utc))
        run, = self.store.list_runs()
        self.assertEqual(run['dedup_key'], 'sign:' + task['id'] + ':2026-11-01')
        self.assertEqual((await self.settle(run['id']))['status'], 'submitted')
        self.assertEqual(len(self.gateway.calls), 1)

    def test_reply_quota_day_uses_the_configured_workspace_timezone(self):
        engine = Engine(self.store, self.gateway, timezone='Pacific/Kiritimati')
        instant = datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc)
        self.assertEqual(engine._quota_day(instant), '2026-01-02')
