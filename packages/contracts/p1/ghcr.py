"""单平台 GHCR 镜像的批准范围。身份字段只保存凭据编号。"""

from typing import Annotated

from pydantic import Field, StrictBool, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.build_artifacts import ArtifactLimits
from packages.contracts.p1.build_records import BuildArtifactRecord, build_digest

GhcrIdentity = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]


class GhcrImage(Contract):
    project_id: Identifier
    repository: str = Field(
        max_length=240,
        pattern=r"^[a-z0-9]+(-[a-z0-9]+)*/[a-z0-9]+([._-][a-z0-9]+)*$",
    )
    artifact: BuildArtifactRecord
    pull_identity: GhcrIdentity
    max_bytes: int = Field(strict=True, ge=1024, le=ArtifactLimits().max_archive_bytes)
    # Registry 只保存清单、配置和层。还原原始 tar 还需要文件头、顺序和两个布局文件。
    archive_layout: str = Field(min_length=1, max_length=16384)

    @model_validator(mode="after")
    def check_quota(self):
        if self.artifact.archive_bytes > self.max_bytes:
            raise ValueError("ghcr_quota_exceeded")
        return self

    @property
    def role(self):
        return self.artifact.role

    @property
    def reference(self) -> str:
        return f"ghcr.io/{self.repository}@{self.artifact.manifest_digest}"


class GhcrUploadApproval(Contract):
    image: GhcrImage
    push_identity: GhcrIdentity
    approved_for_upload: StrictBool

    @model_validator(mode="after")
    def check_approval(self):
        if not self.approved_for_upload or self.push_identity == self.image.pull_identity:
            raise ValueError("ghcr_upload_not_authorized")
        return self

    @property
    def operation_id(self) -> str:
        return "ghcr-upload-" + build_digest(self)[7:]
