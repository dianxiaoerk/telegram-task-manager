import json
import os
import tempfile
import unittest
from pathlib import Path

from task_manager.backup import BackupError, create_snapshot, restore_snapshot, verify_snapshot
from task_manager.store import Store


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        self.source.mkdir(mode=0o700)
        store = Store(self.source / 'app.sqlite3')
        account = store.create_account('备份账号')
        store.create_task(dict(name='备份任务', kind='sign', account_id=account['id'], target='@backup_bot',
                               steps=[{'type': 'send', 'text': '/checkin'}]))
        store.close()
        sessions = self.source / 'sessions' / 'nested'
        sessions.mkdir(mode=0o700, parents=True)
        (sessions / 'account.session').write_bytes(b'synthetic session bytes')

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_contains_consistent_database_manifest_and_sessions(self):
        snapshot = self.root / 'snapshot'
        manifest = create_snapshot(self.source, snapshot)
        self.assertEqual(manifest['format_version'], 1)
        self.assertEqual({entry['path'] for entry in manifest['files']},
                         {'app.sqlite3', 'sessions/nested/account.session'})
        self.assertEqual(verify_snapshot(snapshot), manifest)
        self.assertFalse((snapshot / '.instance.lock').exists())

    def test_restore_rebuilds_data_into_new_directory(self):
        snapshot = self.root / 'snapshot'
        create_snapshot(self.source, snapshot)
        restored = self.root / 'restored'
        manifest = restore_snapshot(snapshot, restored)
        self.assertEqual(manifest['schema_version'], 1)
        self.assertEqual((restored / 'sessions/nested/account.session').read_bytes(), b'synthetic session bytes')
        store = Store(restored / 'app.sqlite3')
        try:
            self.assertEqual([task['name'] for task in store.list_tasks()], ['备份任务'])
        finally:
            store.close()

    def test_snapshot_rejects_tampering_and_restore_does_not_overwrite(self):
        snapshot = self.root / 'snapshot'
        create_snapshot(self.source, snapshot)
        (snapshot / 'sessions/nested/account.session').write_bytes(b'tampered')
        with self.assertRaises(BackupError):
            verify_snapshot(snapshot)
        target = self.root / 'existing'
        target.mkdir()
        with self.assertRaises(BackupError):
            restore_snapshot(snapshot, target)

    def test_snapshot_rejects_destination_inside_source(self):
        with self.assertRaises(BackupError):
            create_snapshot(self.source, self.source / 'nested-snapshot')

    def test_snapshot_rejects_session_symlink(self):
        link = self.source / 'sessions' / 'link.session'
        try:
            os.symlink(self.source / 'sessions/nested/account.session', link)
        except OSError:
            self.skipTest('当前环境不支持创建符号链接')
        with self.assertRaises(BackupError):
            create_snapshot(self.source, self.root / 'snapshot')

    def test_manifest_is_json_without_source_path_or_session_content(self):
        snapshot = self.root / 'snapshot'
        create_snapshot(self.source, snapshot)
        manifest = json.loads((snapshot / 'manifest.json').read_text())
        text = json.dumps(manifest, ensure_ascii=False)
        self.assertNotIn(str(self.source), text)
        self.assertNotIn('synthetic session bytes', text)


if __name__ == '__main__':
    unittest.main()
