import asyncio
import copy
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
import test_bot_tasks as f
from storage import read_json,write_json
from grab_editor import apply_grab_edit,grab_spec
from workflow_policy import options,validate_workflow
from packet_actions import PacketActions
import test_packet_actions as fixtures


class PostSchemaTests(unittest.TestCase):
    def test_defaults_are_disabled_and_empty(self):
        self.assertFalse(options({})['post_speak_enabled']);self.assertEqual(options({})['post_speak_messages'],[])
    def test_editor_changes_only_post_fields_and_requires_pool_to_enable(self):
        task={'type':'grab','workflow':{'mode':'continuous','quiz_enabled':True},'enable_pre_speak':True,'trigger_words':['前置']}
        with self.assertRaises(ValueError):apply_grab_edit(task,'grab_post_speak','on')
        result=apply_grab_edit(task,'grab_post_messages','谢谢老板\n好运\n谢谢老板')
        self.assertEqual(result['workflow'],{**task['workflow'],'post_speak_messages':['谢谢老板','好运']})
        on=apply_grab_edit(result,'grab_post_speak','on');self.assertTrue(on['workflow']['post_speak_enabled'])
        self.assertEqual(on['trigger_words'],['前置']);self.assertEqual(task['workflow'],{'mode':'continuous','quiz_enabled':True})
    def test_validation_bounds_empty_and_types(self):
        for patch_value in ({'post_speak_enabled':'true'},{'post_speak_messages':['x'*81]},{'post_speak_messages':['']},{'post_speak_messages':['x']*41}):
            with self.assertRaises(ValueError):validate_workflow(patch_value)
        with self.assertRaises(ValueError):apply_grab_edit({'type':'grab'},'grab_post_messages','')
        self.assertIn('成功',grab_spec({'type':'grab'},'grab_post_speak')['hint'])


class PostPanelTests(unittest.IsolatedAsyncioTestCase):
    call=f.TaskPanelTests.call;detail=f.TaskPanelTests.detail
    enter_text=f.TaskPanelTests.enter_text;save_reply=f.TaskPanelTests.save_reply
    def setUp(self):f.TaskPanelTests.setUp(self)
    async def menu(self):
        e=await self.detail('grab');e=await self.call(f.action(e,'编辑设置'));return await self.call(f.action(e,'领取成功后发言'))
    async def test_content_then_enable_requires_preview_and_does_not_send(self):
        e=await self.menu();self.assertIn('关闭',e.edits[-1][0]);await self.call(f.action(e,'后置发言内容'))
        draft=await self.enter_text('谢谢老板\n好运');self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.save_reply(draft)
        e=await self.menu();e=await self.call(f.action(e,'后置发言开关'));e=await self.call(f.action(e,'开启'))
        self.assertFalse(read_json(self.tasks_path,[])[1]['workflow'].get('post_speak_enabled',False))
        e=await self.call(f.action(e,'确认保存'))
        task=read_json(self.tasks_path,[])[1];self.assertTrue(task['workflow']['post_speak_enabled'])
        self.assertEqual(task['workflow']['post_speak_messages'],['谢谢老板','好运']);self.assertEqual(self.executions,[]);self.assertEqual(self.jobs,[])
    async def test_enable_without_pool_does_not_offer_a_save(self):
        e=await self.menu();e=await self.call(f.action(e,'后置发言开关'));e=await self.call(f.action(e,'开启'))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial);self.assertTrue(e.answers)
    async def test_expired_foreign_and_web_changed_drafts_cannot_save(self):
        e=await self.menu();await self.call(f.action(e,'后置发言内容'));draft=await self.enter_text('谢谢老板')
        other=f.Event(f.reply_action(draft,'确认保存'));other.sender_id=other.chat_id=999;await self.panel.handle(other)
        self.clock+=301;await self.save_reply(draft);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_callbacks_bounded_and_menu_explains_no_old_packet_backfill(self):
        e=await self.menu();self.assertIn('不补发',e.edits[-1][0]);self.assertTrue(all(len(b.data)<=64 for b in f.buttons(e)))


class PostEngineTests(fixtures.ReplayTests):
    # Do not inherit unrelated ReplayTests methods, while reusing their fake external boundary.
    async def asyncSetUp(self):pass
    def setUp(self):
        fixtures.ReplayTests.setUp(self)
        self.task['enable_pre_speak']=False
        self.task['workflow'].update(post_speak_enabled=True,post_speak_messages=['谢谢老板'])
        self.engine.post_actions=PacketActions(Path(self.tmp.name)/'post.json',clock=lambda:self.now)
    async def test_confirmed_callback_sends_exactly_one_post_message(self):
        job=self.job();await self.engine._run(job)
        self.assertEqual(self.sent,['谢谢老板']);self.assertEqual(job.state,'confirmed');self.assertTrue(self.engine.post_actions.contains(job.key))
        await self.engine._post_speak(job);self.assertEqual(self.sent,['谢谢老板'])
    async def test_non_success_states_never_send_post_message(self):
        for popup in ('你已领取过','红包已领完','领取失败','未获得','已提交'):
            self.setUp();self.task['workflow'].update(mode='once');self.responses=[popup]
            self.engine.result_wait_seconds=0
            await self.engine._run(self.job());self.assertFalse(self.sent,popup)
    async def test_disabled_feature_sends_nothing(self):
        self.task['workflow']['post_speak_enabled']=False;await self.engine._run(self.job());self.assertFalse(self.sent)
    async def test_post_failure_does_not_destroy_claim_success_or_retry(self):
        async def fail(peer,text,**kw):self.sent.append(text);raise TimeoutError('fixture ambiguous')
        self.client.send_message=fail;job=self.job();await self.engine._run(job)
        self.assertEqual(job.state,'confirmed');self.assertEqual(self.sent,['谢谢老板'])
        await self.engine._post_speak(job);self.assertEqual(self.sent,['谢谢老板'])
    async def test_restart_and_repeated_confirmations_cannot_resend_post(self):
        job=self.job();await self.engine._run(job)
        self.engine.post_actions=PacketActions(Path(self.tmp.name)/'post.json',clock=lambda:self.now)
        job.post_sent=False;await self.engine._post_speak(job);self.assertEqual(self.sent,['谢谢老板'])
    async def test_task_changed_or_stopped_after_success_suppresses_post(self):
        for change in ('disable','version'):
            self.setUp();job=self.job();job.state='confirmed';job.post_success_verified=True
            if change=='disable':self.task['enabled']=False
            else:self.task['workflow']['claim_delay']=2
            await self.engine._post_speak(job);self.assertFalse(self.sent)
    async def test_ledger_write_failure_prevents_post_without_losing_claim(self):
        job=self.job();job.state='confirmed';job.post_success_verified=True
        with patch('packet_actions.write_json',side_effect=OSError('fixture failure')):
            await self.engine._post_speak(job)
        self.assertFalse(self.sent);self.assertEqual(job.state,'confirmed')
    async def test_uncorrelated_group_success_does_not_trigger_post(self):
        job=self.job();job.state='confirmed';job.post_success_verified=False
        await self.engine._post_speak(job);self.assertFalse(self.sent)
    async def test_success_from_related_private_bot_triggers_post(self):
        job=self.job();job.bot_key=('a',42);self.engine.pending[job.bot_key]=job
        event=NS(_sender=NS(id=42,bot=True),message=NS(id=10,message='领取成功',media=None))
        await self.engine._private('a',self.client,event)
        self.assertTrue(job.post_success_verified);job.state='confirmed';await self.engine._post_speak(job)
        self.assertEqual(self.sent,['谢谢老板'])
    async def test_no_post_message_text_leaks_into_journal(self):
        job=self.job();await self.engine._run(job)
        rows=self.engine.journal.query([self.task],limit=200)
        self.assertNotIn('谢谢老板',str(rows));self.assertTrue(any(r['state']=='post_spoke' for r in rows))

    async def test_group_receipt_requires_reply_to_this_flows_outbound_message(self):
        for reply_id,expected in ((None,False),(99999,False),(111,True)):
            self.setUp();job=self.job();job.waiting_result=True;job.sent_ids=[111]
            event=NS(message=NS(id=100,message='领取成功，红包到账',buttons=[],reply_to_msg_id=reply_id),
                chat_id=-100123,_chat=self.event._chat,_sender=self.event._sender,is_private=False,out=False)
            result=await self.engine.handle('a',self.client,event)
            self.assertEqual(result,'group_result');self.assertEqual(job.post_success_verified,expected)
            job.state='confirmed';await self.engine._post_speak(job)
            self.assertEqual(bool(self.sent),expected)
    async def test_group_reply_can_reference_own_claim_message_but_not_packet_root(self):
        for reply_id,expected in ((99,False),(222,True)):
            self.setUp();job=self.job();job.waiting_result=True;job.claim_sent_ids=[222]
            event=NS(message=NS(id=100,message='领取成功，红包到账',buttons=[],reply_to=NS(reply_to_msg_id=reply_id)),
                chat_id=-100123,_chat=self.event._chat,_sender=self.event._sender,is_private=False,out=False)
            await self.engine.handle('a',self.client,event);self.assertEqual(job.post_success_verified,expected)
    async def test_post_is_not_part_of_pre_speak_auto_delete_targets(self):
        self.task['enable_pre_speak']=True
        job=self.job();await self.engine._run(job)
        self.assertEqual(self.sent,['随机前置','谢谢老板']);self.assertEqual(len(job.sent_ids),1)
        self.assertEqual(job.state,'confirmed')
    async def test_random_pool_sends_one_chosen_message(self):
        self.task['workflow']['post_speak_messages']=['谢谢老板','好运']
        with patch('grab_workflow.random.choice',return_value='好运'):
            await self.engine._run(self.job())
        self.assertEqual(self.sent,['好运'])
    async def test_saving_configuration_does_not_backfill_previous_packet(self):
        self.task['workflow']['post_speak_enabled']=False;job=self.job();await self.engine._run(job)
        self.assertFalse(self.sent);self.task['workflow']['post_speak_enabled']=True
        self.assertEqual(await self.engine.handle('a',self.client,self.event),'duplicate');self.assertFalse(self.sent)
    async def test_cancellation_during_post_preserves_claim_and_reserves_send(self):
        entered=asyncio.Event()
        async def waiting(peer,text,**kwargs):
            self.sent.append(text);entered.set();await asyncio.Event().wait()
        self.client.send_message=waiting;job=self.job();task=asyncio.create_task(self.engine._run(job))
        await entered.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(job.state,'confirmed');self.assertTrue(self.engine.post_actions.contains(job.key))

# Reuse the fixture setup/job helpers without collecting its parent test methods again.
for name in list(dir(fixtures.ReplayTests)):
    if name.startswith('test_') and name not in PostEngineTests.__dict__:setattr(PostEngineTests,name,None)

if __name__=='__main__':unittest.main()
