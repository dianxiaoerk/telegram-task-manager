import datetime as dt
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sign_history as h

class ReceiptTests(unittest.TestCase):
    def classify(self, text, task=None):
        from sign_receipt import classify_receipt
        return classify_receipt(task or {}, text)

    def test_classification_and_numeric_evidence(self):
        for text, expected in [('签到成功，获得 12.50 积分，连续签到 3 天','success'),
                               ('今天已经签到，请明天再来','already'), ('签到失败，积分不足','failed'),
                               ('欢迎使用，当前积分 30','unknown'), ('未签到成功','unknown')]:
            with self.subTest(text=text):
                r=self.classify(text); self.assertEqual(r['result'], expected)
        r=self.classify('签到成功，获得 12.50 积分，连续签到 3 天')
        self.assertEqual(r['points'],'12.50');self.assertEqual(r['streak'],3)
        self.assertIsNone(self.classify('欢迎使用，积分 30')['points'])

    def test_conditional_questions_other_people_and_negatives_are_unknown(self):
        for text in ('如果签到成功奖励5积分','签到成功后可领取','签到成功了吗？','他人签到成功',
                     '签到成功？','未能签到成功','签到成功，签到失败','并非今日已签','尚未已签到'):
            with self.subTest(text=text):self.assertEqual(self.classify(text)['result'],'unknown')

    def test_negated_custom_success_and_zero_streak_are_not_confirmed(self):
        self.assertEqual(self.classify('未完成打卡',{'sign_success_keywords':'完成打卡'})['result'],'unknown')
        self.assertIsNone(self.classify('签到成功，连续签到0天')['streak'])

    def test_rewards_require_unambiguous_positive_award_not_balance(self):
        for text, points, streak in (
                ('签到成功，积分余额100，获得5积分','5',None),
                ('签到成功，当前积分100',None,None),
                ('签到成功，获得5积分，奖励6积分',None,None),
                ('签到成功，获得-5积分，连续签到-3天',None,None),
                ('签到成功，获得999999999999999999积分，连续签到999999999999999999天',None,None),
                ('签到成功，连续签到3天，连续签到4天',None,None)):
            with self.subTest(text=text):
                r=self.classify(text);self.assertEqual(r['points'],points);self.assertEqual(r['streak'],streak)
        self.assertEqual(self.classify('签到成功',{'sign_success_keywords':'完成'})['result'],'success')
        self.assertEqual(self.classify('签到成功',{'sign_failure_keywords':'成功'})['result'],'unknown')

    def test_custom_keywords_conflict_and_validation(self):
        from sign_receipt import validate_keywords
        self.assertEqual(self.classify('打卡完成', {'sign_success_keywords':'打卡完成'})['result'],'success')
        self.assertEqual(self.classify('完成但出错', {'sign_success_keywords':'完成','sign_failure_keywords':'出错'})['result'],'unknown')
        for task in ({'sign_success_keywords':['完成']}, {'sign_success_keywords':'完成','sign_failure_keywords':'完成'},
                     {'sign_repeat_keywords':'x'*81}):
            with self.assertRaises(ValueError):validate_keywords(task)

    def test_excerpt_redacts_before_truncation(self):
        from sign_receipt import safe_excerpt
        value=safe_excerpt('token=abc123 password: secret +8613800138000 user@example.com https://x.test/?key=abcd ' + '文'*500)
        for secret in ('abc123','secret','13800138000','user@example.com','abcd'):self.assertNotIn(secret,value)
        self.assertLessEqual(len(value),400)

    def test_editor_preserves_fields_and_can_clear_keywords(self):
        from task_editor import apply_edit
        task={'id':'a','actions':[{'content':'private'}],'sign_success_keywords':'完成'}
        edited=apply_edit(task,'sign_success_keywords','')
        self.assertEqual(edited['actions'],task['actions']);self.assertEqual(edited['sign_success_keywords'],'')

class HistoryV15Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'runs.json'
        self.now=dt.datetime(2026,12,15,0,tzinfo=dt.timezone.utc)
        self.history=h.RunHistory(self.path,now=lambda:self.now)
        self.task={'id':'one','account_id':'a','owner':'u','cron_time':'08:30','type':'sign'}
    def finish(self, result='unknown', attempted=1):
        key=self.history.begin(self.task,'manual');p=h.Progress();p.attempted=attempted
        p.evidence={'result':result,'excerpt':'签到失败' if result=='failed' else '请核对','points':None,'streak':None,
                    'message_url':'https://t.me/test/1','receipt_url':'https://t.me/test/2'}
        self.history.finish(key,p);return key
    def test_delayed_receipt_requires_chat_revision_reply_and_time(self):
        from types import SimpleNamespace
        run=self.history.begin(self.task,'manual');p=h.Progress();p.attempted=1;p.returned(42);p.chat_id=-100777
        self.history.finish(run,p)
        msg=SimpleNamespace(id=50,chat_id=-100888,reply_to_msg_id=42,date=self.now,message='签到成功，获得5积分',out=False)
        self.assertFalse(self.history.observe_receipt(self.task,msg))
        msg.chat_id=-100777
        self.assertFalse(self.history.observe_receipt(dict(self.task,cron_time='09:00'),msg))
        msg.reply_to_msg_id=99;self.assertFalse(self.history.observe_receipt(self.task,msg))
        msg.reply_to_msg_id=42;msg.date=self.now-dt.timedelta(seconds=1)
        self.assertFalse(self.history.observe_receipt(self.task,msg))
        msg.date=self.now;row=self.history.observe_receipt(self.task,msg)
        self.assertEqual(row['result'],'success');self.assertEqual(row['receipt_url'],'https://t.me/c/777/50')
        self.assertEqual(row['message_ids'],[42]);self.assertFalse(self.history.observe_receipt(self.task,msg))

    def test_delayed_private_chat_never_fabricates_link_and_expires(self):
        from types import SimpleNamespace
        run=self.history.begin(self.task,'manual');p=h.Progress();p.attempted=1;p.returned(42);p.chat_id=777
        self.history.finish(run,p)
        self.now+=dt.timedelta(minutes=11)
        msg=SimpleNamespace(id=50,chat_id=777,reply_to_msg_id=42,date=self.now,message='签到成功',out=False)
        self.assertFalse(self.history.observe_receipt(self.task,msg))
        self.now-=dt.timedelta(minutes=10);msg.date=self.now
        row=self.history.observe_receipt(self.task,msg);self.assertIsNone(row['receipt_url'])

    def test_before_attempt_failure_prevents_increment(self):
        p=h.Progress();seen=[];p.before_attempt=lambda:seen.append(p.attempted+1);p.attempt()
        self.assertEqual(seen,[1]);self.assertEqual(p.attempted,1)
        def fail():raise ValueError('disk')
        p.before_attempt=fail
        with self.assertRaises(ValueError):p.attempt()
        self.assertEqual(p.attempted,1)
    def test_unknown_blocks_across_schedule_edit_and_restart(self):
        self.finish();self.now+=dt.timedelta(hours=1)
        self.history=h.RunHistory(self.path,now=lambda:self.now)
        self.task['cron_time']='11:00'
        self.assertTrue(self.history.manual_blocked(self.task))
        with self.assertRaises(ValueError):self.history.begin(self.task,'scheduled')
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual',makeup_key=self.history.rows[-1]['id'])
    def test_failure_key_only_allows_one_confirmed_makeup(self):
        key=self.finish('failed')
        self.assertTrue(self.history.manual_blocked(self.task))
        self.assertFalse(self.history.manual_blocked(self.task,makeup_key=key))
        run=self.history.begin(self.task,'manual',makeup_key=key)
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual',makeup_key=key)
        p=h.Progress();p.attempted=1;p.evidence={'result':'unknown'};self.history.finish(run,p)
        self.assertTrue(self.history.manual_blocked(self.task,makeup_key=key))
    def test_success_and_evidence_persist_and_other_owner_isolated(self):
        self.finish('success');row=self.history.recent('one')[0]
        self.assertEqual(row['result'],'success');self.assertEqual(row['receipt_url'],'https://t.me/test/2')
        self.assertFalse(self.history.manual_blocked(dict(self.task,owner='other')))
        self.now+=dt.timedelta(days=1);self.assertFalse(self.history.manual_blocked(self.task))
    def test_cross_midnight_action_day_blocks_today_and_persists_attempt(self):
        self.now=dt.datetime(2026,12,15,15,59,tzinfo=dt.timezone.utc)
        run=self.history.begin(self.task,'scheduled',state='queued')
        self.now+=dt.timedelta(minutes=2)
        row=self.history.before_attempt(run)
        self.assertEqual(row['action_day'],'2026-12-16');self.assertEqual(row['attempted'],1)
        p=h.Progress();p.attempted=1;p.returned(42);self.history.finish(run,p)
        self.assertTrue(self.history.manual_blocked(self.task))
        item=h.task_overview([self.task],[],{},self.history,None)['items']['one']
        self.assertTrue(item['has_today']);self.assertEqual(item['result'],'unknown')
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual')

    def test_before_attempt_rechecks_competing_today_row_atomically(self):
        from storage import write_json
        run=self.history.begin(self.task,'manual')
        competing=dict(self.history.rows[0],id='other',status='submitted',attempted=1,result='unknown')
        write_json(self.path,[competing,*self.history.rows])
        with self.assertRaises(ValueError):self.history.before_attempt(run)
        self.assertEqual(self.history.recent('one')[0]['attempted'],0)

    def test_capacity_fails_closed_without_discarding_daily_marker(self):
        from storage import write_json
        rows=[{'id':str(i),'task_id':str(i),'account_id':'a','owner':'u','revision':'old',
               'origin':'manual','status':'submitted','result':'unknown','attempted':1,'accepted':1,
               'started_utc':self.now.isoformat()} for i in range(1000)]
        write_json(self.path,rows)
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual')
        self.history.reload();self.assertEqual(len(self.history.rows),1000)
        self.assertTrue(self.history.manual_blocked(dict(self.task,id='0')))

    def test_new_failure_requires_new_key_and_unknown_never_retries(self):
        key=self.finish('failed');run=self.history.begin(self.task,'manual',makeup_key=key)
        p=h.Progress();p.evidence={'result':'failed'};self.history.finish(run,p)
        self.assertTrue(self.history.manual_blocked(self.task,makeup_key=key))
        self.assertFalse(self.history.manual_blocked(self.task,makeup_key=run))
        run2=self.history.begin(self.task,'manual',makeup_key=run)
        p=h.Progress();p.attempted=1;p.problem('TimeoutError');self.history.finish(run2,p)
        self.assertTrue(self.history.manual_blocked(self.task,makeup_key=run2))

    def test_two_stores_cannot_begin_same_day(self):
        other=h.RunHistory(self.path,now=lambda:self.now)
        self.history.begin(self.task,'manual')
        with self.assertRaises(ValueError):other.begin(self.task,'scheduled')
    def test_missed_requires_stable_explicit_makeup_key(self):
        self.history.check_missed([self.task]);self.now+=dt.timedelta(minutes=35)
        self.history.check_missed([self.task])
        item=h.task_overview([self.task],[],{},self.history,None)['items']['one']
        self.assertEqual(item['result'],'missed');self.assertTrue(item['can_makeup']);self.assertFalse(item['blocked'])
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual')
        key=self.history.begin(self.task,'manual',makeup_key=item['makeup_key'])
        self.assertTrue(key)
        with self.assertRaises(ValueError):self.history.begin(self.task,'manual',makeup_key=item['makeup_key'])

    def test_baseline_unchanged_does_not_rewrite_metadata(self):
        self.history.check_missed([self.task]);before=self.history.meta_path.stat().st_mtime_ns
        self.history.check_missed([self.task]);self.assertEqual(before,self.history.meta_path.stat().st_mtime_ns)

    def test_missed_baseline_and_notification_dedup_survive_restart(self):
        self.assertEqual(self.history.check_missed([self.task]),[])
        self.now+=dt.timedelta(minutes=34);self.assertEqual(self.history.check_missed([self.task]),[])
        self.now+=dt.timedelta(minutes=1);rows=self.history.check_missed([self.task])
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['owner'],'u')
        self.history=h.RunHistory(self.path,now=lambda:self.now)
        self.assertEqual(self.history.check_missed([self.task]),[])
    def test_late_first_observation_and_edited_schedule_do_not_infer_missed(self):
        self.now+=dt.timedelta(hours=5)
        self.assertEqual(self.history.check_missed([self.task]),[])
        self.task['cron_time']='09:00';self.assertEqual(self.history.check_missed([self.task]),[])
        result=h.task_overview([self.task],[],{},self.history,None)
        self.assertEqual(result['items']['one']['result'],'unknown')
    def test_overview_counts_links_and_makeup(self):
        key=self.finish('failed');result=h.task_overview([self.task],[],{},self.history,None)
        item=result['items']['one'];self.assertEqual(result['sign_counts']['failed'],1)
        self.assertTrue(item['can_makeup']);self.assertEqual(item['makeup_key'],key);self.assertFalse(item['blocked'])
        self.assertEqual(item['history'][0]['message_url'],'https://t.me/test/1')

if __name__=='__main__':unittest.main()
