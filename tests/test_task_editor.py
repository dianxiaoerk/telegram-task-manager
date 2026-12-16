import copy
import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from task_editor import apply_edit, action_spec, next_plan
import datetime


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.task={'id':'a','name':'测试','enabled':True,'cron_time':'08:30','type':'sign',
                   'account_id':'account','workflow':{'custom':42},'actions':[
                       {'type':'send_command','content':'old','custom':True},
                       {'type':'wait','content':'1500'},
                       {'type':'group_chat_points','messages':'签到\n早上好','content':'fallback',
                        'repeat_count':1,'interval':8,'message_mode':'random','auto_delete':True}]}
    def test_changes_one_command_without_replacing_other_actions(self):
        new=apply_edit(self.task,'content','/checkin@DNSHEbot',0)
        expected=copy.deepcopy(self.task);expected['actions'][0]['content']='/checkin@DNSHEbot'
        self.assertEqual(new,expected);self.assertEqual(self.task['actions'][0]['content'],'old')
    def test_edits_effective_message_bank_and_preserves_advanced_fields(self):
        new=apply_edit(self.task,'content','签到',2)
        expected=copy.deepcopy(self.task);expected['actions'][2]['messages']='签到'
        self.assertEqual(new,expected)
        self.assertIn('每行',action_spec(self.task,2)['hint'])
    def test_legacy_message_content_field_is_supported(self):
        self.task['actions']=[{'type':'group_chat_points','content':'旧签到','repeat_count':1}]
        new=apply_edit(self.task,'content','新签到',0)
        self.assertEqual(new['actions'],[{'type':'group_chat_points','content':'新签到','repeat_count':1}])
    def test_button_keyword_is_editable_and_unknown_steps_are_not(self):
        self.task['actions']=[{'type':'click_button','content':'old','extra':7}]
        self.assertEqual(apply_edit(self.task,'content','签到',0)['actions'][0]['extra'],7)
        with self.assertRaises(ValueError):apply_edit(self.task,'content','text',1)
        self.task['actions']=[{'type':'ai_vision_button','content':'old'}]
        with self.assertRaises(ValueError):apply_edit(self.task,'content','new',0)
    def test_invalid_or_oversize_text_is_rejected(self):
        for value in ('','   ','🙂'*2100):
            with self.assertRaises(ValueError):apply_edit(self.task,'content',value,0)
    def test_name_and_time_changes_do_not_touch_other_fields(self):
        new=apply_edit(self.task,'name','新名称')
        self.assertEqual(new['actions'],self.task['actions'])
        self.assertEqual(apply_edit(self.task,'time','8:35')['cron_time'],'08:35')
        for value in ('25:00','08:99','/checkin'):
            with self.assertRaises(ValueError):apply_edit(self.task,'time',value)
    def test_next_plan_is_beijing_and_disabled_task_has_no_schedule(self):
        now=datetime.datetime(2026,12,15,0,0,tzinfo=datetime.timezone.utc)
        self.assertIn('今天 08:30',next_plan(self.task,now))
        self.assertIn('明天 08:30',next_plan(self.task,now+datetime.timedelta(hours=1)))
        self.task['enabled']=False;self.assertIn('停用',next_plan(self.task,now))
    def test_due_current_minute_is_not_falsely_reported_as_tomorrow(self):
        now=datetime.datetime(2026,12,15,8,30,20,tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        self.assertIn('本分钟',next_plan(self.task,now))
        self.assertIn('明天 08:30',next_plan(self.task,now,was_planned=lambda *_:True))

if __name__=='__main__':unittest.main()
