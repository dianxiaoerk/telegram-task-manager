"""Scheduled sign waves: validation, restart-safe execution and idempotency."""
import asyncio
from contextlib import ExitStack, contextmanager
import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from task_manager.engine import Engine
from task_manager.models import DomainError, validate_task
from task_manager.tasks.schedule import (
    ScheduleWave, due_waves, resolve_wave, task_waves, wave_key,
)
from tests_v3.test_engine import EngineCase


_UNSET = object()


def draft(steps, schedule=_UNSET, kind='sign'):
    return dict(name='多时段签到', kind=kind, account_id='acc_1', target='@example_bot',
                schedule={'time': '10:20', 'timezone': 'Asia/Shanghai'} if schedule is _UNSET else schedule,
                steps=steps)


def wave_steps():
    return [
        {'type': 'send', 'text': '/zao'},
        {'type': 'wait', 'seconds': 60},
        {'type': 'send', 'text': '早上打卡'},
        {'type': 'send', 'text': '冒个泡', 'at': '14:30', 'jitter_seconds': 120},
        {'type': 'wait', 'seconds': 30},
        {'type': 'send', 'text': '顺便领积分'},
        {'type': 'send', 'text': '晚安', 'at': '22:00'},
    ]


class WaveValidationTests(EngineCase):
    def assert_invalid(self, steps, field, **kw):
        with self.assertRaises(DomainError) as caught:
            validate_task(draft(steps, **kw))
        self.assertIn(field, caught.exception.fields or {})

    def test_valid_interval_only_fixed_only_mixed_and_choices(self):
        for steps in (
            [{'type': 'send', 'text': 'a'}, {'type': 'wait', 'seconds': 5}, {'type': 'send', 'text': 'b'}],
            [{'type': 'send', 'text': 'a'}, {'type': 'send', 'text': 'b', 'at': '14:30'},
             {'type': 'send', 'text': 'c', 'at': '18:00', 'jitter_seconds': 60}],
            wave_steps(),
            [{'type': 'send', 'text': 'a'}, {'type': 'send', 'choices': ['早', '安'], 'at': '14:30'}],
            [{'type': 'send', 'text': 'a'}, {'type': 'send', 'text': 'b', 'at': '14:30'},
             {'type': 'wait', 'seconds': 2}, {'type': 'click', 'text': '签到'}],
        ):
            with self.subTest(steps=steps):
                clean = validate_task(draft(steps))
                self.assertEqual(clean['steps'][0], steps[0])

    def test_invalid_timing_combinations_report_matching_fields(self):
        base = [{'type': 'send', 'text': 'a'}]
        for bad in ('24:00', '9:00', 'abc', '10:60', None, 1234):
            with self.subTest(bad=bad):
                steps = base + [{'type': 'send', 'text': 'b', 'at': bad}]
                self.assert_invalid(steps, 'steps.1.at')
        self.assert_invalid([{'type': 'send', 'text': 'a', 'at': '14:30'}], 'steps.0.at')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '10:20'}], 'steps.1.at')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '09:00'}], 'steps.1.at')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30'},
                                    {'type': 'send', 'text': 'c', 'at': '14:30'}], 'steps.2.at')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30'},
                                    {'type': 'send', 'text': 'c', 'at': '11:00'}], 'steps.2.at')
        self.assert_invalid(base + [{'type': 'wait', 'seconds': 5},
                                    {'type': 'send', 'text': 'b', 'at': '14:30'}], 'steps.1')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30'}],
                            'steps.1.at', schedule=None, kind='monitor')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'jitter_seconds': 5}],
                            'steps.1.jitter_seconds', schedule=None, kind='monitor')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30'}],
                            'steps.1.at', schedule=None)
        # Leading wait before first send still forbids at on the first message.
        self.assert_invalid([{'type': 'wait', 'seconds': 5},
                             {'type': 'send', 'text': 'a', 'at': '14:30'}], 'steps.1.at')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'jitter_seconds': 0}], 'steps.1.jitter_seconds')
        self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30', 'jitter_seconds': True}],
                            'steps.1.jitter_seconds')
        for jitter in (-1, 3601, None, True, float('inf'), float('nan'), '5'):
            self.assert_invalid(base + [{'type': 'send', 'text': 'b', 'at': '14:30', 'jitter_seconds': jitter}],
                                'steps.1.jitter_seconds')
        self.assert_invalid([{'type': 'wait', 'seconds': 3600}, {'type': 'wait', 'seconds': 3600}, *base,
                             {'type': 'send', 'text': 'b', 'at': '14:30', 'jitter_seconds': 1},
                             {'type': 'wait', 'seconds': 3600}, {'type': 'wait', 'seconds': 3600}],
                            'steps')

    def test_wave_budget_is_independent_and_jitter_zero_is_normalized(self):
        steps = [
            {'type': 'send', 'text': '早'},
            {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
            {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
            {'type': 'send', 'text': '早二'},
            {'type': 'send', 'text': '午', 'at': '20:00', 'jitter_seconds': 0},
            {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
            {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
            {'type': 'send', 'text': '午二'},
        ]
        # Each wave independently sums to 7200s even though total across waves is 14400s.
        clean = validate_task(draft(steps))
        self.assertEqual(clean['steps'][4], {'type': 'send', 'text': '午', 'at': '20:00'})
        with self.assertRaises(DomainError) as caught:
            validate_task(draft(steps[:4] + [{'type': 'send', 'text': '午', 'at': '20:00', 'jitter_seconds': 1},
                                             {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
                                             {'type': 'wait', 'seconds': 3600, 'max_seconds': 3600},
                                             {'type': 'send', 'text': '午二'}]))
        self.assertIn('steps', caught.exception.fields)

    def test_legacy_tasks_round_trip_byte_identical_without_revision_bump(self):
        legacy = validate_task(draft([
            {'type': 'send', 'text': '/zao'}, {'type': 'wait', 'seconds': 2.5, 'max_seconds': 5},
            {'type': 'send', 'choices': ['早', '安']},
        ]))
        legacy['account_id'] = self.account['id']
        task = self.task(**legacy)
        again = validate_task({k: task[k] for k in legacy})
        self.assertEqual(json.dumps(again, ensure_ascii=False, sort_keys=True),
                         json.dumps(legacy, ensure_ascii=False, sort_keys=True))
        self.assertEqual(self.store.update_task(task['id'], 1, {'steps': legacy['steps']})['revision'], 1)
        updated = self.store.update_task(task['id'], 1, {
            'steps': [*legacy['steps'], {'type': 'send', 'text': '午', 'at': '14:30', 'jitter_seconds': 0}],
        })
        self.assertEqual(updated['revision'], 2)
        same = self.store.update_task(task['id'], 2, {
            'steps': [*legacy['steps'], {'type': 'send', 'text': '午', 'at': '14:30', 'jitter_seconds': 0}],
        })
        self.assertEqual(same['revision'], 2)
        self.assertNotIn('jitter_seconds', same['steps'][-1])

    def test_click_requires_send_in_the_same_wave(self):
        # Wave k >= 1 starts with send(at), so a click after it has a send in the same wave.
        ok = validate_task(draft([
            {'type': 'send', 'text': '早'},
            {'type': 'send', 'text': '午', 'at': '14:30'},
            {'type': 'click', 'text': '签到'},
        ]))
        self.assertEqual(len(ok['steps']), 3)
        # Wave 0 still rejects click before its first send.
        with self.assertRaises(DomainError) as caught:
            validate_task(draft([
                {'type': 'click', 'text': '签到'},
                {'type': 'send', 'text': '午', 'at': '14:30'},
            ]))
        self.assertIn('steps.0', caught.exception.fields)


class WaveScheduleTests(unittest.TestCase):
    def test_task_waves_and_keys(self):
        task = {**draft(wave_steps()), 'id': 't1', 'enabled': True, 'updated_at': '2026-01-01T00:00:00Z'}
        waves = task_waves(task)
        self.assertEqual(waves[0], ScheduleWave(0, '10:20', 0, 3, 0))
        self.assertEqual(waves[1], ScheduleWave(1, '14:30', 3, 6, 120))
        self.assertEqual(waves[2], ScheduleWave(2, '22:00', 6, 7, 0))
        day = date(2026, 12, 26)
        self.assertEqual(wave_key(task, day, waves[0]), 'sign:t1:2026-12-26')
        self.assertEqual(wave_key(task, day, waves[1]), 'sign:t1:2026-12-26:at:14:30')
        single = task_waves({**task, 'steps': [{'type': 'send', 'text': 'a'}]})
        self.assertEqual(len(single), 1)
        self.assertEqual(wave_key(task, day, single[0]), 'sign:t1:2026-12-26')
        self.assertEqual(task_waves({**task, 'schedule': None}), [])
        self.assertEqual(task_waves({**task, 'kind': 'monitor'}), [])

    def test_due_waves_and_resolve_wave(self):
        task = {**draft(wave_steps()), 'id': 't1', 'enabled': True, 'updated_at': '2026-01-01T00:00:00Z'}
        morning = datetime(2026, 12, 26, 2, 20, 5, tzinfo=timezone.utc)
        afternoon = datetime(2026, 12, 26, 6, 30, 10, tzinfo=timezone.utc)
        self.assertEqual([k for _, k in due_waves(task, morning)], ['sign:t1:2026-12-26'])
        self.assertEqual([k for _, k in due_waves(task, afternoon)], ['sign:t1:2026-12-26:at:14:30'])
        self.assertEqual(due_waves({**task, 'updated_at': '2026-12-26T06:30:01Z'}, afternoon), [])
        self.assertEqual(resolve_wave(task, 'sign:t1:2026-12-26:at:22:00').index, 2)
        self.assertEqual(resolve_wave(task, 'sign:t1:2026-12-26').index, 0)
        self.assertIsNone(resolve_wave(task, 'sign:t1:2026-12-26:at:13:00'))
        self.assertIsNone(resolve_wave(task, 'manual:abc'))
        single = {**task, 'steps': [{'type': 'send', 'text': 'a'}]}
        self.assertEqual(resolve_wave(single, 'any-key').index, 0)


class WaveEngineTests(EngineCase):
    BUSINESS_DAY = date(2026, 12, 26)
    ZONE = ZoneInfo('Asia/Shanghai')

    def local_task(self, times, *, extra=None):
        steps = [{'type': 'send', 'text': f'msg-{clock}'} for clock in times]
        for index in range(1, len(steps)):
            steps[index]['at'] = times[index]
        if extra:
            for index, patch_fields in extra.items():
                steps[index].update(patch_fields)
        return self.task(schedule={'time': times[0], 'timezone': 'Asia/Shanghai'}, steps=steps)

    def at_utc(self, hour, minute=0, second=0):
        day = self.BUSINESS_DAY
        return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=timezone.utc)

    @contextmanager
    def wave_clock(self, hour, minute=0):
        """Pin model/store timestamps and engine clock to BUSINESS_DAY local time."""
        start_local = datetime.combine(self.BUSINESS_DAY, datetime.min.time(), tzinfo=self.ZONE)
        start_utc = start_local.replace(hour=hour, minute=minute).astimezone(timezone.utc)
        real_now = datetime.now
        offset = start_utc - real_now(timezone.utc)

        class ShiftedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                current = real_now(timezone.utc) + offset
                return current.astimezone(tz) if tz is not None else current.replace(tzinfo=None)

        with ExitStack() as stack:
            stack.enter_context(patch('task_manager.models.datetime', ShiftedDatetime))
            stack.enter_context(patch('task_manager.engine.datetime', ShiftedDatetime))
            yield

    def assert_created_before(self, task, hour, minute=0):
        updated_at = datetime.fromisoformat(self.store.get_task(task['id'])['updated_at'])
        self.assertLess(updated_at, self.at_utc(hour, minute))

    async def test_restart_between_waves_and_duplicate_tick_never_resend(self):
        with self.wave_clock(10, 0):
            task = self.local_task(['10:20', '14:30', '22:00'])
            self.assert_created_before(task, 2, 20)
            # Local 10:20 is UTC 02:20.
            await self.engine.tick(self.at_utc(2, 20, 1))
            runs = self.store.list_runs(task_id=task['id'])
            self.assertEqual(len(runs), 1)
            done0 = await self.settle(runs[0]['id'])
            self.assertEqual(done0['status'], 'submitted')
            self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-10:20'])
            self.assertEqual(done0['reason'], '10:20 时段动作已提交，等待可关联回执')

            # Simulate service restart (close Engine + queue, rebuild on same SQLite store).
            await self.engine.close()
            self.engine = Engine(self.store, self.gateway)
            await self.engine.start()
            await self.engine.tick(self.at_utc(12, 0))
            self.assertEqual(len(self.store.list_runs(task_id=task['id'])), 1)

            await self.engine.tick(self.at_utc(6, 30, 1))
            runs = self.store.list_runs(task_id=task['id'])
            self.assertEqual(len(runs), 2)
            wave1 = next(r for r in runs if r['dedup_key'].endswith(':at:14:30'))
            done = await self.settle(wave1['id'])
            self.assertEqual(done['status'], 'submitted')
            self.assertEqual(done['reason'], '14:30 时段动作已提交，等待可关联回执')
            self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-10:20', 'msg-14:30'])

            # Repeated ticks within the same minute (or after a restart inside 14:30) do not duplicate.
            await self.engine.tick(self.at_utc(6, 30, 30))
            await self.engine.close()
            self.engine = Engine(self.store, self.gateway)
            await self.engine.start()
            await self.engine.tick(self.at_utc(6, 30, 50))
            self.assertEqual(len(self.store.list_runs(task_id=task['id'])), 2)
            self.assertEqual(len(self.gateway.calls), 2)

    async def test_queued_wave_is_recovered_and_only_runs_its_own_slice(self):
        task = self.local_task(['10:20', '14:30', '22:00'])
        await self.engine.close()
        key = f"sign:{task['id']}:2026-12-26:at:14:30"
        queued, created = self.store.reserve_run(task['id'], task['revision'], key, 'schedule')
        self.assertTrue(created)
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()
        done = await self.settle(queued['id'])
        self.assertEqual(done['status'], 'submitted')
        self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-14:30'])

    async def test_disable_during_jitter_cancels_before_sending(self):
        task = self.local_task(['10:20', '14:30'], extra={1: {'jitter_seconds': 600}})
        with patch('task_manager.engine.random.uniform', return_value=300):
            run = await self.engine.enqueue(task['id'], task['revision'],
                                            f"sign:{task['id']}:2026-12-26:at:14:30", 'schedule')
            for _ in range(100):
                actions = self.store.list_actions(run['id'])
                if actions and actions[0]['type'] == 'wait':
                    break
                await asyncio.sleep(0.005)
            self.store.update_task(task['id'], task['revision'], {'enabled': False})
            done = await self.settle(run['id'])
        self.assertEqual(done['status'], 'cancelled')
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(self.store.list_actions(run['id'])[0]['status'], 'cancelled')

    async def test_crash_mid_wave_is_unknown_not_replayed_and_later_wave_still_fires(self):
        with self.wave_clock(10, 0):
            task = self.local_task(['10:20', '14:30', '22:00'])
            self.assert_created_before(task, 2, 20)
            key = f"sign:{task['id']}:2026-12-26:at:14:30"
            run, _ = self.store.reserve_run(task['id'], task['revision'], key, 'schedule')
            self.store.set_run_status(run['id'], 'running')
            self.store.begin_action(run['id'], 0, 'wait', reason='指定时间随机延迟')
            await self.engine.close()
            self.engine = Engine(self.store, self.gateway)
            await self.engine.start()
            self.assertEqual(self.store.get_run(run['id'])['status'], 'unknown')
            await self.engine.tick(self.at_utc(14, 0, 5))  # local 22:00
            runs = self.store.list_runs(task_id=task['id'])
            self.assertEqual(len(runs), 2)
            wave2 = next(r for r in runs if r['dedup_key'].endswith(':at:22:00'))
            self.assertEqual(wave2['dedup_key'], f"sign:{task['id']}:2026-12-26:at:22:00")
            await self.settle(wave2['id'])
            self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-22:00'])

    async def test_deleting_middle_wave_does_not_collide_later_time_key(self):
        task = self.local_task(['10:20', '14:30', '20:00'])
        key_1430 = f"sign:{task['id']}:2026-12-26:at:14:30"
        old = await self.engine.enqueue(task['id'], task['revision'], key_1430, 'schedule')
        await self.settle(old['id'])
        steps = [s for s in task['steps'] if s.get('at') != '14:30']
        edited = self.store.update_task(task['id'], task['revision'], {'steps': steps})
        # Force updated_at earlier in the simulated day so 20:00 is eligible.
        with self.store._transaction(write=True) as conn:
            conn.execute("UPDATE tasks SET updated_at = '2026-12-26T00:00:00Z' WHERE id = ?", (task['id'],))
        await self.engine.tick(self.at_utc(12, 0, 5))  # local 20:00
        keys = [r['dedup_key'] for r in self.store.list_runs(task_id=task['id'])]
        self.assertIn(f"sign:{task['id']}:2026-12-26:at:20:00", keys)
        self.assertEqual(len(keys), 2)

    async def test_manual_enqueue_by_wave_index_reserves_only_that_wave(self):
        with self.wave_clock(6, 0):
            task = self.local_task(['10:20', '14:30'], extra={1: {'jitter_seconds': 300}})
            self.assert_created_before(task, 2, 20)
            run = await self.engine.enqueue(task['id'], task['revision'], 'manual:x', 'manual', wave_index=1)
            done = await self.settle(run['id'])
            self.assertEqual(done['status'], 'submitted')
            today = self.BUSINESS_DAY.isoformat()
            self.assertEqual(done['dedup_key'], f"sign:{task['id']}:{today}:at:14:30")
            self.assertTrue(done['dedup_key'].endswith(':at:14:30'))
            # Manual run skips jitter (no leading wait action) and sends only wave 1.
            self.assertEqual([a['type'] for a in self.store.list_actions(run['id'])], ['send'])
            self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-14:30'])
            # The 14:30 scheduled wave is now reserved and will not fire again.
            # Prove dedup, not updated_at filtering, blocks it: due_waves must yield this wave.
            self.assertLess(datetime.fromisoformat(self.store.get_task(task['id'])['updated_at']),
                            self.at_utc(6, 30))
            due = due_waves(self.store.get_task(task['id']), self.at_utc(6, 30, 2))
            self.assertEqual([key for _wave, key in due], [done['dedup_key']])
            await self.engine.tick(self.at_utc(6, 30, 2))
            self.assertEqual(len(self.store.list_runs(task_id=task['id'])), 1)
            self.assertEqual([c['text'] for c in self.gateway.calls], ['msg-14:30'])
