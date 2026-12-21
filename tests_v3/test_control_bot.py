"""Exercise the private V3 bot without connecting to Telegram."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from telethon import types

from task_manager.config import Settings
from task_manager.control_bot import ControlBot
from task_manager.gateway import FakeGateway
from task_manager.runtime import Runtime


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
        event.data = b'v3:tasks:0'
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
        valid = self.event(token)
        await self.bot.on_callback(valid)
        await self.bot.on_callback(valid)
        valid.answer.assert_awaited_once()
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
        self.assertTrue(self.runtime.store.get_task(self.task['id'])['enabled'])
        await self.bot.on_callback(self.event(await self.prepare('toggle')))
        self.assertFalse(self.runtime.store.get_task(self.task['id'])['enabled'])
        self.assertEqual(self.gateway.calls, [])

    async def test_runs_only_after_verifying_the_expected_bot(self):
        client = SimpleNamespace(start=AsyncMock(), get_me=AsyncMock(return_value=SimpleNamespace(
            bot=True, id=12345, username='offline_test_bot')),
            add_event_handler=Mock(), disconnect=AsyncMock(),
            run_until_disconnected=asyncio.Event().wait)
        with patch('task_manager.control_bot.TelegramClient', return_value=client):
            listening = asyncio.create_task(self.bot.run())
            try:
                async with asyncio.timeout(2):
                    while not self.bot.online:
                        await asyncio.sleep(.005)
                self.assertEqual(client.add_event_handler.call_count, 2)
            finally:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)
        client.disconnect.assert_awaited_once()
        self.assertFalse(self.bot.online)
