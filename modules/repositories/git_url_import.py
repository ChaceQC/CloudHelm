"""Controlled Git repository import, empty-repo init, and incremental fetch into managed bare storage."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import rfc8785
from pydantic import Field, model_validator

from modules.common.git_objects import GitTreeEntry, inspect_source_tree as _inspect, managed_repository_slot, read_commit_files
from modules.common.git_process import validate_bare_metadata
from modules.common.git_store import write_git_object, write_tree as _write_tree, initialize_bare
from modules.common.safe_paths import (
    PrivateRoot,
    directory_at,
    exists_at,
    read_regular,
    remove_staging,
    write_new_file,
)
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.projects.sources import GitRepositoryUrl, SourceOperationKind
from packages.contracts.workspaces.git import (
    GitObjectId,
    RegisteredGitSource,
    SourceTree,
    content_digest,
    manifest_bytes,
    workspace_path,
)

if TYPE_CHECKING:
    from modules.repositories.credentials import DecryptedGitCredential

_EMPTY_REPO_README = b"# CloudHelm Project\n\nInitialized empty managed repository.\n"


class ExternalGitImportSpec(Contract):
    kind: SourceOperationKind = "git_url"
    source: RegisteredGitSource
    repository_url: GitRepositoryUrl | None = None
    git_ref: str = Field(default="main", min_length=1, max_length=120)
    credential_id: Identifier | None = None

    @model_validator(mode="after")
    def check_supported(self):
        if self.source.kind != "managed_bare" or self.source.object_format != "sha1":
            raise ValueError("git_import_mode_unsupported")
        workspace_path(self.source.target_branch)
        if self.kind == "empty_repo":
            if self.repository_url is not None or self.credential_id is not None:
                raise ValueError("git_import_mode_unsupported")
        elif self.repository_url is None:
            raise ValueError("git_import_mode_unsupported")
        return self


def external_git_import_digest(spec: ExternalGitImportSpec) -> str:
    return content_digest(rfc8785.dumps({
        "schema_revision": "git-url-import-r2",
        "kind": spec.kind,
        "source": spec.source.model_dump(mode="json"),
        "repository_url": spec.repository_url,
        "git_ref": spec.git_ref,
        "credential_id": spec.credential_id,
    }))


class ExternalGitImportReceipt(Contract):
    """Git evidence with the complete file manifest bound by its digest."""

    schema_revision: Literal["git-url-import-r2"] = "git-url-import-r2"
    kind: SourceOperationKind = "git_url"
    operation_id: Identifier
    request_digest: Digest
    source: RegisteredGitSource
    repository_url: str | None = None
    git_ref: str
    credential_id: Identifier | None = None
    import_commit: GitObjectId
    tree_id: GitObjectId
    manifest_digest: Digest
    file_count: int = Field(strict=True, ge=1)
    total_bytes: int = Field(strict=True, ge=0)
    prepared_at: UtcTimestamp


class ExternalGitImportFailure(Contract):
    operation_id: Identifier
    request_digest: Digest
    code: Literal["git_import_fetch_failed", "source_import_verification_failed"] = "git_import_fetch_failed"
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


def _write_private_file(path: Path, data: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _replace_file_atomic(directory: Path, name: str, data: bytes) -> None:
    tmp_path = directory / f".{name}.{uuid4().hex}.tmp"
    _write_private_file(tmp_path, data, 0o600)
    try:
        os.replace(tmp_path, directory / name)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def prepare_git_auth_env(env: dict[str, str], credential: DecryptedGitCredential) -> Path:
    tmp_dir = Path(tempfile.mkdtemp(prefix="cloudhelm-git-auth-"))
    os.chmod(tmp_dir, 0o700)
    if credential.kind == "https_basic":
        user_file = tmp_dir / "u"
        token_file = tmp_dir / "p"
        askpass_file = tmp_dir / "askpass.sh"
        _write_private_file(user_file, ((credential.username or "") + "\n").encode("utf-8"), 0o600)
        _write_private_file(token_file, ((credential.token or "") + "\n").encode("utf-8"), 0o600)
        script = (
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            f"  *Username*|*username*) cat -- {shlex.quote(str(user_file))} ;;\n"
            f"  *) cat -- {shlex.quote(str(token_file))} ;;\n"
            "esac\n"
        )
        _write_private_file(askpass_file, script.encode("utf-8"), 0o700)
        env["GIT_ASKPASS"] = str(askpass_file)
    else:
        key_file = tmp_dir / "id_key"
        kh_file = tmp_dir / "known_hosts"
        pem = credential.private_key_pem or ""
        if not pem.endswith("\n"):
            pem += "\n"
        _write_private_file(key_file, pem.encode("utf-8"), 0o600)
        ssh_args = [
            "ssh", "-i", str(key_file), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        ]
        if credential.known_hosts and credential.known_hosts.strip():
            kh_text = credential.known_hosts.strip() + "\n"
            _write_private_file(kh_file, kh_text.encode("utf-8"), 0o600)
            ssh_args.extend(["-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={kh_file}"])
        else:
            ssh_args.extend(["-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={kh_file}"])
        env["GIT_SSH_COMMAND"] = shlex.join(ssh_args)
    return tmp_dir


class ExternalGitSourceImporter:
    """Safely imports, initializes, or fetches a project Git repository in managed bare storage."""

    def __init__(
        self,
        repository_root,
        resolve_operation: Callable[[str], ExternalGitImportSpec],
        *,
        resolve_credential: Callable[[str, str], DecryptedGitCredential] | None = None,
    ):
        self._root = PrivateRoot(repository_root)
        self._root_path = Path(repository_root)
        self._resolve_operation = resolve_operation
        self._resolve_credential = resolve_credential
        with self._root.exclusive() as root:
            for path in ("operations", "projects"):
                with directory_at(root, path, create=True):
                    pass

    @property
    def repository_root(self) -> Path:
        return self._root_path

    def _load_credential(self, spec: ExternalGitImportSpec) -> DecryptedGitCredential | None:
        if spec.credential_id is None:
            return None
        resolver = self._resolve_credential
        if resolver is None:
            owner = getattr(self._resolve_operation, "__self__", None)
            if owner is not None:
                resolver = getattr(owner, "resolve_git_credential", None)
                if resolver is None:
                    repos = getattr(owner, "repositories", None) or getattr(owner, "sources", None)
                    resolver = getattr(repos, "resolve_git_credential", None) if repos is not None else None
        if resolver is None:
            raise WorkspaceFileError("git_credential_unavailable")
        try:
            credential = resolver(spec.source.project_id, spec.credential_id)
        except WorkspaceFileError:
            raise
        except Exception as error:
            code = getattr(error, "code", None)
            raise WorkspaceFileError(code if isinstance(code, str) and code else "git_credential_unavailable") from None
        if credential is None:
            raise WorkspaceFileError("git_credential_unavailable")
        return credential

    def _run_git(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        timeout: int = 120,
        credential: DecryptedGitCredential | None = None,
    ) -> subprocess.CompletedProcess[str]:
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
            "GIT_ALLOW_PROTOCOL": "https:http:ssh",
        }
        # 允许运维通过 CLOUDHELM_GIT_PROXY 或标准代理环境变量让受控 git 经本机代理访问外网仓库。
        explicit_proxy = os.environ.get("CLOUDHELM_GIT_PROXY", "").strip()
        if explicit_proxy and not any(ch in explicit_proxy for ch in ("\r", "\n", "\x00")):
            env["HTTP_PROXY"] = explicit_proxy
            env["HTTPS_PROXY"] = explicit_proxy
            env["http_proxy"] = explicit_proxy
            env["https_proxy"] = explicit_proxy
        else:
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                value = os.environ.get(key, "").strip()
                if value and not any(ch in value for ch in ("\r", "\n", "\x00")):
                    env[key] = value
        no_proxy = (
            os.environ.get("CLOUDHELM_GIT_NO_PROXY", "").strip()
            or os.environ.get("NO_PROXY", "").strip()
            or os.environ.get("no_proxy", "").strip()
            or "127.0.0.1,localhost"
        )
        if not any(ch in no_proxy for ch in ("\r", "\n", "\x00")):
            env["NO_PROXY"] = no_proxy
            env["no_proxy"] = no_proxy
        tmp_dir: Path | None = None
        try:
            if credential is not None:
                tmp_dir = prepare_git_auth_env(env, credential)
            return subprocess.run(
                [git_bin, "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false",
                 "-c", "credential.helper=", *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, umask=0o077,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            raise WorkspaceFileError("git_import_timeout") from None
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def _verify_receipt(
        self, root: int, slot: str, operation_id: str, digest: str,
        spec: ExternalGitImportSpec, receipt: ExternalGitImportReceipt,
    ) -> ExternalGitImportReceipt:
        if (receipt.operation_id != operation_id or receipt.request_digest != digest
                or receipt.kind != spec.kind or receipt.source != spec.source
                or receipt.repository_url != spec.repository_url or receipt.git_ref != spec.git_ref
                or receipt.credential_id != spec.credential_id):
            raise WorkspaceFileError("source_import_receipt_conflict")
        with directory_at(root, slot) as repo:
            validate_bare_metadata(repo, spec.source.object_format)
            tree = _inspect(
                repo, spec.source, receipt.import_commit, time.monotonic() + 60,
                require_branch_ancestor=False,
            )
            if (tree.tree_id != receipt.tree_id or tree.manifest_digest != receipt.manifest_digest
                    or len(tree.files) != receipt.file_count or tree.total_bytes != receipt.total_bytes):
                raise WorkspaceFileError("source_import_receipt_mismatch")
        return receipt

    def _status(self, root: int, operation_id: str, spec: ExternalGitImportSpec) -> ExternalGitImportStatus:
        digest = external_git_import_digest(spec)
        status = ExternalGitImportStatus(operation_id=operation_id, request_digest=digest, state="not_found")
        slot = managed_repository_slot(spec.source)
        op_name = _slot("import", operation_id)

        with directory_at(root, "operations") as operations:
            if exists_at(operations, op_name):
                pending = status.model_copy(
                    update={"state": "pending", "reason_code": "source_import_pending_reconciliation"},
                )
                try:
                    with directory_at(operations, op_name) as operation:
                        claim = _FetchClaim.model_validate_json(read_regular(operation, "intent.json", 4096))
                        if claim.operation_id != operation_id or claim.request_digest != digest:
                            raise ValueError
                        if exists_at(operation, "receipt.json"):
                            receipt = ExternalGitImportReceipt.model_validate_json(
                                read_regular(operation, "receipt.json", 65536),
                            )
                            if not exists_at(root, slot):
                                return pending
                            try:
                                verified = self._verify_receipt(root, slot, operation_id, digest, spec, receipt)
                            except WorkspaceFileError as error:
                                if error.code in {"source_import_receipt_mismatch", "source_import_receipt_conflict"}:
                                    failure = ExternalGitImportFailure(
                                        operation_id=operation_id,
                                        request_digest=digest,
                                        code="source_import_verification_failed",
                                        fetch_exit_code=1,
                                        recorded_at=receipt.prepared_at,
                                    )
                                    return status.model_copy(
                                        update={"state": "failed", "reason_code": failure.code, "failure": failure},
                                    )
                                raise
                            return status.model_copy(update={"state": "published", "receipt": verified})
                        if exists_at(operation, "failure.json"):
                            if spec.kind != "git_fetch" and exists_at(root, claim.stage_id):
                                return pending
                            failure = ExternalGitImportFailure.model_validate_json(
                                read_regular(operation, "failure.json", 4096),
                            )
                            if failure.operation_id != operation_id or failure.request_digest != digest:
                                raise ValueError
                            return status.model_copy(
                                update={"state": "failed", "reason_code": failure.code, "failure": failure},
                            )
                except ValueError:
                    return pending.model_copy(update={"reason_code": "source_import_failure_unverified"})

                # Crash recovery for initial import: renamed into slot before receipt.json was written.
                if spec.kind != "git_fetch" and exists_at(root, slot):
                    try:
                        with directory_at(root, slot) as repo:
                            receipt = ExternalGitImportReceipt.model_validate_json(
                                read_regular(repo, "cloudhelm-import.json", 65536),
                            )
                        verified = self._verify_receipt(root, slot, operation_id, digest, spec, receipt)
                        return status.model_copy(update={"state": "published", "receipt": verified})
                    except ValueError:
                        return pending.model_copy(update={"reason_code": "source_import_receipt_unverified"})
                return pending

        if spec.kind != "git_fetch" and exists_at(root, slot):
            try:
                with directory_at(root, slot) as repo:
                    receipt = ExternalGitImportReceipt.model_validate_json(
                        read_regular(repo, "cloudhelm-import.json", 65536),
                    )
                verified = self._verify_receipt(root, slot, operation_id, digest, spec, receipt)
                return status.model_copy(update={"state": "published", "receipt": verified})
            except ValueError:
                return status.model_copy(update={"state": "pending", "reason_code": "source_import_receipt_unverified"})
        return status

    def query(self, operation_id: str) -> ExternalGitImportStatus:
        with self._root.exclusive() as root:
            return self._status(root, operation_id, self._resolve_operation(operation_id))

    def import_repository(self, operation_id: str) -> ExternalGitImportStatus:
        with self._root.exclusive() as root:
            spec = self._resolve_operation(operation_id)
            status = self._status(root, operation_id, spec)
            if status.state != "not_found":
                return status
            claim = _FetchClaim(
                operation_id=operation_id, request_digest=status.request_digest, stage_id="stage-" + uuid4().hex,
            )
            with directory_at(root, "operations/" + _slot("import", operation_id), create=True) as operation:
                write_new_file(operation, "intent.json", claim.model_dump_json().encode("utf-8"))
                if spec.kind == "empty_repo":
                    return self._init_empty_repo(root, operation, claim, spec, status)
                if spec.kind == "git_fetch":
                    return self._fetch_update(root, operation, claim, spec, status)
                return self._fetch_initial(root, operation, claim, spec, status)

    def _build_receipt(
        self, claim: _FetchClaim, spec: ExternalGitImportSpec, commit: str, tree: SourceTree,
    ) -> ExternalGitImportReceipt:
        return ExternalGitImportReceipt(
            kind=spec.kind,
            operation_id=claim.operation_id,
            request_digest=claim.request_digest,
            source=spec.source,
            repository_url=spec.repository_url,
            git_ref=spec.git_ref,
            credential_id=spec.credential_id,
            import_commit=commit,
            tree_id=tree.tree_id,
            manifest_digest=tree.manifest_digest,
            file_count=len(tree.files),
            total_bytes=tree.total_bytes,
            prepared_at=_now(),
        )

    def _publish_staged_repo(
        self, root: int, operation: int, claim: _FetchClaim, spec: ExternalGitImportSpec,
        commit: str, status: ExternalGitImportStatus,
    ) -> ExternalGitImportStatus:
        slot = managed_repository_slot(spec.source)
        with directory_at(root, claim.stage_id) as staged:
            validate_bare_metadata(staged, "sha1")
            tree = _inspect(staged, spec.source, commit, time.monotonic() + 60)
            receipt = self._build_receipt(claim, spec, commit, tree)
            raw_receipt = receipt.model_dump_json().encode("utf-8")
            write_new_file(staged, "cloudhelm-import.json", raw_receipt)
            os.fsync(staged)
        if self._resolve_operation(claim.operation_id) != spec:
            raise WorkspaceFileError("source_import_operation_binding_mismatch")
        os.rename(claim.stage_id, slot, src_dir_fd=root, dst_dir_fd=root)
        write_new_file(operation, "receipt.json", raw_receipt)
        os.fsync(root)
        return status.model_copy(update={"state": "published", "receipt": receipt})

    def _seed_initial_commit(self, staged: int, source: RegisteredGitSource) -> str:
        readme_path = f"{source.source_prefix}/README.md" if source.source_prefix else "README.md"
        blob_id = write_git_object(staged, "blob", _EMPTY_REPO_README, source.object_format)
        tree_id = _write_tree(
            staged, [GitTreeEntry(path=readme_path, mode="100644", blob_id=blob_id)], source.object_format,
        )
        timestamp = int(datetime.now(UTC).timestamp())
        commit_body = (
            f"tree {tree_id}\n"
            f"author CloudHelm <cloudhelm@local> {timestamp} +0000\n"
            f"committer CloudHelm <cloudhelm@local> {timestamp} +0000\n"
            "\n"
            "Initial commit\n"
        ).encode("utf-8")
        commit = write_git_object(staged, "commit", commit_body, source.object_format)
        ref_parent, ref_leaf = source.target_branch.rsplit("/", 1)
        with directory_at(staged, ref_parent, create=True) as ref_dir:
            write_new_file(ref_dir, ref_leaf, (commit + "\n").encode("ascii"))
        return commit

    def _init_empty_repo(
        self, root: int, operation: int, claim: _FetchClaim, spec: ExternalGitImportSpec,
        status: ExternalGitImportStatus,
    ) -> ExternalGitImportStatus:
        os.mkdir(claim.stage_id, 0o700, dir_fd=root)
        with directory_at(root, claim.stage_id) as staged:
            initialize_bare(staged, spec.source)
            commit = self._seed_initial_commit(staged, spec.source)
        return self._publish_staged_repo(root, operation, claim, spec, commit, status)

    def _fetch_initial(
        self, root: int, operation: int, claim: _FetchClaim, spec: ExternalGitImportSpec,
        status: ExternalGitImportStatus,
    ) -> ExternalGitImportStatus:
        slot = managed_repository_slot(spec.source)
        stage_path = self._root_path / claim.stage_id
        credential = self._load_credential(spec)
        os.mkdir(claim.stage_id, 0o700, dir_fd=root)
        with directory_at(root, claim.stage_id) as staged:
            initialize_bare(staged, spec.source)
        fetch_kwargs: dict[str, object] = {"cwd": stage_path}
        if credential is not None:
            fetch_kwargs["credential"] = credential
        fetch = self._run_git(
            ["fetch", "--no-tags", "--no-recurse-submodules",
             "--", spec.repository_url or "", f"{spec.git_ref}:{spec.source.target_branch}"],
            **fetch_kwargs,
        )
        if fetch.returncode < 0:
            raise WorkspaceFileError("git_import_interrupted")
        if fetch.returncode > 0:
            probe = self._run_git(
                ["ls-remote", "--heads", "--tags", "--", spec.repository_url or ""],
                **fetch_kwargs,
            )
            if probe.returncode < 0:
                raise WorkspaceFileError("git_import_interrupted")
            if probe.returncode == 0 and not probe.stdout.strip():
                (stage_path / "FETCH_HEAD").unlink(missing_ok=True)
                with directory_at(root, claim.stage_id) as staged:
                    commit = self._seed_initial_commit(staged, spec.source)
                return self._publish_staged_repo(root, operation, claim, spec, commit, status)
            if exists_at(root, slot):
                return status.model_copy(
                    update={"state": "pending", "reason_code": "source_import_pending_reconciliation"},
                )
            remove_staging(root, claim.stage_id)
            os.fsync(root)
            failure = ExternalGitImportFailure(
                operation_id=claim.operation_id, request_digest=claim.request_digest,
                fetch_exit_code=fetch.returncode, recorded_at=datetime.now(UTC),
            )
            write_new_file(operation, "failure.json", failure.model_dump_json().encode("utf-8"))
            return status.model_copy(update={"state": "failed", "reason_code": failure.code, "failure": failure})

        (stage_path / "FETCH_HEAD").unlink(missing_ok=True)
        revision = self._run_git(["rev-parse", "--verify", spec.source.target_branch + "^{commit}"], cwd=stage_path)
        if revision.returncode != 0:
            raise WorkspaceFileError("git_import_revision_unverified")
        commit = revision.stdout.strip()
        return self._publish_staged_repo(root, operation, claim, spec, commit, status)

    def _fetch_update(
        self, root: int, operation: int, claim: _FetchClaim, spec: ExternalGitImportSpec,
        status: ExternalGitImportStatus,
    ) -> ExternalGitImportStatus:
        slot = managed_repository_slot(spec.source)
        if not exists_at(root, slot):
            raise WorkspaceFileError("source_import_repository_missing")
        repo_path = self._root_path / slot
        credential = self._load_credential(spec)
        tmp_ref = f"refs/cloudhelm-fetch/{claim.stage_id}"
        fetch_kwargs: dict[str, object] = {"cwd": repo_path}
        if credential is not None:
            fetch_kwargs["credential"] = credential
        fetch = self._run_git(
            ["fetch", "--no-tags", "--no-recurse-submodules",
             "--", spec.repository_url or "", f"+{spec.git_ref}:{tmp_ref}"],
            **fetch_kwargs,
        )
        if fetch.returncode < 0:
            self._run_git(["update-ref", "-d", "--", tmp_ref], cwd=repo_path)
            raise WorkspaceFileError("git_import_interrupted")
        if fetch.returncode > 0:
            self._run_git(["update-ref", "-d", "--", tmp_ref], cwd=repo_path)
            failure = ExternalGitImportFailure(
                operation_id=claim.operation_id, request_digest=claim.request_digest,
                fetch_exit_code=fetch.returncode, recorded_at=datetime.now(UTC),
            )
            write_new_file(operation, "failure.json", failure.model_dump_json().encode("utf-8"))
            return status.model_copy(update={"state": "failed", "reason_code": failure.code, "failure": failure})

        (repo_path / "FETCH_HEAD").unlink(missing_ok=True)
        try:
            revision = self._run_git(["rev-parse", "--verify", tmp_ref + "^{commit}"], cwd=repo_path)
            if revision.returncode != 0:
                raise WorkspaceFileError("git_import_revision_unverified")
            commit = revision.stdout.strip()
            with directory_at(root, slot) as repo:
                validate_bare_metadata(repo, "sha1")
                gitlinks: dict[str, str] = {}
                symlinks: dict[str, str] = {}
                tree_id, files = read_commit_files(
                    repo, commit, spec.source.source_prefix, time.monotonic() + 60,
                    gitlinks=gitlinks, symlinks=symlinks,
                )
                try:
                    SourceTree(
                        source=spec.source, commit=commit, tree_id=tree_id, files=files,
                        manifest_digest=content_digest(manifest_bytes(files)),
                        submodules=gitlinks, symlinks=symlinks,
                    )
                except ValueError:
                    raise WorkspaceFileError("git_source_paths_unsupported") from None
            if self._resolve_operation(claim.operation_id) != spec:
                raise WorkspaceFileError("source_import_operation_binding_mismatch")
            updated = self._run_git(["update-ref", "--", spec.source.target_branch, commit], cwd=repo_path)
            if updated.returncode != 0:
                raise WorkspaceFileError("git_target_branch_update_failed")
            _replace_file_atomic(repo_path, "HEAD", f"ref: {spec.source.target_branch}\n".encode("utf-8"))
        finally:
            self._run_git(["update-ref", "-d", "--", tmp_ref], cwd=repo_path)

        with directory_at(root, slot) as repo:
            validate_bare_metadata(repo, "sha1")
            tree = _inspect(repo, spec.source, commit, time.monotonic() + 60)
            receipt = self._build_receipt(claim, spec, commit, tree)
            raw_receipt = receipt.model_dump_json().encode("utf-8")
            _replace_file_atomic(repo_path, "cloudhelm-import.json", raw_receipt)
            os.fsync(repo)
        write_new_file(operation, "receipt.json", raw_receipt)
        os.fsync(root)
        return status.model_copy(update={"state": "published", "receipt": receipt})

    def close(self) -> None:
        self._root.close()
