"""Exercise the two menu entry points against the same isolated application."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_security as fixture
from test_bot_tasks import Event, buttons, action
from participation_history import ParticipationHistory

app = fixture.app
Request = fixture.Request


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.SecurityTests.setUp(self)
        app._PARTICIPATION_HISTORY = ParticipationHistory()
        self.task = fixture.SecurityTests.task(self, name='签到一', cron_time='09:01',
            actions=[{'type':'send_command','content':'/checkin'}])
        self.save(self.task)
        self.client.send_message = AsyncMock(return_value=SimpleNamespace(id=41))
        self.client.get_messages = AsyncMock(return_value=[])
        self.notifications = self.enterContext(patch.object(app, 'send_tg_notification', new=AsyncMock()))
        app.MultiAccountManager.target_locks = {}
        self.panel = app.get_bot_task_panel()
        self.payload = {'taskId':self.task['id'], 'revision':self.panel.revision(self.task), 'confirm':True}

    def save(self, *tasks):
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE, list(tasks))

    async def run_sign(self, request):
        self.assertTrue(hasattr(app, 'handle_run_sign'))
        return await app.handle_run_sign(request)

    async def test_cached_test_button_and_draft_preview_have_no_side_effects(self):
        with patch.object(app.asyncio, 'sleep', new=AsyncMock()):
            for payload in ({'taskId':'task_a'}, {'task':self.task}):
                result = await app.handle_test_task(Request(payload))
                self.assertEqual(result.status, 200)
                self.client.send_message.assert_not_awaited()
                self.assertTrue(json.loads(result.text)['preview_only'])
        self.assertEqual(app.get_sign_history().rows, [])
        self.notifications.assert_not_awaited()

    async def test_stale_web_toggle_cannot_overwrite_bot_edits_or_recreate_deleted_task(self):
        updated = dict(self.task, name='新名称', cron_time='19:00')
        self.save(updated)
        data = {'task':dict(self.task, enabled=False), 'revision':self.payload['revision'], 'toggleOnly':True}
        self.assertEqual((await app.handle_save_single_task(Request(data))).status, 409)
        self.assertEqual(self.panel.tasks(), [updated])
        data['revision'] = self.panel.revision(updated)
        self.assertEqual((await app.handle_save_single_task(Request(data))).status, 200)
        self.assertEqual(self.panel.tasks(), [dict(updated, enabled=False)])
        self.save()
        self.assertEqual((await app.handle_save_single_task(Request(data))).status, 409)
        self.assertEqual(self.panel.tasks(), [])

    async def test_explicit_confirmation_requires_visible_saved_sign_and_current_revision(self):
        self.assertEqual((await self.run_sign(Request(self.payload, user=None))).status, 401)
        self.assertEqual((await self.run_sign(Request(self.payload, user='ordinary-user'))).status, 403)
        for case in (dict(self.payload, confirm=1), dict(self.payload, confirm=False), {'task':self.task}, []):
            self.assertEqual((await self.run_sign(Request(case))).status, 400)
        self.save(dict(self.task, name='已改名'))
        self.assertEqual((await self.run_sign(Request(self.payload))).status, 409)
        grab = dict(self.task, type='grab', target_chat='@fixture_group')
        self.save(grab)
        self.assertEqual((await self.run_sign(Request(dict(self.payload,revision=self.panel.revision(grab))))).status, 400)
        self.client.send_message.assert_not_awaited()

    async def test_web_and_bot_share_one_execution_and_cooldown(self):
        with patch.object(app.asyncio, 'sleep', new=AsyncMock()):
            result = await self.run_sign(Request(self.payload))
            self.assertEqual(result.status, 200)
            self.assertEqual(json.loads(result.text)['run_state'], 'submitted')
            self.assertNotIn('/checkin',result.text)
            self.assertEqual((await self.run_sign(Request(self.payload))).status, 409)
            with self.assertRaises(ValueError):
                self.panel.reserve_run(self.task)
        self.client.send_message.assert_awaited_once()
        self.assertFalse(self.panel.running)

    async def test_changed_during_wait_and_concurrent_second_submit_do_not_send(self):
        lock = app.MultiAccountManager.get_target_lock('acc_a', app.clean_single_tg_target(self.task['target']))
        async with lock:
            pending = asyncio.create_task(self.run_sign(Request(self.payload)))
            await asyncio.sleep(0)
            self.assertTrue(self.panel.running)
            self.assertEqual((await self.run_sign(Request(self.payload))).status, 409)
            self.save(dict(self.task, enabled=False))
        self.assertEqual((await pending).status, 409)
        self.assertFalse(self.panel.running)
        self.client.send_message.assert_not_awaited()

    async def test_overview_is_scoped_and_does_not_expose_invisible_activity(self):
        own = dict(self.task, account_id='acc_b', owner='ordinary-user', id='other', cron_time='17:00')
        self.save(self.task, own)
        history = app.get_sign_history()
        history.finish_state(history.begin(self.task,'manual'), 'failed', 'ButtonNotFound')
        app._PARTICIPATION_HISTORY.record(dict(self.task, type='grab'), account_name='a', chat_id=-10042,
            message_id=1, chat_title='fixture', chat_username='', receipt='', source='attempt', outcome='pending')
        data = json.loads((await app.handle_get_tasks(Request(user='ordinary-user'))).text)
        self.assertIn('overview', data)
        overview = data['overview']
        self.assertEqual(list(overview['items']), ['other'])
        self.assertEqual(overview['pending_count'], 0)
        self.assertEqual(overview['today_count'], 0)
        self.assertEqual(overview['attention_count'], 1)
        self.assertEqual(overview['items']['other']['history'], [])
        admin = json.loads((await app.handle_get_tasks(Request())).text)['overview']
        self.assertEqual(admin['pending_count'], 1)
        self.assertEqual(admin['today_count'], 1)
        self.assertEqual(admin['items']['task_a']['revision'], self.payload['revision'])
        self.assertNotIn('/checkin', json.dumps(admin))

    async def test_private_home_exposes_read_only_shortcuts_and_rejects_group(self):
        event = Event(b'menu_main')
        event.sender_id = app.SUPER_ADMIN_ID
        event.chat_id = -100123
        await app.handle_control_panel_callback(event)
        self.assertFalse(event.edits)
        event.chat_id = app.SUPER_ADMIN_ID
        await app.handle_control_panel_callback(event)
        data = {getattr(b, 'data', None) for b in buttons(event)}
        self.assertTrue({b'tp:today:0',b'tp:attention:0',b'tp:wins:all:1:0:pending'} <= data)
        self.assertIn('今日签到', event.edits[0][0])
        self.client.send_message.assert_not_awaited()


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.SecurityTests.setUp(self)
        self.bot = SimpleNamespace(is_connected=lambda:True, send_message=AsyncMock(),
                                   get_me=AsyncMock(return_value=SimpleNamespace(bot=True)))
        self.enterContext(patch.object(app.MultiAccountManager, 'bot_client', self.bot))
        self.topic = self.enterContext(patch.object(app, 'SIGN_TOPIC_NOTIFIER', new=AsyncMock(return_value=False)))

    async def tap(self, callback, message_id=5, chat_id=None):
        event = Event(callback)
        event.sender_id = app.SUPER_ADMIN_ID
        event.chat_id = chat_id or event.sender_id
        event.message_id = message_id
        await app.handle_control_panel_callback(event)
        return event

    async def draft(self):
        main = await self.tap(b'menu_main')
        self.assertTrue(any('签到通知' in b.text for b in buttons(main)))
        page = await self.tap(action(main, '签到通知'))
        return action(await self.tap(action(page, '开启私聊')), '确认开启')

    async def test_notice_requires_confirmation_bound_to_message_owner_and_generation(self):
        confirmation = await self.draft()
        await self.tap(confirmation, chat_id=-100123)
        await self.tap(confirmation, message_id=6)
        await self.tap(b'menu_main')
        await self.tap(confirmation)
        self.assertFalse(app.private_sign_notices())
        self.bot.send_message.assert_not_awaited()
        confirmation = await self.draft()
        await self.tap(confirmation)
        self.assertTrue(app.private_sign_notices())
        page = await self.tap(b'notice:menu')
        await self.tap(action(await self.tap(action(page,'关闭私聊')), '确认关闭'))
        await self.tap(confirmation)
        self.assertFalse(app.private_sign_notices())
        self.bot.send_message.assert_not_awaited()

    async def test_private_route_only_for_owner_and_no_replay_after_timeout(self):
        await app.send_tg_notification('example', target_user_id=app.SUPER_ADMIN_ID, sign_result=True)
        self.topic.assert_awaited_once()
        self.bot.send_message.assert_not_awaited()
        await self.tap(await self.draft())
        self.topic.reset_mock()
        await app.send_tg_notification('other', target_user_id=999, sign_result=True)
        self.bot.send_message.assert_not_awaited()
        self.topic.assert_awaited_once_with('other')
        self.topic.reset_mock()
        self.bot.send_message.side_effect = TimeoutError()
        await app.send_tg_notification('example', target_user_id=app.SUPER_ADMIN_ID, sign_result=True)
        self.bot.send_message.assert_awaited_once_with(app.SUPER_ADMIN_ID, 'example', parse_mode=None, link_preview=False)
        self.topic.assert_not_awaited()
