"""单个 OCI 镜像的内容记录、存放位置和部署读取路径契约。"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal

import rfc8785
from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import EngineeringRef, UtcTimestamp
from packages.contracts.releases.build_requests import BuildArtifactRole, BuildPlatform

OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYER = "application/vnd.oci.image.layer.v1.tar"
OCI_LAYER_GZIP = "application/vnd.oci.image.layer.v1.tar+gzip"
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
MAX_MEMBERS = 8192
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_LAYERS = 2048
MAX_RECEIPT_BYTES = 1024 * 1024
ArtifactStorageId = Annotated[str, Field(pattern=r"^oci-[0-9a-f]{64}$")]


class ArtifactLimits(Contract):
    """Logical intake bounds, independent of Runner physical storage quotas."""

    max_archive_bytes: int = Field(default=1024**3, strict=True, ge=1024, le=MAX_ARCHIVE_BYTES)
    max_members: int = Field(default=4096, strict=True, ge=4, le=MAX_MEMBERS)
    max_json_bytes: int = Field(default=4 * 1024 * 1024, strict=True, ge=256, le=MAX_JSON_BYTES)
    max_layers: int = Field(default=1024, strict=True, ge=0, le=MAX_LAYERS)


class OciDescriptor(Contract):
    media_type: Literal[
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.config.v1+json",
        "application/vnd.oci.image.layer.v1.tar",
        "application/vnd.oci.image.layer.v1.tar+gzip",
    ]
    digest: Digest
    size_bytes: int = Field(strict=True, ge=0, le=MAX_ARCHIVE_BYTES)


ARTIFACT_CONTENT_SCHEMA = "artifact-content-r1"


class ArtifactContent(Contract):
    schema_revision: Literal["artifact-content-r1"] = ARTIFACT_CONTENT_SCHEMA
    storage_id: ArtifactStorageId
    archive_digest: Digest
    archive_bytes: int = Field(strict=True, ge=1024, le=MAX_ARCHIVE_BYTES)
    platform: BuildPlatform = "linux/amd64"
    manifest: OciDescriptor
    config: OciDescriptor
    image_id: Digest
    layers: tuple[OciDescriptor, ...] = Field(max_length=MAX_LAYERS)

    @model_validator(mode="after")
    def check_content_identity(self):
        if self.storage_id != "oci-" + self.archive_digest.removeprefix("sha256:"):
            raise ValueError("artifact_storage_identity_mismatch")
        if self.manifest.media_type != OCI_MANIFEST or self.config.media_type != OCI_CONFIG:
            raise ValueError("artifact_metadata_media_type_invalid")
        if self.image_id != self.config.digest:
            raise ValueError("artifact_image_identity_mismatch")
        if any(layer.media_type not in {OCI_LAYER, OCI_LAYER_GZIP} for layer in self.layers):
            raise ValueError("artifact_layer_media_type_invalid")
        descriptors = (self.manifest, self.config, *self.layers)
        by_digest = {entry.digest: entry for entry in descriptors}
        if any(by_digest[entry.digest] != entry for entry in descriptors):
            raise ValueError("artifact_descriptor_identity_conflict")
        return self


def artifact_content_bytes(content: ArtifactContent) -> bytes:
    """Versioned receipt metadata, separate from archive/config/blob digests."""
    if type(content) is not ArtifactContent:
        raise TypeError("artifact_content_type_invalid")
    encoded = rfc8785.dumps(content.model_dump(mode="json"))
    if len(encoded) > MAX_RECEIPT_BYTES:
        raise ValueError("artifact_receipt_too_large")
    return encoded


def artifact_content_ref(content: ArtifactContent) -> EngineeringRef:
    digest = "sha256:" + hashlib.sha256(artifact_content_bytes(content)).hexdigest()
    return EngineeringRef(
        kind="artifact", object_id=content.storage_id, revision=content.schema_revision,
        authority="artifacts", digest=digest, digest_algorithm="sha256",
    )


ArtifactStoreKind = Literal["hub", "node_archive_store"]
ArtifactLocationStatus = Literal["verified", "corrupted", "disabled"]
ArtifactDeliveryMode = Literal["node_local", "hub_pull"]
ArtifactSourceKind = Literal["build", "registry_download"]


class ArtifactLocationRecord(Contract):
    """某份制品内容在 Hub 或节点归档库中的一条副本位置记录。"""

    location_id: Identifier
    project_id: Identifier
    archive_digest: Digest
    storage_id: ArtifactStorageId
    store_kind: ArtifactStoreKind
    archive_store_id: Identifier | None = None
    runner_id: Identifier | None = None
    physical_host_id: Identifier | None = None
    status: ArtifactLocationStatus
    last_verified_at: UtcTimestamp
    last_error_code: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def check_location_binding(self):
        if self.storage_id != "oci-" + self.archive_digest.removeprefix("sha256:"):
            raise ValueError("artifact_storage_identity_mismatch")
        if self.store_kind == "hub":
            if self.archive_store_id is not None or self.runner_id is not None:
                raise ValueError("artifact_location_scope_invalid")
        elif self.archive_store_id is None:
            raise ValueError("artifact_location_scope_invalid")
        return self


class ArtifactDeliveryRoute(Contract):
    """部署计划中为单个服务选定的制品读取路径。"""

    role: BuildArtifactRole
    storage_id: ArtifactStorageId
    archive_digest: Digest
    platform: BuildPlatform = "linux/amd64"
    location_id: Identifier
    mode: ArtifactDeliveryMode
    archive_store_id: Identifier | None = None
    runner_id: Identifier | None = None

    @model_validator(mode="after")
    def check_route_binding(self):
        if self.storage_id != "oci-" + self.archive_digest.removeprefix("sha256:"):
            raise ValueError("artifact_storage_identity_mismatch")
        if self.mode == "node_local":
            if self.archive_store_id is None:
                raise ValueError("artifact_route_scope_invalid")
        elif self.archive_store_id is not None or self.runner_id is not None:
            raise ValueError("artifact_route_scope_invalid")
        return self


class MissingArtifactLocation(Contract):
    """无法为目标安装找到可用副本时记录缺失服务与制品摘要。"""

    role: BuildArtifactRole
    archive_digest: Digest
    storage_id: ArtifactStorageId
    reason: Identifier

    @model_validator(mode="after")
    def check_missing_identity(self):
        if self.storage_id != "oci-" + self.archive_digest.removeprefix("sha256:"):
            raise ValueError("artifact_storage_identity_mismatch")
        return self


class ArtifactDeliveryResolution(Contract):
    """一次部署规划对全部服务解析出的制品读取路径及缺失项。"""

    routes: tuple[ArtifactDeliveryRoute, ...] = Field(default=(), max_length=16)
    missing: tuple[MissingArtifactLocation, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def check_unique_roles(self):
        route_roles = [item.role for item in self.routes]
        missing_roles = [item.role for item in self.missing]
        if (
            len(set(route_roles)) != len(route_roles)
            or len(set(missing_roles)) != len(missing_roles)
            or set(route_roles) & set(missing_roles)
        ):
            raise ValueError("artifact_resolution_roles_conflict")
        return self

    @property
    def ok(self) -> bool:
        return not self.missing

    def routes_by_role(self) -> dict[str, ArtifactDeliveryRoute]:
        return {item.role: item for item in self.routes}

    def missing_by_role(self) -> dict[str, MissingArtifactLocation]:
        return {item.role: item for item in self.missing}

    def route_for(self, role: str) -> ArtifactDeliveryRoute | None:
        return self.routes_by_role().get(role)
