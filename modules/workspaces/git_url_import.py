"""Controlled HTTPS Git repository import into managed bare project storage."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Literal
from uuid import uuid4

import rfc8785
from pydantic import Field, model_validator

from modules.workspaces.git_objects import _inspect, managed_repository_slot
from modules.workspaces.git_process import validate_bare_metadata
from modules.workspaces.reference_seed import initialize_bare
from modules.workspaces.safe_paths import (
    PrivateRoot, WorkspaceFileError, directory_at, exists_at, read_regular, remove_staging, write_new_file,
)
from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.source_requests import GitRepositoryUrl
from packages.contracts.p1.workspace_git import (
    GitObjectId, RegisteredGitSource, SourceTree, content_digest, manifest_bytes, workspace_path,
)


class ExternalGitImportSpec(Contract):
    kind: Literal["git_url"] = "git_url"
    source: RegisteredGitSource
    repository_url: GitRepositoryUrl
    git_ref: str = Field(min_length=1, max_length=120)

    @model_validator(mode="after")
    def check_supported(self):
        if (self.source.kind != "managed_bare" or self.source.object_format != "sha1"
                or self.source.source_prefix or self.source.source_revision != 1):
            raise ValueError("git_import_mode_unsupported")
        workspace_path(self.source.target_branch)
        return self


def external_git_import_digest(spec: ExternalGitImportSpec) -> str:
    return content_digest(rfc8785.dumps({
        "schema_revision": "p1-git-url-import-r1",
        "source": spec.source.model_dump(mode="json"),
        "repository_url": spec.repository_url,
        "git_ref": spec.git_ref,
    }))


class ExternalGitImportReceipt(Contract):
    """Git evidence with the complete file manifest bound by its digest."""

    schema_revision: Literal["p1-git-url-import-r1"] = "p1-git-url-import-r1"
    operation_id: Identifier
    request_digest: Digest
    source: RegisteredGitSource
    repository_url: str
    git_ref: str
    import_commit: GitObjectId
    tree_id: GitObjectId
    manifest_digest: Digest
    file_count: int = Field(strict=True, ge=1)
    total_bytes: int = Field(strict=True, ge=0)
    prepared_at: UtcTimestamp


class ExternalGitImportFailure(Contract):
    operation_id: Identifier
    request_digest: Digest
    code: Literal["git_import_fetch_failed"] = "git_import_fetch_failed"
    fetch_exit_code: int = Field(strict=True, gt=0)
    recorded_at: UtcTimestamp


class ExternalGitImportStatus(Contract):
    operation_id: Identifier
    request_digest: Digest
    state: Literal["not_found", "pending", "failed", "published"]
    receipt: ExternalGitImportReceipt | None = None
    reason_code: str | None = None
    failure: ExternalGitImportFailure | None = None


class _FetchClaim(Contract):
    operation_id: Identifier
    request_digest: Digest
    stage_id: str = Field(pattern=r"^stage-[0-9a-f]{32}$")


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _slot(prefix: str, identity: str) -> str:
    return prefix + "-" + content_digest(rfc8785.dumps(identity))[7:]


class ExternalGitSourceImporter:
    """Safely clones a user-specified Git repository into managed bare storage (hooks disabled)."""

    def __init__(self, repository_root, resolve_operation: Callable[[str], ExternalGitImportSpec]):
        self._root = PrivateRoot(repository_root)
        self._root_path = Path(repository_root)
        self._resolve_operation = resolve_operation
        with self._root.exclusive() as root:
            for path in ("operations", "projects"):
                with directory_at(root, path, create=True):
                    pass

    def _run_git(self, args: list[str], *, cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
        git_bin = shutil.which("git")
        if not git_bin:
            raise WorkspaceFileError("git_binary_unavailable")
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "HOME": "/nonexistent",
            "XDG_CONFIG_HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/bin/false",
            "GIT_ALLOW_PROTOCOL": "https",
        }
        try:
            proc = subprocess.run(
                [git_bin, "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false",
                 "-c", "credential.helper=", *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, umask=0o077,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            raise WorkspaceFileError("git_import_timeout") from None
        return proc

    def _status(self, root: int, operation_id: str, spec: ExternalGitImportSpec) -> ExternalGitImportStatus:
        digest = external_git_import_digest(spec)
        status = ExternalGitImportStatus(operation_id=operation_id, request_digest=digest, state="not_found")
        slot = managed_repository_slot(spec.source)
        if exists_at(root, slot):
            try:
                with directory_at(root, slot) as repo:
                    receipt = ExternalGitImportReceipt.model_validate_json(read_regular(repo, "cloudhelm-import.json", 65536))
                    if (receipt.operation_id != operation_id or receipt.request_digest != digest
                            or receipt.source != spec.source or receipt.repository_url != spec.repository_url
                            or receipt.git_ref != spec.git_ref):
                        raise WorkspaceFileError("source_import_receipt_conflict")
                    validate_bare_metadata(repo, spec.source.object_format)
                    tree = _inspect(repo, spec.source, receipt.import_commit, time.monotonic() + 60)
                    if (tree.tree_id != receipt.tree_id or tree.manifest_digest != receipt.manifest_digest
                            or len(tree.files) != receipt.file_count or tree.total_bytes != receipt.total_bytes):
                        raise WorkspaceFileError("source_import_receipt_mismatch")
            except ValueError:
                return status.model_copy(update={"state": "pending", "reason_code": "source_import_receipt_unverified"})
            return status.model_copy(update={"state": "published", "receipt": receipt})

        with directory_at(root, "operations") as operations:
            name = _slot("import", operation_id)
            if not exists_at(operations, name):
                return status
            pending = status.model_copy(update={"state": "pending", "reason_code": "source_import_pending_reconciliation"})
            try:
                with directory_at(operations, name) as operation:
                    claim = _FetchClaim.model_validate_json(read_regular(operation, "intent.json", 4096))
                    if claim.operation_id != operation_id or claim.request_digest != digest:
                        raise ValueError
                    if not exists_at(operation, "failure.json") or exists_at(root, claim.stage_id):
                        return pending
                    failure = ExternalGitImportFailure.model_validate_json(read_regular(operation, "failure.json", 4096))
                    if failure.operation_id != operation_id or failure.request_digest != digest:
                        raise ValueError
            except ValueError:
                return pending.model_copy(update={"reason_code": "source_import_failure_unverified"})
        return status.model_copy(update={"state": "failed", "reason_code": failure.code, "failure": failure})

    def query(self, operation_id: str) -> ExternalGitImportStatus:
        with self._root.exclusive() as root:
            return self._status(root, operation_id, self._resolve_operation(operation_id))

    def import_repository(self, operation_id: str) -> ExternalGitImportStatus:
        with self._root.exclusive() as root:
            spec = self._resolve_operation(operation_id)
            status = self._status(root, operation_id, spec)
            if status.state != "not_found":
                return status
            claim = _FetchClaim(operation_id=operation_id, request_digest=status.request_digest, stage_id="stage-" + uuid4().hex)
            with directory_at(root, "operations/" + _slot("import", operation_id), create=True) as operation:
                write_new_file(operation, "intent.json", claim.model_dump_json().encode("utf-8"))
                return self._fetch(root, operation, claim, spec, status)

    def _fetch(self, root: int, operation: int, claim: _FetchClaim, spec: ExternalGitImportSpec,
               status: ExternalGitImportStatus) -> ExternalGitImportStatus:
        slot = managed_repository_slot(spec.source)
        stage_path = self._root_path / claim.stage_id
        os.mkdir(claim.stage_id, 0o700, dir_fd=root)
        with directory_at(root, claim.stage_id) as staged:
            initialize_bare(staged, spec.source)
        fetch = self._run_git(
            ["fetch", "--no-tags", "--no-recurse-submodules",
             "--", spec.repository_url, f"{spec.git_ref}:{spec.source.target_branch}"],
            cwd=stage_path,
        )
        if fetch.returncode < 0:
            raise WorkspaceFileError("git_import_interrupted")
        if fetch.returncode > 0:
            if exists_at(root, slot):
                return status.model_copy(update={"state": "pending", "reason_code": "source_import_pending_reconciliation"})
            remove_staging(root, claim.stage_id)
            os.fsync(root)
            failure = ExternalGitImportFailure(operation_id=claim.operation_id, request_digest=claim.request_digest,
                                               fetch_exit_code=fetch.returncode, recorded_at=datetime.now(UTC))
            write_new_file(operation, "failure.json", failure.model_dump_json().encode("utf-8"))
            return status.model_copy(update={"state": "failed", "reason_code": failure.code, "failure": failure})

        (stage_path / "FETCH_HEAD").unlink(missing_ok=True)
        revision = self._run_git(["rev-parse", spec.source.target_branch], cwd=stage_path)
        if revision.returncode != 0:
            raise WorkspaceFileError("git_import_revision_unverified")
        commit = revision.stdout.strip()
        with directory_at(root, claim.stage_id) as staged:
            validate_bare_metadata(staged, "sha1")
            tree = _inspect(staged, spec.source, commit, time.monotonic() + 60)
            receipt = ExternalGitImportReceipt(
                operation_id=claim.operation_id, request_digest=claim.request_digest, source=spec.source,
                repository_url=spec.repository_url, git_ref=spec.git_ref, import_commit=commit,
                tree_id=tree.tree_id, manifest_digest=tree.manifest_digest,
                file_count=len(tree.files), total_bytes=tree.total_bytes, prepared_at=_now(),
            )
            write_new_file(staged, "cloudhelm-import.json", receipt.model_dump_json().encode("utf-8"))
            os.fsync(staged)
        if self._resolve_operation(claim.operation_id) != spec:
            raise WorkspaceFileError("source_import_operation_binding_mismatch")
        os.rename(claim.stage_id, slot, src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
        return status.model_copy(update={"state": "published", "receipt": receipt})

    def close(self) -> None:
        self._root.close()
