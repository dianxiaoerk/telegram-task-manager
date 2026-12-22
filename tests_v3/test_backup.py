import fcntl
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import backup_v3
from task_manager import backup
from task_manager.accounts.sessions import resolve_session
from task_manager.backup import BackupError, create_snapshot, restore_snapshot, verify_snapshot
from task_manager.store import Store


def update_entry(manifest, root, relative):
    data = (root / relative).read_bytes()
    entry = next(e for e in manifest['files'] if e['path'] == relative)
    entry.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
    (root / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        self.snapshot = self.root / 'snapshot'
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
        self.assertEqual(manifest['schema_version'], Store.schema_version)
        self.assertEqual({entry['path'] for entry in manifest['files']},
                         {'app.sqlite3', 'sessions/nested/account.session'})
        self.assertEqual(verify_snapshot(snapshot), manifest)
        self.assertFalse((snapshot / '.instance.lock').exists())

    def test_snapshot_and_restore_keep_all_files_private(self):
        restored = self.root / 'restored'
        create_snapshot(self.source, self.snapshot)
        restore_snapshot(self.snapshot, restored)
        for root in (self.snapshot, restored):
            for item in (root, *root.rglob('*')):
                with self.subTest(item=item.relative_to(self.root)):
                    self.assertEqual(item.stat().st_mode & 0o077, 0)

    def test_restore_rebuilds_data_into_new_directory(self):
        snapshot = self.root / 'snapshot'
        create_snapshot(self.source, snapshot)
        restored = self.root / 'restored'
        manifest = restore_snapshot(snapshot, restored)
        self.assertEqual(manifest['schema_version'], Store.schema_version)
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

    def test_rejects_invalid_database_even_with_matching_hashes_before_publication(self):
        for index, damage in enumerate((
            'empty', 'PRAGMA user_version=0', 'PRAGMA user_version=999',
            'DELETE FROM schema_version', 'DROP TABLE quotas',
            "UPDATE tasks SET account_id='missing'",
        )):
            with self.subTest(damage=damage):
                snapshot = self.root / f'bad-{index}'
                manifest = create_snapshot(self.source, snapshot)
                database = snapshot / 'app.sqlite3'
                if damage == 'empty':
                    database.write_bytes(b'')
                else:
                    with closing(sqlite3.connect(database, isolation_level=None)) as conn:
                        conn.execute('PRAGMA foreign_keys=OFF')
                        conn.execute(damage)
                        self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                update_entry(manifest, snapshot, 'app.sqlite3')
                for operation in (verify_snapshot, restore_snapshot, create_snapshot):
                    target = self.root / f'{operation.__name__}-{index}'
                    with self.subTest(operation=operation.__name__):
                        with self.assertRaises(BackupError):
                            if operation is verify_snapshot:
                                operation(snapshot)
                            else:
                                operation(snapshot, target)
                        self.assertFalse(target.exists())

    def test_snapshot_preserves_migratable_v1_without_upgrading_it(self):
        with closing(sqlite3.connect(self.source / 'app.sqlite3')) as conn:
            conn.executescript('''DROP TABLE IF EXISTS workspace;
                DROP TABLE IF EXISTS task_creations;
                DROP TABLE IF EXISTS account_revisions;
                DROP INDEX IF EXISTS runs_account_status;
                PRAGMA user_version=1;
                UPDATE schema_version SET version=1;''')
        manifest = create_snapshot(self.source, self.snapshot)
        self.assertEqual(manifest['schema_version'], 1)
        restored = self.root / 'restored'
        self.assertEqual(restore_snapshot(self.snapshot, restored), manifest)
        for root in (self.source, self.snapshot, restored):
            with closing(sqlite3.connect((root / 'app.sqlite3').as_uri() + '?immutable=1', uri=True)) as conn:
                self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_offline_snapshot_includes_committed_wal_pages_and_verify_has_no_side_effects(self):
        with closing(sqlite3.connect(self.source / 'app.sqlite3', isolation_level=None)) as conn:
            conn.execute("UPDATE accounts SET name='committed in WAL'")
            self.assertGreater((self.source / 'app.sqlite3-wal').stat().st_size, 0)
            create_snapshot(self.source, self.snapshot)
        database = self.snapshot / 'app.sqlite3'
        before = {item.name: item.stat().st_mtime_ns for item in self.snapshot.iterdir()}
        verify_snapshot(self.snapshot)
        self.assertEqual({item.name: item.stat().st_mtime_ns for item in self.snapshot.iterdir()}, before)
        with closing(sqlite3.connect(database.as_uri() + '?immutable=1', uri=True)) as conn:
            self.assertEqual(conn.execute('SELECT name FROM accounts').fetchone()[0], 'committed in WAL')

    def test_live_sessions_must_resolve_in_the_snapshot_including_original_absolute_qr_paths(self):
        live = self.root / 'live'
        live.mkdir()
        session = live / 'sessions/qr-a12/login.session'
        session.parent.mkdir(parents=True)
        session.write_bytes(b'synthetic qr')
        with closing(Store(live / 'app.sqlite3')) as store:
            account = store.create_account('扫码', mode='live', account_id='tg_1', session_path=str(session))
            store.create_account('绑定', mode='live', account_id='tg_2')
        for missing in (True, False):
            with self.subTest(missing=missing):
                target = self.root / f'invalid-{missing}'
                if not missing:
                    (live / 'sessions/tg_2.session').touch()
                with self.assertRaises(BackupError):
                    create_snapshot(live, target)
                self.assertFalse(target.exists())
        (live / 'sessions/tg_2.session').write_bytes(b'synthetic default')
        manifest = create_snapshot(live, self.snapshot)
        restored = self.root / 'restored'
        restore_snapshot(self.snapshot, restored)
        self.assertEqual(resolve_session(restored / 'sessions', account),
                         restored / 'sessions/qr-a12/login.session')
        relative = session.relative_to(live).as_posix()
        (self.snapshot / relative).unlink()
        manifest['files'] = [e for e in manifest['files'] if e['path'] != relative]
        (self.snapshot / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaises(BackupError):
            verify_snapshot(self.snapshot)
        self.assertEqual(session.read_bytes(), b'synthetic qr')

    def test_rejects_unsafe_live_binding_even_when_file_exists(self):
        live = self.root / 'live'
        live.mkdir()
        path = self.root / 'outside.session'
        path.write_bytes(b'outside')
        with closing(Store(live / 'app.sqlite3')) as store:
            store.create_account('扫码', mode='live', session_path=str(path))
        with self.assertRaises(BackupError):
            create_snapshot(live, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_runtime_lock_excludes_snapshot_and_cli_explains_shutdown(self):
        with (self.source / '.instance.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stderr(errors), redirect_stdout(output):
                status = backup_v3.main(['snapshot', str(self.source), str(self.snapshot)])
            self.assertEqual(status, 1)
            self.assertIn('停止', errors.getvalue())
            self.assertFalse(output.getvalue())
            self.assertFalse(self.snapshot.exists())
        create_snapshot(self.source, self.snapshot)

    def test_instance_lock_is_held_while_copying_sessions_and_released_after_failure(self):
        lock = self.source / '.instance.lock'
        lock.touch()

        def interrupt(*args):
            with lock.open('a+') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise BackupError('copy failed')

        with patch.object(backup, '_copy_session_files', side_effect=interrupt):
            with self.assertRaisesRegex(BackupError, 'copy failed'):
                create_snapshot(self.source, self.snapshot)
        self.assertFalse(self.snapshot.exists())
        self.assertFalse(list(self.root.glob('.snapshot.tmp-*')))
        with lock.open('a+') as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lock_and_sessions_root_must_not_be_dangling_symlinks(self):
        for name in ('.instance.lock', 'sessions'):
            with self.subTest(name=name):
                link = self.source / name
                if link.is_dir():
                    link.rename(self.source / 'unused')
                link.symlink_to(self.root / 'missing')
                with self.assertRaises(BackupError):
                    create_snapshot(self.source, self.root / f'bad-{name}')
                self.assertFalse((self.root / 'missing').exists())
                link.unlink()

    def test_replacing_the_instance_lock_mid_copy_invalidates_the_snapshot(self):
        copy = backup._copy_session_files
        lock = self.source / '.instance.lock'
        lock.touch()

        def swap_lock(*args):
            lock.rename(self.root / 'old-lock')
            lock.touch()
            return copy(*args)

        with patch.object(backup, '_copy_session_files', side_effect=swap_lock):
            with self.assertRaises(BackupError):
                create_snapshot(self.source, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_unreadable_directory_is_not_silently_skipped_during_copy_or_verify(self):
        create_snapshot(self.source, self.snapshot)
        hidden = self.snapshot / 'sessions/unreadable'
        hidden.mkdir()
        (hidden / 'extra').write_bytes(b'extra')
        scandir = os.scandir

        def deny(path):
            if os.path.samestat(os.stat(path), denied.stat()):
                raise PermissionError('directory not readable')
            return scandir(path)

        denied = self.source / 'sessions/nested'
        target = self.root / 'incomplete'
        with patch('os.scandir', side_effect=deny):
            with self.assertRaises(BackupError):
                create_snapshot(self.source, target)
            self.assertFalse(target.exists())
            denied = hidden
            with self.assertRaises(BackupError):
                verify_snapshot(self.snapshot)

    def test_restore_rejects_nested_paths_before_creating_any_directories(self):
        create_snapshot(self.source, self.snapshot)
        alias = self.root / 'alias'
        alias.symlink_to(self.snapshot, target_is_directory=True)
        roots = [self.snapshot, alias]
        if (self.root / 'SNAPSHOT').exists():
            roots.append(self.root / 'SNAPSHOT')
        for root in roots:
            with self.subTest(root=root):
                with self.assertRaises(BackupError):
                    restore_snapshot(self.snapshot, root / 'new/restored')
                self.assertFalse((self.snapshot / 'new').exists())
                verify_snapshot(self.snapshot)

    def test_restore_never_replaces_existing_directory_or_follows_dangling_destination(self):
        create_snapshot(self.source, self.snapshot)
        target = self.root / 'exists'
        target.mkdir()
        link = self.root / 'dangling'
        link.symlink_to(self.root / 'outside')
        for path in (target, link, link / 'nested'):
            with self.subTest(path=path):
                with self.assertRaises(BackupError):
                    restore_snapshot(self.snapshot, path)
                self.assertFalse((self.root / 'outside').exists())

    def test_late_destination_collision_does_not_replace_an_empty_directory(self):
        create_snapshot(self.source, self.snapshot)
        target = self.root / 'restored'
        sync_directory = backup._fsync_directory

        def race(path):
            if path.parent == self.root.resolve() and not target.exists():
                target.mkdir()
            sync_directory(path)

        with patch.object(backup, '_fsync_directory', side_effect=race):
            with self.assertRaises(BackupError):
                restore_snapshot(self.snapshot, target)
        self.assertEqual(list(target.iterdir()), [])

    def test_empty_session_and_nonregular_file_are_not_published(self):
        empty = self.source / 'sessions/empty.session'
        empty.touch()
        with self.assertRaises(BackupError):
            create_snapshot(self.source, self.snapshot)
        self.assertFalse(self.snapshot.exists())
        empty.unlink()
        os.mkfifo(empty)
        with self.assertRaises(BackupError):
            create_snapshot(self.source, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_cli_reports_unusable_parent_without_traceback(self):
        target = self.root / 'file'
        target.write_bytes(b'keep')
        errors = io.StringIO()
        with redirect_stderr(errors):
            result = backup_v3.main(['snapshot', str(self.source), str(target / 'child')])
        self.assertEqual(result, 1)
        self.assertNotIn('Traceback', errors.getvalue())
        self.assertEqual(target.read_bytes(), b'keep')

    def test_restore_rechecks_verified_bytes_and_parents_before_publication(self):
        load = backup.load_verified_snapshot
        for change in ('content', 'manifest', 'parent symlink'):
            with self.subTest(change=change):
                snapshot = self.root / change
                manifest = create_snapshot(self.source, snapshot)
                relative = 'sessions/nested/account.session'
                target = self.root / f'restored-{change}'

                def replace_after_verification(path):
                    result = load(path)
                    if Path(path).samefile(snapshot):
                        if change == 'content':
                            (snapshot / relative).write_bytes(b'altered')
                            update_entry(manifest, snapshot, relative)
                        elif change == 'manifest':
                            with (snapshot / 'manifest.json').open('ab') as stream:
                                stream.write(b' ')
                        else:
                            (snapshot / 'sessions').rename(self.root / 'moved')
                            (snapshot / 'sessions').symlink_to(self.source / 'sessions', target_is_directory=True)
                    return result

                with patch.object(backup, 'load_verified_snapshot', side_effect=replace_after_verification):
                    with self.assertRaises(BackupError):
                        restore_snapshot(snapshot, target)
                self.assertFalse(target.exists())

    def test_restore_stops_if_source_changes_after_copying_the_database(self):
        create_snapshot(self.source, self.snapshot)
        target = self.root / 'restored'
        copy = backup._copy_file

        def change_after_copy(source, destination, relative):
            copy(source, destination, relative)
            if relative == Path('app.sqlite3'):
                (source / relative).write_bytes(b'changed')

        with patch.object(backup, '_copy_file', side_effect=change_after_copy):
            with self.assertRaises(BackupError):
                restore_snapshot(self.snapshot, target)
        self.assertFalse(target.exists())

    def test_swapped_staging_parent_cannot_redirect_session_writes(self):
        create_snapshot(self.source, self.snapshot)
        target = self.root / 'restored'
        outside = self.root / 'outside'
        outside.mkdir()
        copy = backup._copy_file

        def redirect_session(source, destination, relative):
            if relative.parts[0] == 'sessions':
                (destination / 'sessions').symlink_to(outside, target_is_directory=True)
            copy(source, destination, relative)

        with patch.object(backup, '_copy_file', side_effect=redirect_session):
            with self.assertRaises(BackupError):
                restore_snapshot(self.snapshot, target)
        self.assertFalse(target.exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_manifest_requires_unambiguous_metadata_and_canonical_paths(self):
        manifest = create_snapshot(self.source, self.snapshot)
        path = self.snapshot / 'manifest.json'
        for change in ({'format_version': True}, {'format_version': 1.0}, {'schema_version': True},
                       {'schema_version': 999}, {'schema_version': None}, {'created_at': 'bad'},
                       {'extra': 'unexpected'}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**manifest, **change}))
                with self.assertRaises(BackupError):
                    verify_snapshot(self.snapshot)
        raw = json.dumps(manifest)
        path.write_text('{"format_version":1,' + raw[1:])
        with self.assertRaises(BackupError):
            verify_snapshot(self.snapshot)
        for name in ('.', '../escape', 'sessions/../escape', 'sessions', 'sessions//name', 'sessions/./name',
                     'sessions/evil\\name', 'sessions/x\x00', 'app.sqlite3/child'):
            with self.subTest(name=name):
                manifest['files'][-1]['path'] = name
                path.write_text(json.dumps(manifest))
                with self.assertRaises(BackupError):
                    verify_snapshot(self.snapshot)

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


class BackupCliTests(unittest.TestCase):
    def test_upload_cli_requires_the_local_encryption_key(self):
        key = bytes(range(32))
        config = object()
        with (
            patch.object(backup_v3, 'config_from_env', return_value=config),
            patch.object(backup_v3, 'encryption_key_from_env', return_value=key, create=True),
            patch.object(backup_v3, 'R2Client') as client_type,
            redirect_stdout(io.StringIO()),
        ):
            client_type.return_value.upload_snapshot.return_value = {'prefix': 'tgm/backup-example'}
            self.assertEqual(backup_v3.main(['upload', '/tmp/snapshot']), 0)
        client_type.assert_called_once_with(config)
        client_type.return_value.upload_snapshot.assert_called_once_with(
            '/tmp/snapshot', encryption_key=key,
        )

    def test_download_cli_passes_authenticated_prefix_and_new_snapshot_path(self):
        key = bytes(range(32))
        config = object()
        prefix = 'tgm/backup-' + 'ab' * 16
        with (
            patch.object(backup_v3, 'config_from_env', return_value=config),
            patch.object(backup_v3, 'encryption_key_from_env', return_value=key, create=True),
            patch.object(backup_v3, 'R2Client') as client_type,
            redirect_stdout(io.StringIO()),
        ):
            client_type.return_value.download_snapshot.return_value = {'format_version': 1}
            self.assertEqual(backup_v3.main(['download', prefix, '/tmp/local-snapshot']), 0)
        client_type.assert_called_once_with(config)
        client_type.return_value.download_snapshot.assert_called_once_with(
            prefix, '/tmp/local-snapshot', encryption_key=key,
        )


if __name__ == '__main__':
    unittest.main()
