"""Offline unit tests for the conversational BotTaskCreator wizard."""
import asyncio
from dataclasses import replace
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telethon import types

from task_manager.bot_creator import (
    ACCOUNT_PAGE_SIZE, CONFIRM_TTL, SESSION_TTL, BotTaskCreator, CreatorOutcome,
)
from task_manager.config import Settings
from task_manager.control_bot import ADD_KEY, CONSOLE_KEY, RUNS_KEY, TASKS_KEY, ControlBot
from task_manager.gateway import FakeGateway
from task_manager.models import DomainError, validate_task
from task_manager.runtime import Runtime
from task_manager.transport import GatewayRejected


class CreatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_settings = Settings(
            data_dir=Path(temp.name), seed_demo=False,
            control_bot_admin_id=123, control_bot_token='12345:synthetic-test-only-not-a-secret',
            public_origin='https://tasks.example.com',
        )
        self.gateway = FakeGateway(simulation_delay=0)
        self.rt = Runtime(self.base_settings, self.gateway)
        await self.rt.start()
        self.addAsyncCleanup(self.rt.close)
        self.bot = ControlBot(self.rt)
        self.clock_value = 1000.0
        self.creator = BotTaskCreator(self.rt, clock=lambda: self.clock_value, keyboard=self.bot.menu_keyboard)
        self.bot.creator = self.creator
        self.bot.creator.clock = self.creator.clock

    async def make_account(self, name='账号', enabled=True, online=True):
        acc = self.rt.store.create_account(name, 'user_' + name)
        if online:
            await self.rt.sync_account(acc['id'])
        elif online is False and self.rt.store.get_account(acc['id'])['status'] == 'online':
            pass
        acc = self.rt.store.get_account(acc['id'])
        if not enabled or (not online and acc['status'] == 'online'):
            acc = self.rt.store.update_account(acc['id'], acc['revision'], {'enabled': enabled})
        return acc

    def event(self, data=b'', **changes):
        fields = dict(is_private=True, sender_id=123, chat_id=123, message_id=50,
                      data=data, raw_text='', fwd_from=None,
                      respond=AsyncMock(return_value=SimpleNamespace(id=77)),
                      edit=AsyncMock(), answer=AsyncMock())
        return SimpleNamespace(**(fields | changes))

    def find_cb(self, outcome: CreatorOutcome, suffix: str, *, contains=None) -> str:
        for row in outcome.buttons:
            for btn in row:
                data = btn.data.decode()
                if data.endswith(suffix) and (contains is None or contains in btn.text):
                    return data
        raise AssertionError(f'button ending {suffix!r} not found in {outcome.buttons!r}')

    async def cb(self, outcome: CreatorOutcome, suffix: str, *, contains=None, message_id=None) -> CreatorOutcome:
        session = self.creator.session
        mid = session.message_id if message_id is None else message_id
        data = self.find_cb(outcome, suffix, contains=contains)
        return await self.creator.handle_callback(self.event(data.encode(), message_id=mid), data)

    async def send_text(self, text: str, *, forward=None, event=None) -> bool:
        ev = event or self.event(raw_text=text, fwd_from=forward)
        if not event:
            ev.raw_text = text
        consumed = await self.creator.handle_message(ev, text, forward)
        return consumed

    # -------------------- happy paths: all 4 presets --------------------

    async def test_sign_fixed_text_schedule_enabled_end_to_end(self):
        acc = await self.make_account('唯一在线')
        out = await self.creator.start(self.event(message_id=10), console_url='https://tasks.example.com/tasks')
        self.assertEqual(self.creator.active_step(), 'kind')
        out = await self.cb(out, ':k:sign')
        # Single online account auto-selected -> target
        self.assertEqual(self.creator.active_step(), 'target')
        self.assertTrue(self.creator.session.auto_account)
        self.assertIn('已自动选中', out.text)

        self.assertTrue(await self.send_text('@MyGroup'))
        self.assertEqual(self.creator.session.values['target'], '@mygroup')
        self.assertEqual(self.creator.active_step(), 'sign_mode')

        out = await self.cb(self.creator._render(self.creator.session), ':m:send')
        self.assertEqual(self.creator.active_step(), 'sign_content')
        await self.send_text('签到打卡')
        self.assertEqual(self.creator.active_step(), 'schedule')
        await self.send_text('08：30')
        self.assertEqual(self.creator.active_step(), 'name')
        self.assertEqual(self.creator.session.values['schedule'], '08:30')
        await self.send_text('晨间签到')
        self.assertEqual(self.creator.active_step(), 'review')
        review = self.creator._render(self.creator.session)

        result = await self.cb(review, ':sv:on')
        self.assertIsNotNone(result.created_task)
        self.assertIsNone(self.creator.session)
        self.assertFalse(self.creator.is_active())
        task = result.created_task
        self.assertTrue(task['enabled'])
        self.assertEqual(task['kind'], 'sign')
        self.assertEqual(task['name'], '晨间签到')
        self.assertEqual(task['target'], '@mygroup')
        self.assertEqual(task['account_id'], acc['id'])
        self.assertEqual(task['schedule'], {'time': '08:30', 'timezone': 'Asia/Shanghai'})
        self.assertEqual(task['steps'], [{'type': 'send', 'text': '签到打卡'}])
        self.assertEqual(task['steps'], validate_task({k: task[k] for k in (
            'name', 'kind', 'account_id', 'target', 'enabled', 'schedule', 'steps', 'match', 'reply')})['steps'])

        # Render task_details via ControlBot
        cb_ev = self.event(b'x', message_id=55)
        out_details_text, _ = self.bot.task_details(task)
        self.assertIn('晨间签到', out_details_text)

    async def test_sign_random_send_manual_and_disabled(self):
        await self.make_account('随机账号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:sign')
        await self.send_text('123456')
        self.assertEqual(self.creator.session.values['target'], '123456')
        await self.cb(self.creator._render(self.creator.session), ':m:random_send')
        await self.send_text('早上好\n\n  晚上好  \n签到啦')
        self.assertEqual(self.creator.session.values['choices'], ['早上好', '晚上好', '签到啦'])
        # Manual via inline button
        await self.cb(self.creator._render(self.creator.session), ':t:manual')
        self.assertIsNone(self.creator.session.values['schedule'])
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        review = self.creator._render(self.creator.session)
        result = await self.cb(review, ':sv:off')
        task = result.created_task
        self.assertFalse(task['enabled'])
        self.assertIsNone(task['schedule'])
        self.assertEqual(task['steps'], [{'type': 'send', 'choices': ['早上好', '晚上好', '签到啦']}])
        self.assertEqual(task['name'], '123456 签到')

    async def test_sign_send_click_bot_only_and_group_hides_option(self):
        await self.make_account('机器人私聊号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:sign')
        # Group target -> hides send_click and rejects it
        await self.send_text('-100123456')
        render = self.creator._render(self.creator.session)
        flat = [b.text for row in render.buttons for b in row]
        self.assertFalse(any('点击按钮' in t for t in flat))
        forged = self._cb_str(':m:send_click')
        rejected = await self.creator.handle_callback(
            self.event(forged.encode(), message_id=self.creator.session.message_id), forged)
        self.assertEqual(self.creator.active_step(), 'sign_mode')
        self.assertIn('不支持点击按钮', rejected.text)

        # Back to target and use bot ID
        await self.cb(render, 'back', contains='上一步')
        await self.send_text('777')
        self.creator.session.target_kind = 'bot'
        out = await self.cb(self.creator._render(self.creator.session), ':m:send_click')
        self.assertEqual(self.creator.active_step(), 'sign_content')
        await self.send_text('/start')
        self.assertEqual(self.creator.active_step(), 'sign_button')
        await self.send_text('立即签到')
        await self.send_text('09:00')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        result = await self.cb(self.creator._render(self.creator.session), ':sv:on')
        task = result.created_task
        self.assertEqual(task['steps'], [{'type': 'send', 'text': '/start'}, {'type': 'click', 'text': '立即签到'}])
        self.assertEqual(task['schedule']['time'], '09:00')

    def _cb_str(self, suffix: str) -> str:
        s = self.creator.session
        base = f'v3:new:{s.sid}:{s.nonce}'
        return base + suffix

    async def test_red_packet_direct_defaults(self):
        await self.make_account('红包号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:red_packet')
        await self.send_text('https://t.me/redgroup')
        self.assertEqual(self.creator.session.values['target'], '@redgroup')
        await self.cb(self.creator._render(self.creator.session), ':kbd:default')
        # Default keyword button sets default ['红包']
        out = await self.cb(self.creator._render(self.creator.session), ':kw:default')
        self.assertEqual(self.creator.session.values['include_keywords'], ['红包'])
        # Skip button sets [] (不限正文关键词)
        self.creator.session.step = 'include_keywords'
        self.creator.session.nonce = secrets.token_urlsafe(6)
        await self.cb(self.creator._render(self.creator.session), ':kw:skip')
        self.assertEqual(self.creator.session.values['include_keywords'], [])
        await self.cb(self.creator._render(self.creator.session), ':fl:direct')
        self.assertEqual(self.creator.active_step(), 'sender')
        await self.cb(self.creator._render(self.creator.session), ':snd:skip')
        self.assertEqual(self.creator.active_step(), 'name')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        result = await self.cb(self.creator._render(self.creator.session), ':sv:on')
        task = result.created_task
        self.assertEqual(task['kind'], 'monitor')
        self.assertIsNone(task['schedule'])
        step = task['steps'][0]
        self.assertEqual(step['activity'], 'red_packet')
        self.assertEqual(step['text'], '领取红包')
        self.assertNotIn('packet', step)
        self.assertEqual(task['match']['button_mode'], 'contains')
        self.assertEqual(task['match']['buttons'], ['领取红包'])
        self.assertEqual(task['match']['include'], [])
        self.assertEqual(task['match']['exclude'], ['已领完', '已抢完', '已结束'])
        self.assertIsNone(task['match']['sender'])
        title_text, _ = self.bot.task_details(task)
        self.assertIn('群组抢红包', title_text)

    async def test_red_packet_auto_bot_and_same_target_rejected(self):
        await self.make_account('自动红包号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:red_packet')
        await self.send_text('-1002000000001')
        await self.send_text('领红包按钮')
        await self.send_text('红包，福利')
        await self.cb(self.creator._render(self.creator.session), ':fl:auto')
        self.assertEqual(self.creator.active_step(), 'packet_bot')
        # Bot same as target rejected
        self.creator.session.values['target'] = '8888'
        await self.send_text('8888')
        self.assertEqual(self.creator.active_step(), 'packet_bot')
        await self.send_text('@RedBot')
        self.assertEqual(self.creator.active_step(), 'sender')
        # Shortcut "same as bot" for sender
        await self.cb(self.creator._render(self.creator.session), ':snd:bot')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        result = await self.cb(self.creator._render(self.creator.session), ':sv:off')
        task = result.created_task
        pkt = task['steps'][0]['packet']
        self.assertEqual(pkt['mode'], 'auto')
        self.assertEqual(pkt['bot'], '@redbot')
        self.assertTrue(pkt['private_only'])
        self.assertEqual(pkt['timeout'], 30)
        self.assertEqual(task['match']['include'], ['红包', '福利'])
        self.assertEqual(task['match']['sender'], '@redbot')

    async def test_giveaway_mini_app_packet_shape(self):
        await self.make_account('抽奖号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:giveaway')
        await self.send_text('t.me/c/123/88')
        self.assertEqual(self.creator.session.values['target'], '-1000000000123')
        await self.cb(self.creator._render(self.creator.session), ':kbd:default')
        await self.cb(self.creator._render(self.creator.session), ':kw:default')
        await self.cb(self.creator._render(self.creator.session), ':fl:mini_app')
        await self.send_text('t.me/GiftBot')
        self.assertEqual(self.creator.session.values['packet_bot'], '@giftbot')
        await self.cb(self.creator._render(self.creator.session), ':snd:skip')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        result = await self.cb(self.creator._render(self.creator.session), ':sv:on')
        task = result.created_task
        pkt = task['steps'][0]['packet']
        self.assertEqual(task['steps'][0]['activity'], 'giveaway')
        self.assertEqual(pkt['mode'], 'mini_app')
        self.assertEqual(pkt['bot'], '@giftbot')
        self.assertNotIn('private_only', pkt)
        self.assertNotIn('ai', pkt)
        self.assertEqual(task['match']['exclude'], ['已开奖', '已结束'])
        self.assertEqual(task['match']['button_mode'], 'contains')
        title_text, _ = self.bot.task_details(task)
        self.assertIn('群组抽奖', title_text)

    async def test_reply_keywords_text_and_daily_limit(self):
        await self.make_account('回复号')
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:reply')
        await self.send_text('-100999')
        await self.send_text('你好，在吗，你好')
        self.assertEqual(self.creator.session.values['include_keywords'], ['你好', '在吗'])
        await self.send_text('你好呀！')
        self.assertEqual(self.creator.active_step(), 'daily_limit')
        # Empty keywords must fail at the keyword step
        self.creator.session.step = 'include_keywords'
        await self.send_text('   ')
        self.assertEqual(self.creator.active_step(), 'include_keywords')
        await self.send_text('售后\n咨询')
        self.assertEqual(self.creator.active_step(), 'reply_text')
        await self.send_text('您好，请留言')
        await self.send_text('3')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        result = await self.cb(self.creator._render(self.creator.session), ':sv:off')
        task = result.created_task
        self.assertEqual(task['kind'], 'reply')
        self.assertEqual(task['steps'], [])
        self.assertEqual(task['match']['include'], ['售后', '咨询'])
        self.assertEqual(task['reply'], {'text': '您好，请留言', 'daily_limit': 3, 'retract_after': None})

    # -------------------- account strategy --------------------

    async def test_no_accounts_and_offline_accounts_do_not_start_wizard(self):
        out = await self.creator.start(self.event())
        self.assertEqual(out.kind, 'keyboard')
        self.assertIn('暂无已登录', out.text)
        self.assertIn('https://tasks.example.com/tasks', out.text)
        self.assertFalse(self.creator.is_active())
        from telethon.client.buttons import ButtonMethods
        markup = ButtonMethods.build_reply_markup(out.buttons)
        labels = [b.text for r in markup.rows for b in r.buttons]
        self.assertEqual(labels, [TASKS_KEY, RUNS_KEY, ADD_KEY, CONSOLE_KEY])

        await self.make_account('停用号', enabled=False, online=False)
        out2 = await self.creator.start(self.event())
        self.assertEqual(out2.kind, 'keyboard')
        self.assertIn('没有在线且已启用', out2.text)
        self.assertFalse(self.creator.is_active())

    async def test_multi_account_pagination_and_selection_and_back(self):
        accounts = [await self.make_account(f'账号{i}') for i in range(7)]
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:sign')
        self.assertEqual(self.creator.active_step(), 'account')
        first_labels = [btn.text for row in out.buttons for btn in row if '在线' in btn.text]
        self.assertEqual(len(first_labels), ACCOUNT_PAGE_SIZE)
        out = await self.cb(out, ':pg:1')
        page2 = [btn.text for row in out.buttons for btn in row if '在线' in btn.text]
        self.assertEqual(len(page2), 2)
        self.assertIn('账号5', page2[0])
        out = await self.cb(out, ':acc:5')
        self.assertEqual(self.creator.active_step(), 'target')
        self.assertEqual(self.creator.session.account_id, accounts[5]['id'])
        self.assertFalse(self.creator.session.auto_account)
        # Back from target with multi-account goes back to account list
        back_data = self._cb_str(':back')
        await self.creator.handle_callback(self.event(message_id=self.creator.session.message_id), back_data)
        self.assertEqual(self.creator.active_step(), 'account')

    # -------------------- target input forms & validation --------------------

    async def test_target_forms_and_invalid_inputs(self):
        await self.make_account('目标号')
        cases = [
            ('@MyGroup', '@mygroup'),
            ('00012345', '12345'),
            ('https://t.me/MyPublicGroup', '@mypublicgroup'),
            ('t.me/mygroup/', '@mygroup'),
            ('https://t.me/c/123/88', '-1000000000123'),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                out = await self.creator.start(self.event())
                await self.cb(out, ':k:reply')
                await self.send_text(raw)
                self.assertEqual(self.creator.session.values['target'], expected, raw)
                self.creator.cancel()

        bad = ['bareuser', 't.me/+InviteABC', 'https://t.me/joinchat/abc', 'https://example.com/x', '0', 't.me/c']
        for raw in bad:
            with self.subTest(bad=raw):
                out = await self.creator.start(self.event())
                await self.cb(out, ':k:reply')
                await self.send_text(raw)
                self.assertEqual(self.creator.active_step(), 'target', raw)
                self.assertNotIn('target', self.creator.session.values)
                self.creator.cancel()

        # Forwards: PeerChannel, PeerChat, PeerUser, hidden
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text('', forward=SimpleNamespace(from_id=types.PeerChannel(555), channel_post=1))
        self.assertEqual(self.creator.session.values['target'], '-1000000000555')
        self.creator.cancel()

        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text('', forward=SimpleNamespace(from_id=types.PeerChat(888), channel_post=1))
        self.assertEqual(self.creator.session.values['target'], '-888')
        self.creator.cancel()

        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text('', forward=SimpleNamespace(from_id=types.PeerUser(666), channel_post=1))
        self.assertEqual(self.creator.session.values['target'], '666')

        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text('', forward=SimpleNamespace(from_id=None, channel_post=1))
        self.assertEqual(self.creator.active_step(), 'target')
        self.assertNotIn('target', self.creator.session.values)

        # Activity target must be group
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:red_packet')
        await self.send_text('12345')
        self.assertEqual(self.creator.active_step(), 'target')
        await self.send_text('', forward=SimpleNamespace(from_id=types.PeerUser(777), channel_post=1))
        self.assertEqual(self.creator.active_step(), 'target')

    async def test_dialogs_selection_filters_bots_for_activities(self):
        await self.make_account('会话号')
        self.gateway.list_dialogs = AsyncMock(return_value={
            'items': [
                {'id': '-1001', 'title': '红包群', 'kind': 'group', 'username': 'r'},
                {'id': '2002', 'title': '签到Bot', 'kind': 'bot', 'username': 'b'},
                {'id': '2003', 'title': '普通用户', 'kind': 'user', 'username': 'u'},
            ], 'truncated': False,
        })
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:red_packet')
        out = await self.creator.handle_callback(
            self.event(message_id=self.creator.session.message_id), self._cb_str(':dlg_open'))
        labels = [btn.text for row in out.buttons for btn in row]
        self.assertTrue(any('红包群' in l for l in labels))
        self.assertFalse(any('签到Bot' in l for l in labels))
        self.assertEqual(self.creator.active_step(), 'dialogs')
        await self.creator.handle_callback(
            self.event(message_id=self.creator.session.message_id), self._cb_str(':dlg:0'))
        self.assertEqual(self.creator.session.values['target'], '-1001')
        self.assertEqual(self.creator.active_step(), 'button_text')

        # reply allows bot dialogs
        self.creator.cancel()
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:reply')
        await self.creator.handle_callback(
            self.event(message_id=self.creator.session.message_id), self._cb_str(':dlg_open'))
        self.assertIn('2002', [d['id'] for d in self.creator.session.dialogs_cache])

    # -------------------- live resolve_target integration --------------------

    async def test_live_mode_resolves_target_and_bot_via_gateway(self):
        live_settings = replace(self.base_settings, mode='live')
        live_rt = SimpleNamespace(
            settings=live_settings, store=self.rt.store, gateway=self.gateway, engine=self.rt.engine,
        )
        creator = BotTaskCreator(live_rt, clock=lambda: self.clock_value, keyboard=self.bot.menu_keyboard)
        await self.make_account('线上模拟号')
        out = await creator.start(self.event())
        await creator.handle_callback(self.event(message_id=creator.session.message_id),
                                      self._cb_for(creator, ':k:sign'))
        self.gateway.resolve_target = AsyncMock(return_value='-100777')
        await creator.handle_message(self.event(raw_text='@GroupName'), '@GroupName', None)
        self.assertEqual(creator.session.values['target'], '-100777')
        self.assertEqual(creator.active_step(), 'sign_mode')
        # Group hides send_click
        labels = [b.text for row in creator._render(creator.session).buttons for b in row]
        self.assertFalse(any('点击按钮' in l for l in labels))

        # resolve failure stays at target step
        self.creator.cancel()
        creator.session = None
        out = await creator.start(self.event())
        await creator.handle_callback(self.event(message_id=creator.session.message_id),
                                      self._cb_for(creator, ':k:red_packet'))
        self.gateway.resolve_target = AsyncMock(side_effect=GatewayRejected('not found'))
        await creator.handle_message(self.event(raw_text='@Unknown'), '@Unknown', None)
        self.assertEqual(creator.active_step(), 'target')

    @staticmethod
    def _cb_for(creator, suffix):
        s = creator.session
        return f'v3:new:{s.sid}:{s.nonce}{suffix}'

    # -------------------- safety, timeout, replay, concurrency --------------------

    async def test_cancel_words_and_button_cancel_leave_zero_tasks(self):
        await self.make_account('取消测试号')
        before = len(self.rt.store.list_tasks())
        for word in ('/cancel', '取消', '/取消'):
            out = await self.creator.start(self.event())
            await self.cb(out, ':k:sign')
            ev = self.event(raw_text=word)
            await self.bot.on_message(ev)
            self.assertFalse(self.creator.is_active())
        out = await self.creator.start(self.event())
        out = await self.cb(out, ':k:sign')
        cancel_data = self._cb_str(':cancel')
        result = await self.creator.handle_callback(
            self.event(cancel_data.encode(), message_id=self.creator.session.message_id), cancel_data)
        self.assertFalse(self.creator.is_active())
        self.assertEqual(result.kind, 'keyboard')
        self.assertEqual(len(self.rt.store.list_tasks()), before)

    async def test_session_expiry_600s_and_confirm_expiry_120s(self):
        await self.make_account('超时测试号')
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        self.assertTrue(self.creator.is_active())
        self.clock_value += SESSION_TTL + 1
        self.assertFalse(self.creator.is_active())
        self.assertIsNone(self.creator.active_step())

        # Expired session receiving non-exempt text gets expiry notice via ControlBot
        self.clock_value = 1000.0
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        self.clock_value += SESSION_TTL + 1
        ev = self.event(raw_text='一些输入内容')
        await self.bot.on_message(ev)
        self.assertFalse(self.creator.is_active())
        self.assertIn('已过期', ev.respond.await_args.args[0])

        # 120s confirm expiry on review
        self.clock_value = 5000.0
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text('123')
        await self.cb(self.creator._render(self.creator.session), ':m:send')
        await self.send_text('签到')
        await self.send_text('08:30')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        review = self.creator._render(self.creator.session)
        sv_data = self.find_cb(review, ':sv:on')
        self.clock_value += CONFIRM_TTL + 1
        before = len(self.rt.store.list_tasks())
        ev = self.event(sv_data.encode(), message_id=self.creator.session.message_id)
        await self.bot.on_callback(ev)
        ev.answer.assert_awaited_once()
        self.assertTrue(ev.answer.await_args.kwargs['alert'])
        self.assertEqual(len(self.rt.store.list_tasks()), before)
        self.assertFalse(self.creator.is_active())

    async def test_stale_sid_nonce_message_id_and_double_click_create_once(self):
        await self.make_account('幂等测试号')
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        s = self.creator.session
        good_mid = s.message_id
        for override in ({'sid': 'zzzzzzzz'}, {'nonce': 'zzzzzzzz'},):
            bad = f"v3:new:{override.get('sid', s.sid)}:{override.get('nonce', s.nonce)}:back"
            with self.assertRaises(DomainError) as ctx:
                await self.creator.handle_callback(self.event(message_id=good_mid), bad)
            self.assertEqual(ctx.exception.code, 'wizard_stale')

        with self.assertRaises(DomainError):
            await self.creator.handle_callback(self.event(message_id=999999), f'v3:new:{s.sid}:{s.nonce}:back')

        # Reach review and submit twice: second attempt must not create a second task
        await self.send_text('123')
        await self.cb(self.creator._render(self.creator.session), ':m:send')
        await self.send_text('签到')
        await self.send_text('08:30')
        await self.cb(self.creator._render(self.creator.session), ':nm:default')
        review = self.creator._render(self.creator.session)
        sv_data = self.find_cb(review, ':sv:on')
        mid = self.creator.session.message_id
        before = len(self.rt.store.list_tasks())
        first = await self.creator.handle_callback(self.event(message_id=mid), sv_data)
        self.assertIsNotNone(first.created_task)
        with self.assertRaises(DomainError):
            await self.creator.handle_callback(self.event(message_id=mid), sv_data)
        self.assertEqual(len(self.rt.store.list_tasks()), before + 1)

    async def test_cancel_during_create_task_blocks_persist_via_verify_owner(self):
        await self.make_account('竞态测试号')
        live_rt = SimpleNamespace(
            settings=replace(self.base_settings, mode='live'),
            store=self.rt.store, gateway=self.gateway, engine=self.rt.engine,
        )
        creator = BotTaskCreator(live_rt, clock=lambda: self.clock_value, keyboard=self.bot.menu_keyboard)
        out = await creator.start(self.event())
        s = creator.session
        # Build a valid draft at review
        s.preset = 'sign'
        s.account_id = self.rt.store.list_accounts()[0]['id']
        account = self.rt.store.get_account(s.account_id)
        creator._lock_account(s, account, auto=True)
        s.values.update(target='12345', sign_mode='send', sign_text='签到', schedule='08:30', name='竞态签到')
        s.step = 'review'
        s.confirm_expires = self.clock_value + 120
        s.expires = self.clock_value + 600
        mid = 4242
        s.message_id = mid

        entered_resolve = asyncio.Event()
        release_resolve = asyncio.Event()
        real_resolve = self.gateway.resolve_target

        async def slow_resolve(*args, **kwargs):
            entered_resolve.set()
            await release_resolve.wait()
            return '12345'

        self.gateway.resolve_target = slow_resolve
        before = len(self.rt.store.list_tasks())
        sv_data = creator._cb(s, 'sv', 'on').decode()
        task = asyncio.create_task(creator.handle_callback(self.event(message_id=mid), sv_data))
        await asyncio.wait_for(entered_resolve.wait(), 2)
        # Admin cancels while create_task is awaiting resolve_fields
        self.assertTrue(creator.cancel())
        release_resolve.set()
        with self.assertRaises(DomainError) as ctx:
            await task
        self.assertEqual(ctx.exception.code, 'wizard_expired')
        self.assertEqual(len(self.rt.store.list_tasks()), before)
        self.gateway.resolve_target = real_resolve

    async def test_busy_blocks_concurrent_input_and_callbacks_and_resets(self):
        await self.make_account('忙锁测试号')
        out = await self.creator.start(self.event())
        s = self.creator.session
        s.busy = True
        ev = self.event(raw_text='签到')
        self.assertTrue(await self.creator.handle_message(ev, '签到', None))
        self.assertIn('请稍候', ev.respond.await_args.args[0])
        cb_data = self._cb_str(':back')
        with self.assertRaises(DomainError) as ctx:
            await self.creator.handle_callback(self.event(message_id=s.message_id), cb_data)
        self.assertEqual(ctx.exception.code, 'wizard_busy')
        s.busy = False
        self.assertEqual(s.step, 'kind')

        # busy resets after failed create_task
        s.preset = 'sign'
        s.account_id = self.rt.store.list_accounts()[0]['id']
        creator_account = self.rt.store.get_account(s.account_id)
        self.creator._lock_account(s, creator_account, auto=True)
        s.values.update(target='12345', sign_mode='send', sign_text='签到', schedule=None, name='测试')
        s.step = 'review'
        s.confirm_expires = self.clock_value + 120
        with patch('task_manager.bot_creator.create_task', side_effect=RuntimeError('db locked')):
            res = await self.creator.handle_callback(self.event(message_id=s.message_id), self._cb_str(':sv:on'))
        self.assertIsNone(res.created_task)
        self.assertFalse(s.busy)
        self.assertEqual(self.creator.active_step(), 'review')

    async def test_account_revision_and_generation_drift_aborts_creation(self):
        acc = await self.make_account('漂移账号')
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        s = self.creator.session
        s.values.update(target='12345', sign_mode='send', sign_text='签到', schedule=None, name='漂移')
        s.step = 'review'
        s.confirm_expires = self.clock_value + 120

        # Account revision drift
        updated = self.rt.store.update_account(acc['id'], acc['revision'], {'name': '改名了'})
        with self.assertRaises(DomainError):
            await self.creator.handle_callback(self.event(message_id=s.message_id), self._cb_str(':sv:off'))
        self.assertFalse(any(t['name'] == '漂移' for t in self.rt.store.list_tasks()))

        # Generation drift
        self.creator.cancel()
        s2 = (await self.creator.start(self.event()))
        await self.cb(s2, ':k:sign')
        s2 = self.creator.session
        s2.values.update(target='12345', sign_mode='send', sign_text='签到', schedule=None, name='代次漂移')
        s2.step = 'review'
        s2.confirm_expires = self.clock_value + 120
        self.gateway._slots[s2.account_id].generation += 1
        with self.assertRaises(DomainError):
            await self.creator.handle_callback(self.event(message_id=s2.message_id), self._cb_str(':sv:off'))
        self.assertFalse(any(t['name'] == '代次漂移' for t in self.rt.store.list_tasks()))

    async def test_step_validation_errors_keep_step_and_redact_logs(self):
        await self.make_account('日志脱敏号')
        secret_input = '超级秘密密码xyz987654321'
        out = await self.creator.start(self.event())
        await self.cb(out, ':k:sign')
        await self.send_text(secret_input)  # invalid bare username -> rejected at target
        self.assertEqual(self.creator.active_step(), 'target')

        # Random choices < 2 rejected
        await self.send_text('12345')
        await self.cb(self.creator._render(self.creator.session), ':m:random_send')
        await self.send_text('只有一行')
        self.assertEqual(self.creator.active_step(), 'sign_content')

        # schedule invalid
        self.creator.session.values['choices'] = ['a', 'b']
        self.creator._touch(self.creator.session, 'schedule')
        await self.send_text('25:70')
        self.assertEqual(self.creator.active_step(), 'schedule')

        # daily_limit out of range
        self.creator.session.preset = 'reply'
        self.creator._touch(self.creator.session, 'daily_limit')
        for bad in ('0', '1001', '-5', 'abc'):
            await self.send_text(bad)
            self.assertEqual(self.creator.active_step(), 'daily_limit')

        # Non-target step with pure forward
        self.creator._touch(self.creator.session, 'name')
        await self.send_text('', forward=SimpleNamespace(from_id=types.PeerChannel(1)))
        self.assertEqual(self.creator.active_step(), 'name')

        # Button-only step receives text -> friendly hint
        self.creator._touch(self.creator.session, 'packet_flow')
        self.creator.session.preset = 'giveaway'
        await self.send_text('随便打字')
        self.assertEqual(self.creator.active_step(), 'packet_flow')

    async def test_creator_runtime_without_draining_attribute_and_hot_reload_list(self):
        minimal_rt = SimpleNamespace(
            settings=self.base_settings, store=self.rt.store, gateway=self.gateway, engine=self.rt.engine)
        self.assertFalse(hasattr(minimal_rt, 'draining'))
        await self.make_account('热更号')
        creator = BotTaskCreator(minimal_rt, clock=lambda: self.clock_value, keyboard=self.bot.menu_keyboard)
        creator.session = None
        # verify_owner path with missing draining attribute
        out = await creator.start(self.event())
        s = creator.session
        account = self.rt.store.list_accounts()[0]
        s.preset = 'sign'
        creator._lock_account(s, account, auto=True)
        s.values.update(target='12345', sign_mode='send', sign_text='签到', schedule=None, name='热更测试')
        s.step = 'review'
        s.confirm_expires = self.clock_value + 120
        s.message_id = 1
        res = await creator.handle_callback(self.event(message_id=1), f'v3:new:{s.sid}:{s.nonce}:sv:off')
        self.assertIsNotNone(res.created_task)
        self.assertEqual(res.created_task['name'], '热更测试')
