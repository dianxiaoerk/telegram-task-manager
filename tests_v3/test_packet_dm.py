"""A group post and the configured DM bot can be different Telegram peers."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telethon import types, utils

from tests_v3 import test_packet_workflows as wire
from tests_v3.test_packet_workflows import BOT_ID, GROUP_ID, LABEL, message, quiz

button = types.KeyboardButtonCallback
PUBLISHER = 888
ENTRY = button(LABEL, b'claim')
CHOICES = (button('A. 15', b'wrong'), button('✅ 12', b'twelve'), button('18', b'other'))


class PrivateBotTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = wire.PacketFlowTests.asyncSetUp
    draft = wire.PacketFlowTests.draft
    trigger = wire.PacketFlowTests.trigger
    settled = wire.PacketFlowTests.settled

    def clicks(self):
        return [(utils.get_peer_id(r.peer), r.msg_id, r.data) for r in self.client.requests]

    async def exercise_route(self, route, mode):
        link = 't.me/Packet_Test_Bot?start=Activity_A-b'
        keyboard = types.KeyboardButtonUrl(LABEL, link) if route == 'url' else ENTRY
        self.client.source = message(81, keyboard, group=True, sender=PUBLISHER)
        question = message(502, *CHOICES, text='请计算：3×4=?', reply=None if route == 'dm' else 501)
        if route != 'dm':
            self.client.response = question

        async def invoke(client, request):
            client.requests.append(request)
            if request.msg_id == 81:
                if route == 'url_callback':
                    return types.messages.BotCallbackAnswer(cache_time=0, url=link)
                # Both updates precede the RPC response. Only the configured bot may be used.
                await client.deliver(message(501, *CHOICES, sender=PUBLISHER, text='3×4=?'))
                await client.deliver(question)
                return types.messages.BotCallbackAnswer(cache_time=0, message='请前往机器人私聊验证')
            await client.deliver(message(503, text='领取成功', reply=502))
            return types.messages.BotCallbackAnswer(cache_time=0)

        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger(mode)
            await self.settled('submitted')
        expected = [] if route == 'url' else [(int(GROUP_ID), 81, b'claim')]
        self.assertEqual(self.clicks(), [*expected, (BOT_ID, 502, b'twelve')])
        self.assertEqual(self.client.sends, [] if route == 'dm' else [(BOT_ID, '/start Activity_A-b')])
        self.assertFalse(self.gateway._lease('tg_123').packet_inboxes)

    async def test_quiz_group_url(self):
        await self.exercise_route('url', 'quiz')

    async def test_auto_group_url(self):
        await self.exercise_route('url', 'auto')

    async def test_quiz_callback_url(self):
        await self.exercise_route('url_callback', 'quiz')

    async def test_auto_callback_url(self):
        await self.exercise_route('url_callback', 'auto')

    async def test_quiz_unsolicited_dm(self):
        await self.exercise_route('dm', 'quiz')

    async def test_auto_unsolicited_dm(self):
        await self.exercise_route('dm', 'auto')

    async def test_loading_welcome_transition_two_edits_and_delayed_final_callback(self):
        self.client.response = message(502, text='正在加载验证…', reply=501)
        events = []

        async def later():
            await asyncio.sleep(.5)
            await self.client.deliver(message(502, button('🎁 立即领取', b'finish'), reply=501,
                                              text='验证通过，点击下方「立即领取」按钮'), edited=True)

        async def advance(request):
            if request.data == b'begin':
                await self.client.deliver(message(502, *CHOICES, text='2+10=?', reply=501), edited=True)
            elif request.data == b'twelve':
                await self.client.deliver(message(502, button('7', b'seven'), button('8', b'eight'),
                                                  text='🔢 请点击对应的数字「7」完成验证！', reply=501), edited=True)
            elif request.data == b'seven':
                await self.client.deliver(message(502, text='回答正确', reply=501), edited=True)
                events.append(asyncio.create_task(later()))
            elif request.data == b'finish':
                await self.client.deliver(message(502, text='领取成功', reply=501), edited=True)

        self.client.on_click = advance
        await self.trigger('quiz', questions=2)
        async with asyncio.timeout(1):
            while 502 not in self.client.reads:
                await asyncio.sleep(.005)
        await self.client.deliver(message(502, button('开始验证', b'begin'), reply=501,
                                          text='欢迎参与活动'), edited=True)
        await self.settled('submitted')
        await asyncio.gather(*events)
        self.assertEqual(self.clicks(), [(BOT_ID, 502, d) for d in (b'begin', b'twelve', b'seven', b'finish')])
        actions = self.store.list_actions(self.run_id)
        self.assertIn('开始答题', actions[1]['reason'])
        self.assertIn('领取', actions[-1]['reason'])

    async def test_private_only_ignores_group_reply_and_handles_plain_dm_reply_and_resume(self):
        self.client.source = message(81, ENTRY, group=True)
        sent = []

        async def invoke(client, request):
            client.requests.append(request)
            if len(client.requests) == 1:
                await client.deliver(message(82, *CHOICES, group=True, reply=81, text='2+10=?'))
                await client.deliver(message(501, text='欢迎参与活动'))
                await client.deliver(message(502, text='请回复数字：（３＋１）×３＝？'))
                return types.messages.BotCallbackAnswer(cache_time=0, message='请前往机器人私聊验证')
            return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功')

        async def send(peer, text, **kwargs):
            sent.append((peer.id, text, kwargs.get('reply_to')))
            await self.client.deliver(message(504, text='验证成功，请返回群里再点一次领取', reply=503))
            return SimpleNamespace(id=503)

        self.client.send_message = send
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto', private_only=True)
            await self.settled('submitted')
        self.assertEqual(sent, [(BOT_ID, '12', 502)])
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim')] * 2)

    async def test_keyboard_only_edit_replaces_question_with_claim(self):
        self.client.response = quiz()

        async def edit(request):
            if request.data == b'correct':
                await self.client.deliver(message(502, button('立即领取', b'final'), reply=501,
                                                  text=quiz().message), edited=True)
            elif request.data == b'final':
                await self.client.deliver(message(503, text='领取成功', reply=502))

        self.client.on_click = edit
        await self.trigger('auto')
        await self.settled('submitted')
        self.assertEqual(self.clicks(), [(BOT_ID, 502, b'correct'), (BOT_ID, 502, b'final')])

    async def test_custom_final_button_after_quiz(self):
        self.client.response = quiz()

        async def advance(request):
            if request.data == b'correct':
                await self.client.deliver(message(503, button('收下奖励', b'collect'), text='验证通过', reply=502))
            else:
                await self.client.deliver(message(504, text='领取成功', reply=503))

        self.client.on_click = advance
        await self.trigger('quiz', join_text='收下奖励')
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct', b'collect'])

    async def test_no_digit_by_digit_guess_or_credential_entry(self):
        self.client.response = message(502, *(button(str(i), bytes([i])) for i in range(10)),
                                       text='请计算：3×4=?', reply=501)
        await self.trigger('quiz')
        run = await self.settled('failed')
        self.assertIn('逐位', run['reason'])
        self.assertEqual(self.clicks(), [])
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])

    async def test_duplicate_transition_and_human_verification_remain_manual(self):
        self.client.response = message(502, button('点击答题', b'a'), button('开始验证', b'b'),
                                       text='欢迎参与活动', reply=501)
        await self.trigger('auto')
        await self.settled('failed')
        self.assertEqual(self.clicks(), [])

    async def test_transition_requires_same_prompt_and_unique_keyboard_on_readback(self):
        self.client.response = message(502, button('点击答题', b'a'), text='欢迎参与活动', reply=501)

        def change(mid):
            if self.client.reads.count(mid) == 2:
                self.client.private[mid] = message(mid, button('点击答题', b'a'), button('开始验证', b'b'),
                                                   text='欢迎参与活动', reply=501)

        self.client.on_read = change
        await self.trigger('quiz')
        await self.settled('failed')
        self.assertGreaterEqual(self.client.reads.count(502), 2)
        self.assertFalse(self.client.requests)

    async def test_cross_publisher_wrong_destination_link_still_rejected(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        self.client.callback_url = 't.me/not_the_configured_bot?start=opaque'
        await self.trigger('quiz')
        await self.settled('failed')
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim')])
        self.assertFalse(self.client.sends)

    async def test_group_reclick_needs_unchanged_private_instruction(self):
        self.client.source = message(81, ENTRY, group=True)
        async def advance(request):
            if len(self.client.requests) == 1:
                await self.client.deliver(quiz(reply=None))
            elif request.data == b'correct':
                await self.client.deliver(message(503, text='验证成功，请返回群里再点一次领取', reply=502))
            else:
                await self.client.deliver(message(504, text='领取成功'))
        self.client.on_click = advance

        def change(mid):
            if mid == 503 and self.client.reads.count(mid) == 2:
                self.client.private[mid] = message(mid, text='验证失败', reply=502)
        self.client.on_read = change
        await self.trigger('quiz', private_only=True)
        await self.settled('failed')
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim'), (BOT_ID, 502, b'correct')])

    async def test_callback_dm_does_not_accept_an_unrelated_group_question(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def advance(request):
            if request.msg_id == 81:
                await self.client.deliver(message(82, *CHOICES, group=True, reply=81, text='2+10=?'))
                await self.client.deliver(quiz(reply=None))
            else:
                await self.client.deliver(message(503, text='领取成功', reply=502))
        self.client.on_click = advance
        await self.trigger('auto')
        await self.settled('submitted')
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim'), (BOT_ID, 502, b'correct')])

    async def test_preliminary_notice_with_button_must_not_launch_human_verification(self):
        self.client.response = message(502, button('开始验证', b'begin'), text='请证明您是真人', reply=501)
        await self.trigger('quiz')
        await self.settled('failed')
        self.assertFalse(self.clicks())

    async def test_credential_prompt_is_never_answered_even_when_it_has_a_unique_number(self):
        self.client.response = message(502, *CHOICES, text='请点击验证码数字 12', reply=501)
        await self.trigger('auto')
        run = await self.settled('failed')
        self.assertIn('本人', run['reason'])
        self.assertFalse(self.clicks())

    async def test_explicit_private_mode_must_be_boolean_and_excludes_mini_apps(self):
        for draft in (self.draft(private_only='yes'), self.draft('mini_app', private_only=True)):
            response = await self.http.post('/api/tasks', json=draft, headers=self.headers)
            self.assertEqual(response.status, 422)
            self.assertIn('steps.0.packet.private_only', (await response.json())['error']['fields'])

    async def test_private_control_cannot_replace_answer_with_a_numeric_join_label(self):
        self.client.response = message(502, *CHOICES, text='请计算：3×4=?', reply=501)
        await self.trigger('auto', join_text='18')
        await self.settled('submitted')
        self.assertEqual(self.clicks(), [(BOT_ID, 502, b'twelve')])

    async def test_text_reply_followed_by_private_claim_edit(self):
        sent = []
        async def send(peer, text, **kwargs):
            sent.append((peer.id, text, kwargs.get('reply_to')))
            if len(sent) == 1:
                await self.client.deliver(message(502, text='欢迎参与活动', reply=501))
                await self.client.deliver(message(503, text='12+6=? 请直接回复数字', reply=502))
                return SimpleNamespace(id=501)
            await self.client.deliver(message(503, button('立即领取', b'claim_dm'),
                                              text='验证通过，点击下方「立即领取」按钮', reply=502), edited=True)
            return SimpleNamespace(id=504)

        self.client.send_message = send
        await self.trigger('quiz', private_only=True)
        await self.settled('submitted')
        self.assertEqual(sent, [(BOT_ID, '/start opaque-activity', None), (BOT_ID, '18', 503)])
        self.assertEqual(self.clicks(), [(BOT_ID, 503, b'claim_dm')])

    async def test_final_claim_cannot_start_an_unrelated_second_round(self):
        self.client.response = quiz()
        async def advance(request):
            if request.data == b'correct':
                await self.client.deliver(message(503, button('立即领取', b'finish'), text='验证成功', reply=502))
            elif request.data == b'finish':
                await self.client.deliver(quiz(504, answer=b'other_round', reply=None))
                await self.client.deliver(message(505, text='领取成功', reply=503))

        self.client.on_click = advance
        await self.trigger('auto', questions=3)
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct', b'finish'])

    async def test_delayed_private_message_after_answer_stays_cancellable(self):
        self.client.response = quiz()
        self.client.on_click = lambda _: asyncio.sleep(0)
        await self.trigger('quiz', timeout=5)
        async with asyncio.timeout(1):
            while not self.client.requests:
                await asyncio.sleep(.005)
        await asyncio.sleep(.45)
        self.assertEqual(self.store.get_run(self.run_id)['status'], 'running')
        await self.engine.cancel(self.run_id)
        await self.client.deliver(message(503, button('立即领取', b'late'), text='验证通过', reply=502))
        await self.settled('cancelled')
        self.assertEqual([r.data for r in self.client.requests], [b'correct'])

    async def test_private_wrong_bot_cannot_answer_when_group_callback_is_silent(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def advance(request):
            if request.msg_id == 81:
                await self.client.deliver(message(501, *CHOICES, sender=PUBLISHER, text='3×4=?'))
                await self.client.deliver(message(502, text='欢迎参与活动'))
                await self.client.deliver(quiz(503, reply=502))
            else:
                await self.client.deliver(message(504, text='领取成功', reply=503))
        self.client.on_click = advance
        await self.trigger('quiz', private_only=True)
        await self.settled('submitted')
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim'), (BOT_ID, 503, b'correct')])
        self.assertFalse(self.client.sends)

    async def test_callback_directing_to_private_quiz_is_not_a_terminal_receipt(self):
        self.client.source = message(81, ENTRY, group=True, sender=PUBLISHER)
        async def invoke(client, request):
            client.requests.append(request)
            if request.msg_id == 81:
                await client.deliver(quiz(reply=None))
                return types.messages.BotCallbackAnswer(cache_time=0, message='参与成功，请前往机器人私聊验证')
            return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto', private_only=True)
            await self.settled('submitted')
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim'), (BOT_ID, 502, b'correct')])
