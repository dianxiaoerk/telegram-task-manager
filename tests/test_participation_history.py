import copy
import datetime as dt
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import test_bot_tasks as f
import test_packet_actions as fixtures
from participation_history import ParticipationHistory as WinHistory,reward_from_receipt
from storage import read_json


class WinStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'wins.json';self.now=dt.datetime(2026,12,15,2,tzinfo=dt.timezone.utc)
        self.history=WinHistory(self.path,now=lambda:self.now)
        self.task={'id':'g','name':'任务','type':'grab','account_id':'a','owner':'alice'}
    def add(self,message=1,**kw):
        return self.history.record(self.task,account_name='账号',chat_id=-100123,message_id=message,
            chat_title='真实群名',chat_username='test_group',receipt='领取成功，获得 2.5 USDT',source='callback',**kw)
    def test_durable_unique_key_no_raw_receipt_and_read_only_query(self):
        self.assertTrue(self.add());self.assertFalse(self.add())
        raw=self.path.read_bytes();self.assertNotIn('领取成功',raw.decode());self.assertNotIn('receipt',raw.decode())
        loaded=WinHistory(self.path,now=lambda:self.now,read_only=True);page=loaded.page()
        row=page['records'][0];self.assertEqual(row['chat_title'],'真实群名');self.assertEqual(row['reward'],{'value':'2.5','unit':'USDT'})
        self.assertEqual(row['packet_url'],'https://t.me/test_group/1');self.assertEqual(page['counts']['today'],1)
        self.assertEqual(raw,self.path.read_bytes());self.assertEqual(self.path.stat().st_mode&0o777,0o600)
    def test_timezone_counts_and_fixed_snapshot_paging(self):
        for i in range(12):self.add(i+1)
        page=self.history.page(page=1,per_page=5);self.assertEqual(len(page['records']),5)
        snapshot=page['pagination']['snapshot'];self.add(13)
        page2=self.history.page(page=2,per_page=5,snapshot=snapshot)
        self.assertFalse(set(r['id'] for r in page['records'])&set(r['id'] for r in page2['records']))
        self.assertEqual(page2['pagination']['total'],12)
        self.now=dt.datetime(2026,12,15,16,1,tzinfo=dt.timezone.utc)
        counts=self.history.page()['counts'];self.assertEqual(counts['today'],0);self.assertEqual(counts['last7days'],13)
    def test_filter_before_paging_keeps_full_counts_and_clamps_after_backfill(self):
        for n in range(1, 13):
            self.add(n, outcome='pending' if n%2 else 'won')
        page = self.history.page(outcome='pending', per_page=5, page=2)
        self.assertEqual(page['counts']['retained'], 12)
        self.assertEqual(page['pagination']['total'], 6)
        self.assertEqual([r['message_id'] for r in page['records']], [1])
        row = page['records'][0]
        self.history.update(row['id'], 'lost', row['revision'])
        self.add(13, outcome='pending')
        page = self.history.page(outcome='pending', per_page=5, page=2, snapshot=page['pagination']['snapshot'])
        self.assertEqual(page['pagination']['page'], 1)
        self.assertEqual(page['counts']['lost'], 1)
        self.assertEqual([r['message_id'] for r in page['records']], [11,9,7,5,3])
        with self.assertRaises(ValueError):
            self.history.page(outcome='invalid')
    def test_retention_bounds_and_deleted_tasks_visible_to_admin(self):
        self.history=WinHistory(self.path,now=lambda:self.now,maximum=4,per_task=3)
        for i in range(5):self.add(i+1)
        self.assertEqual(self.history.page()['pagination']['total'],3)
        self.assertEqual(self.history.page(allowed=set())['pagination']['total'],0)
        self.assertEqual(self.history.page(allowed={('g','a','alice')})['pagination']['total'],3)
        self.now+=dt.timedelta(days=91);self.assertEqual(self.history.page()['pagination']['total'],0)
    def test_write_failure_keeps_old_state_and_recording_without_acceptable_source_rejected(self):
        self.add();before=self.path.read_bytes()
        with patch('participation_history.write_json',side_effect=OSError('fixture disk failure')):
            with self.assertRaises(OSError):self.add(2)
        self.assertEqual(self.path.read_bytes(),before);self.assertEqual(self.history.page()['pagination']['total'],1)
        with self.assertRaises(ValueError):self.history.record(self.task,account_name='账号',chat_id=-100123,message_id=3,chat_title='群',chat_username='',receipt='成功',source='unknown')
    def test_numeric_and_private_links_are_safe_and_invalid_paging_rejected(self):
        self.history.record(self.task,account_name='账号',chat_id=-100123,message_id=1,chat_title='群',chat_username='bad" onclick=alert(1)',receipt='',source='private')
        row=self.history.page()['records'][0];self.assertEqual(row['packet_url'],'https://t.me/c/123/1');self.assertIsNone(row['reward'])
        for page,snapshot in ((0,None),(1,999),(True,None)):
            with self.assertRaises(ValueError):self.history.page(page=page,snapshot=snapshot)
    def test_corrupt_history_does_not_silently_clear(self):
        self.path.write_text('broken')
        with self.assertRaises(ValueError):WinHistory(self.path)
    def test_reward_parser_does_not_guess_unlabelled_or_mixed_values(self):
        for text in ('领取成功','余额 100 USDT','3+5=?','领取成功，余额 100 USDT','获得 1 USDT 和获得 2 USDT'):
            self.assertIsNone(reward_from_receipt(text),text)
        self.assertEqual(reward_from_receipt('领取成功，获得 8 积分'),{'value':'8','unit':'积分'})
        self.assertEqual(reward_from_receipt('已领取 +0.50 USDT'),{'value':'0.5','unit':'USDT'})

    def test_pending_updates_to_won_and_manual_results_take_precedence(self):
        kwargs=dict(account_name='账号',chat_id=-100123,message_id=1,chat_title='群',chat_username='',receipt='',source='attempt',outcome='pending',request_state='unconfirmed')
        self.history.record(self.task,**kwargs);row=self.history.page()['records'][0]
        self.assertEqual(row['request_state'],'unconfirmed');self.assertEqual(row['outcome'],'pending')
        self.history.update(row['id'],'lost',row['revision'])
        self.add();row=self.history.page()['records'][0]
        self.assertEqual(row['outcome'],'lost');self.assertEqual(row['result_source'],'manual');self.assertIsNone(row['reward'])
        self.history.update(row['id'],'pending',row['revision'])
        self.assertEqual(self.history.page()['counts']['pending'],1)
    def test_stale_or_unauthorized_result_update_does_not_write(self):
        self.add();row=self.history.page()['records'][0];old=self.path.read_bytes()
        for revision,allowed in ((99,None),(row['revision'],set())):
            with self.assertRaises(ValueError):self.history.update(row['id'],'lost',revision,allowed)
            self.assertEqual(self.path.read_bytes(),old)
        self.history.update(row['id'],'lost',row['revision'])
        with self.assertRaises(ValueError):self.history.update(row['id'],'won',row['revision'])
    def test_pending_duplicate_updates_request_without_counting_twice(self):
        kwargs=dict(account_name='账号',chat_id=-100123,message_id=1,chat_title='群',chat_username='',receipt='',source='attempt',outcome='pending')
        self.history.record(self.task,request_state='unconfirmed',**kwargs)
        self.history.record(self.task,request_state='submitted',**kwargs)
        self.history.record(self.task,request_state='unconfirmed',**kwargs)
        page=self.history.page();self.assertEqual(page['pagination']['total'],1);self.assertEqual(page['records'][0]['request_state'],'submitted')


class WinPanelTests(unittest.IsolatedAsyncioTestCase):
    call=f.TaskPanelTests.call;detail=f.TaskPanelTests.detail
    def setUp(self):
        f.TaskPanelTests.setUp(self)
        self.panel.wins=WinHistory(Path(self.tmp.name)/'wins.json')
    async def test_global_and_task_empty_pages_are_read_only(self):
        e=await self.call(b'tp:wins:all:1:0');self.assertIn('暂无',e.edits[-1][0])
        e=await self.detail('grab');self.assertTrue(any('已参与记录' in b.text for b in f.buttons(e)))
        e=await self.call(f.action(e,'已参与记录'));self.assertIn('今日',e.edits[-1][0]);self.assertEqual(self.executions,[])
    async def test_record_page_has_real_names_time_reward_and_safe_link(self):
        task=self.initial[1]
        self.panel.wins.record(task,account_name='账号',chat_id=-100123,message_id=9,chat_title='真实群名',chat_username='',receipt='获得 5 积分',source='callback')
        e=await self.call(b'tp:wins:all:1:0');text=e.edits[-1][0]
        self.assertIn('真实群名',text);self.assertIn('5 积分',text);self.assertIn('已中奖',text)
        self.assertTrue(any(getattr(b,'url','')=='https://t.me/c/123/9' for b in f.buttons(e)))
        self.assertTrue(all(len(b.data)<=64 for b in f.buttons(e) if getattr(b,'data',None)))
    async def test_non_admin_cannot_read_wins(self):
        e=f.Event(b'tp:wins:all:1:0');e.sender_id=e.chat_id=999;await self.panel.handle(e);self.assertFalse(e.edits)

    async def test_manual_fill_is_preview_then_confirm_and_cannot_replay(self):
        task=self.initial[1];self.panel.wins.record(task,account_name='账号',chat_id=-100123,message_id=9,chat_title='群',chat_username='',receipt='',source='attempt',outcome='pending')
        row=self.panel.wins.page()['records'][0]
        e=await self.call(f'tp:pr:{row["id"][:16]}'.encode());e=await self.call(f.action(e,'已中奖'))
        self.assertEqual(self.panel.wins.page()['counts']['pending'],1)
        data=f.action(e,'确认回填');await self.call(data)
        self.assertEqual(self.panel.wins.page()['counts']['won'],1);await self.call(data)
        self.assertEqual(self.panel.wins.page()['counts']['won'],1);self.assertEqual(self.executions,[])
    async def test_expired_manual_confirmation_does_not_change_record(self):
        task=self.initial[1];self.panel.wins.record(task,account_name='账号',chat_id=-100123,message_id=9,chat_title='群',chat_username='',receipt='',source='attempt',outcome='pending')
        row=self.panel.wins.page()['records'][0];e=await self.call(f'tp:pr:{row["id"][:16]}'.encode());e=await self.call(f.action(e,'未中奖'))
        self.clock+=301;await self.call(f.action(e,'确认回填'));self.assertEqual(self.panel.wins.page()['counts']['pending'],1)


class WinEngineTests(fixtures.ReplayTests):
    def setUp(self):
        fixtures.ReplayTests.setUp(self);self.task['enable_pre_speak']=False
        self.engine.wins=WinHistory(Path(self.tmp.name)/'wins.json')
    async def test_only_attributable_confirmed_is_recorded_once(self):
        self.responses=['领取成功，获得 5 积分'];job=self.job();await self.engine._run(job)
        records=self.engine.wins.page()['records'];self.assertEqual(len(records),1);self.assertEqual(records[0]['reward'],{'value':'5','unit':'积分'})
        self.engine._save_win(job);self.assertEqual(self.engine.wins.page()['pagination']['total'],1)
    async def test_failure_already_or_unconfirmed_stays_pending(self):
        for popup in ('领取失败','你已领取过','已提交','红包已领完'):
            self.setUp();self.task['workflow']['mode']='once';self.responses=[popup];self.engine.result_wait_seconds=0
            await self.engine._run(self.job());self.assertEqual(self.engine.wins.page()['counts']['won'],0,popup);self.assertEqual(self.engine.wins.page()['counts']['pending'],1,popup)
    async def test_group_success_without_account_evidence_not_recorded(self):
        job=self.job();job.state='confirmed';job.attempts=1;job.post_success_verified=False
        self.engine._save_win(job);self.assertEqual(self.engine.wins.page()['pagination']['total'],0)
    async def test_history_failure_does_not_destroy_success(self):
        job=self.job()
        with patch('participation_history.write_json',side_effect=OSError('fixture disk failure')):await self.engine._run(job)
        self.assertEqual(job.state,'confirmed');self.assertEqual(len(self.clicked),1)
    async def test_result_storage_independent_of_notifications_and_post_speech(self):
        self.task['workflow'].update(notify_success=False,log_enabled=False,post_speak_enabled=False)
        await self.engine._run(self.job());self.assertEqual(self.engine.wins.page()['pagination']['total'],1)

    async def test_uncertain_transport_retained_pending_without_automatic_loss(self):
        async def timeout(request):raise TimeoutError('fixture uncertain')
        class Failure:
            async def __call__(self,request):return await timeout(request)
            is_connected=self.client.is_connected
            get_messages=self.client.get_messages
            get_input_entity=self.client.get_input_entity
        self.client=Failure();await self.engine._run(self.job())
        row=self.engine.wins.page()['records'][0];self.assertEqual(row['outcome'],'pending');self.assertEqual(row['request_state'],'unconfirmed')

for name in dir(fixtures.ReplayTests):
    if name.startswith('test_') and name not in WinEngineTests.__dict__:setattr(WinEngineTests,name,None)

if __name__=='__main__':unittest.main()
