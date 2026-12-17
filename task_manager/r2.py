"""Explicit Cloudflare R2 upload for verified local snapshots.

This module contains only an S3-compatible PUT client. It never runs from
runtime startup. Callers must invoke an explicit upload command with dedicated
R2 credentials. No credential values are included in errors or logs.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .backup import MANIFEST_NAME, load_verified_snapshot


class R2Error(ValueError):
    """R2 configuration or upload failure without secret material."""


def _upload_error(status: int) -> R2Error:
    message = f'R2 上传失败，HTTP 状态 {status}'
    if status in (409, 412):
        message += '：对象已存在或写入冲突，未覆盖。请核对已有备份或改用新前缀'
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
    secret_access_key: str
    bucket: str
    prefix: str = ''

    def __post_init__(self):
        parsed = urllib.parse.urlsplit(self.endpoint.rstrip('/'))
        if parsed.scheme != 'https' or not parsed.netloc or parsed.path not in ('', '/'):
            raise R2Error('R2 endpoint 必须是无路径的 HTTPS 地址')
        if not self.access_key_id or any(ch.isspace() for ch in self.access_key_id):
            raise R2Error('R2 access key 无效')
        if not self.secret_access_key or any(ch.isspace() for ch in self.secret_access_key):
            raise R2Error('R2 secret key 无效')
        if not self.bucket or '/' in self.bucket or any(ch.isspace() for ch in self.bucket):
            raise R2Error('R2 bucket 无效')
        object.__setattr__(self, 'endpoint', self.endpoint.rstrip('/'))
        object.__setattr__(self, 'prefix', _prefix(self.prefix))


class R2Client:
    """Small S3-compatible R2 PUT client with injectable transport."""

    def __init__(self, config: R2Config, *, timeout=30, opener=None, clock=None):
        if type(timeout) not in (int, float) or timeout <= 0:
            raise R2Error('R2 超时必须是正数')
        self.config = config
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _request(self, key: str, payload: bytes, now: datetime):
        parsed = urllib.parse.urlsplit(self.config.endpoint)
        object_path = f'{self.config.bucket}/{key}'
        canonical_uri = '/' + _quote_path(object_path)
        host = parsed.netloc
        payload_hash = hashlib.sha256(payload).hexdigest()
        timestamp = now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        day = timestamp[:8]
        scope = f'{day}/auto/s3/aws4_request'
        headers = {
            'content-type': 'application/octet-stream',
            'host': host,
            'if-none-match': '*',
            'x-amz-content-sha256': payload_hash,
            'x-amz-date': timestamp,
        }
        canonical_headers = ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers))
        signed_headers = ';'.join(sorted(headers))
        canonical_request = '\n'.join((
            'PUT', canonical_uri, '', canonical_headers, signed_headers, payload_hash,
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
        request = urllib.request.Request(
            urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, canonical_uri, '', '')),
            data=payload,
            method='PUT',
            headers={**headers, 'Authorization': authorization},
        )
        try:
            with self.opener(request, timeout=self.timeout) as response:
                status = getattr(response, 'status', None)
                if status is None:
                    status = response.getcode()
                if not 200 <= status < 300:
                    raise _upload_error(status)
        except urllib.error.HTTPError as error:
            error.close()
            raise _upload_error(error.code) from None
        except (OSError, http.client.HTTPException):
            raise R2Error('R2 上传结果未确认，请检查网络和已有备份') from None

    def upload_snapshot(self, snapshot_dir: str | Path) -> dict:
        """Verify and upload all snapshot files, returning a redacted summary."""
        snapshot = load_verified_snapshot(snapshot_dir)
        snapshot_tag = hashlib.sha256(snapshot.manifest_bytes).hexdigest()[:20]
        snapshot_prefix = '/'.join(part for part in (self.config.prefix, f'snapshot-{snapshot_tag}') if part)
        uploaded = []

        def put(name: str, payload: bytes):
            key = f'{snapshot_prefix}/{name}'
            self._request(key, payload, self.clock())
            uploaded.append({'key': key, 'size': len(payload)})

        for entry in sorted(snapshot.manifest['files'], key=lambda item: item['path']):
            put(entry['path'], snapshot.read_payload(entry))
        # A file may have changed after its own PUT. Publish only a complete,
        # unchanged snapshot, using the exact bytes that named this prefix.
        snapshot.check_files()
        put(MANIFEST_NAME, snapshot.checked_manifest())
        return {'bucket': self.config.bucket, 'prefix': snapshot_prefix, 'uploaded': uploaded}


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
