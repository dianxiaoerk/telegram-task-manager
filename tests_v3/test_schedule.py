from datetime import datetime, timezone
import unittest

from task_manager.tasks.schedule import due_key, next_run_at, sign_key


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
