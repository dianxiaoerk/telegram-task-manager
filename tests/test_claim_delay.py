import asyncio
import copy
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from telethon.tl.types import KeyboardButtonCallback
import test_bot_tasks as f
from storage import read_json
from workflow_policy import options,validate_workflow
from grab_editor import apply_grab_edit,grab_spec
from grab_workflow import WorkflowEngine,Job,signature,revision,layered_options


class DelaySchemaTests(unittest.TestCase):
    def test_default_and_finite_decimal_bounds(self):
        self.assertEqual(options({})['claim_delay'],0)
        for value in (0,0.2,3,3600):self.assertEqual(validate_workflow({'claim_delay':value})['claim_delay'],value)
        for value in (-1,3600.1,float('nan'),float('inf'),True,'3'):
            with self.assertRaises(ValueError):validate_workflow({'claim_delay':value})
    def test_editor_preserves_other_fields_and_rejects_invalid_input(self):
        task={'type':'grab','workflow':{'mode':'continuous','quiz_enabled':True,'retry_interval':2},'button_keywords':['领取']}
        before=copy.deepcopy(task);result=apply_grab_edit(task,'grab_claim_delay','2.5')
        self.assertEqual(task,before);self.assertEqual(result,{**task,'workflow':{**task['workflow'],'claim_delay':2.5}})
        self.assertIn('0–3600',grab_spec(task,'grab_claim_delay')['hint'])
        for raw in ('NaN','-1','3601','abc'):
            with self.assertRaises(ValueError):apply_grab_edit(task,'grab_claim_delay',raw)


class DelayPanelTests(unittest.IsolatedAsyncioTestCase):
    call=f.TaskPanelTests.call;detail=f.TaskPanelTests.detail
    enter_text=f.TaskPanelTests.enter_text;save_reply=f.TaskPanelTests.save_reply
    def setUp(self):f.TaskPanelTests.setUp(self)
    async def test_flow_menu_draft_confirm_and_no_execution(self):
        e=await self.detail('grab');e=await self.call(f.action(e,'编辑设置'));e=await self.call(f.action(e,'领取流程'))
        e=await self.call(f.action(e,'首次领取前延迟'));draft=await self.enter_text('3.5')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        self.assertIn('3.5',draft.responses[-1][0]);await self.save_reply(draft)
        expected=copy.deepcopy(self.initial);expected[1]['workflow']['claim_delay']=3.5
        self.assertEqual(read_json(self.tasks_path,[]),expected);self.assertEqual(self.executions,[]);self.assertEqual(self.jobs,[])


class DelayEngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now=100.;self.connected=True;self.clicks=[];self.reads=[];self.after_read=None;self.pause_hook=None
        self.task={'id':'g','type':'grab','account_id':'a','enabled':True,'target_chat':'-100123','target_bot':'@packetbot',
                   'button_keywords':['领取'],'workflow':{'claim_delay':3.,'mode':'once','callback_poll_attempts':0}}
        self.tasks=[self.task];self.rule={}
        async def noop(*a,**kw):pass
        async def get_entity(peer):return NS(id=42,bot=True,username='packetbot')
        async def get_input(peer):return peer
        async def get_messages(peer,ids):
            self.reads.append(self.now)
            if self.after_read:self.after_read()
            return self.message
        outer=self
        class Client:
            is_connected=lambda _:outer.connected
            async def __call__(self,request):
                outer.clicks.append((outer.now,request.data));return NS(message=outer.responses.pop(0) if outer.responses else '领取成功')
        self.client=Client();self.client.get_entity=get_entity;self.client.get_input_entity=get_input;self.client.get_messages=get_messages
        self.responses=[]
        self.engine=WorkflowEngine(lambda:(self.tasks,{'a':self.rule}),noop,noop,lambda **kw:NS(**kw),clock=lambda:self.now)
        self.message=self.msg('红包来了',b'first')
        async def get_chat():return NS(id=123,title='测试群')
        async def get_sender():return NS(id=42,bot=True)
        self.event=NS(message=self.message,chat_id=-100123,input_chat=-100123,get_chat=get_chat,get_sender=get_sender)
        opt=layered_options(self.task,self.rule)
        self.job=Job(('a',-100123,9),copy.deepcopy(self.task),opt,self.client,self.event,NS(id=42,bot=True),self.now,signature(self.task))
        self.job.revision=revision(self.message)
        self.engine.jobs[self.job.key]=self.job
        self.pauses=[]
        async def pause(job,seconds):
            self.pauses.append((job.state,seconds))
            if self.pause_hook:self.pause_hook(job,seconds)
            self.now+=seconds
            if not self.engine._live(job):raise asyncio.CancelledError()
        self.engine._pause=pause
        self.engine._notice=lambda *a,**kw:None
        self.engine._report=lambda *a,**kw:None
        async def wait_result(job):return 'submitted'
        self.engine._wait_result=wait_result
    def msg(self,text,data):return NS(id=9,message=text,buttons=[[KeyboardButtonCallback(text='领取红包',data=data)]],edit_date=None)
    async def run_job(self):
        try:await self.engine._run(self.job)
        except asyncio.CancelledError:pass
    async def test_first_real_callback_waits_and_rereads_before_click(self):
        await self.run_job();self.assertEqual(self.clicks,[(103.,b'first')])
        self.assertGreaterEqual(len(self.reads),2);self.assertEqual(self.pauses,[('claim_delay',3.)])
    async def test_empty_popup_does_not_reclick_even_with_legacy_polling(self):
        self.task['workflow']['callback_poll_attempts'] = 4
        self.job.task = copy.deepcopy(self.task)
        self.job.opt = layered_options(self.task, {})
        self.job.config_signature = signature(self.task)
        self.responses = [''] * 5
        await self.run_job()
        self.assertEqual(self.clicks, [(103., b'first')])
        self.assertEqual(self.job.state, 'submitted')

    async def test_empty_popup_continuous_retry_respects_interval_and_limit(self):
        self.task['workflow'].update(mode='continuous', retry_interval=5, retry_unknown=True,
                                     max_attempts=2, callback_poll_attempts=4)
        self.job.task = copy.deepcopy(self.task)
        self.job.opt = layered_options(self.task, {})
        self.job.config_signature = signature(self.task)
        self.responses = ['', '领取成功']
        await self.run_job()
        self.assertEqual([t for t, _ in self.clicks], [103., 108.])
    async def test_zero_delay_retains_immediate_behavior(self):
        self.task['workflow']['claim_delay']=0.;self.job.task=copy.deepcopy(self.task);self.job.opt=layered_options(self.task,{});self.job.config_signature=signature(self.task)
        await self.run_job();self.assertEqual(self.clicks,[(100.,b'first')]);self.assertFalse(self.pauses)
    async def test_retries_do_not_repeat_first_claim_delay(self):
        self.task['workflow'].update(mode='continuous',retry_interval=2,max_attempts=2)
        self.job.task=copy.deepcopy(self.task);self.job.opt=layered_options(self.task,{});self.job.config_signature=signature(self.task)
        self.responses=['领取失败','领取成功'];await self.run_job()
        self.assertEqual([x[0] for x in self.clicks],[103.,105.]);self.assertEqual(sum(s=='claim_delay' for s,_ in self.pauses),1)
    async def test_changed_button_during_wait_uses_fresh_callback(self):
        def change(job,seconds):self.message=self.msg('红包来了',b'updated')
        self.pause_hook=change;await self.run_job();self.assertEqual(self.clicks,[(103.,b'updated')])
    async def test_end_seen_on_forced_reread_prevents_click(self):
        def end(job,seconds):self.message=self.msg('红包已领完',b'first')
        self.pause_hook=end;await self.run_job();self.assertFalse(self.clicks)
    async def test_forced_reread_failure_does_not_click_stale_button(self):
        async def read(peer,ids):
            self.reads.append(self.now)
            if len(self.reads)>1:raise OSError('fixture read failed')
            return self.message
        self.client.get_messages=read;await self.run_job();self.assertFalse(self.clicks)
    async def test_disable_config_disconnect_or_max_duration_during_delay_stops(self):
        for reason in ('disabled','changed','disconnected','limit'):
            self.setUp()
            if reason=='limit':
                self.task['workflow']['max_seconds']=2;self.job.task=copy.deepcopy(self.task);self.job.opt=layered_options(self.task,{});self.job.config_signature=signature(self.task)
            def change(job,seconds):
                if reason=='disabled':self.task['enabled']=False
                elif reason=='changed':self.task['workflow']['claim_delay']=4
                elif reason=='disconnected':self.connected=False
            self.pause_hook=change;await self.run_job();self.assertFalse(self.clicks,reason)
    async def test_delays_do_not_hold_bot_lock(self):
        def check(job,seconds):
            self.assertFalse(any(lock.locked() for lock in self.engine.bot_locks.values()))
        self.pause_hook=check;await self.run_job();self.assertTrue(self.clicks)
    async def test_real_pause_wakeup_does_not_shorten_deadline(self):
        self.job.opt['claim_delay']=0.04;self.engine.clock=__import__('time').monotonic
        self.job.opt['max_seconds']=0
        start=self.engine.clock()
        async def wake():
            for _ in range(4):
                await asyncio.sleep(.003);self.job.wake.set()
        await asyncio.gather(WorkflowEngine._pause(self.engine,self.job,.04),wake())
        self.assertGreaterEqual(self.engine.clock()-start,.04)

    async def test_locked_packet_starts_delay_only_after_unlock(self):
        self.task['workflow']['wait_unlock']=True
        self.job.task=copy.deepcopy(self.task);self.job.opt=layered_options(self.task,{});self.job.config_signature=signature(self.task)
        self.message=self.msg('红包已锁定',b'first');self.job.event.message=self.message
        def unlock(job,seconds):
            if job.state=='waiting_unlock':
                self.message=self.msg('红包来了',b'open');job.event.message=self.message
        self.pause_hook=unlock;await self.run_job()
        self.assertEqual(self.pauses,[('waiting_unlock',1),('claim_delay',3.)]);self.assertEqual(self.clicks,[(104.,b'open')])
    async def test_removed_message_on_reread_cancels_without_click(self):
        def remove(job,seconds):self.message=None
        self.pause_hook=remove;await self.run_job();self.assertFalse(self.clicks)
    async def test_nonpacket_reread_does_not_send_preclaim_message_or_click(self):
        self.task['enable_pre_speak']=True;self.task['trigger_words']=['签到']
        self.job.task=copy.deepcopy(self.task);self.job.config_signature=signature(self.task)
        def change(job,seconds):self.message=self.msg('抽奖活动',b'first')
        self.pause_hook=change;await self.run_job();self.assertFalse(self.clicks);self.assertFalse(self.job.spoke)

    async def test_client_without_reread_capability_does_not_submit(self):
        del self.client.get_messages
        await self.run_job();self.assertFalse(self.clicks)

if __name__=='__main__':unittest.main()
