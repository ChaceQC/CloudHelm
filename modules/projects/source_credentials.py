"""Hub-managed encrypted Git credentials (HTTPS Basic/Token and SSH private keys)."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.uow import UnitOfWork, require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.projects.source_import_tables import (
    project_git_credential_payloads, project_git_credentials,
)
from modules.projects.tables import projects
from modules.secret_box import open_envelope, read_master_key, seal_envelope
from packages.contracts.projects.sources import (
    CreateGitCredentialRequest,
    GitCredentialListView,
    GitCredentialView,
    MAX_GIT_CREDENTIAL_BYTES,
    is_ssh_repository_url,
)

GIT_SECRET_KEY_ENVS = (
    "CLOUDHELM_GIT_SECRET_KEY_FILE",
    "CLOUDHELM_DELIVERY_SECRET_KEY_FILE",
    "CLOUDHELM_MODEL_SECRET_KEY_FILE",
)
_KEK_DOMAIN = b"cloudhelm-git-credential-kek-v1"
_TAG_PREFIX = b"cloudhelm-git-credential-v1|"


@dataclass(frozen=True, slots=True)
class DecryptedGitCredential:
    credential_id: str
    project_id: str
    kind: Literal["https_basic", "ssh_key"]
    username: str | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)
    private_key_pem: str | None = field(default=None, repr=False)
    known_hosts: str | None = field(default=None, repr=False)


def _read_git_master_key() -> bytes:
    for env_var in GIT_SECRET_KEY_ENVS:
        if os.environ.get(env_var):
            return read_master_key(
                env_var,
                kek_domain=_KEK_DOMAIN,
                unconfigured_code="git_secret_key_unconfigured",
                invalid_code="git_secret_key_invalid",
            )
    raise TaskBoundaryError("git_secret_key_unconfigured", status_code=503)


def _credential_aad(project_id: str, credential_id: str, kind: str) -> bytes:
    return f"git-credential:{project_id}:{credential_id}:{kind}".encode("utf-8")


def _credential_view(row) -> GitCredentialView:
    return GitCredentialView(
        credential_id=row["credential_id"],
        project_id=row["project_id"],
        kind=row["kind"],
        label=row["label"],
        key_hint=row["key_hint"],
        status=row["status"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
    )


def _authorize_project(uow: UnitOfWork, actor, project_id: str, *, manage: bool) -> None:
    validate_actor(actor)
    if not isinstance(actor, AuthenticatedActor):
        raise IdentityError("authentication_failed")
    resource = AuthoritativeResource(project_id, "project", project_id)
    if manage:
        authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")


def _build_payload_and_hint(request: CreateGitCredentialRequest) -> tuple[bytes, str]:
    if request.kind == "https_basic":
        username = (request.username or "").strip()
        token = request.token.get_secret_value() if request.token is not None else ""
        suffix = f"...{token[-4:]}" if len(token) >= 8 else "***"
        key_hint = f"{username[:40]} ({suffix})"[:80]
        payload = {"kind": "https_basic", "username": username, "token": token}
    else:
        raw_key = request.private_key_pem.get_secret_value() if request.private_key_pem is not None else ""
        normalized_key = raw_key.replace("\r\n", "\n")
        if not normalized_key.endswith("\n"):
            normalized_key += "\n"
        known_hosts = None
        if request.known_hosts is not None and request.known_hosts.strip():
            known_hosts = request.known_hosts.replace("\r\n", "\n").strip() + "\n"
        fingerprint = hashlib.sha256(normalized_key.encode("utf-8")).hexdigest()[:12]
        key_hint = f"ssh-key (sha256:{fingerprint})"
        payload = {"kind": "ssh_key", "private_key_pem": normalized_key, "known_hosts": known_hosts}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if not 1 <= len(encoded) <= MAX_GIT_CREDENTIAL_BYTES:
        raise TaskBoundaryError("git_credential_too_large", status_code=422)
    return encoded, key_hint


def create_git_credential(
    engine, actor, project_id: str, request: CreateGitCredentialRequest,
) -> GitCredentialView:
    """Encrypt and store a project-scoped Git credential; never returns plaintext."""
    if type(request) is not CreateGitCredentialRequest:
        raise TaskBoundaryError("git_credential_request_invalid", status_code=422)
    plaintext, key_hint = _build_payload_and_hint(request)
    kek = _read_git_master_key()
    credential_id = "gitcred-" + uuid4().hex[:24]
    ciphertext = seal_envelope(
        plaintext,
        kek=kek,
        aad=_credential_aad(project_id, credential_id, request.kind),
        tag_prefix=_TAG_PREFIX,
        max_bytes=MAX_GIT_CREDENTIAL_BYTES,
        invalid_code="git_credential_too_large",
    )
    with UnitOfWork(engine) as uow:
        _authorize_project(uow, actor, project_id, manage=True)
        exists = uow.connection.scalar(select(projects.c.project_id).where(projects.c.project_id == project_id))
        if exists is None:
            raise TaskBoundaryError("project_not_found", status_code=404)
        uow.connection.execute(insert(project_git_credentials).values(
            credential_id=credential_id,
            project_id=project_id,
            kind=request.kind,
            label=request.label.strip(),
            key_hint=key_hint,
            status="active",
            created_by=actor.principal.subject_id,
        ))
        uow.connection.execute(insert(project_git_credential_payloads).values(
            credential_id=credential_id,
            ciphertext=ciphertext,
        ))
        row = uow.connection.execute(select(project_git_credentials).where(
            project_git_credentials.c.credential_id == credential_id,
        )).mappings().one()
        return _credential_view(row)


def list_git_credentials(engine, actor, project_id: str) -> GitCredentialListView:
    with UnitOfWork(engine) as uow:
        _authorize_project(uow, actor, project_id, manage=False)
        rows = uow.connection.execute(
            select(project_git_credentials)
            .where(project_git_credentials.c.project_id == project_id)
            .order_by(project_git_credentials.c.created_at.desc(), project_git_credentials.c.credential_id.desc())
            .limit(128)
        ).mappings().all()
        return GitCredentialListView(items=tuple(_credential_view(row) for row in rows))


def revoke_git_credential(engine, actor, project_id: str, credential_id: str) -> GitCredentialView:
    with UnitOfWork(engine) as uow:
        _authorize_project(uow, actor, project_id, manage=True)
        row = uow.connection.execute(
            select(project_git_credentials)
            .where(
                project_git_credentials.c.project_id == project_id,
                project_git_credentials.c.credential_id == credential_id,
            )
            .with_for_update()
        ).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("git_credential_not_found", status_code=404)
        if row["status"] != "revoked":
            uow.connection.execute(
                update(project_git_credentials)
                .where(project_git_credentials.c.credential_id == credential_id)
                .values(status="revoked", revoked_at=func.now())
            )
            row = uow.connection.execute(select(project_git_credentials).where(
                project_git_credentials.c.credential_id == credential_id,
            )).mappings().one()
        return _credential_view(row)


def check_git_credential_in_uow(
    connection, project_id: str, credential_id: str, *, repository_url: str | None = None,
) -> str | None:
    """Validate credential existence, active status, and URL protocol compatibility."""
    require_transaction(connection)
    row = connection.execute(select(
        project_git_credentials.c.kind,
        project_git_credentials.c.status,
        project_git_credentials.c.revoked_at,
    ).where(
        project_git_credentials.c.project_id == project_id,
        project_git_credentials.c.credential_id == credential_id,
    )).mappings().one_or_none()
    if row is None:
        return "git_credential_not_found"
    if row["status"] != "active" or row["revoked_at"] is not None:
        return "git_credential_revoked"
    if repository_url is not None:
        ssh_url = is_ssh_repository_url(repository_url)
        if (row["kind"] == "ssh_key") != ssh_url:
            return "git_credential_protocol_mismatch"
    return None


def load_decrypted_git_credential(engine, project_id: str, credential_id: str) -> DecryptedGitCredential:
    """Worker-only decryption of an active Git credential; never logs or returns raw secrets in errors."""
    kek = _read_git_master_key()
    with UnitOfWork(engine) as uow:
        meta = uow.connection.execute(select(
            project_git_credentials.c.kind,
            project_git_credentials.c.status,
            project_git_credentials.c.revoked_at,
        ).where(
            project_git_credentials.c.project_id == project_id,
            project_git_credentials.c.credential_id == credential_id,
        )).mappings().one_or_none()
        if meta is None:
            raise TaskBoundaryError("git_credential_not_found", status_code=404)
        if meta["status"] != "active" or meta["revoked_at"] is not None:
            raise TaskBoundaryError("git_credential_revoked", status_code=409)
        ciphertext = uow.connection.scalar(select(project_git_credential_payloads.c.ciphertext).where(
            project_git_credential_payloads.c.credential_id == credential_id,
        ))
        if ciphertext is None:
            raise TaskBoundaryError("git_credential_payload_missing", status_code=500)
        kind = meta["kind"]
    raw = open_envelope(
        bytes(ciphertext),
        kek=kek,
        aad=_credential_aad(project_id, credential_id, kind),
        tag_prefix=_TAG_PREFIX,
        failed_code="git_credential_decrypt_failed",
    )
    try:
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict) or parsed.get("kind") != kind:
            raise ValueError
        if kind == "https_basic":
            username = parsed.get("username")
            token = parsed.get("token")
            if not isinstance(username, str) or not isinstance(token, str) or not username or not token:
                raise ValueError
            return DecryptedGitCredential(
                credential_id=credential_id, project_id=project_id, kind="https_basic",
                username=username, token=token,
            )
        private_key_pem = parsed.get("private_key_pem")
        known_hosts = parsed.get("known_hosts")
        if not isinstance(private_key_pem, str) or not private_key_pem:
            raise ValueError
        if known_hosts is not None and not isinstance(known_hosts, str):
            raise ValueError
        return DecryptedGitCredential(
            credential_id=credential_id, project_id=project_id, kind="ssh_key",
            private_key_pem=private_key_pem, known_hosts=known_hosts,
        )
    except (UnicodeError, ValueError, TypeError):
        raise TaskBoundaryError("git_credential_decrypt_failed", status_code=500) from None
