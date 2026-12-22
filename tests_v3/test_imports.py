"""Import the rebuilt application without credentials, writes or networking."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


IMPORT_PROBE = r"""
import importlib
import json
import os
from pathlib import Path
import socket
import sys

repository = Path(sys.argv[1]).resolve()
modules = json.loads(sys.argv[2])
sys.path.insert(0, str(repository))
assert sys.dont_write_bytecode, 'Import probe must run with -B'
network_attempts = []
mutations = []

def reject_network(operation):
    def reject(*args, **kwargs):
        network_attempts.append(operation)
        raise AssertionError('Networking during import: ' + operation)
    return reject

# Patch individual methods, preserving the real socket class for asyncio/SSL.
socket.socket.connect = reject_network('socket.connect')
socket.socket.connect_ex = reject_network('socket.connect_ex')
socket.getaddrinfo = reject_network('socket.getaddrinfo')

write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
mutation_events = {
    'os.mkdir', 'os.remove', 'os.rmdir', 'os.rename', 'os.link', 'os.symlink',
    'os.truncate', 'os.chmod', 'os.chown', 'os.utime', 'sqlite3.connect',
    'subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.exec',
}
network_events = {
    'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',
    'socket.gethostbyaddr', 'socket.bind', 'socket.sendto', 'socket.sendmsg',
}

def guard(event, arguments):
    if event in network_events:
        network_attempts.append(event)
        raise AssertionError('Networking during import: ' + event)
    mutation = event in mutation_events
    if event == 'open':
        _, mode, flags = arguments
        mutation = (isinstance(mode, str) and any(flag in mode for flag in 'wax+')) or (
            isinstance(flags, int) and bool(flags & write_flags)
        )
    if mutation:
        mutations.append(event)
        raise AssertionError('State mutation during import: ' + event)

# Prevent accidental writes outside the temporary cwd as well as inside it.
sys.addaudithook(guard)
imported = []
for name in modules:
    module = importlib.import_module(name)
    location = Path(module.__file__).resolve()
    assert location.is_relative_to(repository / 'task_manager'), name
    imported.append(name)

# Also fail if application code swallowed a blocked operation's exception.
assert not network_attempts, network_attempts
assert not mutations, mutations
assert not list(Path.cwd().iterdir()), 'Imports created files in the temporary cwd'
print(json.dumps({'imported': imported, 'network_attempts': network_attempts, 'mutations': mutations}))
"""


class ImportTests(unittest.TestCase):
    def test_all_modules_import_without_credentials_or_side_effects(self):
        repository = Path(__file__).resolve().parents[1]
        modules = set()
        for source in (repository / 'task_manager').rglob('*.py'):
            parts = source.relative_to(repository).with_suffix('').parts
            if parts[-1] == '__init__':
                parts = parts[:-1]
            modules.add('.'.join(parts))
        modules = sorted(modules)
        self.assertIn('task_manager', modules)
        self.assertIn('task_manager.__main__', modules)

        # An allowlist avoids inheriting Telegram, administrator, cloud or other
        # production credentials, including unknown future environment names.
        environment = {
            key: os.environ[key]
            for key in ('SYSTEMROOT', 'WINDIR', 'TMPDIR', 'TEMP', 'TMP', 'LANG', 'LC_ALL')
            if key in os.environ
        }
        environment['PATH'] = os.defpath
        with tempfile.TemporaryDirectory(prefix='tgm-imports-') as directory:
            result = subprocess.run(
                [sys.executable, '-B', '-I', '-c', IMPORT_PROBE, str(repository), json.dumps(modules)],
                cwd=directory, env=environment, capture_output=True, text=True, timeout=30,
            )
            created = sorted(path.name for path in Path(directory).iterdir())
            self.assertEqual(
                result.returncode, 0,
                f'Import probe failed; cwd entries: {created!r}\n'
                f'stdout:\n{result.stdout}\nstderr:\n{result.stderr}',
            )
            self.assertEqual(created, [], 'Imports must leave the temporary cwd empty')
        report = json.loads(result.stdout)
        self.assertEqual(report['imported'], modules)
        self.assertEqual(report['network_attempts'], [])
        self.assertEqual(report['mutations'], [])


if __name__ == '__main__':
    unittest.main()
