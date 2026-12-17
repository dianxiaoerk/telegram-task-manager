import hashlib
import io
import json
import tempfile
import unittest
import urllib.parse
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from task_manager.backup import BackupError, create_snapshot, verify_snapshot
from task_manager.backup_crypto import CHUNK_SIZE, decrypt_stream, encrypt_stream, encryption_key_from_env
from task_manager.r2 import R2Config, R2Client, R2Error, config_from_env
from task_manager.store import Store


class _Response:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _BodyResponse(_Response):
    def __init__(self, body=b'', status=200, content_length=None):
        super().__init__(status)
        self.body = body
        self.offset = 0
        self.content_length = len(body) if content_length is None else content_length

    def getheader(self, name):
        if name.lower() == 'content-length':
            return str(self.content_length)
        return None

    def read(self, size=-1):
        if size < 0:
            size = len(self.body) - self.offset
        result = self.body[self.offset:self.offset + size]
        self.offset += len(result)
        return result


class _NoLengthResponse(_BodyResponse):
    def getheader(self, name):
        return None


class R2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.encryption_key = bytes(range(32))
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

    def test_upload_verifies_snapshot_and_puts_encrypted_objects_with_signed_request(self):
        requests = []
        def opener(request, timeout):
            body = request.data.read() if hasattr(request.data, 'read') else request.data
            requests.append((request, timeout, body))
            return _Response()
        client = R2Client(self.config(), opener=opener,
                          clock=lambda: datetime(2026, 12, 17, 2, 3, 4, tzinfo=timezone.utc))
        result = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(result['bucket'], 'bucket')
        self.assertRegex(result['prefix'], r'^tgm/backup-[0-9a-f]{32}$')
        self.assertEqual(result['object_count'], 3)
        self.assertEqual(len(requests), 3)
        request, timeout, body = requests[0]
        self.assertEqual(timeout, 30)
        self.assertEqual(request.method, 'PUT')
        self.assertIn(f"/bucket/{result['prefix']}/file-00000000.enc", request.full_url)
        self.assertNotIn('app.sqlite3', request.full_url)
        authorization = request.get_header('Authorization')
        self.assertIn('Credential=access-key/20261217/auto/s3/aws4_request', authorization)
        self.assertNotIn('secret-key', authorization)
        self.assertEqual(request.get_header('X-amz-content-sha256'),
                         hashlib.sha256(body).hexdigest())
        self.assertNotIn(b'synthetic', body)
        for request, _, _ in requests:
            self.assertEqual(request.get_header('If-none-match'), '*')
            self.assertIn(';if-none-match;', request.get_header('Authorization'))

    def test_sigv4_signature_matches_fixed_s3_vector(self):
        config = R2Config(
            'https://account.r2.cloudflarestorage.com',
            'AKIDEXAMPLE',
            'wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY',
            'examplebucket',
            'tgm',
        )
        now = datetime(2026, 12, 17, 2, 3, 4, tzinfo=timezone.utc)
        payload = b'fixed payload'
        request = R2Client(config, clock=lambda: now)._signed_request(
            'PUT',
            'tgm/backup-0123456789abcdef0123456789abcdef/file-00000000.enc',
            payload,
            len(payload),
            hashlib.sha256(payload).hexdigest(),
            now,
        )
        self.assertEqual(
            request.get_header('Authorization'),
            'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261217/auto/s3/aws4_request, '
            'SignedHeaders=content-length;content-type;host;if-none-match;'
            'x-amz-content-sha256;x-amz-date, '
            'Signature=69f00c11310a005e9e2f8d207aeb4166673b2fb00eab38e98f5714f6d597771a',
        )

    def test_lost_acknowledgement_error_reports_prefix_and_corrupt_objects_are_preserved(self):
        objects = {}
        lose_file_ack = True
        fail_verification_once = True

        def opener(request, timeout):
            nonlocal lose_file_ack, fail_verification_once
            if request.method == 'PUT':
                if request.full_url in objects:
                    raise urllib.error.HTTPError(request.full_url, 412, 'exists', {}, None)
                body = request.data.read() if hasattr(request.data, 'read') else request.data
                objects[request.full_url] = body
                if request.full_url.endswith('/file-00000000.enc') and lose_file_ack:
                    lose_file_ack = False
                    raise TimeoutError('lost response')
                return _Response()
            if fail_verification_once:
                fail_verification_once = False
                raise urllib.error.HTTPError(request.full_url, 503, 'unavailable', {}, None)
            return _BodyResponse(objects[request.full_url])

        client = R2Client(self.config(), opener=opener)
        with self.assertRaisesRegex(R2Error, '备份前缀为 tgm/backup-') as first_error:
            client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(len(objects), 1)
        resumed = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(resumed['verified_existing_objects'], 1)
        self.assertEqual(len(objects), 3)
        self.assertIn(resumed['prefix'], str(first_error.exception))
        first_key = next(key for key in objects if key.endswith('/file-00000000.enc'))
        objects[first_key] = b'pre-existing content'
        before = objects.copy()
        with self.assertRaisesRegex(R2Error, '认证|核验失败') as retry_error:
            client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(objects, before)
        self.assertIn('备份前缀为 tgm/backup-', str(retry_error.exception))
        self.assertIn('备份前缀为 tgm/backup-', str(first_error.exception))

    def test_retry_resumes_only_after_existing_objects_are_verified(self):
        objects = {}
        requests = []
        lose_manifest_ack = True

        def opener(request, timeout):
            nonlocal lose_manifest_ack
            requests.append(request.method)
            if request.method == 'PUT':
                if request.full_url in objects:
                    raise urllib.error.HTTPError(request.full_url, 412, 'exists', {}, None)
                body = request.data.read() if hasattr(request.data, 'read') else request.data
                objects[request.full_url] = body
                if request.full_url.endswith('/manifest.enc') and lose_manifest_ack:
                    lose_manifest_ack = False
                    raise TimeoutError('lost response')
                return _Response()
            return _BodyResponse(objects[request.full_url])

        client = R2Client(self.config(), opener=opener)
        result = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(result['object_count'], 3)
        self.assertEqual(result['verified_existing_objects'], 1)
        self.assertEqual(len(objects), 3)
        before = objects.copy()

        resumed = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(resumed['verified_existing_objects'], 3)
        self.assertEqual(resumed['uploaded_bytes'], 0)
        self.assertEqual(objects, before)
        self.assertEqual(len(requests), 10)

    def test_http_error_preserves_status_without_exposing_response_details(self):
        for code in (409, 412, 503):
            with self.subTest(code=code):
                def opener(request, timeout):
                    raise urllib.error.HTTPError(request.full_url, code, 'secret-key', {}, None)
                with self.assertRaisesRegex(R2Error, f'HTTP 状态 {code}') as exc:
                    R2Client(self.config(), opener=opener).upload_snapshot(
                        self.snapshot, encryption_key=self.encryption_key,
                    )
                self.assertNotIn('secret-key', str(exc.exception))

    def test_changed_session_does_not_reach_transport_or_publish_manifest(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            (self.snapshot / 'sessions/one.session').write_bytes(b'altered!!')
            request.data.read()
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(
                self.snapshot, encryption_key=self.encryption_key,
            )
        self.assertEqual(len(uploaded), 1)

    def test_replaced_session_symlink_is_rejected_even_if_digest_matches(self):
        uploaded = []
        session = self.snapshot / 'sessions/one.session'
        outside = self.snapshot.parent / 'outside'
        outside.write_bytes(session.read_bytes())

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            request.data.read()
            if len(uploaded) == 1:
                session.unlink()
                session.symlink_to(outside)
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(
                self.snapshot, encryption_key=self.encryption_key,
            )
        self.assertEqual(len(uploaded), 1)

    def test_manifest_changed_during_upload_is_not_published(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            (self.snapshot / 'manifest.json').write_bytes(b'{}')
            request.data.read()
            return _Response()

        with self.assertRaises((R2Error, BackupError)):
            R2Client(self.config(), opener=opener).upload_snapshot(
                self.snapshot, encryption_key=self.encryption_key,
            )
        self.assertNotIn('manifest.enc', uploaded)

    def test_invalid_snapshot_never_starts_upload(self):
        path = self.snapshot / 'manifest.json'
        manifest = json.loads(path.read_bytes())
        manifest['schema_version'] = 999
        path.write_text(json.dumps(manifest))
        client = R2Client(self.config(), opener=lambda *args, **kwargs: self.fail('unexpected PUT'))
        with self.assertRaises(BackupError):
            client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)

    def test_oversized_encrypted_manifest_fails_before_any_upload(self):
        client = R2Client(self.config(), opener=lambda *args, **kwargs: self.fail('unexpected request'))
        with patch('task_manager.r2.MAX_MANIFEST_SIZE', 10):
            with self.assertRaisesRegex(R2Error, '清单超过'):
                client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)

    def test_already_sent_file_changed_before_completion_prevents_manifest_put(self):
        uploaded = []

        def opener(request, timeout):
            uploaded.append(request.full_url.rsplit('/', 1)[1])
            if len(uploaded) == 2:
                (self.snapshot / 'app.sqlite3').write_bytes(b'changed')
            request.data.read()
            return _Response()

        with self.assertRaisesRegex(R2Error, '备份前缀为 tgm/backup-'):
            R2Client(self.config(), opener=opener).upload_snapshot(
                self.snapshot, encryption_key=self.encryption_key,
            )
        self.assertEqual(len(uploaded), 2)

    def test_duplicate_upload_verifies_existing_objects_before_skipping(self):
        objects, requests = {}, []

        def opener(request, timeout):
            requests.append(request)
            if request.method == 'PUT':
                if request.full_url in objects:
                    raise urllib.error.HTTPError(request.full_url, 412, 'exists', {}, None)
                objects[request.full_url] = request.data.read() if hasattr(request.data, 'read') else request.data
                return _Response()
            return _BodyResponse(objects[request.full_url])

        client = R2Client(self.config(), opener=opener)
        client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        before = objects.copy()
        result = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)
        self.assertEqual(result['verified_existing_objects'], 3)
        self.assertEqual([request.method for request in requests[:3]], ['PUT', 'PUT', 'PUT'])
        self.assertEqual([request.method for request in requests[3:]], [
            'PUT', 'GET', 'PUT', 'GET', 'PUT', 'GET',
        ])
        self.assertEqual(objects, before)

    def test_configuration_requires_all_values_and_https_endpoint(self):
        with self.assertRaises(R2Error):
            config_from_env({'TGM_R2_ENDPOINT': 'https://x', 'TGM_R2_BUCKET': 'b'})
        with self.assertRaises(R2Error):
            R2Config('http://account.r2.cloudflarestorage.com', 'a', 's', 'b')
        with self.assertRaises(R2Error):
            R2Config('https://account.r2.cloudflarestorage.com/path', 'a', 's', 'b')
        with self.assertRaises(R2Error):
            R2Config('https://user:secret@account.r2.cloudflarestorage.com', 'a', 's', 'b')
        self.assertNotIn('secret-key', repr(self.config()))

    def test_upload_rejects_non_success_response_without_secret_in_error(self):
        client = R2Client(self.config(), opener=lambda request, timeout: _Response(503))
        with self.assertRaisesRegex(R2Error, 'HTTP 状态 503'):
            client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)

    def test_invalid_encryption_key_prevents_any_upload(self):
        client = R2Client(self.config(), opener=lambda *args, **kwargs: self.fail('unexpected PUT'))
        with self.assertRaises(BackupError):
            client.upload_snapshot(self.snapshot, encryption_key=b'too short')

    def test_prefix_rejects_traversal(self):
        with self.assertRaises(R2Error):
            R2Config('https://account.r2.cloudflarestorage.com', 'a', 's', 'b', '../escape')

    def test_backup_objects_are_authenticated_and_bound_to_their_identity(self):
        key = bytes(range(32))
        backup_id = bytes(range(16))
        plaintext = b'private session and database bytes'
        encrypted = io.BytesIO()
        size = encrypt_stream([plaintext[:10], plaintext[10:]], encrypted, key, backup_id, '00000000')
        self.assertEqual(size, len(encrypted.getvalue()))

        decrypted = io.BytesIO()
        encrypted.seek(0)
        self.assertEqual(decrypt_stream(encrypted, decrypted, key, backup_id, '00000000'), len(plaintext))
        self.assertEqual(decrypted.getvalue(), plaintext)

        for wrong_key, wrong_backup, wrong_object in [
            (b'X' * 32, backup_id, '00000000'),
            (key, b'Y' * 16, '00000000'),
            (key, backup_id, '00000001'),
        ]:
            encrypted.seek(0)
            with self.subTest(wrong_object=wrong_object, wrong_backup=wrong_backup != backup_id):
                with self.assertRaises(BackupError):
                    decrypt_stream(io.BytesIO(encrypted.getvalue()), io.BytesIO(),
                                   wrong_key, wrong_backup, wrong_object)

        tampered = bytearray(encrypted.getvalue())
        tampered[-1] ^= 1
        with self.assertRaises(BackupError):
            decrypt_stream(io.BytesIO(tampered), io.BytesIO(), key, backup_id, '00000000')

    def test_streaming_encryption_round_trip_crosses_chunk_boundaries(self):
        key = bytes(range(32))
        backup_id = bytes(range(16))
        plaintext = bytes((index % 251 for index in range(CHUNK_SIZE + 97)))
        encrypted = io.BytesIO()
        size = encrypt_stream(
            (plaintext[index:index + 137_003] for index in range(0, len(plaintext), 137_003)),
            encrypted, key, backup_id, '00000000',
        )
        self.assertEqual(size, len(encrypted.getvalue()))
        decrypted = io.BytesIO()
        self.assertEqual(
            decrypt_stream(io.BytesIO(encrypted.getvalue()), decrypted, key, backup_id, '00000000'),
            len(plaintext),
        )
        self.assertEqual(decrypted.getvalue(), plaintext)

    def test_encryption_key_comes_from_exact_hex_environment_value(self):
        encoded = bytes(range(32)).hex()
        self.assertEqual(encryption_key_from_env({'TGM_BACKUP_ENCRYPTION_KEY': encoded}), bytes(range(32)))
        for invalid in ('', '00', '0' * 65, '0' * 63 + 'g'):
            with self.subTest(invalid_length=len(invalid)):
                with self.assertRaises(BackupError):
                    encryption_key_from_env({'TGM_BACKUP_ENCRYPTION_KEY': invalid})

    def test_encrypted_snapshot_round_trip_hides_paths_and_payloads(self):
        objects = {}
        requests = []

        def opener(request, timeout):
            requests.append(request)
            key = urllib.parse.urlsplit(request.full_url).path.removeprefix('/bucket/')
            if request.method == 'PUT':
                if key in objects:
                    raise urllib.error.HTTPError(request.full_url, 412, 'exists', {}, None)
                body = request.data.read() if hasattr(request.data, 'read') else request.data
                objects[key] = body
                return _Response()
            if request.method == 'GET':
                if key not in objects:
                    raise urllib.error.HTTPError(request.full_url, 404, 'missing', {}, None)
                return _BodyResponse(objects[key])
            self.fail(f'unexpected method {request.method}')

        key = bytes(range(32))
        client = R2Client(self.config(), opener=opener)
        result = client.upload_snapshot(self.snapshot, encryption_key=key)
        prefix = result['prefix']
        self.assertTrue(prefix.startswith('tgm/backup-'))
        self.assertEqual(len(objects), 3)
        self.assertTrue(requests[-1].full_url.endswith('/manifest.enc'))
        for object_key, payload in objects.items():
            self.assertNotIn('one.session', object_key)
            self.assertNotIn('app.sqlite3', object_key)
            self.assertNotIn(b'synthetic', payload)
            self.assertNotIn(b'sessions/one.session', payload)
            self.assertNotIn(b'app.sqlite3', payload)
            self.assertNotIn('R2 测试账号'.encode(), payload)
        self.assertEqual(requests[-1].method, 'PUT')

        restored = Path(self.tmp.name) / 'restored-snapshot'
        result = client.download_snapshot(prefix, restored, encryption_key=key)
        self.assertEqual(result['files'], verify_snapshot(self.snapshot)['files'])
        self.assertEqual((restored / 'sessions/one.session').read_bytes(), b'synthetic')
        get_request = next(request for request in requests if request.method == 'GET')
        self.assertEqual(get_request.get_header('X-amz-content-sha256'), hashlib.sha256(b'').hexdigest())
        self.assertIsNone(get_request.get_header('If-none-match'))
        self.assertNotIn('if-none-match', get_request.get_header('Authorization'))

    def test_encrypted_download_rejects_wrong_key_and_tampering_without_publishing(self):
        objects = {}

        def opener(request, timeout):
            key = urllib.parse.urlsplit(request.full_url).path.removeprefix('/bucket/')
            if request.method == 'PUT':
                objects[key] = request.data.read() if hasattr(request.data, 'read') else request.data
                return _Response()
            if key not in objects:
                raise urllib.error.HTTPError(request.full_url, 404, 'missing', {}, None)
            return _BodyResponse(objects[key])

        client = R2Client(self.config(), opener=opener)
        encryption_key = bytes(range(32))
        prefix = client.upload_snapshot(self.snapshot, encryption_key=encryption_key)['prefix']
        encrypted_manifest = f'{prefix}/manifest.enc'
        target = Path(self.tmp.name) / 'wrong-key-restore'

        with self.assertRaises(R2Error):
            client.download_snapshot(prefix, target, encryption_key=b'X' * 32)
        self.assertFalse(target.exists())

        manifest_copy = objects[encrypted_manifest]
        objects[encrypted_manifest] = manifest_copy[:-1] + bytes([manifest_copy[-1] ^ 1])
        with self.assertRaises(R2Error):
            client.download_snapshot(prefix, target, encryption_key=encryption_key)
        self.assertFalse(target.exists())

        objects[encrypted_manifest] = manifest_copy
        data_key = next(key for key in objects if key.endswith('/file-00000000.enc'))
        data_copy = objects[data_key]
        objects[data_key] = data_copy[:-1] + bytes([data_copy[-1] ^ 1])
        with self.assertRaises(R2Error):
            client.download_snapshot(prefix, target, encryption_key=encryption_key)
        self.assertFalse(target.exists())

    def test_encrypted_download_rejects_incomplete_backup_without_publishing(self):
        objects = {}

        def opener(request, timeout):
            key = urllib.parse.urlsplit(request.full_url).path.removeprefix('/bucket/')
            if request.method == 'PUT':
                objects[key] = request.data.read() if hasattr(request.data, 'read') else request.data
                return _Response()
            if key not in objects:
                raise urllib.error.HTTPError(request.full_url, 404, 'missing', {}, None)
            return _BodyResponse(objects[key])

        client = R2Client(self.config(), opener=opener)
        prefix = client.upload_snapshot(self.snapshot, encryption_key=self.encryption_key)['prefix']
        del objects[f'{prefix}/file-00000001.enc']
        destination = Path(self.tmp.name) / 'incomplete-snapshot'

        with self.assertRaisesRegex(R2Error, '404'):
            client.download_snapshot(prefix, destination, encryption_key=self.encryption_key)
        self.assertFalse(destination.exists())

    def test_download_enforces_response_size_limit_and_preserves_existing_files(self):
        response = _NoLengthResponse(b'larger-than-limit')
        client = R2Client(self.config(), opener=lambda *args, **kwargs: response)
        destination = Path(self.tmp.name) / 'downloaded-object'

        with self.assertRaises(R2Error):
            client._get('tgm/backup-' + 'ab' * 16 + '/manifest.enc', destination, maximum_size=4)
        self.assertFalse(destination.exists())

        destination.write_bytes(b'keep')
        with self.assertRaises(R2Error):
            client._get('tgm/backup-' + 'ab' * 16 + '/manifest.enc', destination)
        self.assertEqual(destination.read_bytes(), b'keep')

    def test_download_removes_partial_file_when_declared_length_is_truncated(self):
        response = _BodyResponse(b'partial', content_length=20)
        client = R2Client(self.config(), opener=lambda *args, **kwargs: response)
        destination = Path(self.tmp.name) / 'truncated-object'

        with self.assertRaisesRegex(R2Error, '长度不完整'):
            client._get('tgm/backup-' + 'ab' * 16 + '/file-00000000.enc', destination)
        self.assertFalse(destination.exists())


if __name__ == '__main__':
    unittest.main()
