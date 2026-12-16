import asyncio
import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, AsyncMock

import test_security
from sign_history import RunHistory
app=test_security.app


class SignExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.history=RunHistory(Path(self.temp.name)/'runs.json')
        self.history_patch=patch.object(app,'_SIGN_HISTORY',self.history,create=True);self.history_patch.start();self.addCleanup(self.history_patch.stop)
        for name in ('CUSTOM_TASKS_FILE','ACCOUNTS_FILE','USERS_FILE'):
            p=patch.object(app,name,str(Path(self.temp.name)/(name+'.json')));p.start();self.addCleanup(p.stop)
        self.task={'id':'execution-fixture','name':'测试签到','account_id':'account','owner':'admin','enabled':True,
                   'type':'sign','target':'@fixture_bot','cron_time':'08:30',
                   'actions':[{'type':'send_command','content':'PRIVATE-COMMAND'}]}
        self.calls=[]
        parent=self
        class Client:
            def is_connected(self):return True
            async def send_message(self,target,content):
                parent.calls.append((target,content));return SimpleNamespace(id=42)
            async def get_messages(self,*args,**kwargs):
                return [SimpleNamespace(id=1,message='昨天签到成功',date=datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(days=1),
                                        reply_to_msg_id=42,media=None,out=False,buttons=[])]
        self.client=Client()
    async def execute(self):
        with patch.object(app.asyncio,'sleep',new=AsyncMock()), patch.object(app,'send_tg_notification',new=AsyncMock()):
            return await app.execute_custom_task(self.client,self.task,is_test=True)
    async def test_sent_command_is_not_claimed_as_sign_success_or_old_receipt(self):
        result=await self.execute()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(result.get('run_state'),'submitted')
        self.assertEqual(result.get('receipt'),'')
        self.assertEqual(self.history.recent(self.task['id'])[0]['status'],'submitted')
        self.assertNotIn('PRIVATE-COMMAND',self.history.path.read_text())
    async def test_uncertain_send_is_recorded_once_without_replay(self):
        async def fail(*args,**kwargs):self.calls.append('attempt');raise TimeoutError()
        self.client.send_message=fail
        result=await self.execute()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(result.get('run_state'),'unconfirmed')
    async def test_no_matching_button_is_not_a_success(self):
        self.task['actions']=[{'type':'click_button','content':'签到'}]
        result=await self.execute()
        self.assertEqual(self.calls,[])
        self.assertEqual(result.get('run_state'),'failed')
    async def test_missing_button_text_and_partial_labels_are_not_matches(self):
        self.task['actions'] = [{'type':'click_button', 'content':'每日签到'}]
        buttons = [SimpleNamespace(text=text, click=AsyncMock(return_value=None)) for text in ('', '每日')]
        self.client.get_messages = AsyncMock(return_value=[SimpleNamespace(id=7, buttons=[buttons])])
        result = await self.execute()
        for button in buttons:
            button.click.assert_not_awaited()
        self.assertEqual(result['run_state'], 'failed')

    async def test_same_second_direct_reply_is_retained_as_evidence_only(self):
        async def replies(*args, **kwargs):
            when = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
            return [SimpleNamespace(message='签到成功', date=when, reply_to_msg_id=42, out=False)]
        self.client.get_messages = replies
        result = await self.execute()
        self.assertEqual(result['receipt'], '签到成功')
        self.assertEqual(result['run_state'], 'submitted')
        row = self.history.recent(self.task['id'])[0]
        self.assertTrue(row['has_receipt'])
        self.assertNotIn('签到成功', self.history.path.read_text())

    async def test_switching_off_during_random_delay_cancels_before_send(self):
        self.task.update(delay_min=10, delay_max=10)
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE, [self.task])
        app.DataManager.write_json(app.ACCOUNTS_FILE, [{'id':'account','is_active':True}])
        async def sleep(seconds):
            if seconds == 10:
                app.DataManager.write_json(app.CUSTOM_TASKS_FILE, [dict(self.task, enabled=False)])
        with patch.dict(app.MultiAccountManager.active_clients, {'account':self.client}), \
             patch.object(app.asyncio, 'sleep', sleep), patch.object(app, 'send_tg_notification', new=AsyncMock()):
            await app.dispatch_scheduled_sign(self.task, planned_for='2026-12-15 08:30')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.history.recent(self.task['id'])[0]['status'], 'cancelled')
    async def test_message_bank_action_is_tracked_as_submission(self):
        self.task['actions']=[{'type':'group_chat_points','messages':'签到','repeat_count':1}]
        result=await self.execute()
        self.assertEqual(self.calls,[('@fixture_bot','签到')])
        self.assertEqual(result.get('run_state'),'submitted')
    async def test_unsaved_web_draft_can_still_be_tested(self):
        self.task.pop('id')
        result=await self.execute()
        self.assertEqual(result.get('run_state'),'submitted')
        self.assertEqual(len(self.calls),1)
    async def test_current_but_unrelated_receipt_does_not_confirm_this_task(self):
        async def messages(*args,**kwargs):
            return [SimpleNamespace(id=50,message='别人签到成功',date=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=1),
                                    reply_to_msg_id=999,media=None,out=False)]
        self.client.get_messages=messages
        result=await self.execute()
        self.assertEqual(result['receipt'],'')
        self.assertEqual(result['run_state'],'submitted')
    async def test_only_fresh_reply_to_our_sent_message_is_in_receipt(self):
        async def messages(*args,**kwargs):
            return [SimpleNamespace(id=50,message='签到成功',date=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=1),
                                    reply_to_msg_id=42,media=None,out=False)]
        self.client.get_messages=messages
        result=await self.execute()
        self.assertEqual(result['receipt'],'签到成功')
        self.assertEqual(result['run_state'],'submitted')
    async def test_timed_out_callback_is_not_blindly_replayed(self):
        self.task['actions']=[{'type':'click_button','content':'签到'}]
        parent=self
        class Button:
            text='签到';data=b'opaque-callback'
            async def click(self):parent.calls.append('click');raise TimeoutError()
        async def messages(*args,**kwargs):return [SimpleNamespace(id=3,buttons=[[Button()]])]
        self.client.get_messages=messages
        result=await self.execute()
        self.assertEqual(self.calls,['click'])
        self.assertEqual(result['run_state'],'unconfirmed')
    async def test_queued_schedule_does_not_send_after_task_disabled(self):
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE,[self.task])
        lock=asyncio.Lock();await lock.acquire()
        with patch.dict(app.MultiAccountManager.active_clients,{'account':self.client},clear=True), \
             patch.object(app.MultiAccountManager,'get_target_lock',return_value=lock):
            job=asyncio.create_task(app.dispatch_scheduled_sign(self.task,planned_for='2026-12-15 08:30'))
            await asyncio.sleep(0)
            changed={**self.task,'enabled':False};app.DataManager.write_json(app.CUSTOM_TASKS_FILE,[changed])
            lock.release();await job
        self.assertEqual(self.calls,[])
        self.assertEqual(self.history.recent(self.task['id'])[0]['status'],'cancelled')
    async def test_scheduled_plan_is_not_sent_twice_for_same_minute(self):
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE,[self.task])
        app.DataManager.write_json(app.ACCOUNTS_FILE,[{'id':'account','owner':'admin','is_active':True}])
        with patch.dict(app.MultiAccountManager.active_clients,{'account':self.client},clear=True), \
             patch.object(app.asyncio,'sleep',new=AsyncMock()),patch.object(app,'send_tg_notification',new=AsyncMock()):
            await app.dispatch_scheduled_sign(self.task,planned_for='2026-12-15 08:30')
            await app.dispatch_scheduled_sign(self.task,planned_for='2026-12-15 08:30')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.history.recent(self.task['id'])[0]['status'],'submitted')
    async def test_inactive_account_is_not_used_while_socket_still_connected(self):
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE,[self.task])
        app.DataManager.write_json(app.ACCOUNTS_FILE,[{'id':'account','owner':'admin','is_active':False}])
        with patch.dict(app.MultiAccountManager.active_clients,{'account':self.client},clear=True), \
             patch.object(app.asyncio,'sleep',new=AsyncMock()),patch.object(app,'send_tg_notification',new=AsyncMock()):
            await app.dispatch_scheduled_sign(self.task,planned_for='2026-12-15 08:30')
        self.assertEqual(self.calls,[])
        self.assertEqual(self.history.recent(self.task['id'])[0]['status'],'failed')

if __name__=='__main__':unittest.main()
