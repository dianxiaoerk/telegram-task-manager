"""One configured bot can alternate between direct claims and private quizzes."""
import asyncio
import unittest
from unittest.mock import patch

from telethon import types, utils

from tests_v3 import test_packet_workflows as wire
from tests_v3.test_packet_dm import ENTRY, PACKET_CHOICES, PACKET_PAID, PACKET_PROMPT, PUBLISHER
from tests_v3.test_packet_workflows import BOT_ID, GROUP_ID, START, message


class DynamicClaimTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = wire.PacketFlowTests.asyncSetUp
    draft = wire.PacketFlowTests.draft
    trigger = wire.PacketFlowTests.trigger
    settled = wire.PacketFlowTests.settled

    def assert_clean(self):
        self.assertFalse(self.gateway._lease('tg_123').packet_inboxes)
        self.assertFalse(self.client.sends)
        stats = self.store.stats('2000-01-01T00:00:00Z')
        self.assertEqual((stats['success_runs'], stats['attention_runs']), (0, 0))

    async def alternate(self, mode):
        notices = (
            ('🎉 恭喜抢到 +8 香蕉币', '直接领取'),
            ('已领取 +14 香蕉币', '直接领取'),
            ('领取成功', '直接领取'),
            ('已抢完', '已抢完'),
            ('你已领取过', '已领取过'),
            ('活动已结束', '已结束'),
            ('恭喜获得', '直接领取'),
            ('已领取', '直接领取'),
            ('已领取过', '已领取过'),
            ('🧧 这个红包已经被抢完了！', '已抢完'),
            ('恭喜你获得了 8.5 积分！', '直接领取'),
        )
        async def invoke(client, request):
            client.requests.append(request)
            if request.msg_id == 81:
                await client.deliver(message(501, *PACKET_CHOICES, text=PACKET_PROMPT))
                return types.messages.BotCallbackAnswer(cache_time=0, message='请先完成验证')
            if request.msg_id == 501:
                await client.deliver(message(502, text=PACKET_PAID))
                return types.messages.BotCallbackAnswer(cache_time=0)
            return types.messages.BotCallbackAnswer(cache_time=0, alert=True, message=notices[request.msg_id - 82][0])

        with patch.object(wire.PacketClient, '__call__', invoke):
            self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
            await self.trigger(mode, timeout=300, private_only=True)
            first = await self.settled('submitted')
            self.assertEqual([(utils.get_peer_id(r.peer), r.data) for r in self.client.requests],
                             [(int(GROUP_ID), b'claim'), (BOT_ID, b'd')])
            self.assertIn('已领取', first['reason'])
            self.assert_clean()
            for mid, (text, outcome) in enumerate(notices, 82):
                self.client.source = message(mid, ENTRY, group=True, sender=PUBLISHER)
                run, = await self.engine.handle_event('tg_123', dict(self.event, message_id=mid))
                self.run_id = run['id']
                # The two-second test limit is much shorter than the configured window.
                result = await self.settled('submitted')
                self.assertEqual(result['task_revision'], first['task_revision'])
                self.assertEqual(result['task_id'], first['task_id'])
                self.assertIn(outcome, result['reason'], text)
                self.assertNotIn('香蕉币', result['reason'])
                self.assertNotIn('等待', result['reason'])
                action, = self.store.list_actions(self.run_id)
                self.assertEqual((action['type'], action['status'], action['message_id']), ('click', 'submitted', mid))
                self.assert_clean()
            await self.client.deliver(message(505, *PACKET_CHOICES, text=PACKET_PROMPT))
            self.assertEqual([r.msg_id for r in self.client.requests], [81, 501, *range(82, 82 + len(notices))])

    async def test_auto_one_task_switches_between_quiz_and_direct_results(self):
        await self.alternate('auto')

    async def test_quiz_one_task_switches_between_quiz_and_direct_results(self):
        await self.alternate('quiz')

    async def silent(self, mode, notice):
        self.client.source = message(81, ENTRY, group=True)
        async def invoke(client, request):
            client.requests.append(request)
            client.source = message(81, ENTRY, group=True, text='群红包 已领取 2/9，剩余 7 份')
            await client.deliver(client.source, edited=True)
            return types.messages.BotCallbackAnswer(cache_time=0, message=notice)

        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger(mode, timeout=5)
            async with asyncio.timeout(1):
                while not self.client.requests:
                    await asyncio.sleep(.005)
            await asyncio.sleep(.05)
            self.assertEqual(self.store.get_run(self.run_id)['status'], 'running')
            # Exercise the actual minimum configured timeout and release the listener.
            async with asyncio.timeout(6):
                while self.store.get_run(self.run_id)['status'] == 'running':
                    await asyncio.sleep(.05)
        run = await self.settled('submitted')
        self.assertIn('未收到私聊验证题', run['reason'])
        self.assertIn('直接提交', run['reason'])
        self.assertNotIn('已领取', run['reason'])
        self.assertEqual([r.data for r in self.client.requests], [b'claim'])
        action, = self.store.list_actions(self.run_id)
        self.assertEqual(action['status'], 'submitted')
        self.assertIn('已点击群消息', action['reason'])
        self.assert_clean()

    async def test_auto_silent_callback_is_submitted_without_attention(self):
        await self.silent('auto', None)

    async def test_quiz_generic_click_acknowledgement_is_also_submitted(self):
        await self.silent('quiz', '已点击')

    async def test_positive_words_before_verification_do_not_close_dm_listener(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def invoke(client, request):
            client.requests.append(request)
            if request.msg_id == 81:
                return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功前，请先完成验证')
            return types.messages.BotCallbackAnswer(cache_time=0, message='已领取 +14 香蕉币')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto', timeout=300, private_only=True)
            async with asyncio.timeout(1):
                while not self.client.requests:
                    await asyncio.sleep(.005)
            await asyncio.sleep(.05)
            await self.client.deliver(message(501, *PACKET_CHOICES, text=PACKET_PROMPT))
            await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'd'])
        self.assert_clean()

    async def test_final_callback_does_not_start_another_flow_or_answer_late_dm(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def invoke(client, request):
            client.requests.append(request)
            await client.deliver(message(501, *PACKET_CHOICES, text=PACKET_PROMPT))
            return types.messages.BotCallbackAnswer(cache_time=0, message='红包已抢完', url=START)
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('quiz', timeout=300, private_only=True)
            await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim'])
        self.assert_clean()

    async def test_empty_callback_can_still_receive_late_dm(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        await self.trigger('auto', timeout=5, private_only=True)
        async with asyncio.timeout(1):
            while not self.client.requests:
                await asyncio.sleep(.005)
        await asyncio.sleep(.45)
        await self.client.deliver(message(501, *PACKET_CHOICES, text=PACKET_PROMPT))
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'd'])
        self.assert_clean()

    async def test_public_claim_list_without_keyboard_cannot_replace_a_late_private_quiz(self):
        self.client.source = message(81, ENTRY, group=True)
        async def invoke(client, request):
            client.requests.append(request)
            if request.msg_id == 81:
                client.source = message(81, group=True, text='群红包 剩余 7 份\n领取记录：\n其他人领取成功')
                await client.deliver(client.source, edited=True)
                return types.messages.BotCallbackAnswer(cache_time=0)
            return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto', timeout=5)
            await asyncio.sleep(.1)
            self.assertEqual(self.store.get_run(self.run_id)['status'], 'running')
            self.client.source = message(81, ENTRY, group=True)
            await self.client.deliver(message(501, *PACKET_CHOICES, text=PACKET_PROMPT))
            await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'd'])
        self.assert_clean()

    async def test_explicit_verification_without_question_never_becomes_direct_claim(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def invoke(client, request):
            client.requests.append(request)
            return types.messages.BotCallbackAnswer(cache_time=0, message='请前往机器人私聊答题')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto', timeout=5, private_only=True)
            async with asyncio.timeout(7):
                while self.store.get_run(self.run_id)['status'] in ('queued', 'running'):
                    await asyncio.sleep(.05)
        run = await self.settled('failed')
        self.assertIn('要求验证', run['reason'])
        self.assertNotIn('直接提交', run['reason'])
        self.assertEqual([r.data for r in self.client.requests], [b'claim'])
        self.assertFalse(self.gateway._lease('tg_123').packet_inboxes)
