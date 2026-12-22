"""Activity triggers, linked Telegram updates and pre-claim delay, entirely offline."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telethon import types, utils

from task_manager.models import DomainError, match_message, validate_task
from tests_v3 import test_packet_workflows as wire
from tests_v3.test_packet_workflows import BOT_ID, GROUP_ID, LABEL, START, message, quiz

button = types.KeyboardButtonCallback
OPTIONS = (button('3', b'no'), button('７', b'yes'))
QUESTION = '数字验证：请计算（２加３）乘以２减３＝？'


class NumericFlowTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = wire.PacketFlowTests.asyncSetUp
    draft = wire.PacketFlowTests.draft
    settled = wire.PacketFlowTests.settled
    trigger = wire.PacketFlowTests.trigger

    async def direct(self, **settings):
        draft = self.draft()
        step = draft['steps'][0]
        del step['packet']
        step.update(activity='red_packet', **settings)
        response = await self.http.post('/api/tasks', headers=self.headers, json=draft)
        self.assertEqual(response.status, 201, await response.text())
        self.task = await response.json()
        self.event = dict(target=GROUP_ID, message_id=81, text='群红包', buttons=[LABEL],
                          sender=str(BOT_ID))
        run, = await self.engine.handle_event('tg_123', self.event)
        self.run_id = run['id']

    def callback(self, label=LABEL):
        self.client.source = message(81, button(label, b'claim'), group=True)

    async def test_direct_url_binds_to_source_bot_and_answers_early_private_question(self):
        self.client.response = message(502, *OPTIONS, text=QUESTION, reply=501)
        await self.direct()
        await self.settled('submitted')
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual([r.data for r in self.client.requests], [b'yes'])

    async def test_direct_does_not_start_an_unrelated_bot(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, 'https://t.me/another_bot?start=x'), group=True)
        await self.direct()
        await self.settled('failed')
        self.assertFalse(self.client.sends)

    async def test_auto_replies_to_private_arithmetic_once_without_a_keyboard(self):
        sent = []
        async def send(peer, text, **kw):
            sent.append((peer.id, text, kw.get('reply_to')))
            if len(sent) == 1:
                question = message(502, reply=501, text=QUESTION + ' 请直接回复数字')
                await self.client.deliver(question)
                await self.client.deliver(question, edited=True)
                return SimpleNamespace(id=501)
            await self.client.deliver(message(504, reply=503, text='领取成功'))
            return SimpleNamespace(id=503)
        self.client.send_message = send
        await self.trigger('auto')
        await self.settled('submitted')
        self.assertEqual(sent, [(BOT_ID, '/start opaque-activity', None), (BOT_ID, '7', 502)])
        self.assertIn('数字', self.store.list_actions(self.run_id)[1]['reason'])

    async def test_direct_accepts_bound_group_edit_during_callback_even_after_trigger_disappears(self):
        self.callback()
        async def edit(request):
            if request.data == b'claim':
                self.client.source = message(81, *OPTIONS, group=True, text='请点击数字 7')
                await self.client.deliver(self.client.source, edited=True)
                await self.client.deliver(self.client.source, edited=True)
        self.client.on_click = edit
        await self.direct()
        await self.settled('submitted')
        self.assertEqual([(r.msg_id, r.data) for r in self.client.requests], [(81, b'claim'), (81, b'yes')])
        self.assertEqual(len(self.store.list_runs()), 1)

    async def test_group_reply_needs_matching_author_and_reference(self):
        self.callback()
        replies = {}
        read = self.client.get_messages
        async def get(peer, **kw):
            if utils.get_peer_id(peer) == int(GROUP_ID) and kw.get('ids') in replies:
                return replies[kw['ids']]
            return await read(peer, **kw)
        self.client.get_messages = get
        async def respond(request):
            if request.data == b'claim':
                for mid, sender, reply in ((82, 998, 81), (83, BOT_ID, 79), (84, BOT_ID, 81)):
                    replies[mid] = message(mid, *OPTIONS, group=True, sender=sender, reply=reply, text=QUESTION)
                    await self.client.deliver(replies[mid])
        self.client.on_click = respond
        await self.trigger('quiz')
        await self.settled('submitted')
        self.assertEqual([(r.msg_id, r.data) for r in self.client.requests], [(81, b'claim'), (84, b'yes')])

    async def test_popup_question_uses_updated_group_keyboard(self):
        self.callback()
        async def invoke(client, request):
            client.requests.append(request)
            if request.data == b'claim':
                client.source = message(81, *OPTIONS, group=True)
                return types.messages.BotCallbackAnswer(cache_time=0, message=QUESTION, alert=True)
            return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto')
            await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'yes'])

    async def test_unique_decorated_label_is_used_across_simulation_and_refresh(self):
        decorated = '🎁 领取 红包 (3/10)'
        draft = self.draft()
        draft['match']['button_mode'] = 'contains'
        self.client.source = message(81, types.KeyboardButtonUrl(decorated, START), group=True)
        self.client.response = quiz()
        response = await self.http.post('/api/tasks', headers=self.headers, json=draft)
        self.assertEqual(response.status, 201, await response.text())
        task = await response.json()
        sample = dict(text='群红包', buttons=['详情', decorated])
        for path, extra in [('/api/tasks/simulate', {'match': task['match']}),
                            (f"/api/tasks/{task['id']}/simulate", {})]:
            result = await self.http.post(path, headers=self.headers, json={**extra, **sample})
            self.assertEqual((await result.json())['selected_button'], decorated)
        self.assertFalse(match_message(task, '群红包', [LABEL, decorated])['matched'])
        run, = await self.engine.handle_event('tg_123', dict(**sample, target=GROUP_ID, message_id=81))
        self.run_id = run['id']
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct'])

    async def test_text_only_credential_or_image_prompt_requires_manual_action(self):
        self.client.response = message(502, reply=501, text='请证明你不是机器人，回复数字 7')
        await self.trigger()
        run = await self.settled('failed')
        self.assertIn('本人', run['reason'])
        self.assertEqual(len(self.client.sends), 1)

    async def test_trial_supports_numeric_reply_but_not_guesses(self):
        for text, expected in ((QUESTION, '7'), ('请回复答案：8 除以 4 等于几？', '2'),
                               ('1/3=?', None), ('验证码 2+2=?', None), ('请点击数字 7', None),
                               ('2+2=? 请转发', None), ('2+2=?请选择正确答案', None)):
            response = await self.http.post('/api/tasks/simulate-quiz', headers=self.headers,
                                            json=dict(text=text, buttons=[]))
            with self.subTest(text=text):
                self.assertEqual((await response.json())['reply_text'], expected)

    async def test_delay_is_deduplicated_and_cancellable_before_any_request(self):
        await self.direct(delay_seconds=300)
        async with asyncio.timeout(1):
            while not self.store.list_actions(self.run_id):
                await asyncio.sleep(.005)
        run, = await self.engine.handle_event('tg_123', self.event)
        self.assertEqual(run['id'], self.run_id)
        await self.engine.cancel(self.run_id)
        await self.settled('cancelled')
        action, = self.store.list_actions(self.run_id)
        self.assertEqual((action['type'], action['status']), ('wait', 'cancelled'))
        self.assertIn('300 秒', action['reason'])
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_random_delay_precedes_start_and_uses_separate_action_index(self):
        self.client.response = quiz()
        with patch('task_manager.engine.random.uniform', return_value=.025) as sample:
            await self.direct(delay_seconds=.01, delay_max_seconds=.03)
            await self.settled('submitted')
            sample.assert_called_once_with(.01, .03)
        actions = self.store.list_actions(self.run_id)
        self.assertEqual([(a['step_index'], a['type']) for a in actions], [(0, 'wait'), (1, 'send'), (2, 'click')])
        self.assertIn('领取前等待 0.025 秒', actions[0]['reason'])

    def test_old_steps_and_invalid_delay_bounds(self):
        draft = self.draft()
        original = validate_task(draft)['steps'][0]
        for settings, expected in (
                ({}, {}),
                (dict(delay_seconds=0), dict(delay_seconds=0)),
                (dict(delay_seconds=2.5), dict(delay_seconds=2.5)),
                (dict(delay_max_seconds=0), dict(delay_seconds=0, delay_max_seconds=0)),
                (dict(delay_seconds=300, delay_max_seconds=300), dict(delay_seconds=300, delay_max_seconds=300))):
            with self.subTest(settings=settings):
                self.assertEqual(validate_task(dict(draft, steps=[{**draft['steps'][0], **settings}]))['steps'][0],
                                 {**original, **expected})
        for settings, field, message in (
                (dict(delay_seconds=True), 'delay_seconds', '必须是有限数字，不能使用布尔值'),
                (dict(delay_seconds=-1), 'delay_seconds', '必须是有限的非负数'),
                (dict(delay_seconds=301), 'delay_seconds', '等待时间应在 0 至 300 秒之间'),
                (dict(delay_seconds=2, delay_max_seconds=1), 'delay_max_seconds', '最长等待时间不能短于最短等待时间'),
                (dict(delay_max_seconds=301), 'delay_max_seconds', '最长等待时间应在 0 至 300 秒之间')):
            with self.subTest(settings=settings):
                with self.assertRaises(DomainError) as error:
                    validate_task(dict(draft, steps=[{**draft['steps'][0], **settings}]))
                self.assertEqual(error.exception.fields, {f'steps.0.{field}': message})

    async def test_counter_edit_during_private_quiz_does_not_destroy_a_stable_link(self):
        draft = self.draft()
        draft['match']['button_mode'] = 'contains'
        result = await self.http.post('/api/tasks', headers=self.headers, json=draft)
        self.assertEqual(result.status, 201)
        initial = '🎁 领取红包 (1/9)'
        self.client.source = message(81, types.KeyboardButtonUrl(initial, START), group=True)
        send = self.client.send_message

        async def update(peer, text, **kw):
            self.client.source = message(81, types.KeyboardButtonUrl('🎁 领取红包 (2/9)', START),
                                         group=True, text='群红包 已领取 2/9')
            await self.client.deliver(self.client.source, edited=True)
            await self.client.deliver(quiz())
            return await send(peer, text, **kw)

        self.client.send_message = update
        run, = await self.engine.handle_event('tg_123', dict(target=GROUP_ID, message_id=81,
                                                            text='群红包', buttons=[initial], sender=str(BOT_ID)))
        self.run_id = run['id']
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct'])

    async def test_explicit_resume_after_quiz_rechecks_and_reclicks_at_most_once(self):
        self.callback()
        async def invoke(client, request):
            client.requests.append(request)
            if len(client.requests) == 1:
                await client.deliver(quiz(reply=None))
                return types.messages.BotCallbackAnswer(cache_time=0)
            return types.messages.BotCallbackAnswer(cache_time=0, message='回答正确，请再次点击领取红包')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.trigger('auto')
            await self.settled('failed')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'correct', b'claim'])
        self.assertIn('回点', self.store.list_actions(self.run_id)[2]['reason'])

    async def test_group_answer_reserved_before_competing_monitor(self):
        self.callback()
        other = dict(name='群内数字监听', account_id='tg_123', kind='monitor', target=GROUP_ID,
                     match={'buttons': ['７']}, steps=[dict(type='click', text='７')])
        self.store.create_task(other)
        reply = message(82, *OPTIONS, group=True, reply=81, text=QUESTION)
        read = self.client.get_messages
        async def get(peer, **kw):
            return reply if kw.get('ids') == 82 else await read(peer, **kw)
        self.client.get_messages = get
        async def deliver(request):
            if request.msg_id == 81:
                await self.client.deliver(reply)
        self.client.on_click = deliver
        await self.trigger('quiz')
        await self.settled('submitted')
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'yes'])

    async def test_edit_task_while_waiting_cancels_without_submitting(self):
        await self.direct(delay_seconds=30)
        async with asyncio.timeout(1):
            while not self.store.list_actions(self.run_id):
                await asyncio.sleep(.005)
        result = await self.http.patch('/api/tasks/' + self.task['id'], headers=self.headers,
                                       json=dict(enabled=False, revision=self.task['revision']))
        self.assertEqual(result.status, 200)
        await self.settled('cancelled')
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_popup_can_precede_the_numeric_keyboard_edit(self):
        self.callback()
        async def edit():
            await asyncio.sleep(.03)
            self.client.source = message(81, *OPTIONS, group=True)
            await self.client.deliver(self.client.source, edited=True)
        async def invoke(client, request):
            client.requests.append(request)
            if request.data == b'claim':
                asyncio.create_task(edit())
                return types.messages.BotCallbackAnswer(cache_time=0, alert=True, message='4+3=? 请选择正确答案')
            return types.messages.BotCallbackAnswer(cache_time=0, message='领取成功')
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.direct()
            await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'yes'])

    async def test_direct_callback_with_private_digit_choices_stops_on_ambiguous_options(self):
        self.callback()
        async def deliver(request):
            await self.client.deliver(message(501, button('7', b'a'), button('７', b'b'),
                                              text='数字验证：请点击数字 7'))
        self.client.on_click = deliver
        await self.direct()
        await self.settled('failed')
        self.assertEqual([r.data for r in self.client.requests], [b'claim'])
        self.assertFalse(self.client.sends)

    async def test_direct_callback_with_credential_alert_never_follows_private_question(self):
        self.callback()
        async def invoke(client, request):
            client.requests.append(request)
            await client.deliver(quiz(reply=None))
            return types.messages.BotCallbackAnswer(cache_time=0, message='请完成 人 机 验 证', alert=True)
        with patch.object(wire.PacketClient, '__call__', invoke):
            await self.direct()
            await self.settled('failed')
        self.assertEqual([r.data for r in self.client.requests], [b'claim'])

    async def test_direct_bot_asks_for_group_numeric_reply(self):
        self.callback()
        sent = []
        async def request_answer(request):
            self.client.source = message(81, group=True, text='请直接回复数字：8除以2加3=?')
            await self.client.deliver(self.client.source, edited=True)
        async def send(peer, text, **kw):
            sent.append((utils.get_peer_id(peer), text, kw.get('reply_to')))
            return SimpleNamespace(id=82)
        self.client.on_click = request_answer
        self.client.send_message = send
        await self.direct()
        await self.settled('submitted')
        self.assertEqual(sent, [(int(GROUP_ID), '7', 81)])
