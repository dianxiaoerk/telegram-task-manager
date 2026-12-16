"""Task controls exercise real JSON persistence; only Telegram I/O/execution are faked."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import read_json, write_json
from bot_task_panel import TaskPanel


class Event:
    sender_id = 123
    chat_id = 123
    message_id = 9
    raw_text = ''
    def __init__(self, data=b''):
        self.data = data
        self.edits = []
        self.answers = []
        self.responses = []
    async def answer(self, *args, **kwargs): self.answers.append((args, kwargs))
    async def edit(self, text, **kwargs): self.edits.append((text, kwargs))
    async def respond(self, text, **kwargs):
        self.responses.append((text, kwargs))
        parent=self;index=len(self.responses)-1
        class Reply:
            id=77+index
            async def edit(self,text,**kwargs):parent.responses[index]=(text,kwargs)
        self.last_reply_id=Reply.id
        return Reply()


def buttons(event):
    return [getattr(b, 'button', b) for _, kwargs in event.edits[-1:] for row in kwargs.get('buttons', []) for b in row]


def action(event, label):
    return next(b.data for b in buttons(event) if label in b.text)


def reply_action(event,label):
    return next(getattr(b,'button',b).data for _,k in event.responses[-1:]
                for row in k.get('buttons',[]) for b in row if label in getattr(b,'button',b).text)


class TaskPanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.tasks_path = root/'tasks.json'
        self.accounts_path = root/'accounts.json'
        self.initial = [
            {'id':'s1','type':'sign','name':'DNSHE签到','account_id':'a1','owner':'admin','enabled':True,
             'target':'-100123','cron_time':'08:30','actions':[{'type':'send_command','content':'/checkin'}]},
            {'id':'g1','type':'grab','name':'群红包','account_id':'a1','owner':'admin','enabled':True,
             'target_chat':'@group','workflow':{'mode':'once'},'button_keywords':['领取']},
            {'id':'s2','type':'sign','name':'签到二','account_id':'a1','owner':'admin','enabled':False,
             'target':'@test_bot','cron_time':'09:00','actions':[]}]
        write_json(self.tasks_path,self.initial)
        write_json(self.accounts_path,[{'id':'a1','owner':'admin','name':'执行账号','is_active':True}])
        self.clock = 1000.0
        self.executions = []
        self.jobs = []
        self.clients = {'a1':SimpleNamespace(is_connected=lambda:True)}
        self.lock=asyncio.Lock()
        async def execute(client,task,is_test=False):
            self.executions.append((task['id'],is_test))
            return {'status':'ok','logs':[]}
        def spawn(coro):
            t=asyncio.create_task(coro);self.jobs.append(t);return t
        self.panel=TaskPanel(admin_id=123,tasks_file=self.tasks_path,accounts_file=self.accounts_path,
            read=read_json,write=write_json,clients=lambda:self.clients,execute=execute,
            target_lock=lambda *_:self.lock,spawn=spawn,clock=lambda:self.clock)
    async def call(self,data):
        e=Event(data);await self.panel.handle(e);return e
    async def detail(self,kind='sign'):
        e=await self.call(('tp:list:'+kind+':0').encode())
        return await self.call(next(b.data for b in buttons(e) if b.data.startswith(b'tp:task:')))
    async def edit_page(self):
        e=await self.detail();return await self.call(action(e,'编辑设置'))
    async def time_menu(self):
        e=await self.edit_page();return await self.call(action(e,'签到时间'))
    async def enter_text(self,value):
        e=Event();e.raw_text=value;await self.panel.handle_input_message(e);return e
    async def save_reply(self,event):
        callback=Event(reply_action(event,'确认保存'));callback.message_id=event.last_reply_id
        await self.panel.handle(callback);return callback

    async def test_lists_only_selected_type_and_details_actual_time(self):
        e=await self.call(b'tp:list:sign:0')
        self.assertTrue(any('DNSHE' in b.text for b in buttons(e)))
        self.assertFalse(any('群红包' in b.text for b in buttons(e)))
        e=await self.detail();self.assertIn('08:30',e.edits[-1][0]);self.assertIn('/checkin',e.edits[-1][0])

    async def test_stop_one_changes_only_enabled_and_cannot_toggle_twice(self):
        e=await self.detail();data=action(e,'停用此任务');await self.call(data)
        expected=json.loads(json.dumps(self.initial));expected[0]['enabled']=False
        self.assertEqual(read_json(self.tasks_path,[]),expected)
        await self.call(data)
        self.assertEqual(read_json(self.tasks_path,[]),expected)
        self.assertEqual(self.executions,[])

    async def test_stale_button_does_not_overwrite_web_change(self):
        e=await self.detail();data=action(e,'停用此任务')
        tasks=read_json(self.tasks_path,[]);tasks[0]['cron_time']='12:00';write_json(self.tasks_path,tasks)
        e=await self.call(data)
        self.assertTrue(read_json(self.tasks_path,[])[0]['enabled'])
        self.assertTrue(e.answers)

    async def test_batch_requires_confirmation_and_only_changes_requested_type(self):
        e=await self.call(b'tp:list:sign:0');e=await self.call(action(e,'全部停用'))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call(action(e,'确认'))
        tasks=read_json(self.tasks_path,[])
        self.assertFalse(tasks[0]['enabled']);self.assertTrue(tasks[1]['enabled']);self.assertFalse(tasks[2]['enabled'])
        self.assertEqual(self.executions,[])

    async def test_stale_batch_does_not_change_added_or_existing_tasks(self):
        e=await self.call(b'tp:list:sign:0');e=await self.call(action(e,'全部停用'));data=action(e,'确认')
        tasks=read_json(self.tasks_path,[]);tasks.append({**tasks[0],'id':'new'});write_json(self.tasks_path,tasks)
        await self.call(data)
        self.assertEqual(read_json(self.tasks_path,[]),tasks)

    async def test_preset_time_changes_only_selected_sign_cron(self):
        e=await self.time_menu();e=await self.call(action(e,'12:00'))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call(action(e,'确认保存'))
        expected=json.loads(json.dumps(self.initial));expected[0]['cron_time']='12:00'
        self.assertEqual(read_json(self.tasks_path,[]),expected)

    async def test_custom_time_validates_and_expires(self):
        e=await self.time_menu();await self.call(action(e,'自定义'))
        event=Event();event.raw_text='/时间 25:99';await self.panel.handle_time_message(event)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        event.raw_text='/时间 07:35';await self.panel.handle_time_message(event)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.save_reply(event)
        self.assertEqual(read_json(self.tasks_path,[])[0]['cron_time'],'07:35')
        event.raw_text='/时间 08:00';self.clock+=1000;await self.panel.handle_time_message(event)
        self.assertEqual(read_json(self.tasks_path,[])[0]['cron_time'],'07:35')

    async def test_immediate_sign_requires_confirm_and_is_not_replayed(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'))
        self.assertEqual(self.executions,[])
        data=action(e,'确认');await self.call(data);await self.call(data)
        await asyncio.gather(*self.jobs)
        self.assertEqual(self.executions,[('s1',True)])
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_expired_confirmation_never_executes(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'));data=action(e,'确认')
        self.clock+=400;await self.call(data)
        self.assertEqual(self.executions,[])

    async def test_confirmation_bound_to_original_private_message(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'));data=action(e,'确认')
        forwarded=Event(data);forwarded.message_id=10;await self.panel.handle(forwarded)
        self.assertEqual(self.executions,[])

    async def test_changed_task_after_run_confirmation_does_not_execute(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'));data=action(e,'确认')
        tasks=read_json(self.tasks_path,[]);tasks[0]['target']='@different_bot';write_json(self.tasks_path,tasks)
        await self.call(data)
        self.assertEqual(self.executions,[])

    async def test_offline_account_rejects_immediate_sign(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'));data=action(e,'确认')
        self.clients.clear();await self.call(data)
        self.assertEqual(self.executions,[])

    async def test_immediate_sign_uses_same_target_lock_as_scheduler(self):
        await self.lock.acquire()
        try:
            e=await self.detail();e=await self.call(action(e,'立即签到'));await self.call(action(e,'确认'))
            await asyncio.sleep(0)
            self.assertEqual(self.executions,[])
            tasks=read_json(self.tasks_path,[]);tasks[0]['enabled']=False;write_json(self.tasks_path,tasks)
        finally:self.lock.release()
        await asyncio.gather(*self.jobs)
        self.assertEqual(self.executions,[])

    async def test_cancel_custom_time_prevents_later_input_from_writing(self):
        e=await self.time_menu();e=await self.call(action(e,'自定义'))
        await self.call(action(e,'取消'))
        event=Event();event.raw_text='/时间 07:35';await self.panel.handle_time_message(event)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_failed_progress_edit_does_not_leave_a_stuck_running_task(self):
        e=await self.detail();e=await self.call(action(e,'立即签到'));data=action(e,'确认')
        class UneditableEvent(Event):
            async def edit(self,*args,**kwargs):raise OSError('Telegram temporarily unavailable')
        await self.panel.handle(UneditableEvent(data))
        self.assertEqual(self.executions,[])
        self.assertFalse(self.panel.running)

    async def test_lists_and_details_show_real_group_name_with_original_identifier(self):
        queried=[]
        async def entity(peer):
            queried.append(peer)
            return SimpleNamespace(title='DNSHE用户交流社区群组',username=None)
        self.clients['a1'].get_entity=entity
        e=await self.call(b'tp:list:sign:0')
        self.assertTrue(any('DNSHE用户交流社区群组' in b.text for b in buttons(e)))
        e=await self.detail()
        self.assertIn('DNSHE用户交流社区群组',e.edits[-1][0])
        self.assertIn('-100123',e.edits[-1][0])
        self.assertEqual(queried.count(-100123),1)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_bot_target_shows_resolved_bot_name(self):
        async def entity(peer):return SimpleNamespace(title=None,first_name='签到服务机器人',last_name=None,username='test_bot')
        self.clients['a1'].get_entity=entity
        e=await self.call(b'tp:list:sign:0')
        second=next(b.data for b in buttons(e) if '签到二' in b.text)
        e=await self.call(second)
        self.assertIn('签到服务机器人',e.edits[-1][0])
        self.assertIn('@test_bot',e.edits[-1][0])

    async def test_name_lookup_failure_keeps_identifier_and_controls_available(self):
        async def entity(peer):raise RuntimeError('temporary lookup failure')
        self.clients['a1'].get_entity=entity
        e=await self.detail()
        self.assertIn('-100123',e.edits[-1][0])
        self.assertTrue(any('编辑设置' in b.text for b in buttons(e)))

    async def test_content_is_only_draft_until_confirmed_and_preserves_all_other_fields(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'))
        text=await self.enter_text('/start')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        self.assertEqual(self.executions,[])
        await self.save_reply(text)
        expected=json.loads(json.dumps(self.initial));expected[0]['actions'][0]['content']='/start'
        self.assertEqual(read_json(self.tasks_path,[]),expected)
        self.assertEqual(self.executions,[])

    async def test_group_message_bank_edit_keeps_repeat_mode_interval_and_other_steps(self):
        self.initial[0]['actions']=[{'type':'wait','content':'1000'},
            {'type':'group_chat_points','messages':'签到\n打卡','repeat_count':1,'interval':8,'message_mode':'random','auto_delete':True}]
        write_json(self.tasks_path,self.initial)
        e=await self.edit_page();e=await self.call(action(e,'签到内容'));await self.call(action(e,'第2步'))
        text=await self.enter_text('签到');await self.save_reply(text)
        expected=json.loads(json.dumps(self.initial));expected[0]['actions'][1]['messages']='签到'
        self.assertEqual(read_json(self.tasks_path,[]),expected)

    async def test_stale_content_draft_is_not_saved_after_web_edit(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'));text=await self.enter_text('/new')
        tasks=read_json(self.tasks_path,[]);tasks[0]['cron_time']='13:00';write_json(self.tasks_path,tasks)
        await self.save_reply(text)
        self.assertEqual(read_json(self.tasks_path,[]),tasks)

    async def test_cancelled_preview_cannot_be_saved_by_old_button(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'));text=await self.enter_text('/new')
        cancel=Event(reply_action(text,'取消'));cancel.message_id=text.last_reply_id;await self.panel.handle(cancel)
        await self.save_reply(text)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_name_edit_requires_confirmation_and_keeps_task_identity(self):
        e=await self.edit_page();await self.call(action(e,'任务名称'));text=await self.enter_text('新的签到名称')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.save_reply(text)
        expected=json.loads(json.dumps(self.initial));expected[0]['name']='新的签到名称'
        self.assertEqual(read_json(self.tasks_path,[]),expected)

    async def test_expired_input_does_not_save_or_capture_as_a_new_draft(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'));self.clock+=400
        text=await self.enter_text('/new')
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        self.assertFalse(any('确认保存' in str(k.get('buttons')) for _,k in text.responses))

    async def test_detail_shows_actual_group_message_content_not_internal_type_name(self):
        self.initial[0]['actions']=[{'type':'group_chat_points','messages':'签到'}];write_json(self.tasks_path,self.initial)
        e=await self.detail();body=e.edits[-1][0]
        self.assertIn('签到',body);self.assertNotIn('group_chat_points',body)
        self.assertIn('下次计划',body)

    async def test_recent_history_entry_is_available_from_detail(self):
        e=await self.detail();e=await self.call(action(e,'最近记录'))
        self.assertIn('暂无',e.edits[-1][0])

    async def test_grab_record_page_reuses_actual_task_journal_without_execution(self):
        from execution_log import ExecutionLog
        log=ExecutionLog();log.add(self.initial[1],'confirmed',reason='领取结果已确认')
        self.panel.grab_history=lambda task:log.query([task],limit=5)
        e=await self.detail('grab');e=await self.call(action(e,'最近记录'))
        self.assertIn('领取结果已确认',e.edits[-1][0]);self.assertIn('内存',e.edits[-1][0])
        self.assertEqual(self.executions,[])

    async def test_editor_rejects_other_user_text(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'))
        other=Event();other.sender_id=999;other.chat_id=999;other.raw_text='/stolen'
        self.assertFalse(await self.panel.handle_input_message(other))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_content_sample_is_preview_only_until_confirmed(self):
        e=await self.edit_page();e=await self.call(action(e,'签到内容'))
        e=await self.call(action(e,'填入“签到”'))
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.call(action(e,'确认保存'))
        self.assertEqual(read_json(self.tasks_path,[])[0]['actions'][0]['content'],'签到')
        self.assertEqual(self.executions,[])

    async def test_manual_result_feedback_uses_recorded_failure_even_if_executor_returns_ok(self):
        async def execute(*args,**kwargs):return {'status':'ok','run_state':'failed'}
        self.panel.execute=execute
        e=await self.detail();e=await self.call(action(e,'立即签到'));e=await self.call(action(e,'确认'))
        await asyncio.gather(*self.jobs)
        self.assertIn('失败',e.responses[-1][0])

    async def test_retry_draft_changes_value_without_saving_first_preview(self):
        e=await self.edit_page();await self.call(action(e,'签到内容'));first=await self.enter_text('/first')
        retry=Event(reply_action(first,'返回修改'));retry.message_id=first.last_reply_id;await self.panel.handle(retry)
        second=await self.enter_text('/second');await self.save_reply(first)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)
        await self.save_reply(second)
        self.assertEqual(read_json(self.tasks_path,[])[0]['actions'][0]['content'],'/second')

    async def test_renamed_task_target_does_not_reuse_other_groups_name(self):
        async def entity(peer):return SimpleNamespace(title='群一' if peer==-100123 else '群二')
        self.clients['a1'].get_entity=entity
        e=await self.detail();self.assertIn('群一',e.edits[-1][0])
        tasks=read_json(self.tasks_path,[]);tasks[0]['target']='-100456';write_json(self.tasks_path,tasks)
        e=await self.detail();self.assertIn('群二',e.edits[-1][0]);self.assertIn('-100456',e.edits[-1][0])

    async def test_grab_detail_has_no_immediate_execute(self):
        e=await self.detail('grab')
        self.assertFalse(any('立即签到' in b.text or '修改签到时间' in b.text for b in buttons(e)))

    async def test_other_user_and_forwarded_group_cannot_mutate(self):
        e=await self.detail();data=action(e,'停用此任务')
        event=Event(data);event.sender_id=999;await self.panel.handle(event)
        event=Event(data);event.chat_id=-100999;await self.panel.handle(event)
        self.assertEqual(read_json(self.tasks_path,[]),self.initial)

    async def test_pagination_and_button_payload_limits(self):
        write_json(self.tasks_path,[{**self.initial[0],'id':str(i),'name':'超长名字'*40} for i in range(13)])
        e=await self.call(b'tp:list:sign:0')
        self.assertLessEqual(len([b for b in buttons(e) if b.data.startswith(b'tp:task:')]),6)
        self.assertTrue(all(len(b.data)<=64 for b in buttons(e)))
        e=await self.call(action(e,'下一页'))
        self.assertTrue(any('上一页' in b.text for b in buttons(e)))


if __name__=='__main__':unittest.main()
