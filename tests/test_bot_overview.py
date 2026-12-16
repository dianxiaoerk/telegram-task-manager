"""Offline Telegram navigation against the real task, sign-in and participation stores."""
import asyncio
import datetime as dt
from pathlib import Path
import unittest

import test_bot_tasks as fixtures
from participation_history import ParticipationHistory
from sign_history import Progress, RunHistory
from storage import write_json


class OverviewTests(unittest.IsolatedAsyncioTestCase):
    call = fixtures.TaskPanelTests.call

    def setUp(self):
        fixtures.TaskPanelTests.setUp(self)
        self.now = dt.datetime(2026, 12, 15, 2, tzinfo=dt.timezone.utc)
        self.history_file = Path(self.tmp.name) / 'runs.json'
        self.panel.history = RunHistory(self.history_file, now=lambda: self.now)
        self.panel.wins = ParticipationHistory(now=lambda: self.now)
        self.sign, self.grab, self.paused = self.initial

    async def open_page(self, data):
        event = await self.call(data)
        self.assertTrue(event.edits, (data, event.answers))
        for button in fixtures.buttons(event):
            if getattr(button, 'data', None):
                self.assertLessEqual(len(button.data), 64, button.text)
        return event

    async def click(self, event, label):
        matches = [b.data for b in fixtures.buttons(event) if label in b.text]
        self.assertTrue(matches, f'缺少按钮 {label}')
        return await self.open_page(matches[0])

    def submit(self, receipt, origin='manual'):
        run = self.panel.history.begin(self.sign, origin)
        progress = Progress()
        progress.attempt()
        progress.returned(42)
        progress.has_receipt = receipt
        self.panel.history.finish(run, progress)

    def record(self, number, outcome='pending', task=None):
        self.panel.wins.record(task or self.grab, account_name='执行账号', chat_id=-100123,
                               message_id=number, chat_title=f'群聊【{number}】', chat_username='',
                               receipt='', source='attempt', outcome=outcome)

    async def test_today_orders_all_signs_by_local_time_and_links_to_detail(self):
        early = dict(self.sign, id='early', name='晨间', cron_time='7:05')
        manual = dict(self.sign, id='manual', name='手动任务', cron_time='')
        write_json(self.tasks_path, [manual, self.paused, self.grab, self.sign, early])
        self.submit(True, origin='scheduled')
        event = await self.open_page(b'tp:today:0')
        text = event.edits[-1][0]
        self.assertNotIn('群红包', text)
        names = ['晨间', 'DNSHE签到', '签到二', '手动任务']
        self.assertEqual(sorted(names, key=text.index), names)
        for value in ('待核对', '已停用', '08:30', '明天 08:30', '12-15 10:00',
                      '定时', '待核对', '已收到回复'):
            self.assertIn(value, text)
        detail = await self.click(event, 'DNSHE')
        self.assertIn('/checkin', detail.edits[-1][0])
        self.assertEqual(fixtures.action(detail, '今日签到'), b'tp:today:0')
        self.assertFalse(self.executions)

    async def test_today_and_attention_pagination_preserve_the_source_page(self):
        tasks = [dict(self.sign, id=str(i), name=f'任务{i}', cron_time=f'{i:02d}:00') for i in range(7)]
        write_json(self.tasks_path, tasks)
        self.clients.clear()
        for section, label in (('today', '今日签到'), ('attention', '需关注')):
            with self.subTest(section=section):
                start = f'tp:{section}:0'.encode()
                first = await self.open_page(start)
                self.assertNotIn('任务6', first.edits[-1][0])
                second = await self.click(first, '下一页')
                self.assertIn('任务6', second.edits[-1][0])
                self.assertEqual(fixtures.action(second, '上一页'), start)
                detail = await self.click(second, '任务6')
                self.assertEqual(fixtures.action(detail, label), f'tp:{section}:1'.encode())
                self.assertEqual(fixtures.action(second, '主菜单'), b'menu_main')

    async def test_attention_uses_live_connection_and_covers_both_kinds(self):
        self.clients['a1'].is_connected = lambda: False
        event = await self.open_page(b'tp:attention:0')
        text = event.edits[-1][0]
        self.assertIn('DNSHE签到', text)
        self.assertIn('群红包', text)
        self.assertIn('执行账号离线', text)
        self.assertNotIn('签到二', text)
        detail = await self.click(event, '群红包')
        self.assertIn('离线', detail.edits[-1][0])
        self.assertIn('领取按钮词', detail.edits[-1][0])
        self.assertFalse(self.executions)

    async def test_failed_sign_reason_on_overview_list_detail_and_history(self):
        run = self.panel.history.begin(self.sign, 'scheduled')
        self.panel.history.finish_state(run, 'failed', 'ButtonNotFound')
        attention = await self.open_page(b'tp:attention:0')
        self.assertNotIn('群红包', attention.edits[-1][0])
        listing = await self.open_page(b'tp:list:sign:0')
        detail = await self.click(listing, 'DNSHE')
        history = await self.click(detail, '最近记录')
        for page in (attention, listing, detail, history):
            self.assertIn('没有找到匹配按钮', page.edits[-1][0])

    async def test_receipt_flags_are_distinct_from_submission_and_missing_legacy_flag(self):
        ref = self.panel.ref(self.sign)
        for index, (receipt, expected) in enumerate(((None, ''), (False, '未检测到关联回复'), (True, '已收到回复'))):
            with self.subTest(receipt=receipt):
                # Each case gets its own durable store; same-day unknown runs must block repeats.
                self.panel.history = RunHistory(Path(self.tmp.name) / f'receipt-{index}.json', now=lambda: self.now)
                if receipt is None:
                    key = self.panel.history.begin(self.sign, 'scheduled')
                    self.panel.history.change(key, status='submitted', accepted=1, attempted=1)
                else:
                    self.submit(receipt)
                detail = await self.open_page(f'tp:task:{ref}'.encode())
                records = await self.click(detail, '最近记录')
                for page in (detail, records):
                    text = page.edits[-1][0]
                    self.assertIn('待核对', text)
                    self.assertNotRegex(text, r'(?:结果|状态|定时|手动)[： ·\n]+签到成功')
                    self.assertEqual(text.count('已收到回复'), int(receipt is True))
                    self.assertEqual(text.count('未检测到关联回复'), int(receipt is False))
                    if expected:
                        self.assertIn(expected, text)
                self.assertTrue(self.panel.history.manual_blocked(self.sign))

    async def test_empty_lists_offer_a_way_home_without_running_or_writing_tasks(self):
        write_json(self.tasks_path, [])
        before = self.tasks_path.read_bytes()
        for callback in (b'tp:today:0', b'tp:attention:0', b'tp:wins:all:1:0:pending'):
            page = await self.open_page(callback)
            self.assertIn('暂无', page.edits[-1][0])
            self.assertEqual(fixtures.action(page, '主菜单'), b'menu_main')
        self.assertEqual(self.tasks_path.read_bytes(), before)
        self.assertFalse(self.executions)

    async def test_overview_and_filters_are_private_and_cancel_stale_input(self):
        for callback in (b'tp:today:0', b'tp:attention:0', b'tp:wins:all:1:0:pending'):
            self.panel.inputs[123] = {'mode': 'editing'}
            for sender, chat in ((999, 999), (123, -100123)):
                other = fixtures.Event(callback)
                other.sender_id, other.chat_id = sender, chat
                await self.panel.handle(other)
                self.assertFalse(other.edits)
                self.assertIn(123, self.panel.inputs)
            await self.open_page(callback)
            self.assertFalse(self.panel.inputs)

    async def test_old_wins_entry_filters_counts_and_refresh(self):
        self.record(1)
        self.record(2, 'won')
        self.record(3, 'lost')
        page = await self.open_page(b'tp:wins:all:1:0')
        for label, number in (('待开奖', 1), ('已中奖', 2), ('未中奖', 3)):
            page = await self.click(page, label)
            text = page.edits[-1][0]
            self.assertIn('保留记录 3', text)
            self.assertEqual(text.count('群聊【'), 1)
            self.assertIn(f'群聊【{number}】', text)
            page = await self.click(page, '刷新记录')
            self.assertEqual(page.edits[-1][0].count('群聊【'), 1)
        page = await self.click(page, '全部')
        self.assertEqual(page.edits[-1][0].count('群聊【'), 3)

    async def test_filter_snapshot_paging_and_scoped_return_after_confirmation(self):
        for number in range(1, 8):
            self.record(number)
        self.record(8, 'won')
        self.record(9, task=dict(self.grab, id='other'))
        scope = self.panel.ref(self.grab)
        first = await self.open_page(f'tp:wins:{scope}:1:0:pending'.encode())
        self.assertIn('群聊【7】', first.edits[-1][0])
        self.assertNotIn('群聊【8】', first.edits[-1][0])
        self.record(10)
        second = await self.click(first, '下一页')
        self.assertIn('第 2/2 页', second.edits[-1][0])
        self.assertNotIn('群聊【3】', second.edits[-1][0])
        choice = await self.click(second, '回填中奖结果')
        back = await self.click(choice, '返回参与记录')
        self.assertEqual(back.edits[-1][0], second.edits[-1][0])
        choice = await self.click(back, '回填中奖结果')
        preview = await self.click(choice, '未中奖')
        confirm = fixtures.action(preview, '确认回填')
        self.assertEqual(self.panel.wins.page()['counts']['lost'], 0)
        saved = await self.open_page(confirm)
        text = saved.edits[-1][0]
        self.assertIn('第 2/2 页', text)
        self.assertIn('群聊【1】', text)
        self.assertEqual(text.count('群聊【'), 1)
        self.assertEqual(fixtures.action(saved, '返回任务'), f'tp:task:{scope}'.encode())
        await self.call(confirm)
        self.assertEqual(self.panel.wins.page()['counts']['lost'], 1)
        refreshed = await self.click(saved, '刷新记录')
        self.assertIn('群聊【10】', refreshed.edits[-1][0])
        self.assertNotIn('群聊【9】', refreshed.edits[-1][0])

    async def test_pending_last_row_and_stale_confirmation(self):
        self.record(1)
        page = await self.open_page(b'tp:wins:all:1:0:pending')
        choice = await self.click(page, '回填中奖结果')
        preview = await self.click(choice, '已中奖')
        record = self.panel.wins.page()['records'][0]
        self.panel.wins.update(record['id'], 'lost', record['revision'])
        stale = await self.call(fixtures.action(preview, '确认回填'))
        self.assertTrue(stale.answers[-1][1]['alert'])
        self.assertEqual(self.panel.wins.page()['counts']['lost'], 1)
        empty = await self.click(page, '刷新记录')
        self.assertIn('暂无', empty.edits[-1][0])
        self.assertIn('待开奖', empty.edits[-1][0])
        self.assertIn('群聊【1】', (await self.click(empty, '未中奖')).edits[-1][0])

    async def test_long_snapshot_and_revision_fit_buttons_and_return_to_empty_filter(self):
        self.panel.wins.next_seq = 10**18
        self.record(1)
        self.panel.wins.rows[0]['revision'] = 10**9
        scope = self.panel.ref(self.grab)
        page = await self.open_page(f'tp:wins:{scope}:1:0:pending'.encode())
        choice = await self.click(page, '回填中奖结果')
        self.assertEqual(fixtures.action(choice, '返回参与记录'),
                         f'tp:wins:{scope}:1:1000000000000000000:pending'.encode())
        preview = await self.click(choice, '未中奖')
        choice = await self.click(preview, '返回')
        preview = await self.click(choice, '已中奖')
        saved = await self.click(preview, '确认回填')
        self.assertIn('暂无', saved.edits[-1][0])
        self.assertEqual(fixtures.action(saved, '刷新记录'), f'tp:wins:{scope}:1:0:pending'.encode())
        self.assertEqual(self.panel.wins.page()['counts']['won'], 1)

    async def test_deleted_task_falls_back_to_global_filter_after_saving_record(self):
        self.record(1)
        scope = self.panel.ref(self.grab)
        page = await self.open_page(f'tp:wins:{scope}:1:0:pending'.encode())
        choice = await self.click(page, '回填中奖结果')
        preview = await self.click(choice, '已中奖')
        write_json(self.tasks_path, [self.sign])
        saved = await self.click(preview, '确认回填')
        self.assertEqual(fixtures.action(saved, '刷新记录'), b'tp:wins:all:1:0:pending')
        self.assertEqual(self.panel.wins.page()['counts']['won'], 1)

    async def test_legacy_outcome_buttons_still_require_a_new_confirmation(self):
        self.record(1)
        row = self.panel.wins.page()['records'][0]
        legacy = f'tp:ps:{row["id"][:16]}:1:lost'.encode()
        preview = await self.open_page(legacy)
        self.assertEqual(self.panel.wins.page()['counts']['pending'], 1)
        await self.click(preview, '确认回填')
        rejected = await self.call(legacy)
        self.assertTrue(rejected.answers[-1][1]['alert'])
        self.assertEqual(self.panel.wins.page()['counts']['lost'], 1)

    async def test_task_confirmation_does_not_consume_a_notice_ticket(self):
        key = self.panel.ticket(fixtures.Event(), {'action': 'notice', 'enabled': True})
        await self.call(f'tp:confirm:{key}'.encode())
        self.assertIn(key, self.panel.pending)
        self.assertFalse(self.jobs)

    async def test_invalid_filter_is_rejected_without_showing_all_records(self):
        self.record(1)
        page = await self.call(b'tp:wins:all:1:0:unknown')
        self.assertFalse(page.edits)
        self.assertTrue(page.answers[-1][1].get('alert'))
        self.assertIn('筛选', page.answers[-1][0][0])

    async def test_reservation_blocks_bot_and_preserves_running_and_cooldown(self):
        self.assertTrue(callable(getattr(self.panel, 'reserve_run', None)))
        reference = self.panel.reserve_run(self.sign)
        self.assertEqual(reference, self.panel.ref(self.sign))
        detail = await self.open_page(f'tp:task:{reference}'.encode())
        prompt = await self.click(detail, '立即签到')
        await self.call(fixtures.action(prompt, '确认立即签到'))
        self.assertFalse(self.jobs)
        self.panel.running.discard(reference)
        self.clock += 59
        with self.assertRaises(ValueError):
            self.panel.reserve_run(self.sign)
        self.clock += 1
        self.assertEqual(self.panel.reserve_run(self.sign), reference)
        self.clock += 61
        with self.assertRaises(ValueError):
            self.panel.reserve_run(self.sign)

    async def test_queued_or_recent_scheduled_run_blocks_manual_after_restart(self):
        key = self.panel.history.begin(self.sign, 'scheduled', state='queued')
        self.now += dt.timedelta(minutes=3)
        detail = await self.open_page(f'tp:task:{self.panel.ref(self.sign)}'.encode())
        self.assertFalse(any('立即签到' in b.text for b in fixtures.buttons(detail)))
        # An old Telegram message may still expose this callback; confirmation must reject it.
        prompt = await self.open_page(f'tp:run:{self.panel.ref(self.sign)}:{self.panel.revision(self.sign)}'.encode())
        await self.call(fixtures.action(prompt, '确认立即签到'))
        await asyncio.gather(*self.jobs)
        self.assertFalse(self.executions)
        self.assertFalse(self.panel.last_run)
        self.panel.history.start(key)
        self.panel.history.finish_state(key, 'submitted')
        recent_task = dict(self.sign, id='recent-scheduled', name='另一条近期定时任务')
        write_json(self.tasks_path, [*self.initial, recent_task])
        recent = self.panel.history.begin(recent_task, 'scheduled')
        self.panel.history.finish_state(recent, 'submitted')
        self.panel.history = RunHistory(self.history_file, now=lambda: self.now)
        for task in (self.sign, recent_task):
            with self.assertRaises(ValueError):
                self.panel.reserve_run(task)
        self.assertFalse(self.panel.running)

    async def test_disconnect_while_waiting_for_target_lock_aborts_execution(self):
        async with self.lock:
            detail = await self.open_page(f'tp:task:{self.panel.ref(self.sign)}'.encode())
            prompt = await self.click(detail, '立即签到')
            await self.click(prompt, '确认立即签到')
            await asyncio.sleep(0)
            self.assertTrue(self.panel.running)
            self.clients['a1'].is_connected = lambda: False
        await asyncio.gather(*self.jobs)
        self.assertFalse(self.executions)
        self.assertFalse(self.panel.running)

    async def test_scheduler_queues_while_manual_sign_is_waiting_for_lock(self):
        async with self.lock:
            detail = await self.open_page(f'tp:task:{self.panel.ref(self.sign)}'.encode())
            prompt = await self.click(detail, '立即签到')
            submitted = await self.click(prompt, '确认立即签到')
            await asyncio.sleep(0)
            self.assertTrue(self.panel.running)
            self.panel.history.begin(self.sign, 'scheduled', state='queued')
        await asyncio.gather(*self.jobs)
        self.assertFalse(self.executions)
        self.assertFalse(self.panel.running)
        self.assertIn('取消', submitted.responses[-1][0])
        self.assertEqual(self.panel.history.recent('s1')[0]['status'], 'queued')
