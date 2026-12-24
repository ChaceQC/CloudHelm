"""基于标准库实现的通用认证加密封装（HKDF 风格密钥派生 + HMAC-CTR + AAD）。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import os
import secrets
import stat

from modules.collaboration.errors import TaskBoundaryError

SECRET_ALGORITHM = "hkdf-hmac-sha256-ctr-v1"
NONCE_BYTES = 16
TAG_BYTES = 32
ENVELOPE_MAGIC = b"CHSB1"
ENVELOPE_OVERHEAD = len(ENVELOPE_MAGIC) + NONCE_BYTES + TAG_BYTES


@dataclass(frozen=True, slots=True)
class EncryptedPayload:
    algorithm: str
    nonce: bytes
    ciphertext: bytes
    tag: bytes


def read_master_key(
    env_var: str,
    *,
    kek_domain: bytes,
    unconfigured_code: str,
    invalid_code: str,
) -> bytes:
    """从私有 0600 文件读取主密钥并派生 32 字节 KEK，不做任何跨用途回退。"""
    path = os.environ.get(env_var)
    if not path:
        raise TaskBoundaryError(unconfigured_code)
    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        descriptor = os.open(path, flags)
    except OSError:
        raise TaskBoundaryError(invalid_code) from None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size < 32 or info.st_size > 4096:
                raise TaskBoundaryError(invalid_code)
            if hasattr(os, "geteuid"):
                if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise TaskBoundaryError(invalid_code)
            raw = handle.read(4097)
    except TaskBoundaryError:
        raise
    except OSError:
        raise TaskBoundaryError(invalid_code) from None
    material = raw.strip()
    if len(material) < 32:
        raise TaskBoundaryError(invalid_code)
    return hmac.new(kek_domain, material, hashlib.sha256).digest()


def _derive_keys(kek: bytes, nonce: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(kek, nonce + b"|enc|v1", hashlib.sha256).digest()
    mac_key = hmac.new(kek, nonce + b"|mac|v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = bytearray()
    counter = 0
    while len(blocks) < length:
        blocks.extend(hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    return bytes(blocks[:length])


def _compute_tag(mac_key: bytes, tag_prefix: bytes, aad: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    mac = hmac.new(mac_key, tag_prefix, hashlib.sha256)
    mac.update(len(aad).to_bytes(4, "big"))
    mac.update(aad)
    mac.update(nonce)
    mac.update(ciphertext)
    return mac.digest()


def encrypt_bytes(
    plaintext: bytes,
    *,
    kek: bytes,
    aad: bytes,
    tag_prefix: bytes,
    max_bytes: int,
    invalid_code: str,
) -> EncryptedPayload:
    if not plaintext or len(plaintext) > max_bytes:
        raise TaskBoundaryError(invalid_code, status_code=422)
    nonce = secrets.token_bytes(NONCE_BYTES)
    enc_key, mac_key = _derive_keys(kek, nonce)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream, strict=True))
    tag = _compute_tag(mac_key, tag_prefix, aad, nonce, ciphertext)
    return EncryptedPayload(
        algorithm=SECRET_ALGORITHM,
        nonce=nonce,
        ciphertext=ciphertext,
        tag=tag,
    )


def decrypt_bytes(
    *,
    algorithm: str,
    nonce: bytes,
    ciphertext: bytes,
    tag: bytes,
    kek: bytes,
    aad: bytes,
    tag_prefix: bytes,
    failed_code: str,
) -> bytes:
    if algorithm != SECRET_ALGORITHM or len(nonce) != NONCE_BYTES or len(tag) != TAG_BYTES or not ciphertext:
        raise TaskBoundaryError(failed_code)
    enc_key, mac_key = _derive_keys(kek, nonce)
    expected_tag = _compute_tag(mac_key, tag_prefix, aad, nonce, ciphertext)
    if not hmac.compare_digest(expected_tag, tag):
        raise TaskBoundaryError(failed_code)
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))


def seal_envelope(
    plaintext: bytes,
    *,
    kek: bytes,
    aad: bytes,
    tag_prefix: bytes,
    max_bytes: int,
    invalid_code: str,
) -> bytes:
    payload = encrypt_bytes(
        plaintext, kek=kek, aad=aad, tag_prefix=tag_prefix, max_bytes=max_bytes, invalid_code=invalid_code,
    )
    return ENVELOPE_MAGIC + payload.nonce + payload.tag + payload.ciphertext


def open_envelope(
    blob: bytes,
    *,
    kek: bytes,
    aad: bytes,
    tag_prefix: bytes,
    failed_code: str,
) -> bytes:
    if len(blob) <= ENVELOPE_OVERHEAD or not blob.startswith(ENVELOPE_MAGIC):
        raise TaskBoundaryError(failed_code)
    offset = len(ENVELOPE_MAGIC)
    nonce = blob[offset : offset + NONCE_BYTES]
    tag = blob[offset + NONCE_BYTES : offset + NONCE_BYTES + TAG_BYTES]
    ciphertext = blob[offset + NONCE_BYTES + TAG_BYTES :]
    return decrypt_bytes(
        algorithm=SECRET_ALGORITHM,
        nonce=nonce,
        ciphertext=ciphertext,
        tag=tag,
        kek=kek,
        aad=aad,
        tag_prefix=tag_prefix,
        failed_code=failed_code,
    )
