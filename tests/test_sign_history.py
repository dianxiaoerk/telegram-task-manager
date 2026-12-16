import datetime
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import sign_history as history_module
from sign_history import RunHistory, Progress


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'runs.json'
        self.now=datetime.datetime(2026,12,15,tzinfo=datetime.timezone.utc)
        self.store=RunHistory(self.path,now=lambda:self.now)
        self.task={'id':'one','account_id':'account','name':'任务','actions':[{'content':'secret-text'}]}
    def test_submitted_actions_do_not_claim_sign_success_and_have_no_message_body(self):
        run=self.store.begin(self.task,'manual');p=Progress();p.attempt();p.returned(99)
        self.store.finish(run,p)
        self.assertEqual(self.store.recent('one')[0]['status'],'submitted')
        self.assertNotIn('secret-text',self.path.read_text())
    def test_uncertain_mutation_is_not_reported_as_definite_failure_or_success(self):
        run=self.store.begin(self.task,'manual');p=Progress();p.attempt();p.problem('TimeoutError')
        self.store.finish(run,p)
        self.assertEqual(self.store.recent('one')[0]['status'],'unconfirmed')
    def test_missing_button_without_submission_is_a_failure(self):
        run=self.store.begin(self.task,'scheduled');p=Progress();p.problem('ButtonNotFound')
        self.store.finish(run,p)
        self.assertEqual(self.store.recent('one')[0]['status'],'failed')
    def test_unfinished_work_recovers_as_unknown_after_restart(self):
        self.store.begin(self.task,'manual')
        recovered=RunHistory(self.path,now=lambda:self.now)
        self.assertEqual(recovered.recent('one')[0]['status'],'interrupted')
    def test_scheduled_marker_survives_restart(self):
        key='2026-12-15 08:30';self.store.begin(self.task,'scheduled',planned_for=key,state='queued')
        self.assertTrue(RunHistory(self.path,now=lambda:self.now).was_planned('one',key))
        self.assertFalse(self.store.was_planned('other',key))
    def test_history_is_bounded_and_filters_by_task(self):
        # Fill via different identities: production now rejects a repeated daily run.
        for i in range(130):
            task=dict(self.task,account_id='account-'+str(i))
            run=self.store.begin(task,'manual');self.store.finish_state(run,'unconfirmed')
        self.assertEqual(len(self.store.recent('one',200)),130)
        self.assertEqual(self.store.recent('other'),[])
    def test_old_history_expires(self):
        run=self.store.begin(self.task,'manual');self.store.finish_state(run,'unconfirmed')
        self.now+=datetime.timedelta(days=15)
        self.assertEqual(RunHistory(self.path,now=lambda:self.now).recent('one'),[])

    def overview(self, *extra):
        self.assertTrue(hasattr(history_module, 'task_overview'))
        accounts = [{'id':'account', 'is_active':True}]
        clients = {'account':SimpleNamespace(is_connected=lambda:True)}
        return history_module.task_overview([self.task, *extra], accounts, clients, self.store, None)

    def test_two_runs_count_once_then_roll_over_at_beijing_midnight(self):
        self.task['cron_time'] = '08:30'
        self.now = self.now.replace(hour=15, minute=59)
        key = self.store.begin(self.task, 'scheduled')
        self.store.finish_state(key, 'failed', 'ButtonNotFound')
        key = self.store.begin(self.task, 'manual', makeup_key=key)
        self.store.finish_state(key, 'failed', 'ButtonNotFound')
        result = self.overview()
        self.assertEqual(result['today_count'], 1)
        self.assertEqual(result['attention_count'], 1)
        self.assertEqual(len(result['items']['one']['history']), 2)
        self.assertIn('按钮', result['items']['one']['reason'])
        self.now += datetime.timedelta(minutes=1)
        result = self.overview()
        self.assertEqual(result['today_count'], 0)
        self.assertEqual(result['attention_count'], 0)
        self.assertIn('今天 08:30', result['items']['one']['next'])

    def test_no_records_do_not_imply_failure_and_disabled_accounts_are_not_counted_online(self):
        self.task['cron_time'] = '07:00'
        offline = dict(self.task, id='g', type='grab', account_id='offline')
        paused = dict(offline, id='p', enabled=False)
        result = self.overview(offline, paused)
        self.assertEqual(result['sign_count'], 1)
        self.assertEqual(result['attention_count'], 1)
        self.assertTrue(result['items']['g']['attention'])
        self.assertFalse(result['items']['p']['attention'])
        self.assertFalse(result['items']['one']['has_today'])
        self.assertIn('记录', result['items']['one']['today'])

    def test_reassigned_account_cannot_inherit_previous_runs(self):
        for task in (dict(self.task, account_id='old'), dict(self.task, owner='old')):
            self.store.finish_state(self.store.begin(task, 'manual'), 'failed')
        self.assertEqual(self.overview()['items']['one']['history'], [])

    def test_manual_execution_guard_survives_restart_and_queued_delay(self):
        key = self.store.begin(self.task, 'scheduled', state='queued')
        self.assertTrue(hasattr(self.store, 'manual_blocked'))
        self.now += datetime.timedelta(minutes=5)
        self.assertTrue(self.store.manual_blocked(self.task))
        self.store.finish_state(key, 'submitted')
        recovered = RunHistory(self.path, now=lambda:self.now)
        self.assertTrue(recovered.manual_blocked(self.task))
        self.now += datetime.timedelta(seconds=61)
        self.assertTrue(recovered.manual_blocked(self.task))
        self.now += datetime.timedelta(days=1)
        self.assertFalse(recovered.manual_blocked(self.task))

if __name__=='__main__':unittest.main()
