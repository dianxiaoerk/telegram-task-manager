"""Offline checks at the final read / action boundary."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from task_manager.gateway import FakeGateway, GatewayRejected, TelethonGateway, submission_guard
from task_manager.models import DomainError
from tests_v3.test_gateway import Callback, Peer, TelethonHarness, User, message


class EventSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        harness = TelethonHarness()
        self.gateway = TelethonGateway(1, 'virtual', Path(tmp.name) / 'sessions')
        self.enterContext(patch.object(self.gateway, '_telethon', return_value=harness.module))
        self.addAsyncCleanup(self.gateway.close)
        await self.gateway.connect({'id': 'one'})
        self.client = harness.clients[0]
        self.task = dict(kind='monitor', account_id='one', target='777',
                         match=dict(include=['测试'], exclude=['结束'], sender='777', buttons=['签到']))
        self.event = dict(target='777', message_id=81, sender='777', text='测试消息', buttons=['签到'])

    async def submit(self, action):
        if action == 'click':
            return await self.gateway.click('one', '777', '签到', 81)
        return await self.gateway.send('one', '777', '收到', reply_to=81 if action == 'reply' else None)

    async def test_each_action_refreshes_and_uses_the_latest_matching_message(self):
        latest = message(buttons=[[Callback(data=b'updated')]])
        latest.raw_text = '测试消息已编辑'
        self.client.plan['message'] = latest
        for action in ('send', 'reply', 'click'):
            task = dict(self.task, kind='reply') if action == 'reply' else self.task
            with submission_guard(lambda: None, task=task, event=self.event):
                await self.submit(action)
        self.assertEqual(self.client.reads, [{'ids': 81}] * 3)
        self.assertEqual([item[2]['reply_to'] for item in self.client.sends], [None, 81])
        self.assertEqual(self.client.requests[0].data, b'updated')

    async def test_edit_invalidating_any_rule_stops_send_reply_and_click(self):
        excluded, unrelated = message(), message()
        excluded.raw_text, unrelated.raw_text = '测试已结束', '其他内容'
        for latest in (excluded, unrelated, message(sender_id=888), message(buttons=[]),
                       message(buttons=[[Callback(), Callback()]])):
            self.client.plan['message'] = latest
            for action in ('send', 'reply', 'click'):
                with self.subTest(action=action, latest=latest), self.assertRaises(GatewayRejected):
                    with submission_guard(lambda: None, task=self.task, event=self.event):
                        await self.submit(action)
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_send_and_click_require_the_incoming_original_even_without_filters(self):
        for latest in (None, [message(), message()], message(id=82), message(chat_id=-777),
                       message(out=True), message(out=None), message(sender_id=888)):
            self.client.plan['message'] = latest
            for action in ('send', 'click'):
                with self.subTest(action=action, latest=latest), self.assertRaises(GatewayRejected):
                    with submission_guard(lambda: None, task={'match': {}}, event=self.event):
                        await self.submit(action)
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_event_cannot_be_redirected_to_another_peer_or_message(self):
        for change in (dict(target='-777'), dict(message_id=82), dict(message_id=True)):
            for action in ('click', 'reply'):
                with self.subTest(action=action, change=change), self.assertRaises(GatewayRejected):
                    with submission_guard(lambda: None, task=self.task, event=dict(self.event, **change)):
                        await self.submit(action)
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_sender_filter_uses_refreshed_username_only(self):
        task = dict(self.task, match={'sender': '@virtual_bot'})
        event = dict(self.event, sender_username='virtual_bot')
        latest = message()
        self.client.plan['message'] = latest
        with submission_guard(lambda: None, task=task, event=event):
            with self.assertRaises(GatewayRejected):
                await self.submit('send')
            latest.sender = User(username='other')
            with self.assertRaises(GatewayRejected):
                await self.submit('click')
            latest.sender = User(id=888, username='virtual_bot')
            with self.assertRaises(GatewayRejected):
                await self.submit('click')
            latest.sender = User(username='Virtual_Bot')
            await self.submit('send')
        self.assertEqual(len(self.client.sends), 1)
        self.assertFalse(self.client.requests)

    async def test_parallel_and_nested_submissions_keep_distinct_rules(self):
        async def guarded_send(rule):
            with submission_guard(lambda: None, task={'match': rule}, event=self.event):
                return await self.submit('send')

        with submission_guard(lambda: None, task=self.task, event=self.event):
            good, bad = await asyncio.gather(guarded_send({'include': ['测试']}),
                                             guarded_send({'exclude': ['测试']}), return_exceptions=True)
            with self.assertRaises(GatewayRejected):
                await guarded_send({'sender': '888'})
            await self.submit('click')
        self.assertEqual(good, {'message_id': 501})
        self.assertIsInstance(bad, GatewayRejected)
        self.assertEqual((len(self.client.sends), len(self.client.requests)), (1, 1))

    async def test_read_failure_rejects_before_send_and_releases_context(self):
        self.client.plan['read_error'] = True
        with submission_guard(lambda: None, task=self.task, event=self.event):
            with self.assertRaises(GatewayRejected):
                await self.submit('send')
        self.assertFalse(self.client.sends)
        await self.submit('send')
        self.assertEqual(len(self.client.sends), 1)

    async def test_send_rechecks_guard_after_event_read(self):
        gate = self.client.plan['read_gate'] = asyncio.Event()

        def guard():
            if gate.is_set():
                raise DomainError('changed', '任务已修改')

        with submission_guard(guard, task=self.task, event=self.event):
            sending = asyncio.create_task(self.submit('send'))
        try:
            await asyncio.wait_for(self.client.read_started.wait(), 1)
        finally:
            gate.set()
        with self.assertRaises(DomainError):
            await sending
        self.assertFalse(self.client.sends)

    async def test_cancel_during_message_refresh_never_becomes_an_uncertain_send(self):
        release = asyncio.Event()
        self.client.plan.update(read_gate=release, ignore_read_cancel=True)
        with submission_guard(lambda: None, task=self.task, event=self.event):
            sending = asyncio.create_task(self.submit('send'))
        try:
            await asyncio.wait_for(self.client.read_started.wait(), 1)
            sending.cancel()
            await asyncio.wait_for(self.client.cancelled.wait(), 1)
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await sending
        self.assertFalse(self.client.sends)

    async def test_sign_click_refreshes_private_bot_and_reply_to_this_command(self):
        self.client.plan['recent'] = [message()]
        source = await self.gateway.find_button_message('one', '777', '签到', 501)
        for entity, latest in ((User(), message(reply_to=500)), (User(), message(reply_to=None)),
                               (User(), message(sender_id=888)), (User(), message(out=True)),
                               (User(bot=False), message()), (Peer(777), message())):
            self.client.entity = entity
            self.client.plan['message'] = latest
            with self.subTest(entity=entity, latest=latest), self.assertRaises(GatewayRejected):
                with submission_guard(lambda: None, task={'kind': 'sign'}, reply_to_message_id=501):
                    await self.gateway.click('one', '777', '签到', source)
        self.assertFalse(self.client.requests)
        self.client.entity = User()
        self.client.plan['message'] = message()
        with submission_guard(lambda: None, task={'kind': 'sign'}, event={}, reply_to_message_id=501):
            await self.gateway.click('one', '777', '签到', source)
        self.assertEqual([request.msg_id for request in self.client.requests], [81])

    async def test_sign_click_must_have_a_distinct_positive_command_id(self):
        for command in (None, True, 0, -1, 81):
            self.client.plan['message'] = message(reply_to=command)
            with self.subTest(command=command), self.assertRaises(GatewayRejected):
                with submission_guard(lambda: None, task={'kind': 'sign'}, reply_to_message_id=command):
                    await self.submit('click')
        self.assertFalse(self.client.requests)

    async def test_sign_command_and_reply_stay_bound_to_the_tasks_account_and_peer(self):
        for task in (dict(kind='sign', account_id='other'), dict(kind='sign', target='888')):
            with self.subTest(task=task):
                with submission_guard(lambda: None, task=task), self.assertRaises(GatewayRejected):
                    await self.submit('send')
                with submission_guard(lambda: None, task=task, reply_to_message_id=501):
                    with self.assertRaises(GatewayRejected):
                        await self.submit('click')
        self.assertFalse(self.client.sends or self.client.requests)


class FakeSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def connected(self, **kwargs):
        gateway = FakeGateway(0, **kwargs)
        self.addAsyncCleanup(gateway.close)
        await gateway.connect({'id': 'one'})
        return gateway

    async def test_exactly_one_event_button_is_required_even_without_button_filters(self):
        gateway = await self.connected()
        for buttons in ([], ['去签到'], ['签到', '签到'], '签到', None):
            event = dict(message_id=81, target='@bot', buttons=buttons)
            with self.subTest(buttons=buttons), self.assertRaises(GatewayRejected):
                with submission_guard(lambda: None, event=event):
                    await gateway.click('one', '@bot', '签到', 81)
        self.assertFalse(gateway.calls)
        with submission_guard(lambda: None, event=dict(message_id=81, buttons=['签到', '查看'])):
            await gateway.click('one', '@bot', '签到', 81)
        self.assertEqual(len(gateway.calls), 1)

    async def test_event_button_cannot_authorize_a_different_message_or_target(self):
        gateway = await self.connected()
        for target, message_id in (('@other', 81), ('@bot', 82)):
            event = dict(message_id=81, target='@bot', buttons=['签到'])
            with submission_guard(lambda: None, event=event), self.assertRaises(GatewayRejected):
                await gateway.click('one', target, '签到', message_id)
        self.assertFalse(gateway.calls)

    async def test_injected_sequence_is_shared_by_sends_and_synthetic_replies_across_restarts(self):
        allocate = iter([101, 103, 111]).__next__
        gateway = await self.connected(next_message_id=allocate)
        own = await gateway.send('one', '@bot', '/sign')
        self.assertEqual(own, {'message_id': 101})
        for _ in range(2):
            self.assertEqual(await gateway.find_button_message('one', '@bot', '签到', 101), 103)
        with submission_guard(lambda: None, reply_to_message_id=101):
            with self.assertRaises(GatewayRejected):
                await gateway.click('one', '@bot', '签到', 999)
            await gateway.click('one', '@bot', '签到', 103)
        await gateway.close()
        restarted = await self.connected(next_message_id=allocate)
        self.assertEqual(await restarted.send('one', '@bot', '/sign'), {'message_id': 111})

    async def test_invalid_or_failed_allocator_never_records_a_send(self):
        gateway = await self.connected(next_message_id=iter([0, -1, True, '1', None]).__next__)
        for _ in range(6):
            with self.assertRaises(GatewayRejected):
                await gateway.send('one', '@bot', '内容')
        self.assertFalse(gateway.calls)
