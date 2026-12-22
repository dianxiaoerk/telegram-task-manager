import tempfile
import unittest
from pathlib import Path

from task_manager.accounts.sessions import remove_session, resolve_session, validate_session_removal


class SessionPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sessions = self.root / 'restored' / 'sessions'
        self.relative = Path('qr-123abc') / 'login.session'
        self.original = self.root / 'source' / 'sessions' / self.relative
        self.restored = self.sessions / self.relative
        self.original.parent.mkdir(parents=True)
        self.original.write_bytes(b'original')
        self.restored.parent.mkdir(parents=True)
        self.restored.write_bytes(b'restored')
        self.account = dict(id='tg_123', mode='live', session_path=str(self.original))

    def test_moved_database_loads_the_restored_qr_session(self):
        self.assertEqual(resolve_session(self.sessions, self.account), self.restored)
        self.account['session_path'] = str(self.relative)
        self.assertEqual(resolve_session(self.sessions, self.account), self.restored)

    def test_missing_local_file_never_falls_back_to_live_source(self):
        self.restored.unlink()
        with self.assertRaises((ValueError, OSError)):
            resolve_session(self.sessions, self.account)
        self.assertFalse(self.restored.exists())

    def test_path_cannot_escape_through_symlink_or_parent_reference(self):
        self.restored.unlink()
        self.restored.parent.rmdir()
        self.restored.parent.symlink_to(self.original.parent, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            resolve_session(self.sessions, self.account)
        self.account['session_path'] = '../../source/sessions/qr-123abc/login.session'
        with self.assertRaises((ValueError, OSError)):
            resolve_session(self.sessions, self.account)

    def test_default_local_session_resolves_actual_telethon_file(self):
        file = self.sessions / 'tg_123.session'
        file.write_bytes(b'test')
        self.assertEqual(resolve_session(self.sessions, {'id': 'tg_123'}), file)
        with self.assertRaises((ValueError, OSError)):
            resolve_session(self.sessions, {'id': '../tg_123'})

    def test_removal_deletes_only_session_and_sqlite_sidecars(self):
        base = self.restored
        sidecars = [Path(str(base) + suffix) for suffix in ('-wal', '-shm', '-journal')]
        for path in sidecars:
            path.write_bytes(b'session state')
        unrelated = base.parent / 'keep.txt'
        unrelated.write_text('keep')

        validate_session_removal(self.sessions, self.account)
        remove_session(self.sessions, self.account)

        self.assertFalse(base.exists())
        self.assertTrue(all(not path.exists() for path in sidecars))
        self.assertEqual(unrelated.read_text(), 'keep')
        self.assertTrue(base.parent.is_dir())

    def test_removal_rejects_symlinked_session_file(self):
        external = self.root / 'external.session'
        external.write_bytes(b'keep')
        self.restored.unlink()
        self.restored.symlink_to(external)

        with self.assertRaises(ValueError):
            validate_session_removal(self.sessions, self.account)
        with self.assertRaises(ValueError):
            remove_session(self.sessions, self.account)
        self.assertEqual(external.read_bytes(), b'keep')
