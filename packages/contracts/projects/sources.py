"""仓库登记、只读源码版本、导入/拉取与推送契约。"""

import hashlib
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, AnyHttpUrl, Field, SecretStr, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.workspaces.git import GitObjectId, RegisteredGitSource, git_branch_ref, workspace_path
from packages.contracts.workspaces.records import GitSourceRecord

SOURCE_REVISION_SCHEMA = "source-revision-r1"
SourceRevisionOriginKind = Literal["git_url", "empty_repo", "git_fetch", "merge"]
RepositoryKind = Literal["managed_bare", "external"]


def make_source_revision_id(repository_id: str, commit_sha: str, subdirectory: str = "") -> str:
    """按仓库、提交和子目录生成稳定的源码版本编号，重复登记同一提交时复用同一行。"""
    digest = hashlib.sha256(f"{repository_id}:{commit_sha}:{subdirectory}".encode("utf-8")).hexdigest()[:32]
    return f"srev-{digest}"


def revision_git_ref(source_revision_id: str) -> str:
    """生成托管裸仓中用于长期保活的私有引用路径。"""
    return f"refs/cloudhelm/revisions/{source_revision_id}"


class SourceRevisionRecord(Contract):
    schema_revision: Literal["source-revision-r1"] = SOURCE_REVISION_SCHEMA
    source_revision_id: Identifier
    project_id: Identifier
    repository_id: Identifier
    branch: str = Field(min_length=12, max_length=200)
    commit_sha: GitObjectId
    subdirectory: str = ""
    tree_id: GitObjectId
    file_manifest_digest: Digest
    git_ref: str = Field(min_length=1, max_length=256)
    origin_kind: SourceRevisionOriginKind
    origin_operation_id: Identifier | None = None
    created_at: UtcTimestamp

    @field_validator("branch")
    @classmethod
    def check_branch(cls, value: str) -> str:
        return git_branch_ref(value)

    @field_validator("subdirectory")
    @classmethod
    def check_subdirectory(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)

    @model_validator(mode="after")
    def check_identity(self):
        expected_id = make_source_revision_id(self.repository_id, self.commit_sha, self.subdirectory)
        if self.source_revision_id != expected_id:
            raise ValueError("source_revision_id_mismatch")
        if self.git_ref != revision_git_ref(self.source_revision_id):
            raise ValueError("source_revision_git_ref_mismatch")
        return self


class SourceImportRegistration(Contract):
    schema_revision: Literal["source-registration-r2"] = "source-registration-r2"
    operation_id: Identifier
    receipt_digest: Digest
    source_revision_id: Identifier
    source_record: GitSourceRecord
    source_ref: EngineeringRef

    @model_validator(mode="after")
    def check_source(self):
        expect_kind(self.source_ref, "source")
        if (self.source_ref.object_id != self.source_record.source.source_id
                or self.source_ref.authority != "projects"):
            raise ValueError("source_registration_reference_mismatch")
        return self


SourceImportKind = Literal["git_url", "empty_repo"]
SourceOperationKind = Literal["git_url", "empty_repo", "git_fetch"]
GitCredentialKind = Literal["https_basic", "ssh_key"]
GitCredentialStatus = Literal["active", "revoked"]
MAX_GIT_CREDENTIAL_BYTES = 65_536

_SCP_SSH_RE = re.compile(
    r"^([A-Za-z0-9._-]+)@([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:]+\]):([A-Za-z0-9._~/@+-]+)$"
)
_SSH_USER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$|^[0-9A-Fa-f:]+$")


def _has_unsafe_url_chars(value: str) -> bool:
    return any(c in "\\?#" or c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)


def is_ssh_repository_url(value: str) -> bool:
    return value.startswith("ssh://") or bool(_SCP_SSH_RE.fullmatch(value))


def _git_repository_url(value: str) -> str:
    if not value or value.startswith("-") or _has_unsafe_url_chars(value):
        raise ValueError("git_repository_url_invalid")
    if value.startswith(("https://", "http://")):
        scheme = "https://" if value.startswith("https://") else "http://"
        authority = value.removeprefix(scheme).split("/", 1)[0]
        if not authority or "@" in authority or re.search(r"%(?![A-Fa-f0-9]{2})", value):
            raise ValueError("git_repository_url_invalid")
        try:
            AnyHttpUrl(value)
        except ValueError:
            raise ValueError("git_repository_url_invalid") from None
        return value
    if value.startswith("ssh://"):
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("git_repository_url_invalid") from None
        host = parsed.hostname or ""
        if (parsed.scheme != "ssh" or parsed.password is not None or parsed.query or parsed.fragment
                or not host or host.startswith("-") or not _SSH_HOST_RE.fullmatch(host)
                or (parsed.username is not None and not _SSH_USER_RE.fullmatch(parsed.username))
                or (port is not None and not 1 <= port <= 65535)
                or not parsed.path.startswith("/") or not parsed.path.strip("/")
                or ".." in parsed.path.split("/")):
            raise ValueError("git_repository_url_invalid")
        return value
    if "://" in value:
        raise ValueError("git_repository_url_invalid")
    match = _SCP_SSH_RE.fullmatch(value)
    if not match:
        raise ValueError("git_repository_url_invalid")
    repo_path = match.group(3)
    if repo_path.startswith("-") or ".." in repo_path.split("/"):
        raise ValueError("git_repository_url_invalid")
    return value


def normalize_target_branch(value: str) -> str:
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        raise ValueError("git_target_branch_invalid")
    normalized = value if value.startswith("refs/") else "refs/heads/" + value
    return git_branch_ref(normalized)


GitRepositoryUrl = Annotated[str, Field(min_length=3, max_length=1024), AfterValidator(_git_repository_url)]


class CreateGitCredentialRequest(Contract):
    kind: GitCredentialKind
    label: str = Field(min_length=1, max_length=120)
    username: str | None = Field(default=None, min_length=1, max_length=160)
    token: SecretStr | None = None
    private_key_pem: SecretStr | None = None
    known_hosts: str | None = Field(default=None, max_length=16_384)

    @model_validator(mode="after")
    def check_payload(self):
        label = self.label.strip()
        if not label or any(ord(c) < 32 or ord(c) == 127 for c in label):
            raise ValueError("git_credential_label_invalid")
        if self.kind == "https_basic":
            if self.username is None or self.token is None:
                raise ValueError("git_credential_https_fields_required")
            if self.private_key_pem is not None or self.known_hosts is not None:
                raise ValueError("git_credential_unexpected_ssh_fields")
            if any(c in "\r\n\x00" for c in self.username):
                raise ValueError("git_credential_username_invalid")
            raw_token = self.token.get_secret_value()
            if not raw_token or any(c in "\r\n\x00" for c in raw_token) or len(raw_token.encode("utf-8")) > 4096:
                raise ValueError("git_credential_token_invalid")
        else:
            if self.private_key_pem is None:
                raise ValueError("git_credential_ssh_key_required")
            if self.username is not None or self.token is not None:
                raise ValueError("git_credential_unexpected_https_fields")
            raw_key = self.private_key_pem.get_secret_value()
            if ("\x00" in raw_key or "BEGIN " not in raw_key or "PRIVATE KEY" not in raw_key
                    or len(raw_key.encode("utf-8")) > 32_768):
                raise ValueError("git_credential_ssh_key_invalid")
            if self.known_hosts is not None and "\x00" in self.known_hosts:
                raise ValueError("git_credential_known_hosts_invalid")
        return self


class GitCredentialView(Contract):
    credential_id: Identifier
    project_id: Identifier
    kind: GitCredentialKind
    label: str = Field(min_length=1, max_length=120)
    key_hint: str = Field(min_length=1, max_length=80)
    status: GitCredentialStatus
    created_by: Identifier
    created_at: UtcTimestamp
    revoked_at: UtcTimestamp | None = None


class GitCredentialListView(Contract):
    items: tuple[GitCredentialView, ...] = Field(default=(), max_length=128)


class ImportGitSourceRequest(Contract):
    expected_project_revision: Revision
    source_kind: SourceImportKind = "git_url"
    repository_url: GitRepositoryUrl | None = None
    git_ref: str = Field(default="main", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._/-]+$")
    target_branch: str = Field(default="refs/heads/main", min_length=1, max_length=200)
    source_prefix: str = Field(default="", max_length=1024)
    credential_id: Identifier | None = None

    @field_validator("target_branch")
    @classmethod
    def check_target_branch(cls, value: str) -> str:
        return normalize_target_branch(value)

    @field_validator("source_prefix")
    @classmethod
    def check_source_prefix(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)

    @model_validator(mode="after")
    def check_request(self):
        if self.git_ref.startswith("-") or ".." in self.git_ref:
            raise ValueError("git_ref_invalid")
        if self.source_kind == "git_url":
            if self.repository_url is None:
                raise ValueError("git_repository_url_required")
        elif self.repository_url is not None or self.credential_id is not None:
            raise ValueError("empty_repo_unexpected_remote_fields")
        return self


class FetchGitSourceRequest(Contract):
    expected_project_revision: Revision
    git_ref: str = Field(default="main", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._/-]+$")
    target_branch: str | None = Field(default=None, min_length=1, max_length=200)
    repository_url: GitRepositoryUrl | None = None
    credential_id: Identifier | None = None

    @field_validator("target_branch")
    @classmethod
    def check_target_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_target_branch(value)

    @model_validator(mode="after")
    def check_ref(self):
        if self.git_ref.startswith("-") or ".." in self.git_ref:
            raise ValueError("git_ref_invalid")
        return self


class SourceImportCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    project_revision: Revision
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    operation_id: Identifier | None = None
    repository_id: Identifier | None = None
    source: RegisteredGitSource | None = None
    request_digest: Digest | None = None

    @model_validator(mode="after")
    def check_intent(self):
        fields = (self.operation_id, self.repository_id, self.source, self.request_digest)
        if (self.outcome == "accepted" and any(value is None for value in fields)
                or self.outcome == "rejected" and any(value is not None for value in fields)):
            raise ValueError("source_import_result_binding_invalid")
        if self.source is not None:
            if self.source.project_id != self.project_id:
                raise ValueError("source_import_result_project_mismatch")
            if self.repository_id != self.source.source_id:
                raise ValueError("source_import_result_repository_mismatch")
        return self


class SourceImportHttpResult(Contract):
    status_code: Literal[202, 409]
    body: SourceImportCommandResult


class SourceCommitSummary(Contract):
    sha: GitObjectId
    subject: Annotated[str, Field(max_length=200)]
    authored_at: UtcTimestamp


class RepositoryView(Contract):
    repository_id: Identifier
    project_id: Identifier
    source_revision: Revision
    kind: RepositoryKind
    repository_url: str | None = None
    credential_id: Identifier | None = None
    target_branch: str = Field(min_length=12, max_length=200)
    subdirectory: str = ""
    latest_source_revision_id: Identifier | None = None
    latest_commit: GitObjectId | None = None
    source: RegisteredGitSource
    latest_commit_summary: SourceCommitSummary | None = None
    registered_at: UtcTimestamp
    updated_at: UtcTimestamp


class RepositoryListView(Contract):
    items: tuple[RepositoryView, ...] = ()


class SourceRevisionView(Contract):
    source_revision_id: Identifier
    project_id: Identifier
    repository_id: Identifier
    branch: str = Field(min_length=12, max_length=200)
    commit_sha: GitObjectId
    subdirectory: str = ""
    tree_id: GitObjectId
    file_manifest_digest: Digest
    git_ref: str = Field(min_length=1, max_length=256)
    origin_kind: SourceRevisionOriginKind
    origin_operation_id: Identifier | None = None
    digest: Digest
    created_at: UtcTimestamp
    source_ref: EngineeringRef | None = None
    commit_summary: SourceCommitSummary | None = None


class SourceRevisionListView(Contract):
    items: tuple[SourceRevisionView, ...] = ()


class SourceImportView(Contract):
    source_kind: SourceOperationKind = "git_url"
    operation_id: Identifier
    command_id: Identifier
    repository_id: Identifier
    source_revision_id: Identifier | None = None
    state: Literal["accepted", "registered", "failed"] = "accepted"
    code: Literal[
        "source_import_awaiting_executor",
        "source_import_registered",
        "git_import_fetch_failed",
        "source_import_verification_failed",
    ] = "source_import_awaiting_executor"
    source: RegisteredGitSource
    repository_url: str | None = None
    git_ref: str | None = None
    credential_id: Identifier | None = None
    request_digest: Digest
    accepted_project_revision: Revision
    accepted_at: UtcTimestamp
    registration: SourceImportRegistration | None = None
    latest_commit: SourceCommitSummary | None = None
    registered_source_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=20)

    @model_validator(mode="after")
    def check_registration(self):
        if (self.state == "registered") != (self.registration is not None):
            raise ValueError("source_import_registration_state_mismatch")
        if self.state == "registered":
            if self.code != "source_import_registered":
                raise ValueError("source_import_registration_state_mismatch")
            if self.source_revision_id != self.registration.source_revision_id:
                raise ValueError("source_import_registration_binding_mismatch")
        elif self.state == "accepted":
            if self.code != "source_import_awaiting_executor" or self.source_revision_id is not None:
                raise ValueError("source_import_registration_state_mismatch")
        else:
            if self.code not in {"git_import_fetch_failed", "source_import_verification_failed"}:
                raise ValueError("source_import_registration_state_mismatch")
            if self.source_revision_id is not None:
                raise ValueError("source_import_registration_state_mismatch")
        if self.repository_id != self.source.source_id:
            raise ValueError("source_import_registration_binding_mismatch")
        if self.registration is not None and (
            self.registration.operation_id != self.operation_id
            or self.registration.source_record.source != self.source
        ):
            raise ValueError("source_import_registration_binding_mismatch")
        return self


class SourceImportListView(Contract):
    items: tuple[SourceImportView, ...] = ()


class PushGitSourceRequest(Contract):
    expected_project_revision: Revision
    delivery_id: Identifier | None = None
    source_branch: str | None = Field(default=None, min_length=1, max_length=200)
    remote_branch: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._/-]+$")
    repository_url: GitRepositoryUrl | None = None
    credential_id: Identifier | None = None
    force_with_lease: bool = False

    @field_validator("source_branch")
    @classmethod
    def check_source_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_target_branch(value)

    @model_validator(mode="after")
    def check_remote_branch(self):
        if self.remote_branch is not None and (
            self.remote_branch.startswith("-") or ".." in self.remote_branch or self.remote_branch.startswith("/")
        ):
            raise ValueError("git_ref_invalid")
        return self


class SourcePushCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    project_revision: Revision
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    repository_id: Identifier | None = None
    operation_id: Identifier | None = None
    source_branch: str | None = None
    remote_branch: str | None = None
    repository_url: str | None = None
    credential_id: Identifier | None = None


class SourcePushHttpResult(Contract):
    status_code: Literal[202, 409]
    body: SourcePushCommandResult


class SourcePushView(Contract):
    operation_id: Identifier
    command_id: Identifier
    project_id: Identifier
    repository_id: Identifier
    source_id: Identifier
    trigger: Literal["manual", "auto_merge"] = "manual"
    source_branch: str
    remote_branch: str
    repository_url: str
    credential_id: Identifier | None = None
    force_with_lease: bool = False
    state: Literal["accepted", "pushed", "failed"] = "accepted"
    code: Identifier = "source_push_awaiting_executor"
    pushed_commit: str | None = None
    detail: str | None = None
    accepted_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


class SourcePushListView(Contract):
    items: tuple[SourcePushView, ...] = ()


class UpdateGitPushConfigRequest(Contract):
    expected_project_revision: Revision
    auto_push_on_merge: bool = False
    repository_url: GitRepositoryUrl | None = None
    remote_branch: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._/-]+$")
    credential_id: Identifier | None = None

    @model_validator(mode="after")
    def check_config(self):
        if self.remote_branch is not None and (
            self.remote_branch.startswith("-") or ".." in self.remote_branch or self.remote_branch.startswith("/")
        ):
            raise ValueError("git_ref_invalid")
        return self


class GitPushConfigView(Contract):
    command_id: Identifier | None = None
    project_id: Identifier
    repository_id: Identifier
    project_revision: Revision
    auto_push_on_merge: bool = False
    repository_url: str | None = None
    remote_branch: str | None = None
    credential_id: Identifier | None = None
    updated_at: UtcTimestamp | None = None
