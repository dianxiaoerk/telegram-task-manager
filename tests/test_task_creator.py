import copy
import unittest
from types import SimpleNamespace
from telethon.tl.types import User, Channel
import test_bot_tasks as f
from storage import read_json,write_json
from bot_task_creator import build_task, equivalent_task

GROUP=Channel(id=1234,title='只有群名的社区',photo=None,date=None,megagroup=True,username='fixture_group')
BOT=User(id=4321,first_name='签到机器人',bot=True,username='fixture_bot')

class CreatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f.TaskPanelTests.setUp(self)
        self.rule={'candidate_button_words':['红包']}
        self.panel.grab_rules=lambda aid:self.rule
        self.lookups=[]
        async def entity(peer):self.lookups.append(peer);return BOT if peer=='@fixture_bot' else GROUP
        async def dialogs(limit):return [SimpleNamespace(entity=GROUP),SimpleNamespace(entity=BOT)]
        self.clients['a1'].get_entity=entity;self.clients['a1'].get_dialogs=dialogs
    async def call(self,data):
        e=f.Event(data);await self.panel.handle(e);return e
    async def click(self,event,label):
        e=f.Event(f.action(event,label));e.message_id=event.message_id;await self.panel.handle(e);return e
    async def text(self,text):
        e=f.Event();e.raw_text=text;self.assertTrue(await self.panel.handle_input_message(e));return e
    def response_event(self,e):
        # Mirror a Telegram reply for the next callback.
        result=f.Event();result.message_id=e.last_reply_id;result.edits=e.responses[-1:];return result
    async def start(self,kind='sign'):
        e=await self.call(f'tp:new:{kind}'.encode());return await self.click(e,'执行账号')
    async def sign_review(self,action='发送指令',value='/checkin',time='08:30'):
        e=await self.start();e=self.response_event(await self.text('@fixture_bot'))
        await self.click(e,action);await self.text(value)
        e=self.response_event(await self.text(time));return await self.click(e,'使用默认名称')
    async def grab_review(self):
        await self.start('grab');e=self.response_event(await self.text('@fixture_group'))
        e=self.response_event(await self.text('@fixture_bot'))
        e=self.response_event(await self.text('领取红包,開'))
        return await self.click(e,'使用默认名称')
    async def test_entry_present_even_when_task_list_empty(self):
        write_json(self.tasks_path,[])
        for kind,label in [('sign','新增签到'),('grab','新增抢红包')]:
            e=await self.call(f'tp:list:{kind}:0'.encode());self.assertTrue(any(label in b.text for b in f.buttons(e)))
    async def test_sign_draft_does_not_save_until_confirm_then_appends(self):
        review=await self.sign_review();self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        self.assertIn('08:30',review.edits[-1][0]);self.assertIn('/checkin',review.edits[-1][0])
        await self.click(review,'创建为停用')
        tasks=read_json(self.tasks_path,[]);self.assertEqual(tasks[:-1],self.initial)
        self.assertFalse(tasks[-1]['enabled']);self.assertEqual(tasks[-1]['target'],'4321')
        self.assertEqual(tasks[-1]['actions'],[{'type':'send_command','content':'/checkin'}])
        self.assertEqual(tasks[-1]['owner'],'admin');self.assertEqual(self.jobs,[]);self.assertEqual(self.executions,[])
    async def test_each_sign_action_and_manual_schedule(self):
        for label,kind in [('发送指令','send_command'),('发送文字','group_chat_points'),('点击按钮','click_button')]:
            review=await self.sign_review(label,'签到')
            await self.click(review,'创建并启用');task=read_json(self.tasks_path,[])[-1]
            self.assertEqual(task['actions'][0]['type'],kind);self.assertTrue(task['enabled'])
        self.assertEqual(self.executions,[])
    async def test_grab_draft_preserves_rules_and_no_silent_prespeak(self):
        review=await self.grab_review();self.assertIn('候选',review.edits[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.click(review,'创建为停用');task=read_json(self.tasks_path,[])[-1]
        self.assertEqual(task['type'],'grab');self.assertEqual(task['target_chat'],'-1000000001234')
        self.assertEqual(task['target_bot'],'@fixture_bot');self.assertEqual(task['button_keywords'],['领取红包','開'])
        self.assertFalse(task['enable_pre_speak']);self.assertFalse(task['enable_auto_delete'])
        self.assertEqual(task['workflow'],{'mode':'once'});self.assertEqual(self.rule,{'candidate_button_words':['红包']})
        self.assertEqual(self.jobs,[])
    async def test_replayed_confirm_and_old_step_cannot_duplicate(self):
        review=await self.sign_review();data=f.action(review,'创建为停用');await self.click(review,'创建为停用')
        e=f.Event(data);e.message_id=review.message_id;await self.panel.handle(e)
        self.assertEqual(len(read_json(self.tasks_path,[])),len(self.initial)+1)
        self.assertTrue(e.answers)
    async def test_wrong_actor_group_or_message_cannot_confirm(self):
        review=await self.sign_review();data=f.action(review,'创建并启用')
        for actor,chat,mid in [(999,999,review.message_id),(123,456,review.message_id),(123,123,999)]:
            e=f.Event(data);e.sender_id=actor;e.chat_id=chat;e.message_id=mid;await self.panel.handle(e)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_expiry_and_main_navigation_cancel_draft(self):
        review=await self.sign_review();self.clock+=601;await self.click(review,'创建并启用')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        review=await self.sign_review();await self.call(b'tp:list:sign:0');await self.click(review,'创建为停用')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_account_or_rule_change_invalidates_confirmation(self):
        for change in ('account','rules'):
            review=await self.grab_review()
            if change=='account':write_json(self.accounts_path,[{'id':'a1','owner':'another','is_active':True}])
            else:self.rule['candidate_button_words']=['别的候选']
            await self.click(review,'创建并启用');self.assertEqual(read_json(self.tasks_path,[]),self.initial)
            write_json(self.accounts_path,[{'id':'a1','owner':'admin','name':'执行账号','is_active':True}])
    async def test_disconnected_account_cannot_start_or_confirm(self):
        self.clients['a1'].is_connected=lambda:False
        e=await self.call(b'tp:new:sign');self.assertIn('在线',e.edits[-1][0]);self.assertFalse(self.panel.creator.state)
        self.clients['a1'].is_connected=lambda:True;review=await self.sign_review()
        self.clients['a1'].is_connected=lambda:False;await self.click(review,'创建并启用')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_duplicate_task_blocked_even_if_name_changes(self):
        review=await self.sign_review();await self.click(review,'创建为停用')
        review=await self.sign_review();await self.click(review,'创建并启用')
        self.assertEqual(len(read_json(self.tasks_path,[])),len(self.initial)+1)
    async def test_web_changes_preserved_when_new_task_appended(self):
        review=await self.sign_review();tasks=read_json(self.tasks_path,[]);tasks[0]['name']='网页改名';write_json(self.tasks_path,tasks)
        await self.click(review,'创建为停用');self.assertEqual(read_json(self.tasks_path,[])[:-1],tasks)
    async def test_named_dialog_selection_and_back_without_sends(self):
        e=await self.start();e=await self.click(e,'最近会话');self.assertTrue(any('只有群名' in b.text for b in f.buttons(e)))
        e=await self.click(e,'只有群名');self.assertIn('签到方式',e.edits[-1][0])
        e=await self.click(e,'上一步');self.assertIn('目标',e.edits[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial);self.assertEqual(self.executions,[])
    async def test_empty_input_does_not_broaden_bot_scope(self):
        await self.start('grab');await self.text('@fixture_group');e=await self.text('')
        self.assertIn('明确',e.responses[-1][0]);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_explicit_no_bot_scope_and_default_name(self):
        await self.start('grab');e=self.response_event(await self.text('@fixture_group'));e=await self.click(e,'不限机器人')
        e=self.response_event(await self.text('领取'));review=await self.click(e,'使用默认名称')
        self.assertIn('不限',review.edits[-1][0]);await self.click(review,'创建为停用')
        self.assertEqual(read_json(self.tasks_path,[])[-1]['target_bot'],'')
    async def test_invalid_target_and_human_private_rejected(self):
        await self.start('grab');e=await self.text('只有一个中文群名');self.assertIn('ID',e.responses[-1][0])
        async def human(peer):return User(id=555,first_name='普通人')
        self.clients['a1'].get_entity=human;e=await self.text('@someone');self.assertIn('群组',e.responses[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_start_command_is_sign_content_not_global_navigation(self):
        review=await self.sign_review(value='/start');self.assertIn('/start',review.edits[-1][0])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_cancellation_during_network_lookup_cannot_restore_draft(self):
        import asyncio
        entered=asyncio.Event();release=asyncio.Event()
        async def slow(peer):entered.set();await release.wait();return GROUP
        self.clients['a1'].get_entity=slow;await self.start()
        e=f.Event();e.raw_text='@fixture_group';job=asyncio.create_task(self.panel.handle_input_message(e));await entered.wait()
        self.panel.cancel_editing();release.set();await job
        self.assertFalse(self.panel.creator.state);self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_manual_schedule_and_preserved_account_owner(self):
        write_json(self.accounts_path,[{'id':'a1','owner':'ordinary','name':'执行账号','is_active':True}])
        await self.start();e=self.response_event(await self.text('@fixture_bot'));await self.click(e,'发送指令')
        e=self.response_event(await self.text('/checkin'));e=await self.click(e,'仅手动')
        review=await self.click(e,'使用默认名称');await self.click(review,'创建并启用')
        task=read_json(self.tasks_path,[])[-1];self.assertEqual(task['cron_time'],'');self.assertEqual(task['owner'],'ordinary')
        self.assertEqual(self.executions,[])
    async def test_invalid_time_and_oversized_content_cannot_advance(self):
        await self.start();e=self.response_event(await self.text('@fixture_bot'));await self.click(e,'发送指令')
        e=await self.text('x'*4097);self.assertIn('过长',e.responses[-1][0]);self.assertEqual(self.panel.creator.state['step'],'content')
        await self.text('/checkin');e=await self.text('24:00');self.assertIn('北京时间',e.responses[-1][0])
        self.assertEqual(self.panel.creator.state['step'],'time');self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_invalid_bot_ids_and_empty_words_rejected(self):
        await self.start('grab');await self.text('@fixture_group');e=await self.text('-100123')
        self.assertIn('正整数',e.responses[-1][0]);self.assertEqual(self.panel.creator.state['step'],'bots')
        await self.text('@fixture_bot');e=await self.text(' , ， ');self.assertIn('不能为空',e.responses[-1][0])
        self.assertEqual(self.panel.creator.state['step'],'keywords')
    async def test_old_step_nonce_does_not_change_current_step(self):
        e=await self.call(b'tp:new:sign');old=f.action(e,'执行账号');await self.click(e,'执行账号')
        e=f.Event(old);await self.panel.handle(e);self.assertEqual(self.panel.creator.state['step'],'target')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_other_editor_cancels_new_wizard(self):
        review=await self.sign_review();t=self.initial[0]
        await self.call(f'tp:edit:{self.panel.ref(t)}:{self.panel.revision(t)}'.encode())
        await self.click(review,'创建为停用');self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_cancel_command_removes_ephemeral_input(self):
        await self.start();e=await self.text('/cancel');self.assertIn('取消',e.responses[-1][0])
        self.assertFalse(self.panel.creator.state);self.assertEqual(read_json(self.tasks_path,[]),self.initial)
    async def test_dialog_failure_is_recoverable_by_typing_target(self):
        async def failure(limit):raise RuntimeError('fixture failure')
        self.clients['a1'].get_dialogs=failure;e=await self.start();await self.click(e,'最近会话')
        e=await self.text('@fixture_bot');self.assertIn('签到方式',e.responses[-1][0])
    async def test_recent_dialog_pagination_and_type_filter(self):
        async def many(limit):
            return [SimpleNamespace(entity=BOT)]+[SimpleNamespace(entity=Channel(id=i+2000,title='群'+str(i),photo=None,date=None,megagroup=True)) for i in range(9)]
        self.clients['a1'].get_dialogs=many;e=await self.start('grab');e=await self.click(e,'最近会话')
        self.assertFalse(any('签到机器人' in b.text for b in f.buttons(e)))
        e=await self.click(e,'下一页');self.assertIn('第 2 页',e.edits[-1][0])
        e=await self.click(e,'群8');self.assertIn('限定发包机器人',e.edits[-1][0])
    async def test_callback_payload_limits_for_all_creation_steps(self):
        review=await self.grab_review()
        self.assertTrue(all(len(b.data)<=64 for b in f.buttons(review)))
    async def test_legacy_username_duplicate_target_matches_resolved_id(self):
        existing=copy.deepcopy(self.initial[0]);existing.update(target='@fixture_bot',cron_time='08:30')
        write_json(self.tasks_path,[existing]);review=await self.sign_review();await self.click(review,'创建并启用')
        self.assertEqual(read_json(self.tasks_path,[]),[existing])

    async def test_account_picker_paginates_and_uses_stable_ids(self):
        accounts=[{'id':f'a{i}','name':f'账号{i}','owner':'admin','is_active':True} for i in range(1,9)]
        write_json(self.accounts_path,accounts)
        for a in accounts:self.clients[a['id']]=SimpleNamespace(is_connected=lambda:True)
        e=await self.call(b'tp:new:sign');e=await self.click(e,'下一页')
        self.assertIn('第 2 页',e.edits[-1][0]);e=await self.click(e,'账号8')
        self.assertEqual(self.panel.creator.state['values']['account_id'],'a8')
    async def test_simultaneous_confirm_only_appends_once(self):
        import asyncio
        review=await self.sign_review();data=f.action(review,'创建为停用')
        async def save():
            e=f.Event(data);e.message_id=review.message_id;await self.panel.handle(e)
        await asyncio.gather(save(),save())
        self.assertEqual(len(read_json(self.tasks_path,[])),len(self.initial)+1)

if __name__=='__main__':unittest.main()
