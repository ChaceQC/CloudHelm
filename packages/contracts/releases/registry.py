"""通用容器 Registry 镜像源与项目级 Registry 凭据契约。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.releases.artifacts import ArtifactLimits
from packages.contracts.releases.build_requests import BuildPlatform

MAX_REGISTRY_CREDENTIAL_SECRET_BYTES = 16_384

_REGISTRY_HOST_PATTERN = r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[0-9]{1,5})?$"
_REPOSITORY_PATTERN = r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*$"


class RegistryImageSource(Contract):
    """镜像仓库中的原始镜像来源声明，不包含已验证制品结论。

    仅凭仓库地址、标签或远端探测不能作为有效制品；必须按清单摘要拉回并核对
    平台、清单、配置、各层及归档摘要后，才可写入制品内容与位置记录。
    """

    role: Identifier
    registry_host: str = Field(min_length=1, max_length=255, pattern=_REGISTRY_HOST_PATTERN)
    repository: str = Field(min_length=1, max_length=240, pattern=_REPOSITORY_PATTERN)
    manifest_digest: Digest
    config_digest: Digest
    platform: BuildPlatform = "linux/amd64"
    credential_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    max_bytes: int = Field(
        default_factory=lambda: ArtifactLimits().max_archive_bytes,
        strict=True,
        ge=1024,
        le=ArtifactLimits().max_archive_bytes,
    )
    archive_layout: str | None = Field(
        default=None, min_length=1, max_length=16384, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="before")
    @classmethod
    def reject_unpinned_source(cls, data):
        if isinstance(data, Mapping):
            if "tag" in data:
                raise ValueError("registry_tag_reference_rejected")
            repository = data.get("repository")
            if isinstance(repository, str) and (":" in repository or "@" in repository):
                raise ValueError("registry_tag_reference_rejected")
            manifest_digest = data.get("manifest_digest")
            if not isinstance(manifest_digest, str) or not manifest_digest.strip():
                raise ValueError("registry_manifest_digest_required")
        return data

    @field_validator("registry_host")
    @classmethod
    def check_host_port(cls, value: str) -> str:
        if ":" in value:
            host, port_text = value.rsplit(":", 1)
            port = int(port_text)
            if not host or not (1 <= port <= 65535):
                raise ValueError("registry_host_port_invalid")
        return value

    @field_validator("repository")
    @classmethod
    def check_repository_path(cls, value: str) -> str:
        if ".." in value.split("/"):
            raise ValueError("registry_repository_invalid")
        return value

    @property
    def reference(self) -> str:
        return f"{self.registry_host}/{self.repository}@{self.manifest_digest}"


class CreateRegistryCredentialRequest(Contract):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    registry_host: str = Field(min_length=1, max_length=255, pattern=_REGISTRY_HOST_PATTERN)
    auth_kind: Literal["basic", "bearer"] = "basic"
    username: str | None = Field(default=None, min_length=1, max_length=255)
    secret: SecretStr

    @model_validator(mode="after")
    def validate_secret(self) -> "CreateRegistryCredentialRequest":
        raw = self.secret.get_secret_value()
        if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
            raise ValueError("registry_credential_secret_invalid")
        if len(raw.encode("utf-8")) > MAX_REGISTRY_CREDENTIAL_SECRET_BYTES:
            raise ValueError("registry_credential_secret_too_large")
        if self.auth_kind == "basic" and not self.username:
            raise ValueError("registry_credential_username_required")
        if self.auth_kind == "bearer" and self.username is not None:
            raise ValueError("registry_credential_username_unsupported")
        return self


class RegistryCredentialView(Contract):
    credential_id: Identifier
    project_id: Identifier
    name: str = Field(min_length=1, max_length=80)
    registry_host: str = Field(min_length=1, max_length=255)
    auth_kind: Literal["basic", "bearer"]
    username: str | None = None
    secret_sha256: Digest
    status: Literal["active", "revoked"]
    created_by: Identifier
    created_at: UtcTimestamp
    revoked_at: UtcTimestamp | None = None


class RegistryCredentialListView(Contract):
    items: tuple[RegistryCredentialView, ...] = Field(default=(), max_length=128)
