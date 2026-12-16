import copy
import unittest
import test_bot_tasks as f
from storage import read_json,write_json


class GrabPanelTests(unittest.IsolatedAsyncioTestCase):
    call=f.TaskPanelTests.call
    detail=f.TaskPanelTests.detail
    enter_text=f.TaskPanelTests.enter_text
    save_reply=f.TaskPanelTests.save_reply
    def setUp(self):
        f.TaskPanelTests.setUp(self)
        self.rule={'candidate_button_words':['红包'],'trigger_words':['签到']}
        self.panel.grab_rules=lambda account:self.rule
    async def grab_page(self):
        e=await self.detail('grab');return await self.call(f.action(e,'编辑设置'))
    async def test_menu_contains_common_rules_and_trial(self):
        e=await self.grab_page();labels=[b.text for b in f.buttons(e)]
        for word in ('领取按钮词','按钮候选词','发包机器人','前置发言','领取流程','匹配试算'):
            self.assertTrue(any(word in text for text in labels))
    async def test_claim_edit_is_preview_only_and_does_not_modify_candidates(self):
        e=await self.grab_page();await self.call(f.action(e,'领取按钮词'))
        draft=await self.enter_text('领取红包,開')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.save_reply(draft)
        expected=copy.deepcopy(self.initial);expected[1]['button_keywords']=['领取红包','開']
        self.assertEqual(read_json(self.tasks_path,[]),expected)
        self.assertEqual(self.executions,[])
    async def test_link_requires_explicit_action_and_preserves_existing_candidates(self):
        e=await self.grab_page();await self.call(f.action(e,'领取按钮词'));draft=await self.enter_text('领取红包')
        linked=f.Event(f.reply_action(draft,'追加候选词'));linked.message_id=draft.last_reply_id
        await self.panel.handle(linked)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call_from(linked,'确认保存')
        current=read_json(self.tasks_path,[])[1]
        self.assertEqual(current['button_keywords'],['领取红包'])
        self.assertEqual(current['workflow']['candidate_button_words'],['红包','领取红包'])
        self.assertEqual(current['workflow']['mode'],'once')
    async def call_from(self,event,label):
        e=f.Event(f.action(event,label));e.message_id=event.message_id;await self.panel.handle(e);return e
    async def test_account_rule_changes_invalidate_inherited_draft(self):
        e=await self.grab_page();await self.call(f.action(e,'领取按钮词'));draft=await self.enter_text('领取红包')
        self.rule['candidate_button_words'].append('新共享词')
        await self.save_reply(draft)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_explicit_candidate_clear_preserves_claim_words(self):
        e=await self.grab_page();e=await self.call(f.action(e,'按钮候选词'))
        e=await self.call(f.action(e,'清空本层'))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call(f.action(e,'确认保存'))
        current=read_json(self.tasks_path,[])[1]
        self.assertEqual(current['workflow']['candidate_button_words'],[])
        self.assertEqual(current['button_keywords'],['领取'])
    async def test_bot_scope_clear_requires_preview_confirmation(self):
        self.initial[1]['target_bot']='@old_bot';write_json(self.tasks_path,self.initial)
        e=await self.grab_page();e=await self.call(f.action(e,'发包机器人'));e=await self.call(f.action(e,'不限机器人'))
        self.assertIn('范围',e.edits[-1][0]);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call(f.action(e,'确认保存'))
        self.assertEqual(read_json(self.tasks_path,[])[1]['target_bot'],'')
    async def test_mode_change_preserves_existing_workflow(self):
        self.initial[1]['workflow'].update(quiz_enabled=False,max_attempts=7,log_limit=100);write_json(self.tasks_path,self.initial)
        e=await self.grab_page();e=await self.call(f.action(e,'领取流程'));e=await self.call(f.action(e,'领取模式'))
        e=await self.call(f.action(e,'持续尝试'));await self.call(f.action(e,'确认保存'))
        expected=copy.deepcopy(self.initial);expected[1]['workflow']['mode']='continuous'
        self.assertEqual(read_json(self.tasks_path,[]),expected)
    async def test_prespeak_switch_is_not_an_immediate_send(self):
        e=await self.grab_page();e=await self.call(f.action(e,'前置发言'));e=await self.call(f.action(e,'前置发言开关'))
        e=await self.call(f.action(e,'开启'));await self.call(f.action(e,'确认保存'))
        self.assertTrue(read_json(self.tasks_path,[])[1]['enable_pre_speak'])
        self.assertEqual(self.executions,[]);self.assertEqual(self.jobs,[])
    async def start_trial(self,text):
        e=await self.detail('grab');await self.call(f.action(e,'匹配试算'))
        return await self.enter_text(text)
    async def test_trial_reports_text_match_without_saving_or_executing(self):
        await self.start_trial('红包来了');result=await self.enter_text('领取红包\n下一页')
        self.assertIn('文字规则',result.responses[-1][0]);self.assertIn('匹配按钮：领取红包',result.responses[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        self.assertEqual(self.executions,[]);self.assertEqual(self.jobs,[])
    async def test_trial_ended_packet_does_not_claim_it_would_click(self):
        await self.start_trial('红包已领完');result=await self.enter_text('领取红包')
        self.assertIn('结束',result.responses[-1][0]);self.assertNotIn('允许尝试领取',result.responses[-1][0])
    async def test_trial_empty_text_and_empty_buttons_are_explicit_choices(self):
        e=await self.detail('grab');e=await self.call(f.action(e,'匹配试算'));e=await self.call(f.action(e,'无正文'))
        e=await self.call(f.action(e,'无按钮'))
        self.assertIn('试算',e.edits[-1][0]);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_web_change_during_trial_requires_refresh(self):
        await self.start_trial('红包来了')
        tasks=read_json(self.tasks_path,[]);tasks[1]['button_keywords']=['别的'];write_json(self.tasks_path,tasks)
        result=await self.enter_text('领取红包')
        self.assertTrue(any('修改' in text for text,_ in result.responses))
        self.assertEqual(read_json(self.tasks_path,[]),tasks)
    async def test_trial_expiration_does_not_capture_messages_forever(self):
        await self.start_trial('红包来了');self.clock+=400
        result=await self.enter_text('领取红包')
        self.assertIn('过期',result.responses[-1][0]);self.assertFalse(self.panel.inputs)
    async def test_blank_message_does_not_implicitly_broaden_bot_scope(self):
        e=await self.grab_page();await self.call(f.action(e,'发包机器人'));result=await self.enter_text('')
        self.assertIn('明确按钮',result.responses[-1][0]);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_foreign_actor_cannot_change_grab_rules(self):
        e=await self.grab_page();e=await self.call(f.action(e,'领取流程'));e=await self.call(f.action(e,'等待解锁'))
        data=f.action(e,'开启等待');other=f.Event(data);other.sender_id=999;other.chat_id=999
        await self.panel.handle(other);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_callbacks_stay_within_telegram_limit(self):
        events=[await self.grab_page()]
        events.append(await self.call(f.action(events[0],'前置发言')))
        events.append(await self.call(f.action(events[1],'前置发言开关')))
        e=await self.detail('grab');events.append(await self.call(f.action(e,'匹配试算')))
        for event in events:
            self.assertTrue(all(len(b.data)<=64 for b in f.buttons(event) if hasattr(b,'data')))

if __name__=='__main__':unittest.main()
