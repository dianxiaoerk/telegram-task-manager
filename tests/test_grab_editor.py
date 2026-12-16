import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from grab_editor import apply_grab_edit, grab_spec, trial_grab


class GrabEditorTests(unittest.TestCase):
    def setUp(self):
        self.task={'id':'grab','type':'grab','name':'任务','account_id':'a','enabled':True,'target_chat':'@test_group',
            'target_bot':'@old_bot','button_keywords':['领取'],'enable_pre_speak':False,'trigger_words':['签到'],
            'workflow':{'mode':'once','wait_unlock':False,'quiz_enabled':False,
                        'candidate_button_words':['红包'],'candidate_body_words':['口令'],'log_limit':300}}
        self.rule={'candidate_button_words':['共享候选'],'button_keywords':['共享领取'],'enable_pre_speak':True}
    def test_claim_words_do_not_silently_rewrite_candidates(self):
        updated=apply_grab_edit(self.task,'grab_claim','開,领取红包\n开',self.rule)
        expected=copy.deepcopy(self.task);expected['button_keywords']=['開','领取红包','开']
        self.assertEqual(updated,expected)
    def test_link_adds_to_effective_candidates_and_preserves_body_and_other_workflow(self):
        updated=apply_grab_edit(self.task,'grab_claim_linked','领取红包,開',self.rule)
        self.assertEqual(updated['button_keywords'],['领取红包','開'])
        self.assertEqual(updated['workflow']['candidate_button_words'],['红包','领取红包','開'])
        self.assertEqual(updated['workflow']['candidate_body_words'],['口令'])
        self.assertEqual(updated['workflow']['log_limit'],300)
    def test_inherited_candidates_are_not_lost_when_linking(self):
        del self.task['workflow']['candidate_button_words']
        updated=apply_grab_edit(self.task,'grab_claim_linked','领取红包',self.rule)
        self.assertEqual(updated['workflow']['candidate_button_words'],['共享候选','领取红包'])
    def test_candidate_clear_is_an_explicit_empty_layer(self):
        updated=apply_grab_edit(self.task,'grab_candidates','',self.rule)
        self.assertEqual(updated['workflow']['candidate_button_words'],[])
        self.assertEqual(updated['button_keywords'],['领取'])
    def test_bot_references_are_normalized_and_external_links_rejected(self):
        updated=apply_grab_edit(self.task,'grab_bots','https://t.me/DNSHEbot\n123456',self.rule)
        self.assertEqual(updated['target_bot'],'@dnshebot,123456')
        with self.assertRaises(ValueError):apply_grab_edit(self.task,'grab_bots','https://not-telegram.example/bot',self.rule)
        self.assertEqual(apply_grab_edit(self.task,'grab_bots','',self.rule)['target_bot'],'')
    def test_boolean_settings_are_task_local_and_effective_values_are_shown(self):
        self.assertEqual(grab_spec(self.task,'grab_prespeak',self.rule)['value'],'关闭')
        updated=apply_grab_edit(self.task,'grab_prespeak','on',self.rule)
        expected=copy.deepcopy(self.task);expected['enable_pre_speak']=True
        self.assertEqual(updated,expected)
    def test_mode_and_unlock_do_not_reset_limits_quiz_or_other_parameters(self):
        updated=apply_grab_edit(self.task,'grab_mode','continuous',self.rule)
        self.assertEqual(updated['workflow'],{**self.task['workflow'],'mode':'continuous'})
        updated=apply_grab_edit(self.task,'grab_wait','on',self.rule)
        self.assertEqual(updated['workflow'],{**self.task['workflow'],'wait_unlock':True})
    def test_retry_and_retraction_bounds_are_validated(self):
        self.assertEqual(apply_grab_edit(self.task,'grab_retry','1.5',self.rule)['workflow']['retry_interval'],1.5)
        self.assertEqual(apply_grab_edit(self.task,'grab_delay','30',self.rule)['delete_delay'],30)
        for field,value in [('grab_retry','0.1'),('grab_retry','NaN'),('grab_delay','-1'),('grab_delay','1.5')]:
            with self.assertRaises(ValueError):apply_grab_edit(self.task,field,value,self.rule)
    def test_invalid_blank_claims_and_sign_tasks_are_rejected(self):
        with self.assertRaises(ValueError):apply_grab_edit(self.task,'grab_claim','',self.rule)
        with self.assertRaises(ValueError):apply_grab_edit({**self.task,'type':'sign'},'grab_mode','continuous',self.rule)
    def test_trial_is_pure_and_matches_engine_without_performing_claim(self):
        before=copy.deepcopy(self.task)
        result=trial_grab(self.task,'红包来了',['领取红包'],self.rule)
        self.assertTrue(result['candidate']);self.assertEqual(result['click'],'领取红包')
        self.assertEqual(self.task,before)
    def test_trial_does_not_treat_ended_or_non_packet_messages_as_runnable(self):
        ended=trial_grab(self.task,'红包已领完',['领取红包'],self.rule)
        self.assertEqual(ended['state'],'ended');self.assertFalse(ended['runnable_text_rule'])
        other=trial_grab(self.task,'抽奖活动',['抽奖'],self.rule)
        self.assertTrue(other['non_packet']);self.assertFalse(other['runnable_text_rule'])
    def test_disabled_task_does_not_become_enabled_through_trial(self):
        self.task['enabled']=False
        result=trial_grab(self.task,'红包来了',['领取红包'],self.rule)
        self.assertTrue(result['candidate']);self.assertFalse(result['runnable_text_rule'])
    def test_trial_button_limits_are_explicit_not_silently_truncated(self):
        with self.assertRaises(ValueError):trial_grab(self.task,'正文',['领']*21,self.rule)
    def test_oversize_link_does_not_truncate_candidate_words(self):
        self.task['workflow']['candidate_button_words']=[str(i) for i in range(40)]
        with self.assertRaises(ValueError):apply_grab_edit(self.task,'grab_claim_linked','新词',self.rule)

if __name__=='__main__':unittest.main()
