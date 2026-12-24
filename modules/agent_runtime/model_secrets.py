"""模型 API Key 认证加密，复用通用 secret_box 并绑定独立的模型主密钥。"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import SecretStr

from modules.collaboration.errors import TaskBoundaryError
from modules.secret_box import SECRET_ALGORITHM, decrypt_bytes, encrypt_bytes, read_master_key

SECRET_MASTER_KEY_ENV = "CLOUDHELM_MODEL_SECRET_KEY_FILE"
_KEK_DOMAIN = b"cloudhelm-model-secret-kek-v1"
_TAG_PREFIX = b"cloudhelm-model-secret-v1|"
_MAX_SECRET_BYTES = 4096


@dataclass(frozen=True, slots=True)
class EncryptedSecret:
    algorithm: str
    nonce: bytes
    ciphertext: bytes
    tag: bytes
    key_hint: str


def make_key_hint(raw_key: str) -> str:
    """生成用于界面展示的脱敏提示。"""
    trimmed = raw_key.strip()
    if len(trimmed) >= 10:
        return f"{trimmed[:3]}***{trimmed[-4:]}"
    if len(trimmed) >= 5:
        return f"***{trimmed[-2:]}"
    return "****"


def _read_master_key() -> bytes:
    return read_master_key(
        SECRET_MASTER_KEY_ENV,
        kek_domain=_KEK_DOMAIN,
        unconfigured_code="model_secret_master_key_not_configured",
        invalid_code="model_secret_master_key_invalid",
    )


def secret_store_configured() -> bool:
    try:
        _read_master_key()
        return True
    except TaskBoundaryError:
        return False


def _aad_bytes(scope_kind: str, project_id: str | None, config_id: str, secret_version_id: str) -> bytes:
    return f"{scope_kind}:{project_id or ''}:{config_id}:{secret_version_id}".encode("utf-8")


def encrypt_api_key(
    api_key: str,
    *,
    scope_kind: str,
    project_id: str | None,
    config_id: str,
    secret_version_id: str,
    master_key: bytes | None = None,
) -> EncryptedSecret:
    plaintext = api_key.strip().encode("utf-8")
    kek = master_key if master_key is not None else _read_master_key()
    encrypted = encrypt_bytes(
        plaintext,
        kek=kek,
        aad=_aad_bytes(scope_kind, project_id, config_id, secret_version_id),
        tag_prefix=_TAG_PREFIX,
        max_bytes=_MAX_SECRET_BYTES,
        invalid_code="model_api_key_invalid",
    )
    return EncryptedSecret(
        algorithm=encrypted.algorithm,
        nonce=encrypted.nonce,
        ciphertext=encrypted.ciphertext,
        tag=encrypted.tag,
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
    kek = master_key if master_key is not None else _read_master_key()
    plaintext = decrypt_bytes(
        algorithm=algorithm,
        nonce=nonce,
        ciphertext=ciphertext,
        tag=tag,
        kek=kek,
        aad=_aad_bytes(scope_kind, project_id, config_id, secret_version_id),
        tag_prefix=_TAG_PREFIX,
        failed_code="agent_secret_decryption_failed",
    )
    try:
        return SecretStr(plaintext.decode("utf-8"))
    except UnicodeDecodeError:
        raise TaskBoundaryError("agent_secret_decryption_failed") from None
