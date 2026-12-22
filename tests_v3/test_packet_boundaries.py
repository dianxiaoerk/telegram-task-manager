"""Offline packet safety regressions using the workflow HTTP and Telegram fixtures."""
import asyncio
import unittest
from unittest.mock import patch

from telethon import functions, types, utils

from tests_v3 import test_packet_workflows as workflow
from tests_v3.test_packet_workflows import (
    APP, BOT_ID, GROUP_ID, JOIN, LABEL, START, WEB, WEB_RESULT, message, quiz,
)


class PacketBoundaryTests(unittest.IsolatedAsyncioTestCase):
    # Reuse fixture methods only. Inheriting PacketFlowTests would rerun its tests.
    asyncSetUp = workflow.PacketFlowTests.asyncSetUp
    draft = workflow.PacketFlowTests.draft
    trigger = workflow.PacketFlowTests.trigger
    settled = workflow.PacketFlowTests.settled
    open = workflow.PacketFlowTests.open

    async def wait_for_runs(self):
        """Wait for both the packet and any independently scheduled monitor."""
        async with asyncio.timeout(2):
            while any(run['status'] in ('queued', 'running') for run in self.store.list_runs()):
                await asyncio.sleep(.005)

    async def detail(self):
        response = await self.http.get(self.path)
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    def clicks(self):
        return [(utils.get_peer_id(r.peer), r.msg_id, r.data) for r in self.client.requests
                if isinstance(r, functions.messages.GetBotCallbackAnswerRequest)]

    def group_callback(self):
        self.client.source = message(81, types.KeyboardButtonCallback(LABEL, b'claim'), group=True)

    def on_group_recheck(self, hook):
        """Inject an event during the final source read, before any mutation RPC."""
        read = self.client.get_messages
        group_reads = 0

        async def get_messages(entity, **kwargs):
            nonlocal group_reads
            if utils.get_peer_id(entity) == int(GROUP_ID) and kwargs.get('ids') == 81:
                group_reads += 1
                if group_reads == 2:
                    await hook()
            return await read(entity, **kwargs)

        self.client.get_messages = get_messages

    def during_start(self, *replies):
        """Deliver a burst after /start was sent, before its response is returned."""
        send = self.client.send_message

        async def send_message(*args, **kwargs):
            result = await send(*args, **kwargs)
            for reply in replies:
                await self.client.deliver(reply)
            return result

        self.client.send_message = send_message

    async def assert_manual(self, reply, mode='auto'):
        # The closing message also ends the wait if the first update was ignored.
        self.during_start(reply, message(503, text='活动已结束', reply=501))
        await self.trigger(mode)
        await self.wait_for_runs()
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual(self.client.requests, [])
        self.assertNotIn('mini_app', await self.detail())

    async def test_human_verification_with_join_button_is_manual(self):
        await self.assert_manual(message(
            502, types.KeyboardButtonCallback(JOIN, b'join'), text='请完成人机验证', reply=501))

    async def test_image_with_join_button_is_manual(self):
        reply = message(502, types.KeyboardButtonCallback(JOIN, b'join'), text='看图选择', reply=501)
        reply.media = types.MessageMediaPhoto()
        await self.assert_manual(reply, 'mini_app')

    async def test_two_matching_activity_buttons_are_ambiguous(self):
        await self.assert_manual(message(
            502, types.KeyboardButtonCallback(JOIN, b'draw-a'),
            types.KeyboardButtonCallback(JOIN, b'draw-b'), text='请选择抽奖活动', reply=501))

    async def test_no_matching_activity_button_is_manual(self):
        await self.assert_manual(message(
            502, types.KeyboardButtonCallback('查看记录', b'history'),
            types.KeyboardButtonCallback('帮助', b'help'), text='请选择功能', reply=501), 'mini_app')

    async def test_ambiguous_group_entry_cannot_start_or_click(self):
        # The initial event matched, but the live keyboard now has two activities.
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, START),
                                     types.KeyboardButtonCallback(LABEL, b'another'), group=True)
        self.client.response = quiz()
        await self.trigger()
        await self.wait_for_runs()
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_group_verification_prompt_blocks_first_callback(self):
        self.client.source = message(81, types.KeyboardButtonCallback(LABEL, b'claim'),
                                     group=True, text='领取红包需要人机验证')

        async def finish(request):
            await self.client.deliver(message(502, text='活动已结束'))

        self.client.on_click = finish
        await self.trigger('auto')
        await self.wait_for_runs()
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_two_numerically_equal_quiz_answers_are_ambiguous(self):
        await self.assert_manual(message(
            502, types.KeyboardButtonCallback('A. 27', b'a'),
            types.KeyboardButtonCallback('B. 27.0', b'b'), text='6 × 4 + 3 = ?', reply=501), 'quiz')

    async def test_separate_verification_prompt_stops_later_quiz(self):
        self.during_start(message(502, text='请先完成人机验证', reply=501),
                          quiz(503), message(504, text='活动已结束', reply=501))
        await self.trigger()
        await self.wait_for_runs()
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual(self.client.requests, [])

    async def test_join_button_edited_to_verification_before_click_is_manual(self):
        button = types.KeyboardButtonCallback(JOIN, b'join')
        edited = asyncio.Event()

        def edit_on_read(number):
            if number == 502 and self.client.reads.count(502) == 2:
                self.client.private[number] = message(502, button, text='请完成人机验证', reply=501)
                edited.set()

        self.client.on_read = edit_on_read
        await self.assert_manual(message(502, button, text='参与本次抽奖活动', reply=501))
        self.assertTrue(edited.is_set(), 'The edit must occur before the callback is submitted')

    async def assert_verification_alert_stops_flow(self, url=None):
        self.group_callback()
        self.client.response = quiz()
        call = workflow.PacketClient.__call__

        async def callback(client, request):
            result = await call(client, request)
            if request.msg_id == 81:
                if not url:
                    await client.deliver(quiz(reply=None))
                    await client.deliver(message(503, text='活动已结束'))
                return types.messages.BotCallbackAnswer(
                    cache_time=0, alert=True, message='请先在私聊完成人机验证', url=url)
            return result

        with patch.object(workflow.PacketClient, '__call__', callback):
            await self.trigger()
            await self.wait_for_runs()
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim')])
        self.assertFalse(self.client.sends)

    async def test_callback_verification_alert_stops_queued_quiz(self):
        await self.assert_verification_alert_stops_flow()

    async def test_callback_verification_alert_blocks_start_link(self):
        await self.assert_verification_alert_stops_flow(START)

    async def test_private_quiz_received_before_group_rpc_is_not_ours(self):
        self.group_callback()
        before = []

        async def unrelated_quiz():
            before.append(len(self.client.requests))
            await self.client.deliver(quiz(501, answer=b'old', reply=None))

        async def finish(request):
            if request.msg_id == 81:
                await self.client.deliver(message(502, text='活动已结束'))

        self.on_group_recheck(unrelated_quiz)
        self.client.on_click = finish
        await self.trigger()
        await self.wait_for_runs()
        self.assertEqual(before, [0])
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim')])

    async def test_matching_reply_number_in_another_peer_is_rejected(self):
        reply = quiz(reply=501)
        # Even a matching bare ID cannot make a channel into the bot's private chat.
        reply.reply_to.reply_to_peer_id = types.PeerChannel(BOT_ID)
        await self.assert_manual(reply, 'quiz')

    async def test_explicit_same_bot_reply_during_start_is_answered_once(self):
        self.client.response = quiz(reply=501)
        self.client.response.reply_to.reply_to_peer_id = types.PeerUser(BOT_ID)
        await self.trigger()
        await self.settled('submitted')
        self.assertEqual(self.clicks(), [(BOT_ID, 502, b'correct')])

    async def test_reworded_question_cannot_resubmit_same_callback(self):
        self.client.response = quiz()

        async def reword(request):
            if len(self.client.requests) == 1:
                await self.client.deliver(quiz(text='6 × 4 + 3 = ?'), edited=True)
                await self.client.deliver(message(503, text='答题成功', reply=501))
                await self.client.deliver(message(504, text='领取成功', reply=501))

        self.client.on_click = reword
        await self.trigger(questions=2)
        await self.wait_for_runs()
        self.assertEqual(self.clicks(), [(BOT_ID, 502, b'correct')])

    async def test_private_monitor_does_not_reclick_reserved_answer(self):
        monitor = dict(name='普通私聊监听', kind='monitor', account_id=self.account['id'],
                       target=str(BOT_ID), match={'buttons': ['B. 27']},
                       steps=[dict(type='click', text='B. 27')])
        response = await self.http.post('/api/tasks', headers=self.headers, json=monitor)
        self.assertEqual(response.status, 201, await response.text())
        # Control: the ordinary rule must work outside a packet conversation.
        await self.client.deliver(quiz(499, answer=b'ordinary', reply=None))
        await self.wait_for_runs()
        self.assertEqual(self.clicks(), [(BOT_ID, 499, b'ordinary')])

        self.client.response = quiz()
        await self.trigger()
        await self.wait_for_runs()
        actions = (await self.detail())['actions']
        self.assertEqual([a['message_id'] for a in actions
                          if a['type'] == 'click' and a['status'] == 'submitted'], [502])
        # An edit arriving after the private conversation closed must not reassign it.
        await self.client.deliver(quiz(), edited=True)
        await self.wait_for_runs()
        self.assertEqual(self.clicks(), [(BOT_ID, 499, b'ordinary'), (BOT_ID, 502, b'correct')])

    async def test_overflow_stops_before_any_queued_answer(self):
        # A single burst exceeds the 16-update inbox before its first consumer turn.
        self.during_start(*(quiz(number) for number in range(502, 519)))
        await self.trigger()
        await self.wait_for_runs()
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual(self.client.requests, [])

    async def test_overflow_while_reading_a_quiz_blocks_that_answer_too(self):
        self.client.response = quiz()
        read = self.client.get_messages
        burst = asyncio.Event()

        async def burst_during_read(entity, **kwargs):
            if kwargs.get('ids') == 502 and not burst.is_set():
                burst.set()
                for number in range(503, 520):
                    await self.client.deliver(quiz(number))
            return await read(entity, **kwargs)

        self.client.get_messages = burst_during_read
        await self.trigger()
        await self.wait_for_runs()
        self.assertTrue(burst.is_set())
        self.assertEqual(self.client.requests, [])

    async def private_prompt(self, button):
        self.client.response = message(502, button, text='参与本次抽奖活动', reply=501)
        await self.trigger('mini_app')
        await self.settled('prompt')
        detail = await self.detail()
        self.assertFalse(self.client.requests)
        return detail['mini_app']

    async def assert_invalidated(self, prompt):
        response = await self.open(prompt)
        self.assertEqual(response.status, 409)
        self.assertNotIn('url', await response.json())
        self.assertFalse(self.client.requests)
        self.assertNotIn('mini_app', await self.detail())

    async def test_unique_private_join_still_requires_confirmation_for_the_webview(self):
        self.client.response = message(
            502, types.KeyboardButtonCallback(JOIN, b'join'), text='参与本次抽奖活动', reply=501)

        async def send_app(request):
            if request.msg_id == 502:
                await self.client.deliver(message(
                    503, types.KeyboardButtonWebView(JOIN, WEB), text='抽奖入口', reply=502))

        self.client.on_click = send_app
        await self.trigger('mini_app')
        await self.settled('prompt')
        prompt = (await self.detail())['mini_app']
        self.assertEqual(self.clicks(), [(BOT_ID, 502, b'join')])
        self.assertEqual(len(self.client.requests), 1)
        response = await self.open(prompt)
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual((await response.json())['url'], WEB_RESULT)
        self.assertEqual((await self.open(prompt)).status, 409)
        self.assertEqual(len(self.client.requests), 2)
        self.assertIsInstance(self.client.requests[-1], functions.messages.RequestWebViewRequest)

    async def test_private_prompt_edited_to_photo_cannot_open_webview(self):
        prompt = await self.private_prompt(types.KeyboardButtonWebView(JOIN, WEB))
        self.client.private[502].media = types.MessageMediaPhoto()
        await self.assert_invalidated(prompt)

    async def test_removed_group_button_invalidates_private_webview(self):
        prompt = await self.private_prompt(types.KeyboardButtonWebView(JOIN, WEB))
        self.client.source = message(81, group=True, text='红包已结束')
        await self.engine.handle_event(self.account['id'], dict(
            self.event, edited=True, text='红包已结束', buttons=[]))
        await self.assert_invalidated(prompt)

    async def test_deleted_group_message_invalidates_private_simple_webview(self):
        prompt = await self.private_prompt(types.KeyboardButtonSimpleWebView(JOIN, WEB))
        self.client.source = None  # No edit event reaches the gateway.
        await self.assert_invalidated(prompt)

    async def test_replaced_group_start_invalidates_private_app_deep_link(self):
        prompt = await self.private_prompt(types.KeyboardButtonUrl(JOIN, APP))
        replacement = 'https://t.me/packet_test_bot?start=different-activity'
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, replacement), group=True)
        await self.assert_invalidated(prompt)

    async def test_cancel_during_source_recheck_is_cancelled(self):
        self.group_callback()
        reading = asyncio.Event()

        async def block():
            reading.set()
            await asyncio.Event().wait()

        self.on_group_recheck(block)
        await self.trigger()
        async with asyncio.timeout(2):
            await reading.wait()
            response = await self.http.post(self.path + '/cancel', headers=self.headers, json={})
        self.assertEqual(response.status, 200, await response.text())
        self.assertFalse(self.client.requests or self.client.sends)
        detail = await self.detail()
        self.assertEqual(detail['run']['status'], 'cancelled')
        for action in detail['actions']:
            self.assertEqual(action['status'], 'cancelled')

    async def test_cancel_after_callback_submission_remains_unknown(self):
        self.group_callback()
        submitted = asyncio.Event()

        async def block(request):
            submitted.set()
            await asyncio.Event().wait()

        self.client.on_click = block
        await self.trigger()
        async with asyncio.timeout(2):
            await submitted.wait()
            response = await self.http.post(self.path + '/cancel', headers=self.headers, json={})
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(self.clicks(), [(int(GROUP_ID), 81, b'claim')])
        detail = await self.detail()
        self.assertEqual(detail['run']['status'], 'unknown')
        self.assertEqual([a['status'] for a in detail['actions']], ['unknown'])

    async def test_cancel_during_webview_validation_is_cancelled(self):
        prompt = await self.private_prompt(types.KeyboardButtonWebView(JOIN, WEB))
        read = self.client.get_messages
        reading, release = asyncio.Event(), asyncio.Event()

        async def blocked_read(entity, **kwargs):
            reading.set()
            await release.wait()
            return await read(entity, **kwargs)

        self.client.get_messages = blocked_read
        async with asyncio.timeout(2):
            opening = asyncio.create_task(self.open(prompt))
            try:
                await reading.wait()
                cancel = await self.http.post(self.path + '/cancel', headers=self.headers, json={})
            finally:
                release.set()
                response = await opening
        self.assertEqual(cancel.status, 200, await cancel.text())
        self.assertEqual(response.status, 409)
        self.assertNotIn('url', await response.json())
        self.assertEqual(self.client.requests, [])
        self.assertEqual((await self.detail())['run']['status'], 'cancelled')

    async def test_logout_after_webview_submission_hides_url_and_preserves_unknown(self):
        prompt = await self.private_prompt(types.KeyboardButtonWebView(JOIN, WEB))
        call = workflow.PacketClient.__call__
        logout_status = []

        async def revoke_before_response(client, request):
            result = await call(client, request)
            if isinstance(request, functions.messages.RequestWebViewRequest):
                async with self.http.post('/api/auth/logout', headers=self.headers, json={}) as logout:
                    logout_status.append(logout.status)
            return result

        with patch.object(workflow.PacketClient, '__call__', revoke_before_response):
            response = await self.open(prompt)
        self.assertEqual(logout_status, [200])
        self.assertEqual(len(self.client.requests), 1)
        self.assertEqual(response.status, 401)
        self.assertNotIn('url', await response.json())
        self.assertNotIn(WEB_RESULT, await response.text())
        self.assertEqual(self.store.get_run(self.run_id)['status'], 'unknown')
