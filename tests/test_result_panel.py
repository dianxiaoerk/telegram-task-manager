"""security.15 offline Telegram results, drafts, makeup and filter contracts."""
import asyncio
import copy
import datetime as dt
import socket
import unittest
from unittest.mock import Mock, patch

import test_bot_tasks as f
from participation_history import ParticipationHistory
from sign_history import task_revision
from storage import read_json, write_json


class ResultPanelTests(unittest.IsolatedAsyncioTestCase):
    call = f.TaskPanelTests.call
    detail = f.TaskPanelTests.detail
    edit_page = f.TaskPanelTests.edit_page
    enter_text = f.TaskPanelTests.enter_text
    save_reply = f.TaskPanelTests.save_reply

    def setUp(self):
        f.TaskPanelTests.setUp(self)
        for target in ('socket.create_connection', 'socket.socket.connect'):
            guard = patch(target, side_effect=AssertionError('network forbidden in panel tests'))
            guard.start(); self.addCleanup(guard.stop)
        self.sign, self.grab, _ = self.initial
        self.now = dt.datetime(2026, 12, 15, 2, tzinfo=dt.timezone.utc)
        self.panel.wins = ParticipationHistory(now=lambda: self.now)
        self.overview_data = self.panel.overview()
        item = self.overview_data['items'][self.sign['id']]
        item.update(result='missed', can_makeup=True, makeup_key='2026-12-15:slot:abc', blocked=False)
        self.overview_data['sign_counts'] = dict.fromkeys(self.panel.SIGN_RESULTS, 0)
        self.overview_data['sign_counts']['missed'] = 1
        self.panel.overview = lambda: copy.deepcopy(self.overview_data)

    async def open(self, data):
        event = await self.call(data.encode() if isinstance(data, str) else data)
        self.assertTrue(event.edits, event.answers)
        for button in f.buttons(event):
            if getattr(button, 'data', None):self.assertLessEqual(len(button.data), 64)
        return event

    async def click(self, event, label):
        return await self.open(f.action(event, label))

    def row(self, number=1, chat=-100123, participated=True, outcome='pending'):
        self.panel.wins.record(self.grab, account_name='离线账号', chat_id=chat, message_id=number,
            chat_title='群A' if chat == -100123 else '群B', chat_username='', receipt='', source='attempt', outcome=outcome)
        row = self.panel.wins.rows[-1]
        row.update(participated=participated, failure_reason='答题超时' if not participated else '',
            timeline=[dict(at=self.now.isoformat(), stage='quiz', label='答题已提交',
                quiz_result='submitted', duration_ms=125, reason='waiting', detail='等待回执')],
            draw_url='https://t.me/c/123/88')
        return row

    async def test_keyword_draft_changes_only_one_field_and_requires_confirmation(self):
        for code, field in self.panel.SIGN_FIELDS.items():
            page = await self.open(f'tp:keywords:{self.panel.ref(self.sign)}:{task_revision(read_json(self.tasks_path, [])[0])}')
            page = await self.click(page, '编辑' + self.panel.SIGN_LABELS[field])
            before = read_json(self.tasks_path, [])
            value = {'ok': '签到完成\n获得积分', 'fail': '签到出错\n稍后重试', 'repeat': '今日已签到\n请勿重复'}[code]
            message = await self.enter_text(value)
            self.assertEqual(read_json(self.tasks_path, []), before)
            self.assertTrue(f.reply_action(message, '确认保存'))
            saved = await self.save_reply(message)
            self.assertTrue(saved.edits, saved.answers)
            expected = copy.deepcopy(before); expected[0][field] = value
            self.assertEqual(read_json(self.tasks_path, []), expected)
            self.assertFalse(self.executions)

    async def test_clear_keywords_is_explicit_confirm_and_empty_uses_defaults(self):
        tasks = read_json(self.tasks_path, []); tasks[0]['sign_success_keywords'] = '自定义成功'
        write_json(self.tasks_path, tasks)
        page = await self.open(f'tp:kw:{self.panel.ref(tasks[0])}:{task_revision(tasks[0])}:ok')
        draft = await self.click(page, '恢复默认')
        self.assertIn('系统默认', draft.edits[-1][0])
        self.assertEqual(read_json(self.tasks_path, []), tasks)
        await self.click(draft, '确认保存')
        tasks[0]['sign_success_keywords'] = ''
        self.assertEqual(read_json(self.tasks_path, []), tasks)

    async def test_keyword_draft_stale_and_cross_message_cannot_write(self):
        task = self.sign
        page = await self.open(f'tp:kw:{self.panel.ref(task)}:{task_revision(task)}:fail')
        message = await self.enter_text('执行失败')
        callback = f.reply_action(message, '确认保存')
        wrong = await self.call(callback)
        self.assertTrue(wrong.answers[-1][1]['alert'])
        tasks = read_json(self.tasks_path, []); tasks[0]['name'] = '并发修改'
        write_json(self.tasks_path, tasks)
        stale = f.Event(callback); stale.message_id = message.last_reply_id
        await self.panel.handle(stale)
        self.assertTrue(stale.answers[-1][1]['alert'])
        self.assertEqual(read_json(self.tasks_path, []), tasks)

    async def test_today_counts_and_receipt_points_streak_links(self):
        row = dict(time='12-15 10:00', origin='定时', label='已收到回执', reason='', receipt='', previous=False,
            attempted=1, accepted=1, result='success', excerpt='签到成功，获得8积分', points=8, streak=12,
            message_url='https://t.me/c/123/8', receipt_url='https://t.me/test_bot/9')
        self.overview_data['items'][self.sign['id']]['history'] = [row]
        today = await self.open('tp:today:0')
        for label in self.panel.SIGN_RESULTS.values():self.assertIn(label, today.edits[-1][0])
        detail = await self.detail()
        history = await self.click(detail, '最近记录')
        for event in (detail, history):
            text = event.edits[-1][0]
            for expected in ('签到成功', '积分：8', '连续天数：12'):self.assertIn(expected, text)
            self.assertEqual({b.url for b in f.buttons(event) if getattr(b, 'url', None)},
                             {row['message_url'], row['receipt_url']})
        self.assertFalse(self.executions)

    async def test_makeup_confirmation_passes_explicit_key_twice_to_history_and_once_to_execute(self):
        self.panel.history = Mock()
        self.panel.history.manual_blocked.return_value = False
        self.panel.execute = Mock(side_effect=self.execute_makeup)
        detail = await self.detail()
        draft = await self.click(detail, '补签')
        self.assertFalse(self.jobs)
        callback = f.action(draft, '确认补签')
        await self.open(callback)
        await asyncio.gather(*self.jobs)
        key = self.overview_data['items'][self.sign['id']]['makeup_key']
        self.assertEqual(self.executions, [(self.sign['id'], True, key)])
        self.assertEqual(self.panel.history.manual_blocked.call_count, 2)
        for call in self.panel.history.manual_blocked.call_args_list:self.assertEqual(call.kwargs, {'makeup_key': key})
        await self.call(callback)
        self.assertEqual(len(self.executions), 1)

    async def execute_makeup(self, client, task, is_test=False, makeup_key=None):
        self.executions.append((task['id'], is_test, makeup_key))
        return {'status': 'ok'}

    async def test_makeup_rechecks_result_after_preview(self):
        detail = await self.detail(); draft = await self.click(detail, '补签')
        self.overview_data['items'][self.sign['id']]['can_makeup'] = False
        rejected = await self.call(f.action(draft, '确认补签'))
        self.assertTrue(rejected.answers[-1][1]['alert'])
        self.assertFalse(self.jobs)
        self.assertFalse(self.panel.running)

    async def test_makeup_rechecks_after_target_lock_and_never_sends_stale_key(self):
        async with self.lock:
            detail = await self.detail(); draft = await self.click(detail, '补签')
            await self.click(draft, '确认补签')
            await asyncio.sleep(0)
            self.overview_data['items'][self.sign['id']]['makeup_key'] = 'new-key'
        await asyncio.gather(*self.jobs)
        self.assertFalse(self.executions)
        self.assertFalse(self.panel.running)

    async def test_makeup_missing_key_or_blocked_hidden_and_forged_callback_rejected(self):
        item = self.overview_data['items'][self.sign['id']]
        for update in ({'blocked': '已排队'}, {'blocked': False, 'makeup_key': ''}):
            item.update(update)
            rejected = await self.call(f'tp:makeup:{self.panel.ref(self.sign)}:{task_revision(self.sign)}'.encode())
            self.assertTrue(rejected.answers[-1][1]['alert'])
        self.assertFalse(self.jobs)

    async def test_detail_run_and_makeup_entries_follow_guards_with_legacy_fallback(self):
        item = self.overview_data['items'][self.sign['id']]
        cases = (('success', True, False, False, False),
                 ('unknown', True, False, False, False),
                 ('running', True, False, False, False),
                 ('missed', False, True, False, True),
                 ('failed', False, True, False, True),
                 ('failed', True, True, False, False),
                 ('pending', False, False, True, False),
                 (None, True, False, True, False))
        for result, blocked, can_makeup, run_expected, makeup_expected in cases:
            with self.subTest(result=result, blocked=blocked, can_makeup=can_makeup):
                item.update(result=result, blocked=blocked, can_makeup=can_makeup, makeup_key='explicit-key')
                if result is None:item.pop('result')
                detail = await self.detail()
                labels = [button.text for button in f.buttons(detail)]
                self.assertEqual(any('立即签到' in label for label in labels), run_expected)
                self.assertEqual(any('补签（先确认）' in label for label in labels), makeup_expected)
                self.assertNotIn('补签受限：True', detail.edits[-1][0])
                if blocked:self.assertIn('请核对回执', detail.edits[-1][0])
        self.assertFalse(self.executions)

    async def test_ordinary_manual_retains_old_execute_signature(self):
        self.overview_data['items'][self.sign['id']].update(result='pending', can_makeup=False, makeup_key=None, blocked=False)
        detail = await self.detail(); draft = await self.click(detail, '立即签到')
        await self.click(draft, '确认立即签到'); await asyncio.gather(*self.jobs)
        self.assertEqual(self.executions, [(self.sign['id'], True)])

    async def test_final_notice_prefers_receipt_result_over_submitted_transport(self):
        self.overview_data['items'][self.sign['id']].update(result='pending', can_makeup=False, makeup_key=None, blocked=False)
        for value in ('success', 'already', 'failed', 'unknown'):
            with self.subTest(sign_result=value):
                async def execute(client, task, is_test=False):
                    return dict(status='ok', run_state='submitted', sign_result=value)
                self.panel.execute = execute
                self.clock += 61
                detail = await self.detail(); draft = await self.click(detail, '立即签到')
                submitted = await self.click(draft, '确认立即签到')
                await asyncio.gather(*self.jobs)
                text = submitted.responses[-1][0]
                self.assertIn(self.panel.SIGN_RESULTS[value], text)
                self.assertNotIn('签到结果待核对', text)

    async def test_execution_timeline_ai_stats_and_no_outcome_edit_before_participation(self):
        row = self.row(participated=False)
        page = await self.open(self.panel.record_callback(('all', 1, 0, None, None, None, True)))
        self.assertIn('未参与', page.edits[-1][0]); self.assertIn('总数 1', page.edits[-1][0])
        self.assertIn('平均 125', page.edits[-1][0])
        detail = await self.click(page, '执行详情')
        for word in ('答题超时', '答题已提交', '等待回执', '125 ms'):self.assertIn(word, detail.edits[-1][0])
        self.assertFalse(any('回填' in b.text for b in f.buttons(detail)))
        forged = await self.call(f'tp:ps:{row["id"][:16]}:{row["revision"]}:won'.encode())
        self.assertTrue(forged.answers[-1][1]['alert'])
        self.assertFalse(self.executions)

    async def test_task_chat_date_outcome_combination_and_return_after_fill(self):
        one = self.row(1); self.row(2, chat=-100456); self.row(3, outcome='won')
        location = (self.panel.ref(self.grab), 1, 0, 'pending', -100123, '2026-12-15', False)
        page = await self.open(self.panel.record_callback(location))
        self.assertIn('筛选：待开奖 · 1 条', page.edits[-1][0])
        detail = await self.click(page, '回填中奖结果')
        self.assertIn('答题已提交', detail.edits[-1][0])
        self.assertTrue(any(getattr(b, 'url', None) == one['draw_url'] for b in f.buttons(detail)))
        preview = await self.click(detail, '未中奖'); saved = await self.click(preview, '确认回填')
        self.assertIn('暂无', saved.edits[-1][0]); self.assertIn('2026-12-15', saved.edits[-1][0])
        refresh = await self.click(saved, '刷新记录')
        self.assertIn('筛选：待开奖 · 0 条', refresh.edits[-1][0])

    async def test_filter_pickers_and_custom_date_keep_other_conditions(self):
        self.row()
        page = await self.open('tp:wins:all:1:0:pending')
        filters = await self.click(page, '组合筛选'); tasks = await self.click(filters, '按任务')
        selected = await self.click(tasks, self.grab['name'])
        filters = await self.click(selected, '组合筛选'); chats = await self.click(filters, '按群')
        selected = await self.click(chats, '群A')
        filters = await self.click(selected, '组合筛选'); dates = await self.click(filters, '按日期')
        await self.click(dates, '输入日期')
        bad = await self.enter_text('2026-02-30'); self.assertFalse(self.executions)
        self.assertTrue(self.panel.inputs)
        message = await self.enter_text('2026-12-15')
        cb = f.reply_action(message, '查看筛选记录'); selected = await self.open(cb)
        self.assertIn('群：-100123 · 日期：2026-12-15', selected.edits[-1][0])
        self.assertIn('待开奖 · 1 条', selected.edits[-1][0])

    async def test_execution_participation_navigation_and_private_expiring_tokens(self):
        self.row(); self.row(2, participated=False)
        page = await self.open('tp:wins:all:1:0')
        executions = await self.click(page, '查看所有执行记录')
        self.assertIn('筛选：全部 · 2 条', executions.edits[-1][0])
        participated = await self.click(executions, '查看已参与记录')
        self.assertIn('筛选：全部 · 1 条', participated.edits[-1][0])
        data = f.action(participated, '组合筛选')
        for sender, chat in ((999, 999), (123, -100123)):
            denied = f.Event(data); denied.sender_id = sender; denied.chat_id = chat
            await self.panel.handle(denied); self.assertFalse(denied.edits)
        self.clock += 601
        expired = await self.call(data); self.assertTrue(expired.answers[-1][1]['alert'])

    async def test_long_filters_snapshot_and_many_choices_fit_callback_limit(self):
        for number in range(12):self.row(number+1, chat=-1001230000000-number)
        self.panel.wins.next_seq = 10**18
        location = (self.panel.ref(self.grab), 1, 0, 'pending', -1001230000000, '2026-12-15', True)
        page = await self.open(self.panel.record_callback(location))
        filters = await self.click(page, '组合筛选'); chats = await self.click(filters, '按群')
        self.assertTrue(f.action(chats, '下一页'))
        await self.click(chats, '下一页')


if __name__ == '__main__':unittest.main()
