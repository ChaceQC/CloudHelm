"""Authenticated encryption for stored model API keys using stdlib primitives.

Master key material is loaded exclusively from a private file referenced by
CLOUDHELM_MODEL_SECRET_KEY_FILE. Plaintext secrets never enter durable workflow
arguments, command digests, audit payloads, or public API responses.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import os
import secrets
import stat

from pydantic import SecretStr

from modules.collaboration.errors import TaskBoundaryError

SECRET_MASTER_KEY_ENV = "CLOUDHELM_MODEL_SECRET_KEY_FILE"
SECRET_ALGORITHM = "hkdf-hmac-sha256-ctr-v1"
_TAG_PREFIX = b"cloudhelm-model-secret-v1|"
_NONCE_BYTES = 16
_TAG_BYTES = 32
_MAX_SECRET_BYTES = 4096


@dataclass(frozen=True, slots=True)
class EncryptedSecret:
    algorithm: str
    nonce: bytes
    ciphertext: bytes
    tag: bytes
    key_hint: str


def make_key_hint(raw_key: str) -> str:
    """Produce a safe display hint without exposing recoverable key material."""
    trimmed = raw_key.strip()
    if len(trimmed) >= 10:
        return f"{trimmed[:3]}***{trimmed[-4:]}"
    if len(trimmed) >= 5:
        return f"***{trimmed[-2:]}"
    return "****"


def _read_master_key() -> bytes:
    path = os.environ.get(SECRET_MASTER_KEY_ENV)
    if not path:
        raise TaskBoundaryError("model_secret_master_key_not_configured")
    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        descriptor = os.open(path, flags)
    except OSError:
        raise TaskBoundaryError("model_secret_master_key_invalid") from None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size < 32 or info.st_size > 4096:
                raise TaskBoundaryError("model_secret_master_key_invalid")
            if hasattr(os, "geteuid"):
                if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise TaskBoundaryError("model_secret_master_key_invalid")
            raw = handle.read(4097)
    except TaskBoundaryError:
        raise
    except OSError:
        raise TaskBoundaryError("model_secret_master_key_invalid") from None
    material = raw.strip()
    if len(material) < 32:
        raise TaskBoundaryError("model_secret_master_key_invalid")
    # Domain-separated HKDF-Extract style normalization into a 32-byte KEK.
    return hmac.new(b"cloudhelm-model-secret-kek-v1", material, hashlib.sha256).digest()


def secret_store_configured() -> bool:
    """Check whether the master encryption key file is configured and readable."""
    try:
        _read_master_key()
        return True
    except TaskBoundaryError:
        return False


def _aad_bytes(scope_kind: str, project_id: str | None, config_id: str, secret_version_id: str) -> bytes:
    return f"{scope_kind}:{project_id or ''}:{config_id}:{secret_version_id}".encode("utf-8")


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


def _compute_tag(mac_key: bytes, aad: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    mac = hmac.new(mac_key, _TAG_PREFIX, hashlib.sha256)
    mac.update(len(aad).to_bytes(4, "big"))
    mac.update(aad)
    mac.update(nonce)
    mac.update(ciphertext)
    return mac.digest()


def encrypt_api_key(
    api_key: str,
    *,
    scope_kind: str,
    project_id: str | None,
    config_id: str,
    secret_version_id: str,
    master_key: bytes | None = None,
) -> EncryptedSecret:
    """Encrypt one API key bound to its exact scope, config, and secret version."""
    plaintext = api_key.strip().encode("utf-8")
    if not plaintext or len(plaintext) > _MAX_SECRET_BYTES:
        raise TaskBoundaryError("model_api_key_invalid", status_code=422)
    kek = master_key if master_key is not None else _read_master_key()
    nonce = secrets.token_bytes(_NONCE_BYTES)
    enc_key, mac_key = _derive_keys(kek, nonce)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream, strict=True))
    aad = _aad_bytes(scope_kind, project_id, config_id, secret_version_id)
    tag = _compute_tag(mac_key, aad, nonce, ciphertext)
    return EncryptedSecret(
        algorithm=SECRET_ALGORITHM,
        nonce=nonce,
        ciphertext=ciphertext,
        tag=tag,
        key_hint=make_key_hint(api_key),
    )


def decrypt_api_key(
    *,
    algorithm: str,
    nonce: bytes,
    ciphertext: bytes,
    tag: bytes,
    scope_kind: str,
    project_id: str | None,
    config_id: str,
    secret_version_id: str,
    master_key: bytes | None = None,
) -> SecretStr:
    """Verify authenticity in constant time and decrypt one stored API key."""
    if algorithm != SECRET_ALGORITHM or len(nonce) != _NONCE_BYTES or len(tag) != _TAG_BYTES or not ciphertext:
        raise TaskBoundaryError("agent_secret_decryption_failed")
    kek = master_key if master_key is not None else _read_master_key()
    enc_key, mac_key = _derive_keys(kek, nonce)
    aad = _aad_bytes(scope_kind, project_id, config_id, secret_version_id)
    expected_tag = _compute_tag(mac_key, aad, nonce, ciphertext)
    if not hmac.compare_digest(expected_tag, tag):
        raise TaskBoundaryError("agent_secret_decryption_failed")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    try:
        return SecretStr(plaintext.decode("utf-8"))
    except UnicodeDecodeError:
        raise TaskBoundaryError("agent_secret_decryption_failed") from None
