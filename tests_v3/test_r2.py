import tempfile
import unittest
from datetime import datetime, timezone
import hashlib
from pathlib import Path

from task_manager.backup import create_snapshot
from task_manager.r2 import R2Config, R2Client, R2Error, config_from_env
from task_manager.store import Store


class _Response:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class R2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        source = root / 'source'
        source.mkdir(mode=0o700)
        store = Store(source / 'app.sqlite3')
        account = store.create_account('R2 测试账号')
        store.create_task(dict(name='R2 测试任务', kind='sign', account_id=account['id'], target='@r2_bot',
                               steps=[{'type': 'send', 'text': '/checkin'}]))
        store.close()
        (source / 'sessions').mkdir(mode=0o700)
        (source / 'sessions' / 'one.session').write_bytes(b'synthetic')
        self.snapshot = root / 'snapshot'
        create_snapshot(source, self.snapshot)

    def tearDown(self):
        self.tmp.cleanup()

    def config(self):
        return R2Config('https://account.r2.cloudflarestorage.com', 'access-key', 'secret-key', 'bucket', 'tgm')

    def test_upload_verifies_snapshot_and_puts_each_file_with_signed_request(self):
        requests = []
        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response()
        client = R2Client(self.config(), opener=opener,
                          clock=lambda: datetime(2026, 12, 17, 2, 3, 4, tzinfo=timezone.utc))
        result = client.upload_snapshot(self.snapshot)
        self.assertEqual(result['bucket'], 'bucket')
        self.assertRegex(result['prefix'], r'^tgm/snapshot-[0-9a-f]{20}$')
        self.assertEqual([item['key'].rsplit('/', 1)[-1] for item in result['uploaded']],
                         ['app.sqlite3', 'one.session', 'manifest.json'])
        self.assertEqual(len(requests), 3)
        request, timeout = requests[0]
        self.assertEqual(timeout, 30)
        self.assertEqual(request.method, 'PUT')
        self.assertIn(f"/bucket/{result['prefix']}/app.sqlite3", request.full_url)
        authorization = request.get_header('Authorization')
        self.assertIn('Credential=access-key/20261217/auto/s3/aws4_request', authorization)
        self.assertNotIn('secret-key', authorization)
        self.assertEqual(request.get_header('X-amz-content-sha256'),
                         hashlib.sha256(request.data).hexdigest())

    def test_configuration_requires_all_values_and_https_endpoint(self):
        with self.assertRaises(R2Error):
            config_from_env({'TGM_R2_ENDPOINT': 'https://x', 'TGM_R2_BUCKET': 'b'})
        with self.assertRaises(R2Error):
            R2Config('http://account.r2.cloudflarestorage.com', 'a', 's', 'b')
        with self.assertRaises(R2Error):
            R2Config('https://account.r2.cloudflarestorage.com/path', 'a', 's', 'b')

    def test_upload_rejects_non_success_response_without_secret_in_error(self):
        client = R2Client(self.config(), opener=lambda request, timeout: _Response(503))
        with self.assertRaisesRegex(R2Error, 'HTTP 状态 503'):
            client.upload_snapshot(self.snapshot)

    def test_prefix_rejects_traversal(self):
        with self.assertRaises(R2Error):
            R2Config('https://account.r2.cloudflarestorage.com', 'a', 's', 'b', '../escape')


if __name__ == '__main__':
    unittest.main()
