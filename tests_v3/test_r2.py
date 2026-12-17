import hashlib
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

from task_manager.backup import BackupError, create_snapshot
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
        for request, _ in requests:
            self.assertEqual(request.get_header('If-none-match'), '*')
            self.assertIn(';if-none-match;', request.get_header('Authorization'))

    def test_retry_after_lost_acknowledgement_cannot_replace_existing_objects(self):
        objects = {}

        def opener(request, timeout):
            if request.full_url in objects and request.get_header('If-none-match') == '*':
                return _Response(412)
            objects[request.full_url] = request.data
            if request.full_url.endswith('/manifest.json') and len(objects) == 3:
                raise TimeoutError('lost response')
            return _Response()

        client = R2Client(self.config(), opener=opener)
        with self.assertRaises(R2Error):
            client.upload_snapshot(self.snapshot)
        self.assertEqual(len(objects), 3)
        first_key = next(iter(objects))
        objects[first_key] = b'pre-existing content'
        before = objects.copy()
        with self.assertRaisesRegex(R2Error, '412.*前缀'):
            client.upload_snapshot(self.snapshot)
        self.assertEqual(objects, before)

    def test_http_error_preserves_status_without_exposing_response_details(self):
        for code in (409, 412, 503):
            with self.subTest(code=code):
                def opener(request, timeout):
                    raise urllib.error.HTTPError(request.full_url, code, 'secret-key', {}, None)
                with self.assertRaisesRegex(R2Error, f'HTTP 状态 {code}') as exc:
                    R2Client(self.config(), opener=opener).upload_snapshot(self.snapshot)
                self.assertNotIn('secret-key', str(exc.exception))

    def test_changed_session_does_not_reach_transport_or_publish_manifest(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            (self.snapshot / 'sessions/one.session').write_bytes(b'altered!!')
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(self.snapshot)
        self.assertEqual(uploaded, ['app.sqlite3'])

    def test_replaced_session_symlink_is_rejected_even_if_digest_matches(self):
        uploaded = []
        session = self.snapshot / 'sessions/one.session'
        outside = self.snapshot.parent / 'outside'
        outside.write_bytes(session.read_bytes())

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            if len(uploaded) == 1:
                session.unlink()
                session.symlink_to(outside)
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(self.snapshot)
        self.assertEqual(uploaded, ['app.sqlite3'])

    def test_manifest_changed_during_upload_is_not_published(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            (self.snapshot / 'manifest.json').write_bytes(b'{}')
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(self.snapshot)
        self.assertNotIn('manifest.json', uploaded)

    def test_invalid_snapshot_never_starts_upload(self):
        path = self.snapshot / 'manifest.json'
        manifest = json.loads(path.read_bytes())
        manifest['schema_version'] = 999
        path.write_text(json.dumps(manifest))
        client = R2Client(self.config(), opener=lambda *args, **kwargs: self.fail('unexpected PUT'))
        with self.assertRaises(BackupError):
            client.upload_snapshot(self.snapshot)

    def test_already_sent_file_changed_before_completion_prevents_manifest_put(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            if len(uploaded) == 2:
                (self.snapshot / 'app.sqlite3').write_bytes(b'changed')
            return _Response()

        with self.assertRaises(BackupError):
            R2Client(self.config(), opener=opener).upload_snapshot(self.snapshot)
        self.assertEqual(uploaded, ['app.sqlite3', 'one.session'])

    def test_duplicate_upload_stops_at_first_conflict_without_unconditional_retry(self):
        objects, attempts = {}, []

        def opener(request, timeout):
            attempts.append(request.full_url)
            if request.full_url in objects and request.get_header('If-none-match') == '*':
                raise urllib.error.HTTPError(request.full_url, 412, 'exists', {}, None)
            objects[request.full_url] = request.data
            return _Response()

        client = R2Client(self.config(), opener=opener)
        client.upload_snapshot(self.snapshot)
        before = objects.copy()
        with self.assertRaisesRegex(R2Error, '412'):
            client.upload_snapshot(self.snapshot)
        self.assertEqual(attempts, [*before, next(iter(before))])
        self.assertEqual(objects, before)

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
