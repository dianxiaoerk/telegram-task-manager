"""Authenticated encryption for backup objects stored outside the host."""
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .backup import BackupError


MAGIC = b'TGMENC02'
NONCE_SIZE = 12
TAG_SIZE = 16
CHUNK_SIZE = 1024 * 1024
ENCRYPTED_OVERHEAD = len(MAGIC) + NONCE_SIZE + TAG_SIZE


def encryption_key_from_env(environ=None) -> bytes:
    values = environ if environ is not None else os.environ
    encoded = values.get('TGM_BACKUP_ENCRYPTION_KEY', '')
    if not isinstance(encoded, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', encoded):
        raise BackupError('TGM_BACKUP_ENCRYPTION_KEY 必须是 64 位十六进制密钥')
    return bytes.fromhex(encoded)


def validate_encryption_key(key: bytes):
    if not isinstance(key, bytes) or len(key) != 32:
        raise BackupError('备份加密密钥必须是 32 字节')


def _validate_context(key: bytes, backup_id: bytes, object_id: str) -> bytes:
    validate_encryption_key(key)
    if not isinstance(backup_id, bytes) or len(backup_id) != 16:
        raise BackupError('备份 ID 必须是 16 字节')
    if object_id != 'manifest':
        if not isinstance(object_id, str) or not re.fullmatch(r'[0-9]{8}', object_id):
            raise BackupError('备份对象编号无效')
    info = b'tgm-r2-backup-v2/' + object_id.encode('ascii')
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=backup_id, info=info).derive(key)


def encrypt_stream(chunks: Iterable[bytes], output: BinaryIO, key: bytes, backup_id: bytes, object_id: str) -> int:
    """Write a versioned AES-GCM object and return its encoded byte count."""
    object_key = _validate_context(key, backup_id, object_id)
    nonce = os.urandom(NONCE_SIZE)
    header = MAGIC + nonce
    encryptor = Cipher(algorithms.AES(object_key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header + backup_id + object_id.encode('ascii'))
    if output.write(header) != len(header):
        raise BackupError('加密备份写入失败')
    size = len(header)
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise BackupError('备份加密输入必须是字节流')
        if chunk:
            encrypted = encryptor.update(chunk)
            if output.write(encrypted) != len(encrypted):
                raise BackupError('加密备份写入失败')
            size += len(encrypted)
    final = encryptor.finalize()
    if final and output.write(final) != len(final):
        raise BackupError('加密备份写入失败')
    if output.write(encryptor.tag) != len(encryptor.tag):
        raise BackupError('加密备份写入失败')
    return size + len(final) + len(encryptor.tag)


def decrypt_stream(
    source: BinaryIO,
    output: BinaryIO,
    key: bytes,
    backup_id: bytes,
    object_id: str,
    *,
    expected_size: int | None = None,
    maximum_size: int | None = None,
) -> int:
    """Authenticate a complete object before callers publish its private output."""
    object_key = _validate_context(key, backup_id, object_id)
    try:
        start = source.tell()
        source.seek(0, os.SEEK_END)
        end = source.tell()
        source.seek(start)
    except (AttributeError, OSError) as error:
        raise BackupError('加密备份必须来自可定位文件') from error

    header_size = len(MAGIC) + NONCE_SIZE
    encoded_size = end - start
    if encoded_size < header_size + TAG_SIZE:
        raise BackupError('加密备份文件不完整')
    header = source.read(header_size)
    if len(header) != header_size or header[:len(MAGIC)] != MAGIC:
        raise BackupError('加密备份格式或版本无效')
    nonce = header[len(MAGIC):]
    source.seek(end - TAG_SIZE)
    tag = source.read(TAG_SIZE)
    if len(tag) != TAG_SIZE:
        raise BackupError('加密备份认证标签缺失')

    decryptor = Cipher(algorithms.AES(object_key), modes.GCM(nonce, tag)).decryptor()
    decryptor.authenticate_additional_data(header + backup_id + object_id.encode('ascii'))
    remaining = encoded_size - header_size - TAG_SIZE
    source.seek(start + header_size)
    plaintext_size = 0
    try:
        while remaining:
            chunk = source.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                raise BackupError('加密备份数据被截断')
            remaining -= len(chunk)
            plaintext = decryptor.update(chunk)
            plaintext_size += len(plaintext)
            if maximum_size is not None and plaintext_size > maximum_size:
                raise BackupError('解密后的备份对象超出允许大小')
            if plaintext and output.write(plaintext) != len(plaintext):
                raise BackupError('解密备份写入失败')
        final = decryptor.finalize()
    except InvalidTag as error:
        raise BackupError('备份密钥错误或加密对象已被篡改') from error
    plaintext_size += len(final)
    if maximum_size is not None and plaintext_size > maximum_size:
        raise BackupError('解密后的备份对象超出允许大小')
    if expected_size is not None and plaintext_size != expected_size:
        raise BackupError('解密后的备份对象大小与清单不一致')
    if final and output.write(final) != len(final):
        raise BackupError('解密备份写入失败')
    return plaintext_size
