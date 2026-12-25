from datetime import datetime, timezone
import unittest

from task_manager.tasks.schedule import due_key, due_waves, next_run_at, sign_key


def task(clock='08:30', zone='Asia/Shanghai'):
    return dict(id='task1', enabled=True, kind='sign', schedule=dict(time=clock, timezone=zone),
                updated_at='2026-01-01T00:00:00Z')


class ScheduleTests(unittest.TestCase):
    def test_manual_slot_and_scheduler_share_local_day_even_across_utc_midnight(self):
        before = datetime(2026, 12, 16, 23, 55, tzinfo=timezone.utc)
        at = datetime(2026, 12, 17, 0, 30, 25, tzinfo=timezone.utc)
        self.assertEqual(sign_key(task(), before), 'sign:task1:2026-12-17')
        self.assertEqual(due_key(task(), at), 'sign:task1:2026-12-17')
        self.assertEqual(next_run_at(task(), before, {'sign:task1:2026-12-17'}), '2026-12-18T00:30:00+00:00')

    def test_just_edited_or_disabled_task_does_not_fire_this_minute(self):
        now = datetime(2026, 12, 17, 0, 30, 32, tzinfo=timezone.utc)
        self.assertIsNone(due_key({**task(), 'updated_at': '2026-12-17T00:30:15Z'}, now))
        self.assertIsNone(due_key({**task(), 'enabled': False}, now))
        self.assertIsNone(next_run_at({**task(), 'enabled': False}, now, set()))

    def test_skipped_wall_time_does_not_predict_an_impossible_execution(self):
        before = datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(next_run_at(task('02:30', 'America/New_York'), before, set()),
                         '2026-03-09T06:30:00+00:00')

    def test_repeated_wall_time_has_one_slot_and_can_use_second_occurrence(self):
        between = datetime(2026, 11, 1, 5, 45, tzinfo=timezone.utc)
        repeated = task('01:30', 'America/New_York')
        self.assertEqual(next_run_at(repeated, between, set()), '2026-11-01T06:30:00+00:00')
        self.assertEqual(next_run_at(repeated, between, {'sign:task1:2026-11-01'}),
                         '2026-11-02T06:30:00+00:00')

    def test_multi_wave_next_run_at_tracks_remaining_today_and_next_day(self):
        item = {
            **task('10:20', 'Asia/Shanghai'),
            'steps': [
                {'type': 'send', 'text': 'a'},
                {'type': 'send', 'text': 'b', 'at': '14:30', 'jitter_seconds': 60},
                {'type': 'send', 'text': 'c', 'at': '22:00'},
            ],
        }
        before = datetime(2026, 12, 26, 1, 0, tzinfo=timezone.utc)
        self.assertEqual(next_run_at(item, before, set()), '2026-12-26T02:20:00+00:00')
        after_wave0 = datetime(2026, 12, 26, 2, 21, tzinfo=timezone.utc)
        self.assertEqual(next_run_at(item, after_wave0, {'sign:task1:2026-12-26'}),
                         '2026-12-26T06:30:00+00:00')
        after_wave1 = datetime(2026, 12, 26, 6, 40, tzinfo=timezone.utc)
        reserved = {'sign:task1:2026-12-26', 'sign:task1:2026-12-26:at:14:30'}
        self.assertEqual(next_run_at(item, after_wave1, reserved), '2026-12-26T14:00:00+00:00')
        all_done = reserved | {'sign:task1:2026-12-26:at:22:00'}
        self.assertEqual(next_run_at(item, after_wave1, all_done), '2026-12-27T02:20:00+00:00')

    def test_multi_wave_dst_gap_skips_missing_wave_and_autumn_dedupes_once(self):
        item = {
            **task('01:30', 'America/New_York'),
            'steps': [
                {'type': 'send', 'text': 'a'},
                {'type': 'send', 'text': 'b', 'at': '02:30'},
                {'type': 'send', 'text': 'c', 'at': '03:30'},
            ],
        }
        # 2026-03-08 spring forward: 02:30 does not exist, 03:30 is 07:30 UTC (EDT).
        before = datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(next_run_at(item, before, set()), '2026-03-08T06:30:00+00:00')
        after_w0 = {'sign:task1:2026-03-08'}
        self.assertEqual(next_run_at(item, before, after_w0), '2026-03-08T07:30:00+00:00')
        reserved = {'sign:task1:2026-03-08', 'sign:task1:2026-03-08:at:03:30'}
        self.assertEqual(next_run_at(item, before, reserved), '2026-03-09T05:30:00+00:00')

        # 2026-11-01 fall back: 01:30 occurs twice (05:30 UTC and 06:30 UTC); keys are per day.
        item['steps'] = [
            {'type': 'send', 'text': 'a'},
            {'type': 'send', 'text': 'b', 'at': '01:30'},
            {'type': 'send', 'text': 'c', 'at': '10:00'},
        ]
        item['schedule']['time'] = '00:15'
        first_fold = datetime(2026, 11, 1, 5, 30, 10, tzinfo=timezone.utc)
        second_fold = datetime(2026, 11, 1, 6, 30, 10, tzinfo=timezone.utc)
        k1 = [k for _, k in due_waves(item, first_fold)]
        k2 = [k for _, k in due_waves(item, second_fold)]
        self.assertEqual(k1, ['sign:task1:2026-11-01:at:01:30'])
        self.assertEqual(k2, k1)
        self.assertEqual(next_run_at(item, first_fold, set(k1)), '2026-11-01T15:00:00+00:00')
