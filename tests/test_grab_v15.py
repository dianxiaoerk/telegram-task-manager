"""Security.15 offline tests: synthetic Telegram objects and temporary files only."""
import copy
import datetime as dt
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from telethon.tl.types import MessageEntityMentionName
from participation_history import ParticipationHistory
from grab_trace import normalize_timeline,quiz_excerpt
import test_packet_actions as fixtures

UTC=dt.timezone.utc


class HistoryV15Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'history.json'
        self.now=dt.datetime(2026,12,15,2,tzinfo=UTC)
        self.history=ParticipationHistory(self.path,now=lambda:self.now)
        self.task={'id':'grab','type':'grab','account_id':'a','owner':'alice'}
        self.kw=dict(account_name='账号',chat_id=-100123,message_id=5,chat_title='群',chat_username='',sender_id=42)
        self.event={'at':self.now.isoformat(),'stage':'started','label':'开始'}
    def trace(self,**kwargs):
        self.history.trace(self.task,**self.kw,timeline=kwargs.pop('timeline',[self.event]),**kwargs)
    def participate(self):
        self.history.record(self.task,**self.kw,receipt='',source='attempt',outcome='pending')
    def draw(self,text='中奖名单：本人',**kwargs):
        index=text.index('本人');offset=len(text[:index].encode('utf-16-le'))//2
        values=dict(id=9,chat_id=-100123,sender_id=42,reply_to_msg_id=5,
                    date=dt.datetime(2026,12,15,2,0,1,tzinfo=UTC),message=text,entities=[MessageEntityMentionName(offset,2,99)])
        values.update(kwargs);return NS(**values)
    def test_nonparticipation_not_counted_or_backfillable(self):
        self.trace(failure_reason='任务停用')
        self.assertEqual(self.history.page()['pagination']['total'],0)
        page=self.history.page(executions=True);row=page['records'][0]
        self.assertFalse(row['participated']);self.assertEqual(page['counts']['retained'],0)
        with self.assertRaises(ValueError):self.history.update(row['id'],'won',row['revision'])
        self.assertEqual(self.history.find(row['id'])['failure_reason'],'任务停用')
    def test_record_promotes_trace_and_retains_timeline(self):
        self.trace();self.participate()
        row=self.history.page()['records'][0]
        self.assertTrue(row['participated']);self.assertEqual(len(row['timeline']),1)
        self.assertEqual(row['sender_id'],42)
        self.assertEqual(ParticipationHistory(self.path,now=lambda:self.now).page()['counts']['pending'],1)
    def test_full_snapshot_replaces_quiz_result_once_and_aggregates_all_rows(self):
        quiz={**self.event,'stage':'ai_quiz','quiz_result':'submitted','duration_ms':120}
        self.trace(timeline=[self.event,quiz]);self.participate()
        self.trace(timeline=[self.event,{**quiz,'quiz_result':'correct'}])
        stats=self.history.page()['quiz_stats'];self.assertEqual(stats['total'],1)
        self.assertEqual(stats['correct'],1);self.assertEqual(stats['submitted'],0);self.assertEqual(stats['avg_ms'],120)
    def test_filters_and_chat_options_obey_permissions(self):
        self.participate();self.trace()
        self.assertEqual(self.history.page(chat_id=-100123,date='2026-12-15')['pagination']['total'],1)
        self.assertEqual(self.history.page(date='2026-12-14')['pagination']['total'],0)
        self.assertEqual(self.history.page(allowed=set(),executions=True)['chats'],[])
        for kwargs in ({'chat_id':True},{'date':'2026-02-30'},{'date':'2026-1-1'},{'executions':1}):
            with self.assertRaises(ValueError):self.history.page(**kwargs)
    def test_atomic_trace_write_failure_and_read_only(self):
        self.trace();old=copy.deepcopy(self.history.rows);raw=self.path.read_bytes()
        with patch('participation_history.write_json',side_effect=OSError('disk')):
            with self.assertRaises(OSError):self.trace(failure_reason='失败')
        self.assertEqual(old,self.history.rows);self.assertEqual(raw,self.path.read_bytes())
        with self.assertRaises(ValueError):ParticipationHistory(self.path,now=lambda:self.now,read_only=True).trace(self.task,**self.kw,timeline=[])
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)
    def test_legacy_participation_defaults_true(self):
        self.participate();row=self.history.rows[0]
        for key in ('participated','timeline','failure_reason','draw_url','sender_id'):row.pop(key,None)
        self.history.commit([row],self.history.next_seq)
        history=ParticipationHistory(self.path,now=lambda:self.now)
        self.assertTrue(history.find(row['id'])['participated']);self.assertEqual(history.page()['counts']['pending'],1)
    def test_restart_draw_no_job_idempotent_and_manual_priority(self):
        self.participate();message=self.draw();self.now+=dt.timedelta(seconds=2)
        history=ParticipationHistory(self.path,now=lambda:self.now)
        self.assertTrue(history.observe_draw('a',99,message));self.assertFalse(history.observe_draw('a',99,message))
        row=history.page()['records'][0]
        self.assertEqual(row['outcome'],'won');self.assertEqual(row['draw_url'],'https://t.me/c/123/9')
        history.update(row['id'],'pending',row['revision'])
        self.assertFalse(history.observe_draw('a',99,message));self.assertEqual(history.page()['counts']['pending'],1)
    def test_draw_before_actual_participation_not_inferred_from_execution_start(self):
        self.trace();message=self.draw()
        self.now+=dt.timedelta(seconds=2);self.participate()
        self.assertFalse(self.history.observe_draw('a',99,message))

    def test_draw_rejects_wrong_provenance_or_time(self):
        self.participate();self.now+=dt.timedelta(seconds=2)
        for changes in ({'sender_id':43},{'sender_id':True},{'chat_id':-100124},{'reply_to_msg_id':6},
                        {'entities':[]},{'date':self.now-dt.timedelta(days=1)},{'date':self.now+dt.timedelta(days=1)},
                        {'fwd_from':NS()},{'out':True},{'id':4}):
            with self.subTest(changes=changes):self.assertFalse(self.history.observe_draw('a',99,self.draw(**changes)))
        self.assertFalse(self.history.observe_draw('b',99,self.draw()))
        self.assertFalse(self.history.observe_draw('a',98,self.draw()))
    def test_draw_rejects_ambiguous_negative_and_plain_mentions(self):
        self.participate();self.now+=dt.timedelta(seconds=2)
        for text in ('未中奖名单：本人','中奖名单：本人 未中奖','参与者：本人','恭喜本人可能中奖','开奖公告：本人','中奖名单：本人 只是示例'):
            self.assertFalse(self.history.observe_draw('a',99,self.draw(text)),text)
        self.assertEqual(self.history.page()['counts']['pending'],1)
    def test_utf16_entity_and_nonparticipation(self):
        self.trace();self.now+=dt.timedelta(seconds=2)
        self.assertFalse(self.history.observe_draw('a',99,self.draw('🎉中奖名单：本人')))
        self.participate();self.now+=dt.timedelta(seconds=2)
        self.assertTrue(self.history.observe_draw('a',99,self.draw('🎉中奖名单：本人',date=self.now)))
    def test_quiz_excerpt_redacts_and_caps_before_persistence(self):
        secret='sk-'+('secretvalue'*5)
        detail=quiz_excerpt('问题 token=hiddenvalue '+secret+' https://private.example/q '+('题'*900),'2')
        self.assertLessEqual(len(detail),400)
        self.assertNotIn('hiddenvalue',detail);self.assertNotIn(secret,detail)
        self.assertNotIn('private.example',detail);self.assertIn('提交答案摘要：2',detail)
        quiz={**self.event,'stage':'ai_quiz','quiz_result':'submitted','detail':detail}
        self.trace(timeline=[quiz]);self.assertNotIn(secret,self.path.read_text())
        self.assertNotIn('123456',quiz_excerpt('请输入验证码：123456','123456'))

    def test_invalid_timeline_rejected_without_mutation(self):
        for event in ({**self.event,'at':'bad'},{**self.event,'quiz_result':'won'},
                      {**self.event,'duration_ms':float('nan')},{**self.event,'duration_ms':-1}):
            with self.assertRaises(ValueError):self.trace(timeline=[event])
        self.assertEqual(self.history.rows,[])


class EngineV15Tests(fixtures.ReplayTests):
    def setUp(self):
        super().setUp();self.engine.wins=ParticipationHistory(Path(self.tmp.name)/'history.json')
    async def test_execution_timeline_without_participation(self):
        self.task['enabled']=False;self.task['enable_pre_speak']=False;job=self.job()
        await self.engine._run(job)
        row=self.engine.wins.page(executions=True)['records'][0]
        self.assertFalse(row['participated']);self.assertTrue(row['failure_reason']);self.assertTrue(row['timeline'])
    async def test_full_success_trace(self):
        await self.engine._run(self.job())
        row=self.engine.wins.page()['records'][0]
        self.assertTrue(row['participated']);self.assertGreater(len(row['timeline']),3)
        self.assertEqual(row['sender_id'],42)
        for event in row['timeline']:self.assertIsNotNone(dt.datetime.fromisoformat(event['at']).tzinfo)
    async def test_draw_with_claim_button_never_starts_job_or_observes_twice(self):
        self.message.message='中奖名单：本人，红包领取'
        with patch.object(self.engine.wins,'observe_draw',side_effect=AssertionError('app observes once')):
            result=await self.engine.handle('a',self.client,self.event)
        self.assertEqual(result,'draw_announcement');self.assertFalse(self.engine.jobs);self.assertFalse(self.clicked)
    async def test_edited_original_draw_stops_existing_job(self):
        job=self.job();self.message.message='开奖公告：中奖名单：本人'
        self.assertEqual(await self.engine.handle('a',self.client,self.event),'draw_announcement')
        self.assertEqual(job.state,'ended');self.assertFalse(self.engine._live(job))
        self.assertIsNone(self.engine._action(job));self.assertFalse(self.sent)
    async def answer_fixture(self,solve):
        self.engine.solve=solve
        job=self.job();job.bot_key=('a',42);self.engine.pending[job.bot_key]=job
        event=NS(message=NS(id=20,message='1+1=?',buttons=[],edit_date=None),input_chat=42)
        self.engine._question_live=lambda *args:True
        await self.engine._answer(job,event,'1+1=?',(20,b'token'))
        return job
    async def test_actual_ai_submit_then_private_verdict_updates_one_stat(self):
        async def solve(*args):return '2'
        job=await self.answer_fixture(solve)
        stats=self.engine.wins.page(executions=True)['quiz_stats']
        self.assertEqual(stats['submitted'],1);self.assertGreaterEqual(stats['avg_ms'],0)
        event=NS(message=NS(id=21,message='回答错误！',buttons=[]),_sender=NS(id=42,bot=True))
        await self.engine._private('a',self.client,event)
        stats=self.engine.wins.page(executions=True)['quiz_stats']
        self.assertEqual(stats['total'],1);self.assertEqual(stats['wrong'],1)
        self.assertEqual(stats['submitted'],0)
        row=self.engine.wins.page(executions=True)['records'][0]
        quiz=next(e for e in row['timeline'] if e['stage']=='ai_quiz')
        self.assertIn('问题摘要：1+1=?',quiz['detail']);self.assertIn('提交答案摘要：2',quiz['detail'])
    async def test_actual_ai_failure_is_one_failed_result_with_reason(self):
        async def solve(*args):raise ValueError('ai_http_503')
        job=await self.answer_fixture(solve)
        stats=self.engine.wins.page(executions=True)['quiz_stats']
        self.assertEqual(stats['total'],1);self.assertEqual(stats['failed'],1)
        self.assertEqual(stats['reasons'],{'AI 服务 HTTP 503，未发送答案':1})
        self.assertFalse(self.sent)
    async def test_actual_ai_cancellation_stays_unknown(self):
        import asyncio
        async def solve(*args):raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await self.answer_fixture(solve)
        stats=self.engine.wins.page(executions=True)['quiz_stats']
        self.assertEqual(stats['total'],1);self.assertEqual(stats['unknown'],1)
        self.assertFalse(self.sent)

    async def test_quiz_result_updates_one_event_and_preserves_verdict(self):
        job=self.job();self.engine._quiz_trace(job,new=True)
        self.engine._quiz_trace(job,'submitted',duration_ms=100)
        self.engine._quiz_trace(job,'wrong','机器人确认答案错误')
        self.engine._quiz_trace(job,'submitted')
        stats=self.engine.wins.page(executions=True)['quiz_stats']
        self.assertEqual(stats['total'],1);self.assertEqual(stats['wrong'],1)
        self.assertEqual(stats['reasons'],{'机器人确认答案错误':1})

for name in dir(fixtures.ReplayTests):
    if name.startswith('test_') and name not in EngineV15Tests.__dict__:setattr(EngineV15Tests,name,None)
