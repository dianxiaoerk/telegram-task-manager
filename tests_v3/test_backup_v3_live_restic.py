from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import backup_v3_live_restic
from task_manager.backup import verify_snapshot
from task_manager.store import Store


class ResticLiveBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.data_dir = self.root / 'data'
        self.data_dir.mkdir()
        self.store = Store(self.data_dir / 'app.sqlite3', mode='live')
        self.state_dir = self.root / 'state'
        self.env = patch.dict(os.environ, {
            'RESTIC_REPOSITORY': 's3:https://fixture.r2.cloudflarestorage.com/backups/abc1-phoenix',
            'RESTIC_PASSWORD': 'test-password',
            'AWS_ACCESS_KEY_ID': 'test-access-key',
            'AWS_SECRET_ACCESS_KEY': 'test-secret-key',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.store.close)

    def test_thaws_before_upload_and_scopes_retention_to_live_path(self):
        commands = []
        bound = self.data_dir / 'sessions' / 'qr-bound' / 'login.session'
        bound.parent.mkdir(parents=True)
        pending = self.data_dir / 'sessions' / 'qr-pending' / 'login.session'
        pending.parent.mkdir()
        pending.write_bytes(b'pending')
        session = sqlite3.connect(bound)
        self.addCleanup(session.close)
        session.execute('PRAGMA journal_mode=WAL')
        session.execute('CREATE TABLE sessions (auth_key BLOB)')
        session.execute('INSERT INTO sessions VALUES (?)', (b'fixture',))
        session.commit()
        self.store.create_account('合成账号', account_id='tg_123', mode='live', session_path=str(bound))
        snapshot = self.state_dir / 'snapshot'

        def runner(command, **kwargs):
            commands.append(command)
            stdout = ''
            if 'snapshots' in command:
                stdout = json.dumps([dict(id='snapshot-1', paths=[str(snapshot)], tags=['tgm-v3.0.0'])])
            if 'backup' in command:
                self.assertIn('tgm-v3.0.0', command)
                self.assertEqual(commands[-2][1:], ['thaw', 'tgm-v3-live.service'])
                self.assertEqual(command[-1], str(snapshot))
                manifest = verify_snapshot(snapshot)
                self.assertEqual({entry['path'] for entry in manifest['files']},
                                 {'app.sqlite3', 'sessions/qr-bound/login.session'})
                restored = snapshot / bound.relative_to(self.data_dir)
                with closing(sqlite3.connect(restored)) as db:
                    self.assertEqual(db.execute('SELECT auth_key FROM sessions').fetchone(), (b'fixture',))
                stdout = json.dumps({'message_type': 'summary', 'snapshot_id': 'snapshot-1'}) + '\n'
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')

        result = backup_v3_live_restic.backup(
            runner=runner, data_dir=self.data_dir, state_dir=self.state_dir, tag='tgm-v3.0.0')

        self.assertEqual(result, {'snapshot_id': 'snapshot-1', 'host': 'oci-phoenix-arm', 'tag': 'tgm-v3-live'})
        systemctl_operations = [command[1] for command in commands
                                if command[0] == '/usr/bin/systemctl']
        self.assertEqual(systemctl_operations, ['is-active', 'freeze', 'thaw'])
        self.assertEqual(commands[-1][3:], ['forget', '--host', 'oci-phoenix-arm', '--tag', 'tgm-v3-live',
                                           '--path', str(snapshot), '--keep-daily', '7', '--keep-weekly', '4',
                                           '--keep-monthly', '6'])
        self.assertFalse(snapshot.exists())
        self.assertTrue(pending.exists())


    def test_offline_requires_instance_lock_and_readback_before_forget(self):
        commands = []

        def runner(command, **kwargs):
            commands.append(command)
            stdout = json.dumps(dict(message_type='summary', snapshot_id='abc')) if 'backup' in command else '[]'
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')

        with self.assertRaisesRegex(RuntimeError, 'readback'):
            backup_v3_live_restic.backup(runner=runner, data_dir=self.data_dir,
                                         state_dir=self.state_dir, offline=True)
        self.assertEqual([c[3] for c in commands], ['backup', 'snapshots'])
        with backup_v3_live_restic._instance_lock(self.data_dir):
            with self.assertRaisesRegex(ValueError, '实例锁'):
                backup_v3_live_restic.backup(runner=runner, data_dir=self.data_dir,
                                             state_dir=self.state_dir, offline=True)
        self.assertEqual(len(commands), 2)

    def test_thaws_if_local_copy_fails(self):
        commands = []
        with patch.object(backup_v3_live_restic.shutil, 'copytree', side_effect=OSError('full')):
            with self.assertRaisesRegex(OSError, 'full'):
                backup_v3_live_restic.backup(
                    runner=lambda command, **kwargs: commands.append(command),
                    data_dir=self.data_dir, state_dir=self.state_dir)
        self.assertEqual([command[1] for command in commands], ['is-active', 'freeze', 'thaw'])

    def test_missing_bound_session_blocks_upload_and_retention(self):
        self.store.create_account('缺少会话', account_id='tg_456', mode='live')
        commands = []
        with self.assertRaises(ValueError):
            backup_v3_live_restic.backup(
                runner=lambda command, **kwargs: commands.append(command),
                data_dir=self.data_dir, state_dir=self.state_dir)
        self.assertEqual([command[1] for command in commands], ['is-active', 'freeze', 'thaw'])

    def test_failed_upload_cleans_private_copy_and_skips_retention(self):
        commands = []

        def runner(command, **kwargs):
            commands.append(command)
            if 'backup' in command:
                raise subprocess.CalledProcessError(2, command, stderr='private repository detail')
            return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

        with self.assertRaisesRegex(RuntimeError, 'exit status 2') as error:
            backup_v3_live_restic.backup(
                runner=runner, data_dir=self.data_dir, state_dir=self.state_dir)

        self.assertNotIn('private repository detail', str(error.exception))
        self.assertEqual(commands[-2][1:], ['thaw', 'tgm-v3-live.service'])
        self.assertFalse((self.state_dir / 'snapshot').exists())
        self.assertFalse(any('forget' in command for command in commands))

    def test_rejects_other_repository_without_freezing_service(self):
        for repository in ('s3:https://fixture.r2.cloudflarestorage.com/backups/another-repo',
                           's3:https://r2.example/abc1-phoenix'):
            with self.subTest(repository=repository), patch.dict(os.environ, {'RESTIC_REPOSITORY': repository}):
                commands = []
                with self.assertRaisesRegex(ValueError, 'approved ABC1 R2 repository'):
                    backup_v3_live_restic.backup(
                        runner=lambda command, **kwargs: commands.append(command),
                        data_dir=self.data_dir, state_dir=self.state_dir)
                self.assertEqual(commands, [])


if __name__ == '__main__':
    unittest.main()
