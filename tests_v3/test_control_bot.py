"""Exercise the private V3 bot without connecting to Telegram."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from telethon import types
from telethon.client.buttons import ButtonMethods
from telethon.tl.functions.bots import ResetBotCommandsRequest, SetBotCommandsRequest
from telethon.tl.types import BotCommandScopeDefault, ReplyInlineMarkup, ReplyKeyboardMarkup

from task_manager.config import Settings
from task_manager.control_bot import (
    ADD_KEY, CONSOLE_KEY, RUNS_KEY, SETTINGS_KEY, TASKS_KEY, ControlBot,
)
from task_manager.gateway import FakeGateway
from task_manager.runtime import Runtime


def assert_markup_kind(test, markup):
    if markup is None:
        return None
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
        self.account = account
        self.task = self.runtime.store.create_task({
            'name': '测试签到', 'kind': 'sign', 'account_id': account['id'],
            'target': '@test_bot', 'steps': [{'type': 'send', 'text': '签到'}],
        })
        self.bot = ControlBot(self.runtime)
        self._next_mid = 100

    def event(self, data=b'', **changes):
        fields = dict(is_private=True, sender_id=123, chat_id=123, message_id=7,
                      data=data, raw_text='/start', fwd_from=None,
                      edit=AsyncMock(), answer=AsyncMock())
        merged = fields | changes
        if 'respond' not in changes:
            merged['respond'] = AsyncMock(return_value=SimpleNamespace(id=merged['message_id']))
        return SimpleNamespace(**merged)

    async def prepare(self, action):
        event = self.event(f"v3:{action}:{self.task['id']}:{self.task['revision']}".encode())
        await self.bot.on_callback(event)
        return event.edit.await_args.kwargs['buttons'][0][0].data

    def assert_reply_keyboard(self, buttons):
        markup = assert_markup_kind(self, buttons)
        self.assertIsInstance(markup, ReplyKeyboardMarkup)
        self.assertTrue(markup.resize)
        labels = [[b.text for b in row.buttons] for row in markup.rows]
        self.assertEqual(labels, [[TASKS_KEY, RUNS_KEY], [ADD_KEY, CONSOLE_KEY]])
        self.assertEqual(len(markup.rows), 2)

    def assert_inline_menu(self, buttons):
        self.assertIsInstance(assert_markup_kind(self, buttons), ReplyInlineMarkup)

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

    # -------------------- baseline behavior --------------------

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
        self.assert_inline_menu(event.respond.await_args.kwargs['buttons'])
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
        event = self.event(raw_text='https://t.me/c/123/81',
                           respond=AsyncMock(return_value=SimpleNamespace(id=9)))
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
        event = self.event(raw_text='https://t.me/c/123/81',
                           respond=AsyncMock(return_value=SimpleNamespace(id=13)))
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

    async def test_multi_wave_details_and_manual_confirm_default_wave(self):
        self.task = self.runtime.store.update_task(self.task['id'], self.task['revision'], {
            'schedule': {'time': '10:20', 'timezone': 'Asia/Shanghai'},
            'steps': [
                {'type': 'send', 'text': '早'},
                {'type': 'send', 'text': '中', 'at': '14:30'},
                {'type': 'send', 'text': '晚', 'at': '20:00'},
                {'type': 'send', 'text': '深夜', 'at': '23:30'},
            ],
        })
        text, _ = self.bot.task_details(self.task)
        self.assertIn('每天 10:20 等 4 个时段', text)
        self.task = self.runtime.store.update_task(self.task['id'], self.task['revision'], {
            'steps': self.task['steps'][:3],
        })
        text, _ = self.bot.task_details(self.task)
        self.assertIn('每天 10:20、14:30、20:00', text)
        callback_data = await self.prepare('run')
        token = callback_data.decode().split(':')[-1]
        record = self.bot.confirmations[token]
        self.assertEqual(record.wave_index, 0)
        # Confirm default wave 0 executes only wave 0.
        event = self.event(callback_data)
        await self.bot.on_callback(event)
        async with asyncio.timeout(2):
            while not self.runtime.store.list_runs() or self.runtime.store.list_runs()[0]['status'] in ('queued', 'running'):
                await asyncio.sleep(.01)
        self.assertEqual([c['text'] for c in self.gateway.calls], ['早'])
        # Next prepare selects earliest unreserved wave (wave 1, 14:30).
        event2 = self.event(f"v3:run:{self.task['id']}:{self.task['revision']}".encode())
        await self.bot.on_callback(event2)
        self.assertIn('时段 14:30（第 2/3 时段）', event2.edit.await_args.args[0])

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

    # -------------------- command reset & 4-key keyboard --------------------

    async def test_runs_only_after_verifying_the_expected_bot(self):
        client = self.fake_client()
        with patch('telethon.TelegramClient', return_value=client):
            listening = asyncio.create_task(self.bot.run())
            try:
                async with asyncio.timeout(2):
                    await client.ready.wait()
                self.assertTrue(self.bot.online)
                self.assertEqual(client.add_event_handler.call_count, 2)
                self.assertIsInstance(client.rpc.await_args.args[0], ResetBotCommandsRequest)
            finally:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)
        client.disconnect.assert_awaited_once()
        self.assertFalse(self.bot.online)

    async def test_reset_commands_request_shape(self):
        calls = []

        async def on_rpc(request):
            calls.append(request)
            return True

        client = self.fake_client(on_rpc=on_rpc)
        self.assertTrue(await self.bot.reset_commands(client))
        self.assertEqual(len(calls), 1)
        req = calls[0]
        self.assertIsInstance(req, ResetBotCommandsRequest)
        self.assertNotIsInstance(req, SetBotCommandsRequest)
        self.assertIsInstance(req.scope, BotCommandScopeDefault)
        self.assertEqual(req.lang_code, '')

        with patch('telethon.TelegramClient', return_value=client):
            client.rpc.reset_mock()
            client.ready.clear()
            task = asyncio.create_task(self.bot.run())
            try:
                async with asyncio.timeout(2):
                    await client.ready.wait()
                sent_types = [c.args[0].__class__.__name__ for c in client.rpc.call_args_list]
                self.assertIn('ResetBotCommandsRequest', sent_types)
                self.assertNotIn('SetBotCommandsRequest', sent_types)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_reset_commands_degrades_gracefully_on_rpc_error(self):
        secret_token = '12345:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456'
        client = self.fake_client(on_rpc=AsyncMock(
            side_effect=RuntimeError(f'rpc failed with {secret_token} and https://t.me/+secret')))
        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
            ok = await self.bot.reset_commands(client)
        self.assertFalse(ok)
        joined = '\n'.join(logs.output)
        self.assertIn('RuntimeError', joined)
        self.assertNotIn(secret_token, joined)
        self.assertNotIn('t.me', joined)

        failing_client = self.fake_client(on_rpc=AsyncMock(
            side_effect=RuntimeError(f'reset boom {secret_token}')))
        with patch('telethon.TelegramClient', return_value=failing_client):
            task = asyncio.create_task(self.bot.run())
            try:
                async with asyncio.timeout(2):
                    while not self.bot.online or failing_client.rpc.await_count == 0:
                        await asyncio.sleep(.005)
                await asyncio.sleep(.01)
                self.assertTrue(self.bot.online)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.bot.online)

    async def test_menu_keyboard_is_4_keys_without_settings_and_never_mixes_inline(self):
        for trigger in ('/start', '/settings', '设置', '⚙️', SETTINGS_KEY):
            event = self.event(raw_text=trigger)
            await self.bot.on_message(event)
            self.assertEqual(event.respond.await_count, 2)
            first, second = event.respond.await_args_list
            self.assert_reply_keyboard(first.kwargs['buttons'])
            self.assert_inline_menu(second.kwargs['buttons'])
            self.assertTrue(self.bot._keyboard_synced)

    async def test_first_tasks_or_runs_syncs_keyboard_once_without_spam(self):
        for key in (TASKS_KEY, RUNS_KEY):
            self.bot._keyboard_synced = False
            first = self.event(raw_text=key)
            await self.bot.on_message(first)
            self.assertEqual(first.respond.await_count, 2)
            calls = first.respond.await_args_list
            self.assert_reply_keyboard(calls[0].kwargs['buttons'])
            self.assert_inline_menu(calls[1].kwargs['buttons'])
            self.assertTrue(self.bot._keyboard_synced)

            second = self.event(raw_text=key)
            await self.bot.on_message(second)
            self.assertEqual(second.respond.await_count, 1)
            self.assert_inline_menu(second.respond.await_args.kwargs['buttons'])

        for cmd in ('/tasks', '/runs'):
            self.bot._keyboard_synced = False
            event = self.event(raw_text=cmd)
            await self.bot.on_message(event)
            self.assertEqual(event.respond.await_count, 2)
            self.assert_reply_keyboard(event.respond.await_args_list[0].kwargs['buttons'])

        self.bot._keyboard_synced = False
        slash = self.event(raw_text='/tasks')
        await self.bot.on_message(slash)
        self.assertEqual(slash.respond.await_count, 2)
        again = self.event(raw_text=SETTINGS_KEY)
        await self.bot.on_message(again)
        self.assertEqual(again.respond.await_count, 2)
        self.assert_reply_keyboard(again.respond.await_args_list[0].kwargs['buttons'])

    async def test_console_button_syncs_keyboard_and_shows_no_hash_url(self):
        from dataclasses import replace
        self.bot.settings = replace(self.bot.settings, public_origin='https://tasks.example.com')
        console = self.event(raw_text=CONSOLE_KEY)
        await self.bot.on_message(console)
        self.assertIn('https://tasks.example.com/tasks', console.respond.await_args.args[0])
        self.assertNotIn('#', console.respond.await_args.args[0])
        self.assert_reply_keyboard(console.respond.await_args.kwargs['buttons'])
        self.assertTrue(self.bot._keyboard_synced)

        from dataclasses import replace as _replace
        self.bot.settings = _replace(self.bot.settings, public_origin=None)
        offline = self.event(raw_text=CONSOLE_KEY)
        await self.bot.on_message(offline)
        self.assertIn('暂未配置公网访问地址', offline.respond.await_args.args[0])
        self.assert_reply_keyboard(offline.respond.await_args.kwargs['buttons'])

    # -------------------- on_callback robustness (P2-2) --------------------

    async def test_callback_pre_edit_exception_answers_once_with_alert(self):
        secret = 'secret-db-err-token'
        with patch.object(self.runtime.store, 'get_task', side_effect=RuntimeError(secret)):
            event = self.event(f"v3:task:{self.task['id']}".encode())
            with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
                await self.bot.on_callback(event)
        event.answer.assert_awaited_once()
        self.assertTrue(event.answer.await_args.kwargs['alert'])
        self.assertNotIn(secret, event.answer.await_args.args[0])
        event.edit.assert_not_awaited()
        self.assertNotIn(secret, '\n'.join(logs.output))

    async def test_answer_callback_failure_is_redacted_and_non_fatal(self):
        secret = 'secret-answer-crash'
        bad_answer = AsyncMock(side_effect=RuntimeError(secret))
        normal = self.event(b'v3:tasks:0', answer=bad_answer)
        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
            await self.bot.on_callback(normal)
        normal.answer.assert_awaited_once_with()
        normal.edit.assert_awaited_once()
        self.assertNotIn(secret, '\n'.join(logs.output))

        legacy_answer = AsyncMock(side_effect=RuntimeError(secret))
        legacy = self.event(b'tp:today:0', answer=legacy_answer)
        with self.assertLogs('task_manager.control_bot', level='WARNING') as logs:
            await self.bot.on_callback(legacy)
        legacy.answer.assert_awaited_once()
        self.assertTrue(legacy.answer.await_args.kwargs['alert'])
        self.assert_reply_keyboard(legacy.respond.await_args.kwargs['buttons'])
        self.assertNotIn(secret, '\n'.join(logs.output))

    async def test_legacy_and_unknown_callbacks_are_answered_and_reply_with_keyboard(self):
        for data in (b'tp:today:0', b'menu_main', b'v3:bogus', b''):
            event = self.event(data=data)
            await self.bot.on_callback(event)
            event.answer.assert_awaited_once()
            self.assertTrue(event.answer.await_args.kwargs['alert'])
            self.assertIn('小键盘', event.answer.await_args.args[0])
            event.edit.assert_not_awaited()
            self.assert_reply_keyboard(event.respond.await_args.kwargs['buttons'])
            self.assertTrue(self.bot._keyboard_synced)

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
            forged = self.event(raw_text='➕ 添加任务', data=b'v3:new:abcdefgh:abcdefgh:k:sign', **kwargs)
            with self.assertLogs('task_manager.control_bot', level='INFO') as logs:
                for ev in (event, forged):
                    await self.bot.on_message(ev)
                    await self.bot.on_callback(ev)
            for ev in (event, forged):
                ev.respond.assert_not_awaited()
                ev.edit.assert_not_awaited()
                ev.answer.assert_not_awaited()
            joined = '\n'.join(logs.output)
            self.assertNotIn(text, joined)
            self.assertNotIn('999', joined)
            self.assertNotIn('100123456789', joined)
            self.assertNotIn(str(self.bot.settings.control_bot_admin_id), joined)
        self.assertFalse(self.bot.creator.is_active())

    # -------------------- wizard priorities & 31dfc9d compatibility --------------------

    async def test_primary_keys_and_cancel_interrupt_wizard(self):
        for key in (TASKS_KEY, RUNS_KEY, CONSOLE_KEY, ADD_KEY, SETTINGS_KEY):
            start_ev = self.event(raw_text=ADD_KEY)
            await self.bot.on_message(start_ev)
            self.assertTrue(self.bot.creator.is_active())
            switch = self.event(raw_text=key)
            await self.bot.on_message(switch)
            if key == ADD_KEY:
                self.assertTrue(self.bot.creator.is_active())
            else:
                self.assertFalse(self.bot.creator.is_active())

        self.bot.creator.cancel()
        start_ev = self.event(raw_text=ADD_KEY)
        await self.bot.on_message(start_ev)
        cancel_ev = self.event(raw_text='/cancel')
        await self.bot.on_message(cancel_ev)
        self.assertFalse(self.bot.creator.is_active())
        self.assertIn('已取消', cancel_ev.respond.await_args.args[0])
        self.assert_reply_keyboard(cancel_ev.respond.await_args.kwargs['buttons'])

    async def test_wizard_target_consumes_tme_link_and_after_cancel_preview_works(self):
        self.bot.settings = replace_mode(self.bot.settings, 'live')
        await self.bot.on_message(self.event(raw_text=ADD_KEY))
        session = self.bot.creator.session
        self.assertEqual(session.step, 'kind')
        cb_ev = self.event(self._kind_cb(session, 'sign').encode(), message_id=session.message_id)
        await self.bot.on_callback(cb_ev)
        self.assertEqual(self.bot.creator.active_step(), 'target')

        with patch.object(self.bot.creator, '_resolve_if_live', new=AsyncMock(return_value='-100123')):
            link_ev = self.event(raw_text='https://t.me/c/123/81')
            with patch.object(self.bot, 'packet_message', new=AsyncMock()) as packet_mock:
                await self.bot.on_message(link_ev)
                packet_mock.assert_not_awaited()
        self.assertNotEqual(self.bot.creator.active_step(), 'target')
        self.assertEqual(link_ev.respond.await_args.kwargs['buttons'][0][0].text, '💬 发送固定内容/指令')

        cancel_ev = self.event(raw_text='/cancel')
        await self.bot.on_message(cancel_ev)
        self.assertFalse(self.bot.creator.is_active())
        with patch.object(self.bot, 'packet_message', new=AsyncMock()) as packet_mock:
            after = self.event(raw_text='https://t.me/c/123/81')
            await self.bot.on_message(after)
            packet_mock.assert_awaited_once()

    async def test_sign_content_step_accepts_slash_command_without_leaving_wizard(self):
        await self.bot.on_message(self.event(raw_text=ADD_KEY))
        session = self.bot.creator.session
        outcome = await self.bot.creator.handle_callback(
            self.event(message_id=session.message_id), self._kind_cb(session, 'sign'))
        self.assertEqual(outcome.kind, 'inline')
        session.values['sign_mode'] = 'send'
        self.bot.creator._touch(session, 'sign_content')
        await self.bot.on_message(self.event(raw_text='/start'))
        self.assertTrue(self.bot.creator.is_active())
        self.assertEqual(self.bot.creator.session.values.get('sign_text'), '/start')
        self.assertEqual(self.bot.creator.active_step(), 'schedule')

    def _kind_cb(self, session, preset):
        buttons = self.bot.creator._render(session).buttons
        for row in buttons:
            for btn in row:
                if btn.data.decode().endswith(f':k:{preset}'):
                    return btn.data.decode()
        raise AssertionError('preset button not found')

    async def test_legacy_inline_details_label_red_packet_and_giveaway(self):
        pkt = self.runtime.store.create_task({
            'name': '红包活动', 'kind': 'monitor', 'account_id': self.account['id'],
            'target': '-1000000000123', 'steps': [{'type': 'click', 'text': '领取红包', 'activity': 'red_packet'}],
            'match': {'buttons': ['领取红包']},
        })
        text, _ = self.bot.task_details(pkt)
        self.assertIn('群组抢红包', text)
        give = self.runtime.store.create_task({
            'name': '抽奖活动', 'kind': 'monitor', 'account_id': self.account['id'],
            'target': '-1000000000123', 'steps': [{'type': 'click', 'text': '参与抽奖', 'activity': 'giveaway'}],
            'match': {'buttons': ['参与抽奖']},
        })
        text, _ = self.bot.task_details(give)
        self.assertIn('群组抽奖', text)

    async def test_tracked_works_when_runtime_lacks_draining_and_inflight(self):
        minimal = SimpleNamespace(settings=self.settings, store=self.runtime.store,
                                  gateway=self.gateway, engine=self.runtime.engine)
        bot = ControlBot(minimal)
        await bot.on_message(self.event(raw_text='/start'))
        cb = self.event(b'v3:tasks:0')
        await bot.on_callback(cb)
        cb.answer.assert_awaited_once_with()
        cb.edit.assert_awaited_once()

        class Draining:
            draining = True
            inflight = 0
            settings = self.settings
        draining = Draining()
        d_bot = ControlBot(draining)
        ev = self.event()
        await d_bot.on_message(ev)
        ev.respond.assert_not_awaited()
        self.assertEqual(draining.inflight, 0)


def replace_mode(settings, mode):
    from dataclasses import replace
    return replace(settings, mode=mode)
