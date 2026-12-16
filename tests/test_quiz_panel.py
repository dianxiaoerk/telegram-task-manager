import copy
import unittest
import test_bot_tasks as f
from grab_editor import apply_grab_edit,grab_spec,quiz_ai_state
from storage import read_json,write_json


class QuizEditorTests(unittest.TestCase):
    def setUp(self):
        self.task={'id':'g','type':'grab','name':'任务','account_id':'a','target_chat':'@group',
                   'button_keywords':['领取'],'workflow':{'mode':'continuous','candidate_button_words':['红包'],'quiz_enabled':False,'log_limit':300}}
    def test_quiz_fields_only_replace_selected_workflow_key(self):
        values=[('grab_quiz','on','quiz_enabled',True),('grab_quiz_format','choice','quiz_format','choice'),
                ('grab_quiz_timeout','90','quiz_timeout',90),('grab_quiz_limit','2','quiz_limit',2),
                ('grab_quiz_words','考题,计算\n考题','quiz_words',['考题','计算'])]
        for field,value,key,expected in values:
            before=copy.deepcopy(self.task);result=apply_grab_edit(self.task,field,value)
            self.assertEqual(self.task,before);self.assertEqual(result,{**self.task,'workflow':{**self.task['workflow'],key:expected}})
    def test_quiz_bot_is_single_normalized_bot_or_explicit_follow(self):
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_bot','https://t.me/DNSHEbot')['workflow']['quiz_bot'],'@dnshebot')
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_bot','123456')['workflow']['quiz_bot'],'123456')
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_bot','')['workflow']['quiz_bot'],'')
        for value in ('@onebot,@otherbot','-100123','https://example.com/foo','https://t.me/c/123/4'):
            with self.assertRaises(ValueError):apply_grab_edit(self.task,'grab_quiz_bot',value)
    def test_numeric_bounds_integer_only_and_explicit_word_clear(self):
        for field,value in [('grab_quiz_timeout','4'),('grab_quiz_timeout','301'),('grab_quiz_timeout','10.5'),
                            ('grab_quiz_limit','0'),('grab_quiz_limit','4'),('grab_quiz_limit','NaN'),
                            ('grab_quiz','true'),('grab_quiz_format','anything'),('grab_quiz_words','x'*81)]:
            with self.assertRaises(ValueError):apply_grab_edit(self.task,field,value)
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_words','')['workflow']['quiz_words'],[])
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_timeout','5')['workflow']['quiz_timeout'],5)
        self.assertEqual(apply_grab_edit(self.task,'grab_quiz_timeout','300')['workflow']['quiz_timeout'],300)
    def test_specs_explain_scope_and_read_engine_defaults(self):
        self.assertEqual(grab_spec(self.task,'grab_quiz')['value'],'关闭')
        self.assertIn('跟随',grab_spec(self.task,'grab_quiz_bot')['value'])
        self.assertEqual(grab_spec(self.task,'grab_quiz_timeout')['value'],'60')
        self.assertEqual(grab_spec(self.task,'grab_quiz_limit')['value'],'1')
        self.assertIn('AI',grab_spec(self.task,'grab_quiz')['hint'])
    def test_ai_state_never_contains_config_or_key(self):
        self.assertEqual(quiz_ai_state({}),'missing_key')
        self.assertEqual(quiz_ai_state({'ai_vision_api_key':'SECRET','ai_vision_api_base':'http://invalid'}),'invalid_endpoint')
        self.assertEqual(quiz_ai_state({'ai_vision_api_key':'SECRET','ai_vision_api_base':'https://api.example/v1'}),'missing_model')
        self.assertEqual(quiz_ai_state({'ai_vision_api_key':'SECRET','ai_vision_api_base':'https://api.example/v1','ai_vision_model':'model'}),'configured')
        self.assertEqual(quiz_ai_state({'ai_vision_api_key':'SECRET','ai_vision_api_base':'https://user:pass@api.example/v1','ai_vision_model':'model'}),'invalid_endpoint')


class QuizPanelTests(unittest.IsolatedAsyncioTestCase):
    call=f.TaskPanelTests.call
    detail=f.TaskPanelTests.detail
    enter_text=f.TaskPanelTests.enter_text
    save_reply=f.TaskPanelTests.save_reply
    def setUp(self):
        f.TaskPanelTests.setUp(self);self.ai_state='missing_key'
        self.panel.quiz_ai=lambda:self.ai_state
    async def click(self,event,label):
        e=f.Event(f.action(event,label));e.message_id=event.message_id;await self.panel.handle(e);return e
    async def menu(self):
        e=await self.detail('grab');e=await self.click(e,'编辑设置');return await self.click(e,'自动答题')
    async def test_menu_has_fields_and_missing_ai_status(self):
        e=await self.menu();text=e.edits[-1][0];self.assertIn('未配置 AI 密钥',text)
        for label in ('自动答题开关','答题机器人','答案格式','等待时间','答题上限','自定义识题词'):
            self.assertTrue(any(label in b.text for b in f.buttons(e)))
        self.assertIn('验证码',text);self.assertIn('图片',text)
    async def test_enable_warns_and_requires_confirm_without_ai_calls(self):
        e=await self.menu();e=await self.click(e,'自动答题开关');e=await self.click(e,'开启')
        self.assertIn('AI',e.edits[-1][0]);self.assertIn('未配置 AI 密钥',e.edits[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.click(e,'确认保存');expected=copy.deepcopy(self.initial);expected[1]['workflow']['quiz_enabled']=True
        self.assertEqual(read_json(self.tasks_path,[]),expected);self.assertEqual(self.executions,[]);self.assertEqual(self.jobs,[])
    async def test_format_choice_saves_exact_enum(self):
        e=await self.menu();e=await self.click(e,'答案格式');e=await self.click(e,'选项编号');await self.click(e,'确认保存')
        self.assertEqual(read_json(self.tasks_path,[])[1]['workflow']['quiz_format'],'choice')
    async def test_bot_follow_requires_explicit_preview_and_does_not_change_packet_bot(self):
        self.initial[1]['workflow']['quiz_bot']='@oldbot';self.initial[1]['target_bot']='@packetbot';write_json(self.tasks_path,self.initial)
        e=await self.menu();e=await self.click(e,'答题机器人');e=await self.click(e,'跟随领取机器人')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.click(e,'确认保存');task=read_json(self.tasks_path,[])[1]
        self.assertEqual(task['workflow']['quiz_bot'],'');self.assertEqual(task['target_bot'],'@packetbot')
    async def test_text_settings_draft_then_save(self):
        for label,value,key,expected in [('等待时间','80','quiz_timeout',80),('答题上限','2','quiz_limit',2),('自定义识题词','小测验,请选择','quiz_words',['小测验','请选择'])]:
            e=await self.menu();await self.click(e,label);draft=await self.enter_text(value);await self.save_reply(draft)
            self.assertEqual(read_json(self.tasks_path,[])[1]['workflow'][key],expected)
    async def test_blank_text_does_not_clear_bot_and_word_clear_is_explicit(self):
        e=await self.menu();await self.click(e,'答题机器人');draft=await self.enter_text('')
        self.assertIn('明确按钮',draft.responses[-1][0]);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        e=await self.menu();e=await self.click(e,'自定义识题词');e=await self.click(e,'清空自定义识题词')
        await self.click(e,'确认保存');self.assertEqual(read_json(self.tasks_path,[])[1]['workflow']['quiz_words'],[])
    async def test_default_ai_state_unknown_and_status_refreshes(self):
        self.panel.quiz_ai=None;e=await self.menu();self.assertIn('未知',e.edits[-1][0])
        self.panel.quiz_ai=lambda:'configured';e=await self.menu();self.assertIn('未验证连通',e.edits[-1][0])
    async def test_stale_web_edit_and_foreign_user_cannot_save_quiz(self):
        e=await self.menu();e=await self.click(e,'自动答题开关');e=await self.click(e,'开启')
        other=f.Event(f.action(e,'确认保存'));other.sender_id=other.chat_id=999;await self.panel.handle(other)
        tasks=read_json(self.tasks_path,[]);tasks[1]['workflow']['mode']='continuous';write_json(self.tasks_path,tasks)
        await self.click(e,'确认保存');self.assertEqual(read_json(self.tasks_path,[]),tasks)
    async def test_quiz_callbacks_within_telegram_limit(self):
        e=await self.menu();e=await self.click(e,'答案格式')
        self.assertTrue(all(len(b.data)<=64 for b in f.buttons(e)))

    async def test_expired_quiz_preview_cannot_save(self):
        e=await self.menu();e=await self.click(e,'自动答题开关');e=await self.click(e,'开启');self.clock+=301
        await self.click(e,'确认保存');self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_shared_rule_change_invalidates_quiz_preview(self):
        rule={'candidate_button_words':['红包']};self.panel.grab_rules=lambda aid:rule
        e=await self.menu();e=await self.click(e,'自动答题开关');e=await self.click(e,'开启')
        rule['candidate_button_words']=['新词'];await self.click(e,'确认保存')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_unexpected_provider_output_or_failure_never_reaches_menu(self):
        self.panel.quiz_ai=lambda:{'key':'SECRET'};e=await self.menu();self.assertNotIn('SECRET',e.edits[-1][0])
        def broken():raise ValueError('SECRET')
        self.panel.quiz_ai=broken;e=await self.menu();self.assertNotIn('SECRET',e.edits[-1][0]);self.assertIn('未知',e.edits[-1][0])
    async def test_disabling_quiz_keeps_manual_private_listener_and_other_settings(self):
        self.initial[1]['workflow'].update(quiz_enabled=True,listen_private=True,quiz_bot='@helperbot',quiz_limit=3)
        write_json(self.tasks_path,self.initial)
        e=await self.menu();e=await self.click(e,'自动答题开关');e=await self.click(e,'关闭');await self.click(e,'确认保存')
        expected=copy.deepcopy(self.initial);expected[1]['workflow']['quiz_enabled']=False
        self.assertEqual(read_json(self.tasks_path,[]),expected)

if __name__=='__main__':unittest.main()
