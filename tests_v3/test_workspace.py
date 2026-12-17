"""V3 must never recover or migrate a different workspace by mistake."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from task_manager.config import Settings
from task_manager.gateway import FakeGateway
from task_manager.models import DomainError
from task_manager.runtime import Runtime
from task_manager.store import Store


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'app.sqlite3'

    def workspace(self, mode):
        runtime = Runtime(Settings(mode=mode, data_dir=self.root, seed_demo=False), FakeGateway(0))
        self.addAsyncCleanup(runtime.close)
        return runtime

    async def test_wrong_mode_cannot_consume_work_or_change_account_status(self):
        with closing(Store(self.path)) as store:
            account = store.create_account('正式', mode='live', account_id='tg_123')
            task = store.create_task(dict(name='待执行', kind='sign', target='777', account_id=account['id'],
                                          steps=[{'type': 'send', 'text': '/checkin'}]))
            run, _ = store.reserve_run(task['id'], 1, 'once', 'manual')
            store.add_retraction(account['id'], '777', 22, '2000-01-01T00:00:00Z')
        demo = self.workspace('demo')
        with self.assertRaises(DomainError):
            await demo.start()
        self.assertFalse(demo.gateway.calls)
        with closing(Store(self.path)) as store:
            self.assertEqual(store.get_account(account['id']), account)
            self.assertEqual(store.get_run(run['id'])['status'], 'queued')
            self.assertEqual(len(store.due_retractions('2020-01-01T00:00:00Z')), 1)

    async def test_empty_workspace_keeps_mode_after_last_account_is_deleted(self):
        demo = self.workspace('demo')
        await demo.start()
        account = demo.store.create_account('测试')
        demo.store.delete_account(account['id'], account['revision'])
        await demo.close()
        with self.assertRaises(DomainError):
            await self.workspace('live').start()
        # A rejected startup must release the instance lock.
        await self.workspace('demo').start()

    def test_mixed_account_modes_rejected_at_write(self):
        with closing(Store(self.path)) as store:
            store.create_account('正式', mode='live')
            with self.assertRaises(DomainError):
                store.create_account('演示', mode='demo')
            self.assertEqual(len(store.list_accounts()), 1)

    def test_deleted_account_id_cannot_give_a_stale_request_a_fresh_revision(self):
        with closing(Store(self.path)) as store:
            first = store.create_account('原绑定', mode='live', account_id='tg_123')
            first = store.update_account(first['id'], 1, {'name': '原绑定改名'})
            self.assertEqual(first['revision'], 2)
            store.delete_account(first['id'], 2)
        with closing(Store(self.path)) as store:
            replacement = store.create_account('重新登录', mode='live', account_id='tg_123')
            self.assertEqual(replacement['revision'], 3)
            for stale in (1, 2):
                with self.subTest(stale=stale):
                    with self.assertRaises(DomainError):
                        store.delete_account(replacement['id'], stale)
                    with self.assertRaises(DomainError):
                        store.update_account(replacement['id'], stale, {'enabled': False})
            self.assertEqual(store.get_account(replacement['id']), replacement)

    def test_incomplete_existing_schema_never_becomes_a_fresh_ledger(self):
        for damage in ('DROP TABLE quotas', 'DELETE FROM schema_version', 'PRAGMA user_version=0',
                       'ALTER TABLE actions RENAME COLUMN message_id TO lost'):
            with self.subTest(damage=damage):
                path = self.root / (damage.split()[0] + '.sqlite3')
                Store(path).close()
                with closing(sqlite3.connect(path, isolation_level=None)) as conn:
                    conn.execute(damage)
                    self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                    before = list(conn.iterdump())
                    with self.assertRaises(DomainError):
                        Store(path).close()
                    self.assertEqual(list(conn.iterdump()), before)

    def test_truncated_database_is_not_an_empty_new_workspace(self):
        self.path.touch()
        with self.assertRaises(DomainError):
            Store(self.path).close()
        self.assertEqual(self.path.stat().st_size, 0)

    def make_v1(self):
        with closing(Store(self.path)) as store:
            account = store.create_account('演示', account_id='one')
            task = store.create_task(dict(name='签到', kind='sign', target='777', account_id='one',
                                          steps=[{'type': 'send', 'text': '/checkin'}]))
            store.reserve_run(task['id'], 1, 'test-key', 'manual')
            store.add_retraction(account['id'], '777', 88, '2026-12-01T00:00:00Z')
        with closing(sqlite3.connect(self.path, isolation_level=None)) as conn:
            conn.executescript('''DROP TABLE IF EXISTS workspace;
                DROP TABLE IF EXISTS task_creations;
                DROP TABLE IF EXISTS account_revisions;
                DROP INDEX IF EXISTS runs_account_status;
                UPDATE schema_version SET version = 1;
                PRAGMA user_version = 1;''')
        return task

    def test_migration_preserves_previous_reservations_and_binds_mode(self):
        task = self.make_v1()
        with closing(Store(self.path)) as store:
            self.assertEqual(store.schema_version, 2)
            self.assertEqual(store.get_task(task['id']), task)
            self.assertFalse(store.reserve_run(task['id'], 1, 'test-key', 'manual')[1])
            self.assertGreater(store.next_demo_message_id(), 88)
            with self.assertRaises(DomainError):
                store.create_account('正式', mode='live')

    async def test_wrong_mode_or_mixed_v1_is_rejected_before_migration(self):
        self.make_v1()
        with self.assertRaises(DomainError):
            await self.workspace('live').start()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as conn:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 1)
            conn.execute("""INSERT INTO accounts SELECT 'two', name, username, enabled, status, revision,
                         created_at, updated_at, 'live', NULL FROM accounts""")
        with self.assertRaises(DomainError):
            await self.workspace('demo').start()
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_task_creation_replay_survives_restart_and_deletion_does_not_resurrect_task(self):
        with closing(Store(self.path)) as store:
            store.create_account('演示', account_id='one')
            draft = dict(name='签到', kind='sign', target='777', account_id='one',
                         steps=[{'type': 'send', 'text': '/checkin'}])
            request = ('create-01', 'a' * 64)
            task = store.create_task(draft, request=request)
        with closing(Store(self.path)) as store:
            self.assertEqual(store.create_task(draft, request=request), task)
            self.assertEqual(len(store.list_tasks()), 1)
            with self.assertRaises(DomainError):
                store.create_task({**draft, 'name': '不同任务'}, request=('create-01', 'b' * 64))
            store.delete_task(task['id'], 1)
            with self.assertRaises(DomainError):
                store.create_task(draft, request=request)
            self.assertEqual(store.list_tasks(), [])

    def test_delete_account_waits_for_pending_reply_receipt(self):
        with closing(Store(self.path)) as store:
            account = store.create_account('测试')
            task = store.create_task(dict(name='回复', kind='reply', account_id=account['id'], target='777',
                                          match={'include': ['资料']}, reply={'text': '查看置顶', 'retract_after': 5}))
            run, _ = store.reserve_run(task['id'], 1, 'm1', 'event', {'message_id': 41})
            store.set_run_status(run['id'], 'running')
            action = store.begin_action(run['id'], 0, 'send')
            store.delete_task(task['id'], 1)
            with self.assertRaises(DomainError):
                store.delete_account(account['id'], 1)
            receipt = dict(account_id=account['id'], target='777', message_id=42, due_at='2026-12-01T00:00:00Z')
            store.finish_action(action['id'], 'submitted', message_id=42, retraction=receipt)
            store.set_run_status(run['id'], 'cancelled')
            self.assertEqual(store.due_retractions('2026-12-02T00:00:00Z')[0]['message_id'], 42)
