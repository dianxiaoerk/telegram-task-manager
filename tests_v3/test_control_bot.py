"""Exercise the private V3 bot without connecting to Telegram."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from telethon import types
from telethon.client.buttons import ButtonMethods
from telethon.tl.functions.bots import SetBotCommandsRequest
from telethon.tl.types import BotCommandScopeDefault, ReplyInlineMarkup, ReplyKeyboardMarkup

from task_manager.config import Settings
from task_manager.control_bot import (
    ADD_KEY, CONSOLE_KEY, RUNS_KEY, SETTINGS_KEY, TASKS_KEY, ControlBot,
)
from task_manager.gateway import FakeGateway
from task_manager.runtime import Runtime


def assert_markup_kind(test, markup):
    built = ButtonMethods.build_reply_markup(markup)
    if isinstance(built, ReplyKeyboardMarkup):
        test.assertFalse(any(isinstance(b, types.KeyboardButtonCallback) for r in built.rows for b in r.buttons))
    else:
        test.assertIsInstance(built, ReplyInlineMarkup)
    return built


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = Settings(data_dir=Path(temp.name), seed_demo=False, control_bot_admin_id=123,
                                 control_bot_token='12345:synthetic-test-only-not-a-secret')
        self.gateway = FakeGateway(simulation_delay=0)
        self.runtime = Runtime(self.settings, self.gateway)
        await self.runtime.start()
        self.addAsyncCleanup(self.runtime.close)
        account = self.runtime.store.create_account('测试账号')
        await self.runtime.sync_account(account['id'])
        self.task = self.runtime.store.create_task({
            'name': '测试签到', 'kind': 'sign', 'account_id': account['id'],
            'target': '@test_bot', 'steps': [{'type': 'send', 'text': '签到'}],
        })
        self.bot = ControlBot(self.runtime)

    def event(self, data=b'', **changes):
        fields = dict(is_private=True, sender_id=123, chat_id=123, message_id=7, data=data,
                      raw_text='/start', respond=AsyncMock(), edit=AsyncMock(), answer=AsyncMock())
        return SimpleNamespace(**(fields | changes))

    async def prepare(self, action):
        event = self.event(f"v3:{action}:{self.task['id']}:{self.task['revision']}".encode())
        await self.bot.on_callback(event)
        return event.edit.await_args.kwargs['buttons'][0][0].data

    async def test_menu_and_callbacks_require_private_admin(self):
        for event in (self.event(sender_id=321), self.event(is_private=False), self.event(chat_id=-123)):
            await self.bot.on_message(event)
            await self.bot.on_callback(event)
            event.respond.assert_not_awaited()
            event.edit.assert_not_awaited()
            event.answer.assert_not_awaited()
        event = self.event()
        await self.bot.on_message(event)
        self.assertIn('V3', event.respond.await_args.args[0])
        self.assertIsInstance(assert_markup_kind(self, event.respond.await_args.kwargs['buttons']), ReplyInlineMarkup)
        event = self.event(b'v3:tasks:0')
        await self.bot.on_callback(event)
        self.assertIn('测试签到', event.edit.await_args.kwargs['buttons'][0][0].text)
        self.assertEqual(self.gateway.calls, [])

    async def test_forward_without_source_asks_for_message_link(self):
        event = self.event(raw_text='领取红包', fwd_from=SimpleNamespace(
            from_id=types.PeerUser(777), channel_post=None,
        ))
        await self.bot.on_message(event)
        self.assertIn('复制原消息链接', event.respond.await_args.args[0])
        self.assertEqual(self.runtime.store.list_runs(), [])
        self.assertEqual(self.gateway.calls, [])

    async def test_pasted_link_requires_confirmation_and_rereads_the_original(self):
        self.runtime.store.create_task({
            'name': '红包', 'kind': 'monitor', 'account_id': self.task['account_id'],
            'target': '-1000000000123', 'steps': [{'type': 'click', 'text': '领取红包'}],
            'match': {'include': ['红包'], 'buttons': ['领取红包']},
        })
        body = dict(text='第一份红包', buttons=['领取红包'], sender='777', sender_username=None)
        self.gateway.read_message_sample = AsyncMock(side_effect=[body, {**body, 'text': '不同的红包'}])
        event = self.event(raw_text='https://t.me/c/123/81', respond=AsyncMock(return_value=SimpleNamespace(id=9)))
        await self.bot.on_message(event)
        button = event.respond.await_args.kwargs['buttons'][0][0]
        self.assertEqual(button.text, '领取红包')
        self.assertEqual(self.runtime.store.list_runs(), [])
        click = self.event(button.data, message_id=9)
        await self.bot.on_callback(click)
        self.assertIn('原消息已修改', click.answer.await_args.args[0])
        self.assertEqual(self.runtime.store.list_runs(), [])
        self.assertEqual(self.gateway.calls, [])

    async def test_giveaway_preview_labels_participation_separately(self):
        saved = self.runtime.store.create_task({
            'name': '群组抽奖', 'kind': 'monitor', 'account_id': self.task['account_id'],
            'target': '-1000000000123', 'match': {'buttons': ['报名']},
            'steps': [{'type': 'click', 'text': '报名', 'activity': 'giveaway'}],
        })
        self.assertEqual(saved['steps'][0]['activity'], 'giveaway')
        self.gateway.read_message_sample = AsyncMock(return_value=dict(
            text='活动公告', buttons=['报名'], sender='777', sender_username=None,
        ))
        event = self.event(raw_text='https://t.me/c/123/81', respond=AsyncMock(return_value=SimpleNamespace(id=13)))
        await self.bot.on_message(event)
        self.assertEqual(event.respond.await_args.kwargs['buttons'][0][0].text, '参与抽奖')
        self.assertEqual(self.gateway.calls, [])

    async def test_confirms_one_manual_run_and_rejects_replay_or_other_message(self):
        token = await self.prepare('run')
        self.assertEqual(self.runtime.store.list_runs(), [])
        wrong = self.event(token, message_id=99)
        await self.bot.on_callback(wrong)
        wrong.answer.assert_awaited_once()
        self.assertTrue(wrong.answer.await_args.kwargs['alert'])
        valid = self.event(token)
        replay = self.event(token)
        await self.bot.on_callback(valid)
        await self.bot.on_callback(replay)
        valid.answer.assert_awaited_once_with()
        replay.answer.assert_awaited_once()
        self.assertTrue(replay.answer.await_args.kwargs['alert'])
        async with asyncio.timeout(2):
            while self.runtime.store.list_runs()[0]['status'] != 'submitted':
                await asyncio.sleep(.005)
        self.assertEqual(len(self.runtime.store.list_runs()), 1)
        self.assertEqual([call['text'] for call in self.gateway.calls], ['签到'])

    async def test_toggle_rechecks_revision_and_changes_no_other_tasks(self):
        token = await self.prepare('toggle')
        self.task = self.runtime.store.update_task(self.task['id'], 1, {'name': '修改后的签到'})
        stale = self.event(token)
        await self.bot.on_callback(stale)
        stale.answer.assert_awaited_once()
        self.assertTrue(stale.answer.await_args.kwargs['alert'])
        self.assertTrue(self.runtime.store.get_task(self.task['id'])['enabled'])
        fresh = self.event(await self.prepare('toggle'))
        await self.bot.on_callback(fresh)
        fresh.answer.assert_awaited_once_with()
        self.assertFalse(self.runtime.store.get_task(self.task['id'])['enabled'])
        self.assertEqual(self.gateway.calls, [])

    def fake_client(self, *, on_rpc=None):
        class FakeClient:
            def __init__(self):
                self.start = AsyncMock()
                self.get_me = AsyncMock(return_value=SimpleNamespace(
                    bot=True, id=12345, username='offline_test_bot'))
                self.add_event_handler = Mock()
                self.disconnect = AsyncMock()
                self.rpc = AsyncMock(side_effect=on_rpc)
                self.disconnected = asyncio.Event()
                self.ready = asyncio.Event()

            def __call__(self, request):
                async def run():
                    try:
                        return await self.rpc(request)
                    finally:
                        self.ready.set()
                return run()

            async def run_until_disconnected(self):
                await self.disconnected.wait()

        return FakeClient()

    async def test_runs_only_after_verifying_the_expected_bot(self):
        client = self.fake_client()
        with patch('telethon.TelegramClient', return_value=client):
            listening = asyncio.create_task(self.bot.run())
            try:
                async with asyncio.timeout(2):
                    await client.ready.wait()
                self.assertTrue(self.bot.online)
                self.assertEqual(client.add_event_handler.call_count, 2)
                self.assertEqual(client.rpc.await_count, 1)
                self.assertIsInstance(client.rpc.await_args.args[0], SetBotCommandsRequest)
            finally:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)
        client.disconnect.assert_awaited_once()
        self.assertFalse(self.bot.online)

    def assert_reply_keyboard(self, buttons):
        markup = assert_markup_kind(self, buttons)
        self.assertIsInstance(markup, ReplyKeyboardMarkup)
        self.assertTrue(markup.resize)
        labels = [[b.text for b in row.buttons] for row in markup.rows]
        self.assertEqual(labels, [[TASKS_KEY, RUNS_KEY], [CONSOLE_KEY, SETTINGS_KEY]])
        self.assertEqual(len(markup.rows), 2)

    def assert_inline_menu(self, buttons):
        self.assertIsInstance(assert_markup_kind(self, buttons), ReplyInlineMarkup)

    async def test_reply_keyboard_and_inline_buttons_never_mix(self):
        for trigger in ('/start', '/settings', '设置', '⚙️', SETTINGS_KEY):
            event = self.event(raw_text=trigger)
            await self.bot.on_message(event)
            self.assertEqual(event.respond.await_count, 2)
            first, second = event.respond.await_args_list
            self.assert_reply_keyboard(first.kwargs['buttons'])
            self.assert_inline_menu(second.kwargs['buttons'])

    async def test_menu_buttons_and_legacy_text_map_to_expected_views(self):
        for trigger in (TASKS_KEY, '/tasks'):
            event = self.event(raw_text=trigger)
            await self.bot.on_message(event)
            self.assertIn('V3 任务', event.respond.await_args.args[0])
            self.assertIn('测试签到', event.respond.await_args.kwargs['buttons'][0][0].text)
            self.assert_inline_menu(event.respond.await_args.kwargs['buttons'])
        for trigger in (RUNS_KEY, '/runs'):
            event = self.event(raw_text=trigger)
            await self.bot.on_message(event)
            self.assertTrue(event.respond.await_args.args[0].startswith('最近运行'))
            self.assert_inline_menu(event.respond.await_args.kwargs['buttons'])

    async def test_console_and_add_task_buttons_open_urls_without_hash(self):
        self.bot.settings = Settings(**{
            **self.bot.settings.__dict__, 'public_origin': 'https://tasks.example.com',
        })
        console = self.event(raw_text=CONSOLE_KEY)
        await self.bot.on_message(console)
        self.assertIn('https://tasks.example.com/tasks', console.respond.await_args.args[0])
        self.assertNotIn('#', console.respond.await_args.args[0])
        self.assert_reply_keyboard(console.respond.await_args.kwargs['buttons'])

        add = self.event(raw_text=ADD_KEY)
        await self.bot.on_message(add)
        self.assertIn('添加', add.respond.await_args.args[0])
        self.assertIn('https://tasks.example.com/tasks', add.respond.await_args.args[0])
        self.assert_reply_keyboard(add.respond.await_args.kwargs['buttons'])

    async def test_console_and_add_task_without_public_origin(self):
        self.assertIsNone(self.bot.settings.public_origin)
        for trigger in (CONSOLE_KEY, ADD_KEY):
            event = self.event(raw_text=trigger)
            await self.bot.on_message(event)
            text = event.respond.await_args.args[0]
            self.assertIn('暂未配置公网访问地址', text)
            self.assertNotIn('127.0.0.1', text)
            self.assertNotIn(str(self.bot.settings.port), text)
            self.assert_reply_keyboard(event.respond.await_args.kwargs['buttons'])

    async def test_unknown_text_gets_keyboard_hint_and_redacted_log(self):
        secret_text = '秘密内容-12345-super-private-message'
        event = self.event(raw_text='  ' + secret_text + '  ', sender_name='some_username')
        with self.assertLogs('task_manager.control_bot', level='INFO') as logs:
            await self.bot.on_message(event)
        self.assertIn('小键盘', event.respond.await_args.args[0])
        self.assertIn('/start', event.respond.await_args.args[0])
        self.assert_reply_keyboard(event.respond.await_args.kwargs['buttons'])
        joined = '\n'.join(logs.output)
        self.assertNotIn(secret_text, joined)
        self.assertNotIn('some_username', joined)
        self.assertNotIn('sender_id=123', joined)

    async def test_legacy_and_unknown_callbacks_are_answered_and_reply_with_keyboard(self):
        for data in (b'tp:today:0', b'menu_main', b'v3:bogus', b''):
            event = self.event(data=data)
            await self.bot.on_callback(event)
            event.answer.assert_awaited_once()
            self.assertTrue(event.answer.await_args.kwargs['alert'])
            self.assertIn('小键盘', event.answer.await_args.args[0])
            event.edit.assert_not_awaited()
            self.assert_reply_keyboard(event.respond.await_args.kwargs['buttons'])

    async def test_successful_and_failed_v3_callbacks_answer_exactly_once(self):
        ok = self.event(b'v3:tasks:0')
        await self.bot.on_callback(ok)
        ok.answer.assert_awaited_once_with()
        ok.edit.assert_awaited_once()

        prepare = self.event(f"v3:run:{self.task['id']}:{self.task['revision']}".encode())
        await self.bot.on_callback(prepare)
        prepare.answer.assert_awaited_once_with()
        confirm_data = prepare.edit.await_args.kwargs['buttons'][0][0].data
        first = self.event(confirm_data, message_id=prepare.message_id)
        second = self.event(confirm_data, message_id=prepare.message_id)
        await self.bot.on_callback(first)
        await self.bot.on_callback(second)
        first.answer.assert_awaited_once_with()
        second.answer.assert_awaited_once()
        self.assertTrue(second.answer.await_args.kwargs['alert'])
        async with asyncio.timeout(2):
            while not self.runtime.store.list_runs() or self.runtime.store.list_runs()[0]['status'] != 'submitted':
                await asyncio.sleep(.005)

    async def test_callback_edit_exception_still_keeps_answer_single(self):
        event = self.event(b'v3:tasks:0', edit=AsyncMock(side_effect=RuntimeError('boom 123 secret')))
        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
            await self.bot.on_callback(event)
        event.answer.assert_awaited_once_with()
        self.assertNotIn('boom', '\n'.join(logs.output))

    async def test_unauthorized_users_are_silent_and_redacted(self):
        text = '机密消息-unauthorized-secret'
        for kwargs in (
            {'sender_id': 999, 'chat_id': 999},
            {'is_private': False, 'chat_id': -100123456789},
            {'chat_id': 456},
        ):
            event = self.event(raw_text=text, data=b'v3:tasks:0', **kwargs)
            with self.assertLogs('task_manager.control_bot', level='INFO') as logs:
                await self.bot.on_message(event)
                await self.bot.on_callback(event)
            event.respond.assert_not_awaited()
            event.edit.assert_not_awaited()
            event.answer.assert_not_awaited()
            joined = '\n'.join(logs.output)
            self.assertNotIn(text, joined)
            self.assertNotIn('999', joined)
            self.assertNotIn('100123456789', joined)
            self.assertNotIn(str(self.bot.settings.control_bot_admin_id), joined)

    async def test_register_commands_request_shape(self):
        calls = []

        async def on_rpc(request):
            calls.append(request)
            return True

        client = self.fake_client(on_rpc=on_rpc)
        self.assertTrue(await self.bot.register_commands(client))
        self.assertEqual(len(calls), 1)
        req = calls[0]
        self.assertIsInstance(req, SetBotCommandsRequest)
        self.assertIsInstance(req.scope, BotCommandScopeDefault)
        self.assertEqual(req.lang_code, '')
        self.assertEqual([c.command for c in req.commands], ['start', 'tasks', 'runs', 'settings'])
        for command in req.commands:
            self.assertTrue(command.description)

    async def test_register_commands_degrades_gracefully_on_rpc_error(self):
        secret_token = '12345:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456'
        client = self.fake_client(on_rpc=AsyncMock(
            side_effect=RuntimeError(f'rpc failed with {secret_token} and https://t.me/+secret')))
        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
            ok = await self.bot.register_commands(client)
        self.assertFalse(ok)
        joined = '\n'.join(logs.output)
        self.assertIn('RuntimeError', joined)
        self.assertNotIn(secret_token, joined)
        self.assertNotIn('t.me', joined)

    async def test_run_registers_commands_and_survives_command_rpc_failure(self):
        for rpc_fails in (False, True):
            async def on_rpc(request):
                if rpc_fails:
                    raise RuntimeError('SetBotCommands failed')
                return True

            client = self.fake_client(on_rpc=on_rpc)
            with patch('telethon.TelegramClient', return_value=client):
                task = asyncio.create_task(self.bot.run())
                try:
                    if rpc_fails:
                        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
                            async with asyncio.timeout(2):
                                await client.ready.wait()
                            await asyncio.sleep(0)
                        self.assertTrue(any('command menu' in line and 'RuntimeError' in line for line in logs.output))
                    else:
                        async with asyncio.timeout(2):
                            await client.ready.wait()
                        await asyncio.sleep(0)
                    self.assertTrue(self.bot.online)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(client.rpc.await_count, 1)
            self.assertIsInstance(client.rpc.await_args.args[0], SetBotCommandsRequest)
            self.assertFalse(self.bot.online)
