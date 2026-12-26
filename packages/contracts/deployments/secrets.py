"""Hub 托管的环境密钥（环境变量与机密文件）和环境配置文件契约。"""

from __future__ import annotations

import base64
import re

from pydantic import Field, SecretStr, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import SecretVersionReference
from packages.contracts.releases.compose import SecretSlotKind

MAX_SECRET_BYTES = 262_144
MAX_CONFIG_FILE_BYTES = 65_536

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_SLOT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
_SECRET_HINT_RE = re.compile(r"(?:BEGIN\s+[A-Z0-9 ]*PRIVATE KEY|sk-[A-Za-z0-9_-]{20,})")


class CreateEnvironmentSecretRequest(Contract):
    name: str = Field(min_length=1, max_length=80)
    kind: SecretSlotKind
    value: SecretStr | None = None
    content_base64: SecretStr | None = None
    filename: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def validate_payload(self) -> "CreateEnvironmentSecretRequest":
        if self.kind == "env":
            if not _ENV_NAME_RE.fullmatch(self.name):
                raise ValueError("environment_secret_name_invalid")
            if self.value is None or self.content_base64 is not None or self.filename is not None:
                raise ValueError("environment_secret_payload_invalid")
            raw = self.value.get_secret_value()
            if not raw or "\x00" in raw:
                raise ValueError("environment_secret_value_invalid")
            encoded = raw.encode("utf-8")
            if not 1 <= len(encoded) <= MAX_SECRET_BYTES:
                raise ValueError("environment_secret_too_large")
        else:
            if not _SLOT_NAME_RE.fullmatch(self.name):
                raise ValueError("environment_secret_name_invalid")
            if self.content_base64 is None or self.value is not None:
                raise ValueError("environment_secret_payload_invalid")
            if self.filename is not None and not _SAFE_FILENAME_RE.fullmatch(self.filename):
                raise ValueError("environment_secret_filename_invalid")
            b64 = self.content_base64.get_secret_value().strip()
            if not b64 or len(b64) > 360_000:
                raise ValueError("environment_secret_too_large")
            try:
                decoded = base64.b64decode(b64, validate=True)
            except (ValueError, TypeError):
                raise ValueError("environment_secret_base64_invalid") from None
            if not 1 <= len(decoded) <= MAX_SECRET_BYTES:
                raise ValueError("environment_secret_too_large")
        return self


class EnvironmentSecretView(Contract):
    secret_version_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    name: str = Field(min_length=1, max_length=80)
    version: Revision = Field(ge=1)
    secret_ref: SecretVersionReference
    kind: SecretSlotKind
    content_sha256: Digest
    size_bytes: int = Field(strict=True, ge=1, le=MAX_SECRET_BYTES)
    filename: str | None = None
    created_by: Identifier
    created_at: UtcTimestamp
    revoked_at: UtcTimestamp | None = None
    adopted_services: tuple[str, ...] = Field(default=(), max_length=16)
    live_services: tuple[str, ...] = Field(default=(), max_length=16)


class EnvironmentSecretListView(Contract):
    items: tuple[EnvironmentSecretView, ...] = Field(default=(), max_length=256)


class CreateEnvironmentConfigFileRequest(Contract):
    slot_name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    content_utf8: str = Field(max_length=MAX_CONFIG_FILE_BYTES)

    @model_validator(mode="after")
    def validate_content(self) -> "CreateEnvironmentConfigFileRequest":
        if "\x00" in self.content_utf8 or _SECRET_HINT_RE.search(self.content_utf8):
            raise ValueError("environment_config_file_content_unsafe")
        if len(self.content_utf8.encode("utf-8")) > MAX_CONFIG_FILE_BYTES:
            raise ValueError("environment_config_file_too_large")
        return self


class EnvironmentConfigFileView(Contract):
    file_version_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    slot_name: str = Field(min_length=1, max_length=80)
    version: Revision = Field(ge=1)
    content_sha256: Digest
    size_bytes: int = Field(strict=True, ge=0, le=MAX_CONFIG_FILE_BYTES)
    content_utf8: str = Field(max_length=MAX_CONFIG_FILE_BYTES)
    created_by: Identifier
    created_at: UtcTimestamp
    adopted_services: tuple[str, ...] = Field(default=(), max_length=16)
    live_services: tuple[str, ...] = Field(default=(), max_length=16)


class EnvironmentConfigFileListView(Contract):
    items: tuple[EnvironmentConfigFileView, ...] = Field(default=(), max_length=256)
