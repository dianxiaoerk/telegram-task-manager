"""Explicit client-encrypted snapshot transfer for Cloudflare R2."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import os
import re
import secrets
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .backup import (
    BackupError, MANIFEST_NAME, _output_file, _read_manifest, _safe_relative,
    load_verified_snapshot, restore_snapshot,
)
from .backup_crypto import (
    ENCRYPTED_OVERHEAD, decrypt_stream, encrypt_stream, validate_encryption_key,
)


class R2Error(ValueError):
    """R2 configuration or transfer failure without secret material."""


MAX_MANIFEST_SIZE = 16 * 1024 * 1024


def _upload_error(status: int) -> R2Error:
    message = f'R2 上传失败，HTTP 状态 {status}'
    if status in (409, 412):
        message += '：对象已存在或条件写入冲突，客户端将核验已有内容，不会覆盖'
    return R2Error(message)


def _download_error(status: int) -> R2Error:
    message = f'R2 下载失败，HTTP 状态 {status}'
    if status == 404:
        message += '：备份前缀不存在或上传未完成'
    return R2Error(message)


def _hmac(key: bytes, value: str) -> bytes:
    return hmac.new(key, value.encode('utf-8'), hashlib.sha256).digest()


def _signing_key(secret: str, date: str) -> bytes:
    key = _hmac(('AWS4' + secret).encode('utf-8'), date)
    key = _hmac(key, 'auto')
    key = _hmac(key, 's3')
    return _hmac(key, 'aws4_request')


def _quote_path(value: str) -> str:
    return urllib.parse.quote(value, safe='/-_.~')


def _prefix(value: str) -> str:
    if not isinstance(value, str):
        raise R2Error('R2 前缀必须是字符串')
    value = value.strip('/')
    if not value:
        return ''
    parts = value.split('/')
    if any(not part or part in {'.', '..'} for part in parts):
        raise R2Error('R2 前缀包含无效路径')
    return '/'.join(parts)


@dataclass(frozen=True)
class R2Config:
    endpoint: str
    access_key_id: str
    secret_access_key: str = field(repr=False)
    bucket: str
    prefix: str = ''

    def __post_init__(self):
        parsed = urllib.parse.urlsplit(self.endpoint.rstrip('/'))
        if (
            parsed.scheme != 'https' or not parsed.netloc or parsed.path not in ('', '/')
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        ):
            raise R2Error('R2 endpoint 必须是无路径的 HTTPS 地址')
        if not self.access_key_id or any(ch.isspace() for ch in self.access_key_id):
            raise R2Error('R2 access key 无效')
        if not self.secret_access_key or any(ch.isspace() for ch in self.secret_access_key):
            raise R2Error('R2 secret key 无效')
        if not self.bucket or '/' in self.bucket or any(ch.isspace() for ch in self.bucket):
            raise R2Error('R2 bucket 无效')
        object.__setattr__(self, 'endpoint', self.endpoint.rstrip('/'))
        object.__setattr__(self, 'prefix', _prefix(self.prefix))


def _json_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise R2Error('加密备份清单含有重复字段')
    return value


def _canonical_json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


class R2Client:
    """Signed S3-compatible PUT/GET with injected transport for offline tests."""

    def __init__(self, config: R2Config, *, timeout=30, opener=None, clock=None):
        if type(timeout) not in (int, float) or timeout <= 0:
            raise R2Error('R2 超时必须是正数')
        self.config = config
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _signed_request(
        self, method: str, key: str, body, content_length: int, payload_hash: str, now: datetime,
    ):
        parsed = urllib.parse.urlsplit(self.config.endpoint)
        object_path = f'{self.config.bucket}/{key}'
        canonical_uri = '/' + _quote_path(object_path)
        timestamp = now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        day = timestamp[:8]
        scope = f'{day}/auto/s3/aws4_request'
        headers = {
            'host': parsed.netloc,
            'x-amz-content-sha256': payload_hash,
            'x-amz-date': timestamp,
        }
        if method == 'PUT':
            headers.update({
                'content-length': str(content_length),
                'content-type': 'application/octet-stream',
                'if-none-match': '*',
            })
        canonical_headers = ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers))
        signed_headers = ';'.join(sorted(headers))
        canonical_request = '\n'.join((
            method, canonical_uri, '', canonical_headers, signed_headers, payload_hash,
        ))
        request_hash = hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()
        string_to_sign = '\n'.join(('AWS4-HMAC-SHA256', timestamp, scope, request_hash))
        signature = hmac.new(
            _signing_key(self.config.secret_access_key, day),
            string_to_sign.encode('utf-8'), hashlib.sha256,
        ).hexdigest()
        authorization = (
            f'AWS4-HMAC-SHA256 Credential={self.config.access_key_id}/{scope}, '
            f'SignedHeaders={signed_headers}, Signature={signature}'
        )
        url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, canonical_uri, '', ''))
        return urllib.request.Request(
            url, data=body if method == 'PUT' else None, method=method,
            headers={**headers, 'Authorization': authorization},
        )

    def _payload(self, payload):
        if isinstance(payload, bytes):
            digest = hashlib.sha256(payload).hexdigest()
            return payload, len(payload), digest, nullcontext()
        path = Path(payload)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                os.close(descriptor)
                raise R2Error('待上传对象必须是普通文件')
            stream = os.fdopen(descriptor, 'rb')
        except OSError as error:
            raise R2Error('无法安全读取加密备份对象') from error
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
        stream.seek(0)
        return stream, info.st_size, digest.hexdigest(), stream

    def _put(self, key: str, payload) -> bool:
        """Return False only when the object already exists."""
        body, content_length, payload_hash, closer = self._payload(payload)
        try:
            request = self._signed_request(
                'PUT', key, body, content_length, payload_hash, self.clock(),
            )
            with closer:
                with self.opener(request, timeout=self.timeout) as response:
                    status = getattr(response, 'status', None)
                    if status is None:
                        status = response.getcode()
                    if status in (409, 412):
                        return False
                    if not 200 <= status < 300:
                        raise _upload_error(status)
            return True
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status in (409, 412):
                return False
            raise _upload_error(status) from None
        except (OSError, http.client.HTTPException):
            raise R2Error('R2 上传结果未确认，请检查网络和已有备份') from None

    def _put_or_verify(self, key: str, payload, verify_existing: Callable[[], None]) -> bool:
        """Accept a conflict or lost acknowledgement only after verifying stored bytes."""
        try:
            if self._put(key, payload):
                return True
        except R2Error as upload_error:
            try:
                verify_existing()
            except R2Error as verify_error:
                raise R2Error(
                    f'{upload_error}；远端对象核验失败：{verify_error}'
                ) from upload_error
            return False
        verify_existing()
        return False

    def _verify_existing_file(
        self, key: str, encrypted_path: Path, *, encryption_key: bytes, backup_id: bytes,
        object_id: str, entry: dict,
    ) -> None:
        self._get(key, encrypted_path, maximum_size=entry['size'] + ENCRYPTED_OVERHEAD)
        try:
            with encrypted_path.open('rb') as source, tempfile.TemporaryFile(
                mode='w+b', dir=encrypted_path.parent,
            ) as plaintext:
                decrypt_stream(
                    source, plaintext, encryption_key, backup_id, object_id,
                    expected_size=entry['size'], maximum_size=entry['size'],
                )
                plaintext.seek(0)
                digest = hashlib.file_digest(plaintext, 'sha256').hexdigest()
        except (BackupError, OSError) as error:
            raise R2Error('R2 已有对象无法通过认证或读取') from error
        if not hmac.compare_digest(digest, entry['sha256']):
            raise R2Error('R2 已有对象内容与本地快照不一致')

    def _verify_existing_manifest(
        self, key: str, encrypted_path: Path, *, encryption_key: bytes, backup_id: bytes,
        expected_manifest: bytes,
    ) -> None:
        self._get(
            key, encrypted_path, maximum_size=MAX_MANIFEST_SIZE + ENCRYPTED_OVERHEAD,
        )
        try:
            plaintext = io.BytesIO()
            with encrypted_path.open('rb') as source:
                decrypt_stream(
                    source, plaintext, encryption_key, backup_id, 'manifest',
                    expected_size=len(expected_manifest), maximum_size=MAX_MANIFEST_SIZE,
                )
        except (BackupError, OSError) as error:
            raise R2Error('R2 已有 manifest 无法通过认证或读取') from error
        if not hmac.compare_digest(plaintext.getvalue(), expected_manifest):
            raise R2Error('R2 已有 manifest 与本地快照不一致')

    def _get(self, key: str, destination: Path, *, maximum_size: int | None = None):
        if maximum_size is not None and (type(maximum_size) is not int or maximum_size < 0):
            raise R2Error('R2 下载大小限制无效')
        empty_hash = hashlib.sha256(b'').hexdigest()
        request = self._signed_request('GET', key, None, 0, empty_hash, self.clock())
        published = False
        created = False
        try:
            with self.opener(request, timeout=self.timeout) as response:
                status = getattr(response, 'status', None)
                if status is None:
                    status = response.getcode()
                if not 200 <= status < 300:
                    raise _download_error(status)
                expected_length = None
                if hasattr(response, 'getheader'):
                    expected_length = response.getheader('Content-Length')
                if expected_length is None and getattr(response, 'headers', None) is not None:
                    expected_length = response.headers.get('Content-Length')
                try:
                    expected_length = int(expected_length) if expected_length is not None else None
                except (TypeError, ValueError) as error:
                    raise R2Error('R2 下载返回无效的对象长度') from error
                if expected_length is not None and expected_length < 0:
                    raise R2Error('R2 下载返回无效的对象长度')
                if maximum_size is not None and expected_length is not None and expected_length > maximum_size:
                    raise R2Error('R2 下载对象超出允许大小')

                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                descriptor = os.open(
                    destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                )
                created = True
                total = 0
                with os.fdopen(descriptor, 'wb') as output:
                    for block in iter(lambda: response.read(1024 * 1024), b''):
                        if maximum_size is not None and total + len(block) > maximum_size:
                            raise R2Error('R2 下载对象超出允许大小')
                        output.write(block)
                        total += len(block)
                    output.flush()
                    os.fsync(output.fileno())
                if expected_length is not None and total != expected_length:
                    raise R2Error('R2 下载对象长度不完整')
            published = True
        except urllib.error.HTTPError as error:
            error.close()
            raise _download_error(error.code) from None
        except R2Error:
            raise
        except (OSError, http.client.HTTPException):
            raise R2Error('R2 下载结果未确认，请检查网络后重试') from None
        finally:
            if created and not published:
                try:
                    destination.unlink()
                except FileNotFoundError:
                    pass

    def _validated_backup_prefix(self, value: str) -> tuple[str, bytes]:
        if not isinstance(value, str) or value.startswith('/') or _prefix(value) != value:
            raise R2Error('R2 备份前缀无效')
        parent = self.config.prefix
        if parent:
            expected = parent + '/'
            if not value.startswith(expected):
                raise R2Error('R2 备份前缀不属于配置的目录')
            name = value[len(expected):]
        else:
            name = value
        match = re.fullmatch(r'backup-([0-9a-f]{32})', name)
        if match is None:
            raise R2Error('R2 备份前缀格式无效')
        return value, bytes.fromhex(match.group(1))

    def upload_snapshot(self, snapshot_dir: str | Path, *, encryption_key: bytes) -> dict:
        """Upload a verified snapshot as individually authenticated opaque objects."""
        validate_encryption_key(encryption_key)
        snapshot = load_verified_snapshot(snapshot_dir)
        backup_id = hmac.new(
            encryption_key, b'tgm-r2-backup-v2\0' + snapshot.manifest_bytes, hashlib.sha256,
        ).digest()[:16]
        backup_name = f'backup-{backup_id.hex()}'
        backup_prefix = '/'.join(part for part in (self.config.prefix, backup_name) if part)
        uploaded_bytes = 0
        entries = sorted(snapshot.manifest['files'], key=lambda item: item['path'])
        objects = [
            {
                'object_id': f'{index:08d}', 'path': entry['path'],
                'sha256': entry['sha256'], 'size': entry['size'],
            }
            for index, entry in enumerate(entries)
        ]
        envelope = _canonical_json({
            'backup_id': backup_id.hex(),
            'format_version': 2,
            'manifest': snapshot.manifest,
            'objects': objects,
        })
        if len(envelope) > MAX_MANIFEST_SIZE:
            raise R2Error(f'加密备份清单超过 {MAX_MANIFEST_SIZE} 字节限制')

        try:
            with tempfile.TemporaryDirectory(prefix='tgm-r2-upload-') as temporary:
                temporary_root = Path(temporary)
                verified_existing_objects = 0
                for index, entry in enumerate(entries):
                    object_id = f'{index:08d}'
                    object_name = f'file-{object_id}.enc'
                    encrypted_path = temporary_root / object_name
                    with encrypted_path.open('xb') as encrypted:
                        encrypt_stream(
                            snapshot.iter_payload(entry), encrypted, encryption_key, backup_id, object_id,
                        )
                        encrypted.flush()
                        os.fsync(encrypted.fileno())
                    object_key = f'{backup_prefix}/{object_name}'
                    existing_path = temporary_root / f'{object_id}.existing.enc'

                    def verify_existing_file():
                        self._verify_existing_file(
                            object_key, existing_path, encryption_key=encryption_key,
                            backup_id=backup_id, object_id=object_id, entry=entry,
                        )

                    uploaded = self._put_or_verify(
                        object_key, encrypted_path, verify_existing_file,
                    )
                    if uploaded:
                        uploaded_bytes += encrypted_path.stat().st_size
                    else:
                        verified_existing_objects += 1

                snapshot.check_files()
                snapshot.checked_manifest()
                encrypted_manifest = temporary_root / 'manifest.enc'
                with encrypted_manifest.open('xb') as output:
                    encrypt_stream([envelope], output, encryption_key, backup_id, 'manifest')
                    output.flush()
                    os.fsync(output.fileno())
                manifest_key = f'{backup_prefix}/manifest.enc'
                existing_manifest_path = temporary_root / 'manifest-existing.enc'

                def verify_existing_manifest():
                    self._verify_existing_manifest(
                        manifest_key, existing_manifest_path, encryption_key=encryption_key,
                        backup_id=backup_id, expected_manifest=envelope,
                    )

                uploaded = self._put_or_verify(
                    manifest_key, encrypted_manifest, verify_existing_manifest,
                )
                if uploaded:
                    uploaded_bytes += encrypted_manifest.stat().st_size
                else:
                    verified_existing_objects += 1
        except (BackupError, R2Error, OSError) as error:
            raise R2Error(
                f'R2 上传未完成，远端可能已有部分对象。备份前缀为 {backup_prefix}，'
                f'重试时会先验证已存在对象。详细信息：{error}'
            ) from error

        return {
            'bucket': self.config.bucket, 'prefix': backup_prefix,
            'object_count': len(objects) + 1, 'uploaded_bytes': uploaded_bytes,
            'verified_existing_objects': verified_existing_objects,
        }

    def download_snapshot(
        self, backup_prefix: str, destination_dir: str | Path, *, encryption_key: bytes,
    ) -> dict:
        """Download, authenticate and publish a verified local snapshot directory."""
        validate_encryption_key(encryption_key)
        backup_prefix, backup_id = self._validated_backup_prefix(backup_prefix)

        with tempfile.TemporaryDirectory(prefix='tgm-r2-download-') as temporary:
            root = Path(temporary)
            encrypted_manifest_path = root / 'manifest.enc'
            manifest_limit = MAX_MANIFEST_SIZE + ENCRYPTED_OVERHEAD
            self._get(
                f'{backup_prefix}/manifest.enc', encrypted_manifest_path, maximum_size=manifest_limit,
            )
            try:
                plaintext_manifest = io.BytesIO()
                with encrypted_manifest_path.open('rb') as source:
                    decrypt_stream(
                        source, plaintext_manifest, encryption_key, backup_id, 'manifest',
                        maximum_size=MAX_MANIFEST_SIZE,
                    )
                content = plaintext_manifest.getvalue()
                envelope = json.loads(content.decode('utf-8'), object_pairs_hook=_json_pairs)
                if not isinstance(envelope, dict) or set(envelope) != {
                    'backup_id', 'format_version', 'manifest', 'objects',
                }:
                    raise R2Error('加密备份清单字段无效')
                if (
                    type(envelope['format_version']) is not int or envelope['format_version'] != 2
                    or envelope['backup_id'] != backup_id.hex()
                ):
                    raise R2Error('加密备份版本或 ID 与对象前缀不一致')
                manifest_bytes = _canonical_json(envelope['manifest'])
                manifest = _read_manifest(manifest_bytes)
                entries = manifest['files']
                objects = envelope['objects']
                if not isinstance(objects, list) or len(objects) != len(entries):
                    raise R2Error('加密备份对象清单与快照文件数不一致')

                snapshot_root = root / 'snapshot'
                snapshot_root.mkdir(mode=0o700)
                expected_entries = {entry['path']: entry for entry in entries}
                seen_paths = set()
                for index, item in enumerate(objects):
                    if not isinstance(item, dict) or set(item) != {
                        'object_id', 'path', 'sha256', 'size',
                    }:
                        raise R2Error('加密备份对象清单项无效')
                    object_id = f'{index:08d}'
                    path = _safe_relative(item['path']).as_posix()
                    entry = expected_entries.get(path)
                    if (
                        item['object_id'] != object_id or path in seen_paths or entry is None
                        or not isinstance(item['sha256'], str) or item['sha256'] != entry['sha256']
                        or type(item['size']) is not int or item['size'] != entry['size']
                    ):
                        raise R2Error('加密备份对象与已认证清单不一致')
                    seen_paths.add(path)
                    encrypted_path = root / f'{object_id}.enc'
                    encrypted_limit = entry['size'] + ENCRYPTED_OVERHEAD
                    self._get(
                        f'{backup_prefix}/file-{object_id}.enc', encrypted_path,
                        maximum_size=encrypted_limit,
                    )
                    destination = snapshot_root / _safe_relative(path)
                    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with encrypted_path.open('rb') as source, destination.open('xb') as output:
                        decrypt_stream(
                            source, output, encryption_key, backup_id, object_id,
                            expected_size=entry['size'], maximum_size=entry['size'],
                        )
                        output.flush()
                        os.fsync(output.fileno())

                if seen_paths != set(expected_entries):
                    raise R2Error('加密备份缺少快照文件')
                with _output_file(snapshot_root, Path(MANIFEST_NAME)) as output:
                    output.write(manifest_bytes)
                verified = load_verified_snapshot(snapshot_root)
                if verified.manifest != manifest:
                    raise R2Error('恢复快照与加密清单不一致')
            except BackupError as error:
                raise R2Error(f'加密备份校验失败：{error}') from error
            except (UnicodeError, ValueError, TypeError, RecursionError) as error:
                if isinstance(error, R2Error):
                    raise
                raise R2Error('加密备份清单无效') from error

            return restore_snapshot(snapshot_root, destination_dir)


def config_from_env(environ=None) -> R2Config:
    """Read explicit R2 variables without printing or retaining the mapping."""
    values = environ if environ is not None else os.environ
    names = {
        'endpoint': 'TGM_R2_ENDPOINT',
        'access_key_id': 'TGM_R2_ACCESS_KEY_ID',
        'secret_access_key': 'TGM_R2_SECRET_ACCESS_KEY',
        'bucket': 'TGM_R2_BUCKET',
        'prefix': 'TGM_R2_PREFIX',
    }
    missing = [env_name for field, env_name in names.items() if field != 'prefix' and not values.get(env_name)]
    if missing:
        raise R2Error('缺少 R2 配置：' + '、'.join(missing))
    return R2Config(**{field: values.get(env_name, '') for field, env_name in names.items()})
