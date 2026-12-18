"""Domain and SQLite invariants, using temporary databases and no accounts online."""
from __future__ import annotations

import copy
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from task_manager.models import DomainError, VERSION, match_message, new_id, utcnow, validate_task
from task_manager.store import Store


def draft(**changes):
    result = {
        'name': '测试任务', 'kind': 'sign', 'account_id': 'test-account',
        'target': '@example_bot', 'steps': [{'type': 'send', 'text': '/checkin'}],
    }
    result.update(changes)
    return result


class ModelTests(unittest.TestCase):
    def test_sign_click_requires_a_preceding_send_for_correlation(self):
        self.assert_invalid(draft(steps=[{'type': 'click', 'text': '签到'}]), 'steps.0')
        result = validate_task(draft(steps=[{'type': 'send', 'text': '/checkin'}, {'type': 'click', 'text': '签到'}]))
        self.assertEqual(len(result['steps']), 2)

    def assert_invalid(self, data, field=None):
        with self.assertRaises(DomainError) as raised:
            validate_task(data)
        error = raised.exception
        self.assertEqual((error.code, error.status), ('validation_error', 422))
        if field is not None:
            self.assertIn(field, error.fields)

    def test_defaults_are_complete_independent_and_do_not_mutate_input(self):
        payload = draft()
        original = copy.deepcopy(payload)
        first = validate_task(payload)
        second = validate_task(payload)
        self.assertTrue(first['enabled'])
        self.assertIsNone(first['schedule'])
        self.assertEqual(first['match'], {'include': [], 'exclude': [], 'buttons': [], 'sender': None})
        self.assertEqual(first['reply'], {'text': '', 'daily_limit': 1, 'retract_after': None})
        first['match']['include'].append('changed')
        first['steps'][0]['text'] = 'changed'
        self.assertEqual(second['match']['include'], [])
        self.assertEqual(second['steps'][0]['text'], '/checkin')
        self.assertEqual(payload, original)
        self.assertEqual(VERSION, '3.0.0-dev.3')
        self.assertNotEqual(new_id(), new_id())
        self.assertEqual(datetime.fromisoformat(utcnow()).utcoffset().total_seconds(), 0)

    def test_unknown_fields_are_rejected_at_every_configuration_level(self):
        cases = [
            (draft(extra=True), 'extra'),
            (draft(revision=1), 'revision'),
            (draft(schedule={'time': '08:00', 'timezone': 'UTC', 'extra': 1}), 'schedule.extra'),
            (draft(steps=[{'type': 'send', 'text': 'hello', 'seconds': 1}]), 'steps.0.seconds'),
            (draft(steps=[{'type': 'wait', 'seconds': 0, 'text': 'ignored'}]), 'steps.0.text'),
            (draft(match={'include': [], 'extra': True}), 'match.extra'),
            (draft(reply={'text': '', 'extra': True}), 'reply.extra'),
        ]
        for data, field in cases:
            with self.subTest(field=field):
                self.assert_invalid(data, field)

    def test_wrong_types_booleans_nonfinite_and_missing_values_are_rejected(self):
        cases = [None, [], {}, draft(name=None), draft(name=' '), draft(kind=True),
                 draft(kind='invalid'), draft(account_id=1), draft(target=True),
                 draft(enabled=1), draft(enabled='false'), draft(enabled=None),
                 draft(steps={}), draft(steps=[True]), draft(steps=[{'type': []}]),
                 draft(steps=[{'type': 'send', 'text': 123}]),
                 draft(steps=[{'type': 'send', 'text': ' '}]),
                 draft(match=[]), draft(match={'include': 'text'}),
                 draft(match={'include': [1]}), draft(match={'sender': 123}),
                 draft(reply=None), draft(reply={'text': False}),
                 draft(kind='reply', steps=[], reply={'text': ''})]
        for number in (True, False, '1', None, float('nan'), float('inf'), -float('inf'), -1, 10 ** 400):
            cases.append(draft(steps=[{'type': 'wait', 'seconds': number}, {'type': 'send', 'text': 'ok'}]))
            if number is not None:
                cases.append(draft(reply={'retract_after': number}))
        for number in (True, False, 0, -1, 1.0, '1', None, float('nan'), float('inf')):
            cases.append(draft(reply={'daily_limit': number}))
        for index, data in enumerate(cases):
            with self.subTest(index=index):
                self.assert_invalid(data)

    def test_targets_are_only_numeric_strings_or_explicit_usernames(self):
        for supplied, expected in [('1234', '1234'), ('-1001234', '-1001234'),
                                   ('000123', '123'), ('@Example_Bot', '@example_bot'),
                                   (str(-(1 << 63)), str(-(1 << 63)))]:
            with self.subTest(target=supplied):
                self.assertEqual(validate_task(draft(target=supplied))['target'], expected)
        rejected = ['example_bot', 'https://t.me/example_bot', 'http://example.com',
                    't.me/+secret', 'telegram.me/example_bot', 'tg://resolve?domain=test',
                    '+invite', '@https://example.com', '//example.com', 'javascript:run()',
                    '0', '-0', str(1 << 63), str(-(1 << 63) - 1), '1.2', '+123',
                    '@123abc', '@bad/name', '@用户', '１２３', '@' + 'a' * 33, 123, True]
        for target in rejected:
            with self.subTest(target=target):
                self.assert_invalid(draft(target=target), 'target')

    def test_schedule_requires_a_sign_task_a_clock_and_an_iana_zone(self):
        for time in ('8:00', '24:00', '12:60', '08:00:00', 8, None):
            self.assert_invalid(draft(schedule={'time': time, 'timezone': 'UTC'}))
        for zone in ('Mars/Nowhere', '/etc/passwd', '../UTC', 1, None):
            self.assert_invalid(draft(schedule={'time': '08:00', 'timezone': zone}))
        self.assertEqual(validate_task(draft(schedule={'time': '08:00', 'timezone': 'Asia/Shanghai'}))['schedule']['time'], '08:00')
        for kind in ('monitor', 'reply'):
            self.assert_invalid(draft(kind=kind, schedule={'time': '08:00', 'timezone': 'UTC'}), 'schedule')
        self.assertIsNone(validate_task(draft(kind='monitor'))['schedule'])

    def test_configuration_size_and_duration_limits(self):
        cases = [
            (draft(name='n' * 81), 'name'),
            (draft(account_id='a' * 81), 'account_id'),
            (draft(steps=[]), 'steps'),
            (draft(steps=[{'type': 'send', 'text': 'x'}] * 21), 'steps'),
            (draft(steps=[{'type': 'wait', 'seconds': 0}]), 'steps'),
            (draft(kind='monitor', steps=[]), 'steps'),
            (draft(kind='reply', reply={'text': 'ok'}), 'steps'),
            (draft(steps=[{'type': 'send', 'text': 'x' * 4097}]), 'steps.0.text'),
            (draft(steps=[{'type': 'click', 'text': 'x' * 121}]), 'steps.0.text'),
            (draft(steps=[{'type': 'wait', 'seconds': 3600.1}, {'type': 'send', 'text': 'x'}]), 'steps.0.seconds'),
            (draft(steps=[{'type': 'wait', 'seconds': 3600}] * 3 + [{'type': 'send', 'text': 'x'}]), 'steps'),
            (draft(reply={'text': 'x' * 4097}), 'reply.text'),
            (draft(reply={'daily_limit': 1001}), 'reply.daily_limit'),
            (draft(reply={'retract_after': 86401}), 'reply.retract_after'),
        ]
        for field in ('include', 'exclude', 'buttons'):
            cases.append((draft(match={field: ['x'] * 41}), f'match.{field}'))
            cases.append((draft(match={field: ['x' * 121]}), f'match.{field}.0'))
        for payload, field in cases:
            with self.subTest(field=field, payload=payload):
                self.assert_invalid(payload, field)

    def test_valid_upper_boundaries_and_immediate_retraction(self):
        result = validate_task(draft(
            name='n' * 80, account_id='a' * 80,
            steps=[{'type': 'wait', 'seconds': 3600}] * 2 + [{'type': 'send', 'text': 'x' * 4096},
                    {'type': 'click', 'text': 'x' * 120}],
            match={field: ['x' * 120] * 40 for field in ('include', 'exclude', 'buttons')},
            reply={'text': 'x' * 4096, 'daily_limit': 1000, 'retract_after': 86400},
        ))
        self.assertEqual(sum(step.get('seconds', 0) for step in result['steps']), 7200)
        result = validate_task(draft(kind='reply', steps=[], reply={'text': '立即撤回', 'retract_after': 0}))
        self.assertEqual(result['reply']['retract_after'], 0)
        self.assertEqual(result['reply']['daily_limit'], 1)
        self.assertEqual(len(validate_task(draft(steps=[{'type': 'send', 'text': 'x'}] * 20))['steps']), 20)

    def test_match_is_pure_and_requires_one_exact_button(self):
        task = validate_task(draft(kind='monitor', match={
            'include': ['领取', '可用'], 'exclude': ['结束'], 'buttons': ['领取'], 'sender': '@Sender',
        }))
        original = copy.deepcopy(task)
        result = match_message(task, '奖励可用', ['领取', '查看'], '@SENDER')
        self.assertTrue(result['matched'])
        self.assertEqual(result['selected_button'], '领取')
        for text, buttons, sender in [('其他内容', ['领取'], '@sender'),
                                      ('领取结束', ['领取'], '@sender'),
                                      ('领取', ['领取'], None),
                                      ('领取', ['立即领取'], '@sender'),
                                      ('领取', ['领取', '领取'], '@sender')]:
            with self.subTest(text=text, buttons=buttons, sender=sender):
                result = match_message(task, text, buttons, sender)
                self.assertFalse(result['matched'])
                self.assertIsNone(result['selected_button'])
                self.assertTrue(result['reasons'])
        self.assertEqual(task, original)
        task['match']['buttons'] = ['领取', '查看']
        self.assertIsNone(match_message(task, '领取', ['领取', '查看'], '@sender')['selected_button'])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'tasks.sqlite3'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.account = self.store.create_account('测试账号', account_id='test-account', session_path='/temporary/test.session')

    def task(self, **changes):
        return self.store.create_task(draft(**changes))

    def new_run(self, task=None, key=None, trigger='manual', event=None):
        task = task or self.task()
        run, created = self.store.reserve_run(task['id'], task['revision'], key or new_id(), trigger, event)
        self.assertTrue(created)
        return run

    def reopen(self):
        self.store.close()
        self.store = Store(self.path)

    @staticmethod
    def race(functions):
        barrier = threading.Barrier(len(functions))

        def invoke(function):
            barrier.wait(timeout=10)
            return function()

        with ThreadPoolExecutor(max_workers=len(functions)) as pool:
            futures = [pool.submit(invoke, function) for function in functions]
            return [future.result(timeout=15) for future in futures]

    def test_schema_pragmas_persistence_and_explicit_transactions(self):
        with self.store._transaction() as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            self.assertEqual(conn.execute('PRAGMA synchronous').fetchone()[0], 2)
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(conn.execute('SELECT version FROM schema_version').fetchone()[0], 2)
            self.assertTrue(conn.in_transaction)
        self.assertFalse(self.store._conn.in_transaction)
        task = self.task()
        self.reopen()
        self.assertEqual(self.store.get_task(task['id']), task)
        self.assertEqual(self.store.schema_version, 2)
        self.store.close()
        self.store.close()
        with self.assertRaises(DomainError):
            self.store.list_tasks()

    def test_unknown_schema_version_is_rejected_without_rewriting_version(self):
        path = Path(self.tmp.name) / 'future.sqlite3'
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        conn.execute('PRAGMA user_version = 99')
        with self.assertRaises(DomainError) as raised:
            Store(path)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 99)

    def test_account_configuration_revision_and_runtime_status_are_separate(self):
        online = self.store.set_account_status(self.account['id'], 'online')
        self.assertEqual(online['revision'], 1)
        renamed = self.store.update_account(self.account['id'], 1, {'name': '新账号名'})
        changed = self.store.update_account(self.account['id'], renamed['revision'], {'enabled': False})
        self.assertEqual((changed['name'], changed['enabled'], changed['status'], changed['revision']),
                         ('新账号名', False, 'online', 3))
        self.assertEqual(changed['session_path'], '/temporary/test.session')
        changed['name'] = 'outside'
        self.assertEqual(self.store.list_accounts()[0]['name'], '新账号名')
        self.assertEqual(self.store.list_accounts()[0]['session_path'], '/temporary/test.session')
        for patch_value in ({'enabled': 0}, {'status': 'online'}, {'name': 'n' * 81}):
            with self.assertRaises(DomainError):
                self.store.update_account(self.account['id'], 3, patch_value)
        with self.assertRaises(DomainError) as raised:
            self.store.update_account(self.account['id'], 1, {'enabled': True})
        self.assertEqual(raised.exception.status, 409)

    def test_task_rejects_missing_accounts_and_deleting_linked_account(self):
        with self.assertRaises(DomainError):
            self.task(account_id='missing')
        self.assertEqual(self.store.list_tasks(), [])
        task = self.task()
        with self.assertRaises(DomainError):
            self.store.update_task(task['id'], 1, {'account_id': 'missing'})
        self.assertEqual(self.store.get_task(task['id']), task)
        with self.assertRaises(DomainError) as raised:
            self.store.delete_account(self.account['id'], 1)
        self.assertEqual(raised.exception.status, 409)

    def test_revisions_reject_stale_writers_deletes_and_run_reservations(self):
        task = self.task()
        updated = self.store.update_task(task['id'], 1, {'name': '新版'})
        self.assertEqual(updated['revision'], 2)
        operations = [lambda: self.store.update_task(task['id'], 1, {'enabled': False}),
                      lambda: self.store.delete_task(task['id'], 1),
                      lambda: self.store.reserve_run(task['id'], 1, 'stale', 'manual')]
        for operation in operations:
            with self.assertRaises(DomainError) as raised:
                operation()
            self.assertEqual(raised.exception.status, 409)
        for revision in (True, False, 0, 1.0, '2', None):
            with self.subTest(revision=revision), self.assertRaises(DomainError):
                self.store.update_task(task['id'], revision, {'enabled': False})
        self.assertEqual(self.store.get_task(task['id']), updated)

    def test_enabled_patch_preserves_all_configuration_and_returns_fresh_objects(self):
        task = self.task(schedule={'time': '08:00', 'timezone': 'Asia/Shanghai'},
                         match={'include': ['hello']}, reply={'text': 'unused', 'daily_limit': 3})
        toggled = self.store.update_task(task['id'], 1, {'enabled': False})
        expected = {**task, 'enabled': False, 'revision': 2, 'updated_at': toggled['updated_at']}
        self.assertEqual(toggled, expected)
        toggled['steps'][0]['text'] = 'changed'
        toggled['match']['include'].append('changed')
        actual = self.store.get_task(task['id'])
        self.assertEqual(actual['steps'], task['steps'])
        self.assertEqual(actual['match'], task['match'])
        self.assertEqual(self.store.update_task(task['id'], 2, {'enabled': False})['revision'], 2)

    def test_reservation_checks_enabled_configuration_but_same_key_is_idempotent(self):
        task = self.task()
        run = self.new_run(task, 'confirmed')
        disabled = self.store.update_task(task['id'], 1, {'enabled': False})
        repeated, created = self.store.reserve_run(task['id'], 1, 'confirmed', 'manual')
        self.assertFalse(created)
        self.assertEqual(repeated, run)
        with self.assertRaises(DomainError):
            self.store.reserve_run(task['id'], disabled['revision'], 'new', 'manual')
        task = self.store.update_task(task['id'], disabled['revision'], {'enabled': True})
        self.store.update_account(self.account['id'], 1, {'enabled': False})
        with self.assertRaises(DomainError):
            self.store.reserve_run(task['id'], task['revision'], 'account-disabled', 'manual')
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_snapshot_and_event_remain_immutable_after_edits_and_return_value_mutation(self):
        task = self.task(kind='monitor')
        event = {'target': task['target'], 'message_id': 42, 'text': 'original', 'buttons': ['领取']}
        run = self.new_run(task, 'event', 'event', event)
        event['buttons'].append('mutated')
        run['event']['text'] = 'mutated'
        run['snapshot']['steps'][0]['text'] = 'mutated'
        self.store.update_task(task['id'], 1, {'name': 'renamed', 'steps': [{'type': 'send', 'text': 'new'}]})
        self.store.update_account(self.account['id'], 1, {'name': 'renamed account'})
        fresh = self.store.get_run(run['id'])
        self.assertEqual(fresh['snapshot']['name'], task['name'])
        self.assertEqual(fresh['snapshot']['steps'], task['steps'])
        self.assertEqual(fresh['event']['buttons'], ['领取'])
        self.assertEqual(fresh['event']['text'], 'original')
        self.assertEqual((fresh['task_revision'], fresh['account_revision']), (1, 1))
        self.assertEqual(fresh['account_name'], '测试账号')
        self.assertEqual(fresh['dedup_key'], 'event')
        self.assertNotIn('revision', fresh['snapshot'])
        self.assertNotIn('id', fresh['snapshot'])

    def test_same_run_key_competition_reserves_exactly_once(self):
        task = self.task()
        results = self.race([lambda: self.store.reserve_run(task['id'], 1, 'one-key', 'manual')] * 12)
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({run['id'] for run, _ in results}), 1)
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_same_key_from_another_task_returns_original_without_new_actions(self):
        first, second = self.task(kind='monitor'), self.task(kind='monitor')
        event = {'target': first['target'], 'message_id': 10}
        run = self.new_run(first, 'shared-event', 'event', event)
        duplicate, created = self.store.reserve_run(second['id'], 1, 'shared-event', 'event', event)
        self.assertFalse(created)
        self.assertEqual(duplicate['id'], run['id'])
        self.assertEqual(duplicate['task_id'], first['id'])
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(self.store.list_actions(run['id']), [])

    def test_event_key_survives_edits_and_is_scoped_to_account_and_original_message(self):
        task = self.task(kind='monitor')
        event = {'target': '@EXAMPLE_BOT', 'message_id': 42, 'text': 'initial'}
        first = self.new_run(task, 'original', 'event', event)
        task = self.store.update_task(task['id'], 1, {'name': 'edited'})
        duplicate, created = self.store.reserve_run(task['id'], 2, 'different-key', 'event', {**event, 'edited': True})
        self.assertFalse(created)
        self.assertEqual(duplicate['id'], first['id'])
        self.new_run(task, 'next-message', 'event', {**event, 'message_id': 43})
        account = self.store.create_account('第二账号')
        other = self.task(kind='monitor', account_id=account['id'])
        isolated = self.new_run(other, 'other-account', 'event', event)
        self.assertNotEqual(isolated['id'], first['id'])
        self.assertEqual(len(self.store.list_runs()), 3)

    def test_event_identity_competition_is_unique_even_for_different_run_keys(self):
        task = self.task(kind='monitor')
        event = {'target': task['target'], 'message_id': 100}
        functions = [lambda key=str(index): self.store.reserve_run(task['id'], 1, key, 'event', event) for index in range(10)]
        results = self.race(functions)
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({run['id'] for run, _ in results}), 1)

    def test_store_does_not_impose_engine_manual_vs_schedule_date_deduplication(self):
        task = self.task(schedule={'time': '08:00', 'timezone': 'UTC'})
        manual = self.new_run(task, 'manual-confirmation', 'manual')
        scheduled = self.new_run(task, 'schedule:2026-12-16:08:00', 'schedule')
        self.assertNotEqual(manual['id'], scheduled['id'])

    def test_terminal_runs_cannot_be_overwritten_but_submitted_can_be_confirmed(self):
        task = self.task()
        for terminal in ('cancelled', 'failed', 'unknown', 'succeeded'):
            with self.subTest(status=terminal):
                run = self.new_run(task)
                running = self.store.set_run_status(run['id'], 'running')
                self.assertIsNotNone(running['started_at'])
                finished = self.store.set_run_status(run['id'], terminal, 'final reason')
                for late_status in ('running', 'submitted', 'succeeded', 'failed'):
                    self.assertEqual(self.store.set_run_status(run['id'], late_status, 'late worker'), finished)
                self.assertIsNotNone(finished['finished_at'])
        run = self.new_run(task)
        submitted = self.store.set_run_status(run['id'], 'submitted', 'RPC returned')
        self.assertEqual(self.store.set_run_status(run['id'], 'unknown', 'late worker'), submitted)
        self.assertEqual(self.store.set_run_status(run['id'], 'succeeded', 'receipt')['status'], 'succeeded')

    def test_action_key_competition_and_terminal_protection(self):
        run = self.new_run()
        results = self.race([lambda: self.store.begin_action(run['id'], 0, 'send')] * 10)
        self.assertEqual(sum(action['created'] for action in results), 1)
        self.assertEqual(len({action['id'] for action in results}), 1)
        action = results[0]
        self.assertEqual(action['status'], 'sending')
        self.assertIsNone(action['finished_at'])
        unknown = self.store.finish_action(action['id'], 'unknown', 'RPC outcome unknown')
        late = self.store.finish_action(action['id'], 'submitted', 'late', message_id=42)
        self.assertEqual(late, unknown)
        self.assertEqual(len(self.store.list_actions(run['id'])), 1)
        with self.assertRaises(DomainError):
            self.store.begin_action(run['id'], 0, 'click')

    def test_begin_action_rechecks_live_revision_account_and_terminal_state(self):
        task = self.task()
        run = self.new_run(task)
        task = self.store.update_task(task['id'], 1, {'enabled': False})
        with self.assertRaises(DomainError):
            self.store.begin_action(run['id'], 0, 'send')
        self.assertEqual(self.store.list_actions(run['id']), [])
        task = self.store.update_task(task['id'], task['revision'], {'enabled': True})
        run = self.new_run(task)
        self.store.update_account(self.account['id'], 1, {'enabled': False})
        with self.assertRaises(DomainError):
            self.store.begin_action(run['id'], 0, 'send')
        self.store.set_run_status(run['id'], 'cancelled')
        with self.assertRaises(DomainError):
            self.store.begin_action(run['id'], 1, 'send')

    def test_confirming_submitted_action_cannot_replace_its_sent_message_id(self):
        run = self.new_run()
        action = self.store.begin_action(run['id'], 0, 'send')
        self.store.finish_action(action['id'], 'submitted', message_id=41)
        with self.assertRaises(DomainError) as raised:
            self.store.finish_action(action['id'], 'succeeded', message_id=999)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.store.list_actions(run['id'])[0]['message_id'], 41)
        confirmed = self.store.finish_action(action['id'], 'succeeded')
        self.assertEqual((confirmed['status'], confirmed['message_id']), ('succeeded', 41))

    def test_intent_insert_failure_rolls_back_and_does_not_poison_connection(self):
        run = self.new_run()
        with self.store._transaction(write=True) as conn:
            conn.execute("CREATE TRIGGER reject_intent BEFORE INSERT ON actions BEGIN SELECT RAISE(ABORT, 'synthetic disk failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.begin_action(run['id'], 0, 'send')
        self.assertEqual(self.store.list_actions(run['id']), [])
        self.assertFalse(self.store._conn.in_transaction)
        with self.store._transaction(write=True) as conn:
            conn.execute('DROP TRIGGER reject_intent')
        self.assertTrue(self.store.begin_action(run['id'], 0, 'send')['created'])

    def test_intent_commit_failure_is_propagated_and_rolled_back(self):
        run = self.new_run()
        original = self.store._conn

        class CommitFailure:
            def __getattr__(self, key):
                return getattr(original, key)

            def commit(self):
                raise sqlite3.OperationalError('synthetic commit failure')

        with patch.object(self.store, '_conn', CommitFailure()):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.begin_action(run['id'], 0, 'send')
        self.assertEqual(self.store.list_actions(run['id']), [])
        self.assertFalse(original.in_transaction)

    def test_recovery_marks_inflight_unknown_and_returns_only_untouched_queued_ids(self):
        task = self.task()
        queued = self.new_run(task, 'queued')
        running = self.new_run(task, 'running')
        self.store.set_run_status(running['id'], 'running')
        sending = self.new_run(task, 'sending')
        action = self.store.begin_action(sending['id'], 0, 'send')
        finished = self.new_run(task, 'finished')
        self.store.set_run_status(finished['id'], 'submitted')
        self.reopen()
        recovered = self.store.recover_runs()
        self.assertEqual(recovered['queued'], [queued['id']])
        self.assertEqual(set(recovered['unknown']), {running['id'], sending['id']})
        self.assertEqual(self.store.get_run(sending['id'])['status'], 'unknown')
        recovered_action = self.store.list_actions(sending['id'])[0]
        self.assertEqual((recovered_action['id'], recovered_action['status']), (action['id'], 'unknown'))
        self.assertIsNotNone(recovered_action['finished_at'])
        self.assertEqual(self.store.get_run(finished['id'])['status'], 'submitted')
        self.assertEqual(self.store.recover_runs()['unknown'], [])
        self.assertEqual(self.store.set_run_status(sending['id'], 'submitted')['status'], 'unknown')

    def test_quota_same_key_competition_is_one_reservation(self):
        task = self.task(kind='reply', steps=[], reply={'text': '收到'})
        reserve = lambda: self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 1, 'one-quota-key')
        self.assertEqual(self.race([reserve] * 12), [True] * 12)
        self.assertFalse(self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 1, 'second'))
        self.reopen()
        self.assertTrue(reserve())
        self.assertFalse(self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 1, 'third'))

    def test_competing_distinct_quota_keys_do_not_exceed_limit(self):
        task = self.task(kind='reply', steps=[], reply={'text': '收到'})
        functions = [lambda key=str(index): self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 3, key)
                     for index in range(15)]
        self.assertEqual(sum(self.race(functions)), 3)
        self.assertTrue(self.store.reserve_quota(task['id'], self.account['id'], '2026-12-17', 1, 'tomorrow'))

    def test_unknown_and_cancelled_runs_keep_quota_and_keys_cannot_change_scope(self):
        task = self.task(kind='reply', steps=[], reply={'text': '收到'})
        for status in ('unknown', 'cancelled'):
            run = self.new_run(task, status)
            self.assertTrue(self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 2, run['id']))
            self.store.set_run_status(run['id'], status)
        self.assertFalse(self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', 2, 'new'))
        with self.assertRaises(DomainError):
            self.store.reserve_quota(task['id'], self.account['id'], '2026-12-17', 2, run['id'])

    def test_finish_action_and_retraction_are_one_atomic_transaction(self):
        run = self.new_run()
        action = self.store.begin_action(run['id'], 0, 'send')
        obligation = dict(account_id=self.account['id'], target=run['target'], message_id=42, due_at='2026-12-16T12:00:00Z')
        with self.store._transaction(write=True) as conn:
            conn.execute("CREATE TRIGGER reject_retraction BEFORE INSERT ON retractions BEGIN SELECT RAISE(ABORT, 'synthetic disk failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finish_action(action['id'], 'submitted', message_id=42, retraction=obligation)
        actual = self.store.list_actions(run['id'])[0]
        self.assertEqual((actual['status'], actual['message_id']), ('sending', None))
        self.assertEqual(self.store.due_retractions('2026-12-17T00:00:00Z'), [])
        with self.store._transaction(write=True) as conn:
            conn.execute('DROP TRIGGER reject_retraction')
        self.store.finish_action(action['id'], 'submitted', message_id=42, retraction=obligation)
        self.store.finish_action(action['id'], 'submitted', message_id=42, retraction=obligation)
        self.reopen()
        self.assertEqual(self.store.list_actions(run['id'])[0]['message_id'], 42)
        self.assertEqual(len(self.store.due_retractions('2026-12-17T00:00:00Z')), 1)

    def test_atomic_retraction_rejects_wrong_account_target_or_message(self):
        run = self.new_run()
        action = self.store.begin_action(run['id'], 0, 'send')
        valid = dict(account_id=self.account['id'], target=run['target'], message_id=42, due_at='2026-12-16T12:00:00Z')
        for changes in ({'account_id': 'another'}, {'target': '@another'}, {'message_id': 43}):
            with self.subTest(changes=changes), self.assertRaises(DomainError):
                self.store.finish_action(action['id'], 'submitted', message_id=42, retraction={**valid, **changes})
            self.assertEqual(self.store.list_actions(run['id'])[0]['status'], 'sending')

    def test_delete_task_keeps_history_and_an_inflight_reply_retraction(self):
        task = self.task()
        run = self.new_run(task, 'kept-key')
        action = self.store.begin_action(run['id'], 0, 'send')
        self.store.delete_task(task['id'], 1)
        self.assertEqual(self.store.list_tasks(), [])
        with self.assertRaises(DomainError) as raised:
            self.store.get_task(task['id'])
        self.assertEqual(raised.exception.status, 404)
        self.store.finish_action(action['id'], 'submitted', message_id=51, retraction={
            'account_id': self.account['id'], 'target': run['target'], 'message_id': 51, 'due_at': '2026-12-16T00:00:00Z',
        })
        self.store.set_run_status(run['id'], 'submitted')
        self.reopen()
        self.assertEqual(self.store.get_run(run['id'])['snapshot']['name'], task['name'])
        self.assertEqual(len(self.store.list_runs(task_id=task['id'])), 1)
        self.assertEqual(self.store.list_actions(run['id'])[0]['message_id'], 51)
        obligations = self.store.due_retractions('2026-12-17T00:00:00Z')
        self.assertEqual(len(obligations), 1)
        repeated, created = self.store.reserve_run(task['id'], 1, 'kept-key', 'manual')
        self.assertFalse(created)
        self.assertEqual(repeated['id'], run['id'])
        with self.assertRaises(DomainError):
            self.store.delete_account(self.account['id'], 1)
        self.store.finish_retraction(obligations[0]['id'], 'done')
        self.store.delete_account(self.account['id'], 1)
        self.assertEqual(self.store.get_run(run['id'])['account_name'], '测试账号')

    def test_retraction_due_times_retry_and_terminal_states(self):
        due = '2026-12-16T08:00:00+08:00'
        item = self.store.add_retraction(self.account['id'], '@Example_Bot', 55, due)
        self.assertEqual(item['due_at'], '2026-12-16T00:00:00.000000Z')
        self.assertEqual(self.store.due_retractions('2026-12-15T23:59:59Z'), [])
        self.assertEqual(self.store.add_retraction(self.account['id'], '@example_bot', 55, due)['id'], item['id'])
        self.assertEqual([value['id'] for value in self.store.due_retractions('2026-12-16T00:00:00Z')], [item['id']])
        self.store.finish_retraction(item['id'], 'deleting')
        self.assertEqual(self.store.due_retractions('2026-12-17T00:00:00Z'), [])
        self.store.finish_retraction(item['id'], 'failed', 'definitive rejection')
        self.assertEqual(self.store.due_retractions('2026-12-17T00:00:00Z')[0]['status'], 'failed')
        done = self.store.finish_retraction(item['id'], 'done')
        self.assertEqual(self.store.finish_retraction(item['id'], 'failed', 'late worker'), done)
        self.assertEqual(self.store.due_retractions('2026-12-17T00:00:00Z'), [])

    def test_recovery_marks_deleting_retractions_unknown_and_never_automatically_retries(self):
        item = self.store.add_retraction(self.account['id'], '@example_bot', 56, '2026-12-16T00:00:00Z')
        self.store.finish_retraction(item['id'], 'deleting')
        self.reopen()
        recovery = self.store.recover_runs()
        self.assertEqual(recovery['retractions_unknown'], [item['id']])
        self.assertEqual(self.store.due_retractions('2026-12-17T00:00:00Z'), [])
        self.assertEqual(self.store.finish_retraction(item['id'], 'pending')['status'], 'unknown')
        self.assertEqual(self.store.recover_runs()['retractions_unknown'], [])

    def test_stable_run_cursor_with_equal_timestamps_and_concurrent_new_insert(self):
        task = self.task()
        with patch('task_manager.store.utcnow', return_value='2026-12-16T00:00:00.000000Z'):
            runs = [self.new_run(task, str(index)) for index in range(6)]
        first = self.store.list_runs(limit=2)
        self.assertEqual([value['id'] for value in first], [runs[5]['id'], runs[4]['id']])
        self.new_run(task, 'newer')
        second = self.store.list_runs(limit=2, before=first[-1]['id'])
        third = self.store.list_runs(limit=2, before=second[-1]['id'])
        self.assertEqual([value['id'] for value in second + third], [value['id'] for value in reversed(runs[:4])])
        self.store.set_run_status(runs[2]['id'], 'failed')
        filtered = self.store.list_runs(task_id=task['id'], status='failed', before=runs[4]['id'])
        self.assertEqual([value['id'] for value in filtered], [runs[2]['id']])
        self.assertTrue(self.store.list_runs(limit=100))
        for kwargs in ({'limit': 101}, {'limit': 0}, {'limit': True}, {'limit': 1.0}, {'before': 'missing'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(DomainError):
                self.store.list_runs(**kwargs)

    def test_latest_runs_by_task_for_1000_tasks_uses_one_select_with_or_without_runs(self):
        tasks = [self.task(name=f'任务 {index}') for index in range(1000)]

        def read_latest_once():
            statements = []
            with self.store._lock:
                self.store._conn.set_trace_callback(statements.append)
                try:
                    result = self.store.latest_runs_by_task()
                finally:
                    self.store._conn.set_trace_callback(None)
            selects = [sql for sql in statements if sql.lstrip().upper().startswith('SELECT')]
            self.assertEqual(len(selects), 1, statements)
            return result

        self.assertEqual(read_latest_once(), {})
        with_runs = tasks[::2]
        with patch('task_manager.store.utcnow', return_value='2026-12-16T00:00:00.000000Z'):
            for task in with_runs:
                self.new_run(task)
            latest = {task['id']: self.new_run(task) for task in reversed(with_runs)}
        actual = read_latest_once()
        self.assertEqual(len(actual), 500)
        self.assertEqual(actual, latest)
        for task in tasks[1::2]:
            self.assertIsNone(actual.get(task['id']))
        first_id = with_runs[0]['id']
        actual[first_id]['snapshot']['steps'][0]['text'] = 'outside mutation'
        actual[first_id]['reason'] = 'outside mutation'
        self.assertEqual(self.store.get_run(latest[first_id]['id']), latest[first_id])

    def test_stats_does_not_claim_rpc_submission_is_business_success(self):
        self.store.set_account_status(self.account['id'], 'online')
        task = self.task()
        self.task(enabled=False)
        for status in ('submitted', 'succeeded', 'failed', 'unknown', 'cancelled'):
            run = self.new_run(task, status)
            self.store.set_run_status(run['id'], status)
        self.assertEqual(self.store.stats('2000-01-01T00:00:00Z'), {
            'total_tasks': 2, 'enabled_tasks': 1, 'online_accounts': 1,
            'today_runs': 5, 'success_runs': 1, 'attention_runs': 2,
        })

    def test_non_task_numeric_and_timestamp_inputs_are_strict(self):
        task = self.task()
        run = self.new_run(task)
        for value in (True, 0.0, -1, float('nan'), float('inf')):
            with self.subTest(step=value), self.assertRaises(DomainError):
                self.store.begin_action(run['id'], value, 'send')
        for value in (True, 0, 1.0, float('nan')):
            with self.subTest(limit=value), self.assertRaises(DomainError):
                self.store.reserve_quota(task['id'], self.account['id'], '2026-12-16', value, 'quota')
        for value in ('2026-12-16T00:00:00', 'not-time', True):
            with self.subTest(due_at=value), self.assertRaises(DomainError):
                self.store.add_retraction(self.account['id'], '@example_bot', 1, value)
        with self.assertRaises(DomainError):
            self.store.add_retraction(self.account['id'], '@example_bot', True, '2026-12-16T00:00:00Z')
        with self.assertRaises(DomainError):
            self.store.reserve_run(task['id'], 1, 'nan-event', 'event', {'message_id': 1, 'value': float('nan')})


if __name__ == '__main__':
    unittest.main()
