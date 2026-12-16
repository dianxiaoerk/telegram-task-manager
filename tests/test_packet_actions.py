import asyncio
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from telethon.tl.types import KeyboardButtonCallback
from storage import read_json
from packet_actions import PacketActions
from grab_workflow import WorkflowEngine,Job,layered_options,signature,revision


class PacketLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'actions.json';self.now=1000.
        self.ledger=PacketActions(self.path,clock=lambda:self.now)
        self.key=('a',-100123,99)
    def test_persist_before_action_and_restore_without_content(self):
        self.assertTrue(self.ledger.record(self.key));self.assertFalse(self.ledger.record(self.key))
        self.assertTrue(PacketActions(self.path,clock=lambda:self.now).contains(self.key))
        stored=read_json(self.path,{})
        self.assertEqual(set(stored),{'version','entries'});self.assertEqual(stored['entries'],[['a',-100123,99,1000.]])
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)
    def test_expiry_after_24_hours_and_isolated_account_chat_message_keys(self):
        self.ledger.record(self.key)
        for key in [('b',-100123,99),('a',-100124,99),('a',-100123,100)]:self.assertFalse(self.ledger.contains(key))
        self.now+=86400;self.assertFalse(self.ledger.contains(self.key));self.assertTrue(self.ledger.record(self.key))
    def test_capacity_fails_closed_without_evicting_live_keys(self):
        ledger=PacketActions(self.path,clock=lambda:self.now,maximum=1);ledger.record(self.key)
        with self.assertRaises(ValueError):ledger.record(('b',-100123,100))
        self.assertTrue(ledger.contains(self.key))
    def test_corrupt_store_never_silently_reopens_packets(self):
        for value in ('broken','{}','{"version":1,"entries":[["a",-123,2,"invalid"]]}'):
            self.path.write_text(value)
            with self.assertRaises(ValueError):PacketActions(self.path,clock=lambda:self.now)
    def test_write_failure_does_not_admit_action(self):
        from unittest.mock import patch
        with patch('packet_actions.write_json',side_effect=OSError('fixture failure')):
            with self.assertRaises(OSError):self.ledger.record(self.key)
        self.assertFalse(self.ledger.contains(self.key))


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'actions.json';self.now=1000.;self.sent=[];self.clicked=[];self.responses=[]
        self.task={'id':'g','type':'grab','account_id':'a','enabled':True,'target_chat':'-100123','target_bot':'@packetbot',
            'button_keywords':['领取'],'enable_pre_speak':True,'trigger_words':['随机前置'],
            'workflow':{'mode':'continuous','retry_interval':2,'callback_poll_attempts':0}}
        self.tasks=[self.task]
        self.message=NS(id=99,message='红包来了',buttons=[[KeyboardButtonCallback(text='领取红包',data=b'packet')]],edit_date=None)
        async def get_chat():return NS(id=123,title='测试群')
        async def get_sender():return NS(id=42,bot=True,username='packetbot')
        self.event=NS(message=self.message,chat_id=-100123,input_chat=-100123,_chat=NS(id=123,title='测试群'),
            _sender=NS(id=42,bot=True,username='packetbot'),get_chat=get_chat,get_sender=get_sender,is_private=False,out=False)
        outer=self
        class Client:
            def is_connected(self):return True
            async def get_messages(self,peer,ids):return outer.message
            async def get_entity(self,peer):return NS(id=42,bot=True,username='packetbot')
            async def get_input_entity(self,peer):return peer
            async def send_message(self,peer,text,**kw):outer.sent.append(text);return NS(id=111)
            async def __call__(self,request):
                outer.clicked.append(request.data);return NS(message=outer.responses.pop(0) if outer.responses else '领取成功')
        self.client=Client();self.engine=self.new_engine()
    def new_engine(self):
        async def noop(*args,**kwargs):pass
        e=WorkflowEngine(lambda:(self.tasks,{}),noop,noop,lambda **kw:NS(**kw),clock=lambda:self.now,
                         actions=PacketActions(self.path,clock=lambda:self.now))
        e._notice=lambda *a,**kw:None;e._report=lambda *a,**kw:None
        async def pause(job,seconds):self.now+=seconds
        e._pause=pause
        return e
    def job(self,engine=None):
        e=engine or self.engine
        job=Job(('a',-100123,99),copy.deepcopy(self.task),layered_options(self.task,{}),self.client,self.event,
                NS(id=42,bot=True,username='packetbot'),self.now,signature(self.task))
        job.revision=revision(self.message);e.jobs[job.key]=job;return job
    async def test_same_packet_after_config_change_and_ten_minute_cache_expiry_does_not_respeak(self):
        job=self.job();self.engine.attempts.take(job.key)
        await self.engine._speak(job);self.assertEqual(len(self.sent),1)
        self.task['workflow']['quiz_enabled']=True
        self.now+=601;self.engine.jobs.clear()
        result=await self.engine.handle('a',self.client,self.event)
        self.assertEqual(result,'duplicate');self.assertEqual(len(self.sent),1);self.assertFalse(self.engine.jobs)
    async def test_restart_preserves_suppression_and_new_packet_still_works(self):
        job=self.job();await self.engine._speak(job);self.engine.jobs.clear()
        self.engine=self.new_engine();self.assertEqual(await self.engine.handle('a',self.client,self.event),'duplicate')
        self.message.id=100
        result=await self.engine.handle('a',self.client,self.event);self.assertEqual(result,'scheduled')
        await asyncio.gather(*list(self.engine.background));self.assertEqual(len(self.sent),2)
    async def test_active_packet_edits_are_delivered_after_receipt(self):
        job=self.job();await self.engine._speak(job)
        self.message.message='红包更新';self.assertEqual(await self.engine.handle('a',self.client,self.event),'updated')
        self.assertTrue(job.wake.is_set());self.assertEqual(len(self.sent),1)
    async def test_existing_continuous_retry_does_not_block_itself_or_repeat_prespeak(self):
        self.responses=['领取失败','领取成功'];job=self.job()
        await self.engine._run(job)
        self.assertEqual(len(self.sent),1);self.assertEqual(len(self.clicked),2)
    async def test_uncertain_prespeak_send_is_not_replayed_after_restart(self):
        async def failure(peer,text,**kw):self.sent.append(text);raise TimeoutError('fixture ambiguous')
        self.client.send_message=failure;job=self.job()
        await self.engine._run(job);self.assertEqual(len(self.sent),1)
        self.engine=self.new_engine();self.assertEqual(await self.engine.handle('a',self.client,self.event),'duplicate')
        self.assertEqual(len(self.sent),1)
    async def test_claim_without_prespeak_is_also_not_replayed_after_restart(self):
        self.task['enable_pre_speak']=False;job=self.job();await self.engine._run(job)
        self.engine=self.new_engine();self.assertEqual(await self.engine.handle('a',self.client,self.event),'duplicate')
        self.assertEqual(len(self.clicked),1)
    async def test_ledger_failure_stops_before_sending_or_clicking(self):
        from unittest.mock import patch
        job=self.job()
        with patch('packet_actions.write_json',side_effect=OSError('fixture disk failure')):
            await self.engine._run(job)
        self.assertFalse(self.sent);self.assertFalse(self.clicked)
    async def test_config_only_or_cancellation_before_side_effect_does_not_mark_packet(self):
        self.assertFalse(self.engine.actions.contains(('a',-100123,99)))
        job=self.job();self.task['enabled']=False
        await self.engine._run(job);self.assertFalse(self.engine.actions.contains(job.key))

if __name__=='__main__':unittest.main()
