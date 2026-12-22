"""Offline Telegram wire types and a real V3 HTTP server, never a network bot."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer
from telethon import functions, types, utils

from task_manager.api import RUNTIME, create_app
from task_manager.config import Settings
from task_manager.control_bot import ControlBot
from task_manager.gateway import TelethonGateway
from task_manager.models import DomainError, validate_task
from tests_v3.test_gateway import VirtualClient


BOT_ID = 777
GROUP_ID = '-1000000000123'
START = 'https://t.me/packet_test_bot?start=opaque-activity'
APP = 'https://t.me/packet_test_bot/play?startapp=private-activity'
WEB = 'https://example.invalid/draw?invite=synthetic'
WEB_RESULT = 'https://example.invalid/draw#test-data'
LABEL = '领取红包'
JOIN = '参与抽奖'


def message(number, *buttons, text='群红包', group=False, sender=BOT_ID, reply=None):
    return types.Message(
        id=number, peer_id=types.PeerChannel(123) if group else types.PeerUser(sender),
        from_id=types.PeerUser(sender), message=text, out=False,
        reply_to=types.MessageReplyHeader(reply_to_msg_id=reply) if reply else None,
        reply_markup=types.ReplyInlineMarkup([types.KeyboardButtonRow(list(buttons))]) if buttons else None,
    )


def quiz(number=502, text='请计算：6 × 4 + 3 = ?', answer=b'correct', reply=501):
    return message(number, types.KeyboardButtonCallback('A. 24', b'other'),
                   types.KeyboardButtonCallback('B. 27', answer), text=text, reply=reply)


class PacketClient(VirtualClient):
    def __init__(self, folder):
        super().__init__(folder / 'offline', {}, {})
        self.bot = types.User(BOT_ID, bot=True, username='packet_test_bot', access_hash=10)
        self.user = types.User(123, is_self=True)
        self.group = types.InputPeerChannel(123, 44)
        self.source = message(81, types.KeyboardButtonUrl(LABEL, START), group=True)
        self.private = {}
        self.response = None
        self.callback_url = None
        self.launch = WEB_RESULT
        self.on_read = None
        self.on_click = None

    async def get_entity(self, target):
        if target in (BOT_ID, '@packet_test_bot'):
            return self.bot
        if target == int(GROUP_ID):
            return self.group
        return types.User(1122, bot=False)

    async def get_input_entity(self, target):
        return await self.get_entity(target)

    async def get_messages(self, entity, **kwargs):
        if 'limit' in kwargs:
            return [message(500)]
        msg_id = kwargs['ids']
        if utils.get_peer_id(entity) == int(GROUP_ID):
            return self.source
        self.reads.append(msg_id)
        if self.on_read:
            self.on_read(msg_id)
        return self.private.get(msg_id)

    async def deliver(self, msg, edited=False):
        self.private[msg.id] = msg
        handler, _ = self.handlers[int(edited)]
        await handler(SimpleNamespace(message=msg, chat_id=msg.chat_id, sender_id=msg.sender_id,
                                      sender=self.bot))

    async def send_message(self, entity, text, **kwargs):
        self.sends.append((entity.id, text))
        if self.response:
            # Simulate an update arriving before the /start result.
            await self.deliver(self.response)
        return SimpleNamespace(id=501)

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, functions.messages.GetBotCallbackAnswerRequest):
            if self.on_click:
                await self.on_click(request)
            # Default single-question fixtures finish with a receipt. Multi-step
            # fixtures supply their own updates and can keep the DM window open.
            return types.messages.BotCallbackAnswer(
                cache_time=0, url=self.callback_url if request.msg_id == 81 else None,
                message='领取成功' if not self.on_click and request.msg_id != 81 else None)
        if isinstance(request, (functions.messages.RequestWebViewRequest, functions.messages.RequestSimpleWebViewRequest)):
            return SimpleNamespace(url=self.launch)
        raise AssertionError('Unexpected Telegram request')


class PacketFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.gateway = TelethonGateway(1, 'virtual', root / 'sessions')
        settings = Settings(data_dir=root, mode='live', seed_demo=False, admin_password='synthetic-password-only',
                            control_bot_admin_id=123)
        self.app = create_app(settings, gateway=self.gateway)
        self.http = TestClient(TestServer(self.app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)
        self.rt = self.app[RUNTIME]
        self.store = self.rt.store
        self.engine = self.rt.engine
        login = await self.http.post('/api/auth/login', json=dict(username='admin', password=settings.admin_password))
        self.headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
        self.account = self.store.create_account('测试', mode='live', account_id='tg_123')
        self.client = PacketClient(root)
        await self.client.connect()
        await self.gateway._adopt_client(self.account, self.client, guard=lambda: True)
        self.store.set_account_status('tg_123', 'online')

    def draft(self, mode='quiz', **options):
        packet = {'mode': mode, 'bot': '@packet_test_bot', **options}
        return dict(name='红包', account_id='tg_123', kind='monitor', target=GROUP_ID,
                    match={'buttons': [LABEL], 'include': ['红包']},
                    steps=[dict(type='click', text=LABEL, packet=packet)])

    async def trigger(self, mode='quiz', **options):
        result = await self.http.post('/api/tasks', headers=self.headers, json=self.draft(mode, **options))
        self.assertEqual(result.status, 201, await result.text())
        self.task = await result.json()
        self.assertEqual(self.task['steps'][0]['packet']['bot'], str(BOT_ID))
        self.event = dict(target=GROUP_ID, message_id=81, text='群红包', buttons=[LABEL],
                          sender=str(self.client.source.sender_id))
        run, = await self.engine.handle_event('tg_123', self.event)
        self.run_id = run['id']
        self.path = '/api/runs/' + self.run_id

    async def settled(self, expected):
        async with asyncio.timeout(2):
            while True:
                run = self.store.get_run(self.run_id)
                if run['status'] != 'running' and run['status'] != 'queued':
                    self.assertEqual(run['status'], expected, run['reason'])
                    return run
                if expected == 'prompt' and self.engine.mini_apps.details(self.run_id):
                    return self.engine.mini_apps.details(self.run_id)
                await asyncio.sleep(.005)

    async def open(self, prompt):
        return await self.http.post(self.path + '/open-app', headers=self.headers,
                                    json={'request_id': prompt['request_id']})

    async def test_start_and_early_private_reply_submit_only_the_unique_option(self):
        self.client.response = quiz()
        await self.trigger()
        await self.settled('submitted')
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual([(r.msg_id, r.data) for r in self.client.requests], [(502, b'correct')])
        actions = self.store.list_actions(self.run_id)
        self.assertEqual([(r['type'], r['status']) for r in actions],
                         [('send', 'submitted'), ('click', 'submitted')])
        self.assertFalse(self.gateway._lease('tg_123').packet_inboxes)
        await self.engine.handle_event('tg_123', dict(self.event, edited=True))
        self.assertEqual(len(self.client.requests), 1)
        public = await (await self.http.get(self.path)).text()
        for secret in ('opaque-activity', 'correct', '请计算', 'B. 27'):
            self.assertNotIn(secret, public)

    async def test_forwarded_entry_from_admin_routes_once_through_the_other_bot(self):
        saved = await self.http.post('/api/tasks', headers=self.headers, json=self.draft('auto'))
        self.assertEqual(saved.status, 201, await saved.text())
        self.client.response = quiz()
        async def reply_to_click(request):
            if request.msg_id == 502:
                await self.client.deliver(message(503, types.KeyboardButtonCallback(JOIN, b'join'), reply=502))
            elif request.msg_id == 503:
                await self.client.deliver(message(504, text='参与成功', reply=503))
        self.client.on_click = reply_to_click
        bot = ControlBot(self.rt)
        private = dict(is_private=True, sender_id=123, chat_id=123)
        forwarded = SimpleNamespace(**private, raw_text='转发文字不是活动样本', fwd_from=types.MessageFwdHeader(
            date=None, from_id=types.PeerChannel(123), channel_post=81,
        ), respond=AsyncMock(return_value=SimpleNamespace(id=981)))
        await bot.on_message(forwarded)
        callback = forwarded.respond.await_args.kwargs['buttons'][0][0].data
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.client.sends + self.client.requests, [])

        click = SimpleNamespace(**private, data=callback, message_id=981, edit=AsyncMock(), answer=AsyncMock())
        await bot.on_callback(click)
        run, = self.store.list_runs()
        self.run_id = run['id']
        await self.settled('submitted')
        self.assertEqual(self.client.sends, [(BOT_ID, '/start opaque-activity')])
        self.assertEqual([(request.msg_id, request.data) for request in self.client.requests],
                         [(502, b'correct'), (503, b'join')])
        await bot.on_callback(click)
        await bot.on_message(forwarded)
        self.assertIn('已有执行记录', forwarded.respond.await_args.args[0])
        runs = await self.engine.handle_event('tg_123', dict(run['event'], edited=True))
        self.assertEqual([item['id'] for item in runs], [self.run_id])
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.client.requests), 2)

    async def test_group_callback_can_return_a_start_link(self):
        self.client.source = message(81, types.KeyboardButtonCallback(LABEL, b'claim'), group=True)
        self.client.callback_url = START
        self.client.response = quiz()
        await self.trigger()
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'claim', b'correct'])
        self.assertEqual(len(self.client.sends), 1)
        self.assertEqual([a['type'] for a in self.store.list_actions(self.run_id)], ['click', 'send', 'click'])

    async def test_two_questions_and_repeated_event_do_not_double_click(self):
        self.client.response = quiz()
        async def response(request):
            if request.msg_id == 502:
                await self.client.deliver(quiz(), edited=True)
                await self.client.deliver(quiz(503, '30-3=?', b'second'))
            elif request.msg_id == 503:
                await self.client.deliver(message(504, text='领取成功', reply=503))
        self.client.on_click = response
        await self.trigger(questions=2)
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct', b'second'])

    async def test_changed_button_on_readback_is_not_clicked(self):
        self.client.response = quiz()
        def swap(msg_id):
            if len(self.client.reads) == 2:
                self.client.private[msg_id] = quiz(answer=b'changed')
        self.client.on_read = swap
        await self.trigger()
        await self.settled('failed')
        self.assertEqual(self.client.requests, [])

    async def test_newer_unrelated_private_reply_is_not_used(self):
        self.client.response = quiz(reply=495)
        await self.trigger()
        await self.settled('failed')
        self.assertEqual(self.client.requests, [])

    async def test_different_bot_link_never_receives_the_parameter(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, 'https://t.me/other_bot?start=x'), group=True)
        await self.trigger()
        await self.settled('failed')
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_non_bot_rejected_at_save(self):
        result = await self.http.post('/api/tasks', headers=self.headers, json=self.draft(bot='@person'))
        self.assertEqual(result.status, 422)
        self.assertIn('steps.0.packet.bot', (await result.json())['error']['fields'])
        self.assertFalse(self.store.list_tasks())

    async def test_ambiguous_options_or_human_check_stops_without_clicking(self):
        self.client.response = quiz(text='人机验证：6 × 4 + 3 = ?')
        await self.trigger()
        await self.settled('failed')
        self.assertFalse(self.client.requests)

    async def test_mini_app_uses_one_authorized_confirmation_without_storing_the_url(self):
        self.client.response = message(502, types.KeyboardButtonWebView(JOIN, WEB), reply=501)
        await self.trigger('mini_app')
        prompt = await self.settled('prompt')
        self.assertFalse(self.client.requests)
        self.assertEqual(prompt['origin'], 'https://example.invalid')
        detail = await (await self.http.get(self.path)).json()
        self.assertEqual(detail['mini_app']['request_id'], prompt['request_id'])
        pending = (await (await self.http.get('/api/runs/pending-apps')).json())['items']
        self.assertEqual(pending, [dict(run_id=self.run_id, task_name='红包')])
        self.assertNotIn('invite', json.dumps(detail))
        self.assertEqual((await self.http.post(self.path + '/open-app', json=prompt)).status, 403)
        self.assertEqual((await self.open({'request_id': 'wrong'})).status, 409)
        first, second = await asyncio.gather(self.open(prompt), self.open(prompt))
        self.assertEqual(sorted([first.status, second.status]), [200, 409])
        response = first if first.status == 200 else second
        self.assertEqual((await response.json())['url'], WEB_RESULT)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(len(self.client.requests), 1)
        self.assertIsInstance(self.client.requests[0], functions.messages.RequestWebViewRequest)
        await self.settled('submitted')
        self.assertNotIn('test-data', json.dumps(self.store.get_run(self.run_id)))
        self.assertFalse(self.engine.mini_apps.pending())

    async def test_deep_link_requires_user_and_returns_checked_telegram_address(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, APP), group=True)
        await self.trigger('auto')
        prompt = await self.settled('prompt')
        self.assertTrue(prompt['telegram'])
        self.assertFalse(self.client.sends or self.client.requests)
        self.assertEqual((await (await self.open(prompt)).json())['url'], APP)
        await self.settled('submitted')

    async def test_changed_join_button_invalidates_prompt(self):
        self.client.response = message(502, types.KeyboardButtonWebView(JOIN, WEB), reply=501)
        await self.trigger('mini_app')
        prompt = await self.settled('prompt')
        self.client.private[502] = message(502, types.KeyboardButtonWebView(JOIN, WEB + 'changed'), reply=501)
        self.assertEqual((await self.open(prompt)).status, 409)
        self.assertFalse(self.client.requests)
        await self.settled('cancelled')

    async def test_disabled_task_cancels_prompt(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, APP), group=True)
        await self.trigger('auto')
        prompt = await self.settled('prompt')
        await self.http.patch('/api/tasks/' + self.task['id'], headers=self.headers,
                              json={'revision': 1, 'enabled': False})
        self.assertEqual((await self.open(prompt)).status, 409)
        await self.settled('cancelled')
        self.assertFalse(self.client.sends or self.client.requests)

    async def test_expiry_never_launches_app(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, APP), group=True)
        with patch.object(self.engine.mini_apps, 'lifetime', .03):
            await self.trigger('mini_app')
            await self.settled('cancelled')
        self.assertFalse(self.client.requests or self.engine.mini_apps.pending())

    async def test_unsupported_link_stays_manual(self):
        self.client.source = message(81, types.KeyboardButtonUrl(LABEL, 'https://example.invalid/claim'), group=True)
        await self.trigger('auto')
        await self.settled('failed')
        self.assertFalse(self.client.requests or self.client.sends)

    async def test_wait_releases_on_stop_and_blocks_late_question(self):
        await self.trigger()
        async with asyncio.timeout(2):
            while not self.client.sends:
                await asyncio.sleep(.005)
        await self.engine.cancel(self.run_id)
        await self.client.deliver(quiz())
        self.assertFalse(self.client.requests)
        await self.settled('cancelled')

    async def test_offline_trial_checks_ordinary_options_without_touching_telegram(self):
        path = '/api/tasks/simulate-quiz'
        response = await self.http.post(path, headers=self.headers,
                                        json={'text': '6×4+3=?', 'buttons': ['B. 27', 'A. 3']})
        self.assertEqual((await response.json())['selected_button'], 'B. 27')
        self.assertFalse(self.client.requests or self.client.sends or self.store.list_runs())
        self.assertEqual((await self.http.post(path, json={})).status, 403)

    def test_invalid_flows_and_overlong_wait_ranges_are_rejected(self):
        for rule in [dict(timeout=4), dict(timeout=301), dict(questions=0), dict(questions=4),
                     dict(mode='other'), dict(bot='-123'), dict(join_text=''), dict(quiz=True)]:
            with self.subTest(rule=rule), self.assertRaises(DomainError):
                validate_task(self.draft(**rule))
        data = self.draft()
        for steps in [[data['steps'][0], {'type': 'send', 'text': 'extra'}],
                      [{'type': 'wait', 'seconds': 2, 'max_seconds': 1}, *data['steps']],
                      [{'type': 'wait', 'seconds': 0, 'max_seconds': 3600}] * 3 + data['steps']]:
            with self.subTest(steps=steps), self.assertRaises(DomainError):
                validate_task(dict(data, steps=steps))
