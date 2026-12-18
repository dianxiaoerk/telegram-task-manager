"""Multiple sign messages, delay bounds, progress, and cancellation."""
import asyncio
from unittest.mock import patch

from task_manager.models import DomainError, validate_task
from tests_v3.test_engine import EngineCase


class SignSequenceTests(EngineCase):
    async def test_separate_messages_in_order_record_the_actual_delay_once(self):
        task = self.task(steps=[
            dict(type='wait', seconds=0.001),
            dict(type='send', text='签到\n第二行'),
            dict(type='wait', seconds=0.005, max_seconds=0.025),
            dict(type='send', text='/checkin'),
            dict(type='send', text='打卡'),
        ])
        with patch('task_manager.engine.random.uniform', return_value=.01) as choose:
            initial, duplicate = await asyncio.gather(
                self.engine.enqueue(task['id'], 1, 'only-once', 'manual'),
                self.engine.enqueue(task['id'], 1, 'only-once', 'manual'))
            self.assertEqual(initial['id'], duplicate['id'])
            self.assertEqual((await self.settle(initial['id']))['status'], 'submitted')
            choose.assert_called_once_with(.005, .025)
        self.assertEqual([call['text'] for call in self.gateway.calls], ['签到\n第二行', '/checkin', '打卡'])
        history = self.store.list_actions(initial['id'])
        self.assertEqual([action['type'] for action in history], ['wait', 'send', 'wait', 'send', 'send'])
        self.assertEqual([action['step_index'] for action in history], list(range(5)))
        self.assertEqual(history[2]['status'], 'succeeded')
        self.assertIn('0.01 秒', history[2]['reason'])

    async def test_stop_during_second_message_delay_preserves_first_send(self):
        task = self.task(steps=[dict(type='send', text='已发'), dict(type='wait', seconds=5, max_seconds=6),
                                dict(type='send', text='不应发送')])
        run = await self.engine.enqueue(task['id'], 1, 'cancel-gap', 'manual')
        async with asyncio.timeout(1):
            while len(self.store.list_actions(run['id'])) < 2:
                await asyncio.sleep(.005)
        self.store.update_task(task['id'], 1, {'enabled': False})
        await self.engine.invalidate(task_id=task['id'])
        self.assertEqual((await self.settle(run['id']))['status'], 'cancelled')
        self.assertEqual([call['text'] for call in self.gateway.calls], ['已发'])
        self.assertEqual([a['status'] for a in self.store.list_actions(run['id'])], ['submitted', 'cancelled'])

    def test_refuse_invalid_upper_bounds_and_bound_sum_by_worst_case(self):
        for upper in (-1, .1, 3600.01, True, '5', None, float('inf')):
            with self.subTest(upper=upper), self.assertRaises(DomainError):
                self.task(steps=[dict(type='wait', seconds=.5, max_seconds=upper), dict(type='send', text='a')])
        with self.assertRaises(DomainError):
            validate_task(dict(name='超过上限', kind='sign', account_id=self.account['id'], target='-123',
                               steps=[dict(type='wait', seconds=0, max_seconds=2450)] * 3 +
                                     [dict(type='send', text='a')]))

    def test_old_wait_serialization_and_revision_are_stable(self):
        steps = [dict(type='wait', seconds=2.5), dict(type='send', text='打卡')]
        task = self.task(steps=steps)
        self.assertEqual(self.store.get_task(task['id'])['steps'], steps)
        self.assertEqual(self.store.update_task(task['id'], 1, {'steps': steps})['revision'], 1)
