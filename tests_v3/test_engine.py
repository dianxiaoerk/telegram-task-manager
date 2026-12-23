import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from task_manager.engine import Engine
from task_manager.gateway import FakeGateway
from task_manager.models import DomainError
from task_manager.store import Store


class EngineCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'app.sqlite3')
        self.account = self.store.create_account('测试账号')
        self.gateway = FakeGateway(simulation_delay=0)
        await self.gateway.connect(self.account)
        self.store.set_account_status(self.account['id'], 'online')
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()

    async def asyncTearDown(self):
        await self.engine.close()
        await self.gateway.close()
        self.store.close()
        self.tmp.cleanup()

    def task(self, **changes):
        payload = dict(name='测试签到', kind='sign', account_id=self.account['id'],
                       target='@example_bot', enabled=True, schedule=None,
                       steps=[{'type': 'send', 'text': '/checkin'}])
        payload.update(changes)
        return self.store.create_task(payload)

    async def settle(self, run_id):
        for _ in range(200):
            run = self.store.get_run(run_id)
            if run['status'] not in ('queued', 'running'):
                return run
            await asyncio.sleep(.005)
        self.fail('执行未结束')


class EngineTests(EngineCase):
    async def test_drain_finishes_accepted_steps_but_refuses_new_runs(self):
        task = self.task(steps=[{'type': 'wait', 'seconds': .04}, {'type': 'send', 'text': 'finish'}])
        run = await self.engine.enqueue(task['id'], task['revision'], 'before', 'manual')
        await asyncio.sleep(.005)
        self.engine.draining = lambda: True
        self.assertFalse(self.engine.idle)
        with self.assertRaises(DomainError):
            await self.engine.enqueue(task['id'], task['revision'], 'during', 'manual')
        self.assertEqual((await self.settle(run['id']))['status'], 'submitted')
        self.assertEqual(self.gateway.calls[0]['text'], 'finish')
        await asyncio.sleep(0)
        self.assertTrue(self.engine.idle)

    async def test_each_random_sign_step_draws_and_records_one_send(self):
        choices = ['签到', '早上好']
        task = self.task(steps=[{'type': 'send', 'choices': choices},
                                {'type': 'wait', 'seconds': 0},
                                {'type': 'send', 'choices': choices}])
        with patch('task_manager.engine.random.choice', side_effect=['早上好', '早上好']) as choose:
            run = await self.engine.enqueue(task['id'], task['revision'], 'random', 'manual')
            self.assertEqual((await self.settle(run['id']))['status'], 'submitted')
        self.assertEqual([call.args[0] for call in choose.call_args_list], [choices, choices])
        self.assertEqual([call['text'] for call in self.gateway.calls], ['早上好', '早上好'])
        self.assertEqual([action['type'] for action in self.store.list_actions(run['id'])], ['send', 'wait', 'send'])

    async def test_random_messages_require_a_sign_task_and_distinct_fields(self):
        for kind, step in (
            ('monitor', {'type': 'send', 'choices': ['甲', '乙']}),
            ('sign', {'type': 'send', 'choices': ['甲']}),
            ('sign', {'type': 'send', 'choices': ['甲', '乙'], 'text': '固定消息'}),
            ('sign', {'type': 'send', 'choices': ['甲', '乙\n丙']}),
        ):
            with self.subTest(kind=kind, step=step), self.assertRaises(DomainError):
                self.task(kind=kind, steps=[step])

    async def test_confirmation_retry_is_one_run_one_send(self):
        task = self.task()
        a, b = await asyncio.gather(*(self.engine.enqueue(task['id'], task['revision'], 'same', 'manual') for _ in range(2)))
        self.assertEqual(a['id'], b['id'])
        self.assertEqual((await self.settle(a['id']))['status'], 'submitted')
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_disabled_during_wait_does_not_send(self):
        task = self.task(steps=[{'type': 'wait', 'seconds': .08}, {'type': 'send', 'text': 'never'}])
        run = await self.engine.enqueue(task['id'], task['revision'], 'disabled', 'manual')
        await asyncio.sleep(.02)
        self.store.update_task(task['id'], task['revision'], {'enabled': False})
        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])

    async def test_edit_during_wait_does_not_send_old_snapshot(self):
        task = self.task(steps=[{'type': 'wait', 'seconds': .08}, {'type': 'send', 'text': 'old'}])
        run = await self.engine.enqueue(task['id'], task['revision'], 'edited', 'manual')
        await asyncio.sleep(.02)
        self.store.update_task(task['id'], task['revision'], {'name': '新版'})
        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])

    async def test_duplicate_message_edit_is_not_second_reply(self):
        task = self.task(kind='reply', steps=[], match={'include': ['你好']},
                         reply={'text': '收到', 'daily_limit': 3, 'retract_after': None})
        event = dict(target=task['target'], message_id=42, text='你好', buttons=[], sender='1001', edited=False)
        first = await self.engine.handle_event(self.account['id'], event)
        await self.settle(first[0]['id'])
        second = await self.engine.handle_event(self.account['id'], dict(event, edited=True))
        self.assertEqual(first[0]['id'], second[0]['id'])
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_storage_failure_before_intent_prevents_send(self):
        task = self.task()
        def failure(*args, **kwargs):
            raise OSError('synthetic full disk')
        self.store.begin_action = failure
        run = await self.engine.enqueue(task['id'], task['revision'], 'disk', 'manual')
        self.assertEqual((await self.settle(run['id']))['status'], 'failed')
        self.assertEqual(self.gateway.calls, [])

    async def test_timeout_is_unknown_and_not_replayed(self):
        task = self.task()
        async def uncertain(*args, **kwargs):
            self.gateway.calls.append({'type': 'send'})
            raise TimeoutError('response lost')
        self.gateway.send = uncertain
        run = await self.engine.enqueue(task['id'], task['revision'], 'timeout', 'manual')
        self.assertEqual((await self.settle(run['id']))['status'], 'unknown')
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()
        await asyncio.sleep(.02)
        self.assertEqual(len(self.gateway.calls), 1)
        self.assertEqual(self.store.get_run(run['id'])['status'], 'unknown')

    async def test_offline_account_is_rejected(self):
        task = self.task()
        await self.gateway.disconnect(self.account['id'])
        with self.assertRaises(DomainError):
            await self.engine.enqueue(task['id'], task['revision'], 'offline', 'manual')

    async def test_cancel_wait_has_no_later_action(self):
        task = self.task(steps=[{'type': 'wait', 'seconds': .3}, {'type': 'send', 'text': 'never'}])
        run = await self.engine.enqueue(task['id'], task['revision'], 'cancel', 'manual')
        await asyncio.sleep(.02)
        await self.engine.cancel(run['id'])
        await asyncio.sleep(.02)
        self.assertEqual(self.store.get_run(run['id'])['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])

    async def test_same_message_overlapping_tasks_does_not_click_twice(self):
        first = self.task(kind='monitor', steps=[{'type': 'click', 'text': '领取'}], match={'include': ['红包']})
        self.task(name='重复规则', kind='monitor', steps=[{'type': 'click', 'text': '领取'}], match={'include': ['红包']})
        event = dict(target=first['target'], message_id=77, text='红包', buttons=['领取'], sender='1001')
        runs = await self.engine.handle_event(self.account['id'], event)
        await asyncio.sleep(.03)
        self.assertTrue(runs)
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_cancellation_while_rpc_is_in_flight_is_unknown(self):
        task = self.task()
        entered = asyncio.Event()
        async def blocked(*args, **kwargs):
            self.gateway.calls.append({'type': 'send'})
            entered.set()
            await asyncio.Event().wait()
        self.gateway.send = blocked
        run = await self.engine.enqueue(task['id'], task['revision'], 'inflight', 'manual')
        await entered.wait()
        await self.engine.cancel(run['id'])
        self.assertEqual(self.store.get_run(run['id'])['status'], 'unknown')
        self.assertEqual(self.store.list_actions(run['id'])[0]['status'], 'unknown')

    async def test_retraction_survives_task_deletion_and_engine_restart(self):
        task = self.task(kind='reply', steps=[], match={'include': ['你好']},
                         reply={'text': '收到', 'daily_limit': 3, 'retract_after': 0})
        event = dict(target=task['target'], message_id=78, text='你好', buttons=[], sender='1001')
        runs = await self.engine.handle_event(self.account['id'], event)
        await self.settle(runs[0]['id'])
        self.store.delete_task(task['id'], task['revision'])
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()
        await self.engine.retract_due()
        await self.engine.retract_due()
        self.assertEqual(len(self.gateway.calls), 2)

    async def test_scheduled_manual_confirmation_shares_daily_slot(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        task = self.task(schedule={'time': '08:30', 'timezone': 'Asia/Shanghai'})
        day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        manual = await self.engine.enqueue(task['id'], task['revision'], 'explicit', 'manual')
        scheduled = await self.engine.enqueue(task['id'], task['revision'], f"sign:{task['id']}:{day}", 'schedule')
        self.assertEqual(manual['id'], scheduled['id'])
        await self.settle(manual['id'])
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_disable_during_button_read_does_not_click(self):
        task = self.task(steps=[{'type': 'send', 'text': '/checkin'}, {'type': 'click', 'text': '签到'}])
        entered, release = asyncio.Event(), asyncio.Event()
        async def read(*args):
            entered.set()
            await release.wait()
            return 88
        self.gateway.find_button_message = read
        run = await self.engine.enqueue(task['id'], task['revision'], 'read-stop', 'manual')
        await entered.wait()
        self.store.update_task(task['id'], task['revision'], {'enabled': False})
        release.set()
        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual(len(self.gateway.calls), 1)
        self.assertEqual(self.gateway.calls[0]['type'], 'send')

    async def test_known_send_result_survives_one_completion_commit_failure(self):
        task = self.task(kind='reply', steps=[], reply={'text': '收到', 'daily_limit': 1, 'retract_after': 0})
        original = self.store.finish_action
        fail_once = True
        def flaky(*args, **kwargs):
            nonlocal fail_once
            if fail_once and args[1] == 'submitted':
                fail_once = False
                raise OSError('synthetic transient completion failure')
            return original(*args, **kwargs)
        self.store.finish_action = flaky
        runs = await self.engine.handle_event(self.account['id'], dict(target=task['target'], message_id=91, text='hello', buttons=[]))
        await self.settle(runs[0]['id'])
        actions = self.store.list_actions(runs[0]['id'])
        self.assertIsNotNone(actions[0]['message_id'])
        self.assertEqual(actions[0]['status'], 'submitted')
        self.assertEqual(len(self.store.due_retractions('2100-01-01T00:00:00Z')), 1)
        self.assertEqual(len(self.gateway.calls), 1)
        await self.engine.close()
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()
        await self.engine.retract_due()
        self.assertEqual(len(self.gateway.calls), 2)

    async def test_cancel_during_completion_retry_still_preserves_own_message(self):
        task = self.task(kind='reply', steps=[], reply={'text': '收到', 'daily_limit': 1, 'retract_after': 60})
        original, entered = self.store.finish_action, asyncio.Event()
        def flaky(*args, **kwargs):
            if not entered.is_set() and args[1] == 'submitted':
                entered.set()
                raise OSError('synthetic transient completion failure')
            return original(*args, **kwargs)
        self.store.finish_action = flaky
        runs = await self.engine.handle_event(self.account['id'], dict(target=task['target'], message_id=92, text='hello', buttons=[]))
        await entered.wait()
        await self.engine.cancel(runs[0]['id'])
        self.assertEqual(self.store.get_run(runs[0]['id'])['status'], 'cancelled')
        self.assertIsNotNone(self.store.list_actions(runs[0]['id'])[0]['message_id'])
        self.assertEqual(len(self.store.due_retractions('2100-01-01T00:00:00Z')), 1)
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_retraction_timeout_is_unknown_and_not_replayed(self):
        self.engine.retraction_timeout = .01
        self.store.add_retraction(self.account['id'], '@example_bot', 93, '2020-01-01T00:00:00Z')
        async def blocked(*args):
            self.gateway.calls.append({'type': 'delete'})
            await asyncio.Event().wait()
        self.gateway.delete = blocked
        await self.engine.retract_due()
        await self.engine.retract_due()
        self.assertEqual(len(self.gateway.calls), 1)
        self.assertEqual(self.store.due_retractions('2100-01-01T00:00:00Z'), [])


if __name__ == '__main__':
    unittest.main()
