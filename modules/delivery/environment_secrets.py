"""Hub 托管的环境密钥（加密存储）、环境配置文件与项目级 Registry 凭据管理。"""

from __future__ import annotations

import base64
import hashlib
import re
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.request_trace import record_affected
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_bindings
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.secret_tables import (
    environment_config_files,
    environment_secret_payloads,
    environment_secrets,
    registry_credential_payloads,
    registry_credentials,
)
from modules.secret_box import open_envelope, read_master_key, seal_envelope
from packages.contracts.deployments.records import DeploymentPlan, EnvironmentBinding
from packages.contracts.deployments.secrets import (
    CreateEnvironmentConfigFileRequest,
    CreateEnvironmentSecretRequest,
    EnvironmentConfigFileListView,
    EnvironmentConfigFileView,
    EnvironmentSecretListView,
    EnvironmentSecretView,
    MAX_CONFIG_FILE_BYTES,
    MAX_SECRET_BYTES,
)
from packages.contracts.nodes.remote_channel import (
    RemoteBundleInputs,
    RemoteConfigFileBundleItem,
    RemoteRegistryCredentialItem,
    RemoteSecretBundleItem,
)
from packages.contracts.releases.compose import ComposeEnvironmentConfig, ComposeReleaseSpec
from packages.contracts.releases.registry import (
    CreateRegistryCredentialRequest,
    MAX_REGISTRY_CREDENTIAL_SECRET_BYTES,
    RegistryCredentialListView,
    RegistryCredentialView,
)

DELIVERY_SECRET_KEY_ENV = "CLOUDHELM_DELIVERY_SECRET_KEY_FILE"
_KEK_DOMAIN = b"cloudhelm-delivery-secret-kek-v1"
_TAG_PREFIX = b"cloudhelm-delivery-secret-v1|"
_REGISTRY_TAG_PREFIX = b"cloudhelm-registry-credential-v1|"


def _read_delivery_master_key() -> bytes:
    return read_master_key(
        DELIVERY_SECRET_KEY_ENV,
        kek_domain=_KEK_DOMAIN,
        unconfigured_code="delivery_secret_key_unconfigured",
        invalid_code="delivery_secret_key_invalid",
    )


def _secret_aad(project_id: str, binding_id: str, name: str, version: int, kind: str) -> bytes:
    return f"delivery:{project_id}:{binding_id}:{name}:{version}:{kind}".encode("utf-8")


def _registry_aad(project_id: str, credential_id: str, registry_host: str, auth_kind: str) -> bytes:
    return f"registry:{project_id}:{credential_id}:{registry_host}:{auth_kind}".encode("utf-8")


def _env_slug(environment_id: str, binding_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", environment_id).strip("-")[:32] or "env"
    suffix = hashlib.sha256(binding_id.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}-{suffix}"


def _secret_view(
    row,
    *,
    adopted_services: tuple[str, ...] = (),
    live_services: tuple[str, ...] = (),
) -> EnvironmentSecretView:
    return EnvironmentSecretView(
        secret_version_id=row["secret_version_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        name=row["name"],
        version=row["version"],
        secret_ref=row["secret_ref"],
        kind=row["kind"],
        content_sha256=row["content_sha256"],
        size_bytes=row["size_bytes"],
        filename=row["filename"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
        adopted_services=adopted_services,
        live_services=live_services,
    )


def _config_file_view(
    row,
    *,
    adopted_services: tuple[str, ...] = (),
    live_services: tuple[str, ...] = (),
) -> EnvironmentConfigFileView:
    return EnvironmentConfigFileView(
        file_version_id=row["file_version_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        slot_name=row["slot_name"],
        version=row["version"],
        content_sha256=row["content_sha256"],
        size_bytes=row["size_bytes"],
        content_utf8=row["content_utf8"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        adopted_services=adopted_services,
        live_services=live_services,
    )


def _registry_credential_view(row) -> RegistryCredentialView:
    return RegistryCredentialView(
        credential_id=row["credential_id"],
        project_id=row["project_id"],
        name=row["name"],
        registry_host=row["registry_host"],
        auth_kind=row["auth_kind"],
        username=row["username"],
        secret_sha256=row["secret_sha256"],
        status=row["status"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
    )


def _require_binding_row(connection, project_id: str, binding_id: str):
    row = connection.execute(select(environment_bindings).where(
        environment_bindings.c.project_id == project_id,
        environment_bindings.c.binding_id == binding_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    return row, EnvironmentBinding.model_validate(row["value_json"])


def _require_binding(connection, project_id: str, binding_id: str) -> EnvironmentBinding:
    return _require_binding_row(connection, project_id, binding_id)[1]


def create_environment_secret(
    engine, actor, project_id: str, binding_id: str, request: CreateEnvironmentSecretRequest,
) -> EnvironmentSecretView:
    """加密写入一个新的环境密钥版本，不覆写旧版本，不返回明文。"""
    from modules.delivery.deployment_application import delivery_context

    if request.kind == "env":
        raw_bytes = request.value.get_secret_value().encode("utf-8")
    else:
        raw_bytes = base64.b64decode(request.content_base64.get_secret_value().strip(), validate=True)
    if not 1 <= len(raw_bytes) <= MAX_SECRET_BYTES:
        raise TaskBoundaryError("environment_secret_too_large", status_code=422)
    kek = _read_delivery_master_key()

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        _, binding = lock_binding(uow.connection, project_id, binding_id)
        current_version = uow.connection.scalar(select(func.max(environment_secrets.c.version)).where(
            environment_secrets.c.binding_id == binding_id,
            environment_secrets.c.name == request.name,
        ))
        version = int(current_version or 0) + 1
        secret_version_id = "envsec-" + uuid4().hex[:24]
        secret_ref = f"secret://hub/{_env_slug(binding.environment_id, binding_id)}/{request.name}@v{version}"
        digest = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
        ciphertext = seal_envelope(
            raw_bytes,
            kek=kek,
            aad=_secret_aad(project_id, binding_id, request.name, version, request.kind),
            tag_prefix=_TAG_PREFIX,
            max_bytes=MAX_SECRET_BYTES,
            invalid_code="environment_secret_too_large",
        )
        uow.connection.execute(insert(environment_secrets).values(
            secret_version_id=secret_version_id,
            project_id=project_id,
            binding_id=binding_id,
            name=request.name,
            version=version,
            secret_ref=secret_ref,
            kind=request.kind,
            content_sha256=digest,
            size_bytes=len(raw_bytes),
            filename=request.filename if request.kind == "file" else None,
            created_by=actor.principal.subject_id,
        ))
        uow.connection.execute(insert(environment_secret_payloads).values(
            secret_version_id=secret_version_id,
            ciphertext=ciphertext,
        ))
        row = uow.connection.execute(select(environment_secrets).where(
            environment_secrets.c.secret_version_id == secret_version_id,
        )).mappings().one()
        record_affected(("deployments", "environments"), (binding_id,))
        return _secret_view(row)


def list_environment_secrets(
    engine, actor, project_id: str, binding_id: str,
) -> EnvironmentSecretListView:
    from modules.delivery.deployment_application import delivery_context
    from modules.delivery.environment_state import (
        adopted_service_secret_and_file_usage,
        live_service_secret_and_file_usage,
        resolve_environment_runtime,
    )

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        binding_row, _ = _require_binding_row(uow.connection, project_id, binding_id)
        now = uow.connection.scalar(select(func.clock_timestamp()))
        runtime = resolve_environment_runtime(uow.connection, project_id, binding_row, now)
        live_secrets, _ = live_service_secret_and_file_usage(runtime)
        adopted_secrets, _ = adopted_service_secret_and_file_usage(
            uow.connection,
            binding_row,
            runtime_release_id=runtime.effective_release_id or runtime.confirmed_release_id,
        )
        rows = uow.connection.execute(
            select(environment_secrets)
            .where(
                environment_secrets.c.project_id == project_id,
                environment_secrets.c.binding_id == binding_id,
            )
            .order_by(environment_secrets.c.name.asc(), environment_secrets.c.version.desc())
            .limit(256)
        ).mappings().all()
        return EnvironmentSecretListView(
            items=tuple(
                _secret_view(
                    row,
                    adopted_services=adopted_secrets.get(row["secret_ref"], ()),
                    live_services=live_secrets.get(row["secret_ref"], ()),
                )
                for row in rows
            )
        )


def revoke_environment_secret(
    engine, actor, project_id: str, binding_id: str, secret_version_id: str,
) -> EnvironmentSecretView:
    from modules.delivery.deployment_application import delivery_context

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        lock_binding(uow.connection, project_id, binding_id)
        row = uow.connection.execute(select(environment_secrets).where(
            environment_secrets.c.project_id == project_id,
            environment_secrets.c.binding_id == binding_id,
            environment_secrets.c.secret_version_id == secret_version_id,
        )).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("environment_secret_not_found", status_code=404)
        if row["revoked_at"] is None:
            uow.connection.execute(update(environment_secrets).where(
                environment_secrets.c.secret_version_id == secret_version_id,
            ).values(revoked_at=func.now()))
            row = uow.connection.execute(select(environment_secrets).where(
                environment_secrets.c.secret_version_id == secret_version_id,
            )).mappings().one()
        record_affected(("deployments", "environments"), (binding_id,))
        return _secret_view(row)


def create_environment_config_file(
    engine, actor, project_id: str, binding_id: str, request: CreateEnvironmentConfigFileRequest,
) -> EnvironmentConfigFileView:
    from modules.delivery.deployment_application import delivery_context

    encoded = request.content_utf8.encode("utf-8")
    if len(encoded) > MAX_CONFIG_FILE_BYTES:
        raise TaskBoundaryError("environment_config_file_too_large", status_code=422)

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        lock_binding(uow.connection, project_id, binding_id)
        current_version = uow.connection.scalar(select(func.max(environment_config_files.c.version)).where(
            environment_config_files.c.binding_id == binding_id,
            environment_config_files.c.slot_name == request.slot_name,
        ))
        version = int(current_version or 0) + 1
        file_version_id = "envcfg-" + uuid4().hex[:24]
        digest = "sha256:" + hashlib.sha256(encoded).hexdigest()
        uow.connection.execute(insert(environment_config_files).values(
            file_version_id=file_version_id,
            project_id=project_id,
            binding_id=binding_id,
            slot_name=request.slot_name,
            version=version,
            content_sha256=digest,
            size_bytes=len(encoded),
            content_utf8=request.content_utf8,
            created_by=actor.principal.subject_id,
        ))
        row = uow.connection.execute(select(environment_config_files).where(
            environment_config_files.c.file_version_id == file_version_id,
        )).mappings().one()
        record_affected(("deployments", "environments"), (binding_id,))
        return _config_file_view(row)


def list_environment_config_files(
    engine, actor, project_id: str, binding_id: str,
) -> EnvironmentConfigFileListView:
    from modules.delivery.deployment_application import delivery_context
    from modules.delivery.environment_state import (
        adopted_service_secret_and_file_usage,
        live_service_secret_and_file_usage,
        resolve_environment_runtime,
    )

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        binding_row, _ = _require_binding_row(uow.connection, project_id, binding_id)
        now = uow.connection.scalar(select(func.clock_timestamp()))
        runtime = resolve_environment_runtime(uow.connection, project_id, binding_row, now)
        _, live_files = live_service_secret_and_file_usage(runtime)
        _, adopted_files = adopted_service_secret_and_file_usage(
            uow.connection,
            binding_row,
            runtime_release_id=runtime.effective_release_id or runtime.confirmed_release_id,
        )
        rows = uow.connection.execute(
            select(environment_config_files)
            .where(
                environment_config_files.c.project_id == project_id,
                environment_config_files.c.binding_id == binding_id,
            )
            .order_by(environment_config_files.c.slot_name.asc(), environment_config_files.c.version.desc())
            .limit(256)
        ).mappings().all()
        return EnvironmentConfigFileListView(
            items=tuple(
                _config_file_view(
                    row,
                    adopted_services=adopted_files.get(row["file_version_id"], ()),
                    live_services=live_files.get(row["file_version_id"], ()),
                )
                for row in rows
            )
        )


def create_registry_credential(
    connection,
    *,
    project_id: str,
    user_id: str,
    request: CreateRegistryCredentialRequest,
) -> RegistryCredentialView:
    """加密保存项目级容器 Registry 凭据，不返回明文。"""
    if not isinstance(request, CreateRegistryCredentialRequest):
        raise TaskBoundaryError("registry_credential_request_invalid", status_code=422)
    registry_host = request.registry_host.lower()
    secret_bytes = request.secret.get_secret_value().encode("utf-8")
    if not 1 <= len(secret_bytes) <= MAX_REGISTRY_CREDENTIAL_SECRET_BYTES:
        raise TaskBoundaryError("registry_credential_secret_too_large", status_code=422)

    existing = connection.scalar(select(registry_credentials.c.credential_id).where(
        registry_credentials.c.project_id == project_id,
        registry_credentials.c.name == request.name,
    ))
    if existing is not None:
        raise TaskBoundaryError("registry_credential_name_conflict", status_code=409)

    kek = _read_delivery_master_key()
    credential_id = "regcred-" + uuid4().hex[:24]
    secret_sha256 = "sha256:" + hashlib.sha256(secret_bytes).hexdigest()
    ciphertext = seal_envelope(
        secret_bytes,
        kek=kek,
        aad=_registry_aad(project_id, credential_id, registry_host, request.auth_kind),
        tag_prefix=_REGISTRY_TAG_PREFIX,
        max_bytes=MAX_REGISTRY_CREDENTIAL_SECRET_BYTES,
        invalid_code="registry_credential_secret_too_large",
    )
    connection.execute(insert(registry_credentials).values(
        credential_id=credential_id,
        project_id=project_id,
        name=request.name,
        registry_host=registry_host,
        auth_kind=request.auth_kind,
        username=request.username if request.auth_kind == "basic" else None,
        secret_sha256=secret_sha256,
        status="active",
        created_by=user_id,
    ))
    connection.execute(insert(registry_credential_payloads).values(
        credential_id=credential_id,
        ciphertext=ciphertext,
    ))
    row = connection.execute(select(registry_credentials).where(
        registry_credentials.c.credential_id == credential_id,
    )).mappings().one()
    record_affected(("project", "deployments", "environments"), ())
    return _registry_credential_view(row)


def list_registry_credentials(
    connection,
    *,
    project_id: str,
) -> RegistryCredentialListView:
    rows = connection.execute(
        select(registry_credentials)
        .where(registry_credentials.c.project_id == project_id)
        .order_by(registry_credentials.c.created_at.desc(), registry_credentials.c.credential_id.desc())
        .limit(128)
    ).mappings().all()
    return RegistryCredentialListView(items=tuple(_registry_credential_view(row) for row in rows))


def revoke_registry_credential(
    connection,
    *,
    project_id: str,
    credential_id: str,
) -> RegistryCredentialView:
    row = connection.execute(
        select(registry_credentials)
        .where(
            registry_credentials.c.project_id == project_id,
            registry_credentials.c.credential_id == credential_id,
        )
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("registry_credential_not_found", status_code=404)
    if row["status"] != "revoked" or row["revoked_at"] is None:
        connection.execute(
            update(registry_credentials)
            .where(registry_credentials.c.credential_id == credential_id)
            .values(status="revoked", revoked_at=func.now())
        )
        row = connection.execute(select(registry_credentials).where(
            registry_credentials.c.credential_id == credential_id,
        )).mappings().one()
    record_affected(("project", "deployments", "environments"), ())
    return _registry_credential_view(row)


def get_active_registry_credential(
    connection,
    *,
    project_id: str,
    credential_id: str,
    registry_host: str | None = None,
) -> dict:
    """检查项目级 Registry 凭据存在、未撤销且与目标主机一致，仅返回元数据。"""
    row = connection.execute(select(registry_credentials).where(
        registry_credentials.c.project_id == project_id,
        registry_credentials.c.credential_id == credential_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("registry_credential_not_found", status_code=404)
    if row["status"] != "active" or row["revoked_at"] is not None:
        raise TaskBoundaryError("registry_credential_revoked", status_code=409)
    if registry_host is not None and row["registry_host"].lower() != registry_host.lower():
        raise TaskBoundaryError("registry_credential_host_mismatch", status_code=422)
    return dict(row)


def active_binding_secrets(connection, project_id: str, binding_id: str) -> dict[str, EnvironmentSecretView]:
    rows = connection.execute(
        select(environment_secrets)
        .where(
            environment_secrets.c.project_id == project_id,
            environment_secrets.c.binding_id == binding_id,
            environment_secrets.c.revoked_at.is_(None),
        )
        .order_by(environment_secrets.c.name.asc(), environment_secrets.c.version.desc())
        .limit(256)
    ).mappings().all()
    return {row["secret_ref"]: _secret_view(row) for row in rows}


def binding_config_files(connection, project_id: str, binding_id: str) -> dict[str, EnvironmentConfigFileView]:
    rows = connection.execute(
        select(environment_config_files)
        .where(
            environment_config_files.c.project_id == project_id,
            environment_config_files.c.binding_id == binding_id,
        )
        .order_by(environment_config_files.c.slot_name.asc(), environment_config_files.c.version.desc())
        .limit(256)
    ).mappings().all()
    return {row["file_version_id"]: _config_file_view(row) for row in rows}


def validate_binding_references(
    connection,
    project_id: str,
    binding_id: str,
    runtime: ComposeReleaseSpec,
    configuration: ComposeEnvironmentConfig,
    *,
    expected_secret_digests: dict[str, str] | None = None,
) -> dict[str, str]:
    """校验环境配置中引用的密钥与配置文件均归属当前环境、未撤销且类型/摘要一致。"""
    active = active_binding_secrets(connection, project_id, binding_id)
    digests: dict[str, str] = {}
    for slot_name, secret_ref in configuration.secret_refs.items():
        slot = runtime.secret_reference_contract.get(slot_name)
        if slot is None:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
        item = active.get(secret_ref)
        if item is None:
            raise TaskBoundaryError("deployment_secret_reference_unavailable")
        if item.kind != slot.kind:
            raise TaskBoundaryError("deployment_secret_kind_mismatch", status_code=422)
        if expected_secret_digests is not None and expected_secret_digests.get(slot_name) != item.content_sha256:
            raise TaskBoundaryError("deployment_secret_reference_unavailable")
        digests[slot_name] = item.content_sha256

    if configuration.config_files:
        files = binding_config_files(connection, project_id, binding_id)
        for slot_name, file_ref in configuration.config_files.items():
            if slot_name not in runtime.config_file_contract:
                raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
            item = files.get(file_ref.file_version_id)
            if item is None or item.content_sha256 != file_ref.content_sha256:
                raise TaskBoundaryError("deployment_config_file_unavailable")
    return digests


def decrypt_plan_bundle_inputs(
    connection,
    project_id: str | None = None,
    binding_id: str | None = None,
    plan: DeploymentPlan | None = None,
    *,
    operation_id: str | None = None,
    plan_digest: str | None = None,
    runtime: ComposeReleaseSpec | None = None,
    allowed_services: frozenset[str] | None = None,
    include_registry: bool = True,
) -> RemoteBundleInputs:
    """仅供 worker 角色在有效步级许可下按步骤与服务范围解密本次部署绑定的密钥、配置文件与仓库凭据。"""
    if plan is None:
        raise TaskBoundaryError("deployment_plan_invalid", status_code=422)
    effective_project_id = project_id or plan.project_id
    effective_binding_id = binding_id or plan.binding.binding_id
    effective_operation_id = operation_id or plan.plan_id
    effective_plan_digest = plan_digest or delivery_digest(plan)

    config = plan.configuration.configuration
    expected_digests = plan.configuration.secret_digests
    secret_items: list[RemoteSecretBundleItem] = []
    kek: bytes | None = None

    if allowed_services is not None:
        if not allowed_services:
            selected_secret_slots: list[str] = []
            selected_config_slots: list[str] = []
        else:
            if runtime is None:
                raise TaskBoundaryError("remote_bundle_scope_invalid", status_code=403)
            selected_secret_slots = [
                slot_name
                for slot_name in sorted(config.secret_refs)
                if slot_name in runtime.secret_reference_contract
                and bool(set(runtime.secret_reference_contract[slot_name].services) & allowed_services)
            ]
            selected_config_slots = [
                slot_name
                for slot_name in sorted(config.config_files)
                if slot_name in runtime.config_file_contract
                and bool(set(runtime.config_file_contract[slot_name].services) & allowed_services)
            ]
    else:
        selected_secret_slots = sorted(config.secret_refs)
        selected_config_slots = sorted(config.config_files)

    if selected_secret_slots:
        kek = _read_delivery_master_key()
        refs = tuple(sorted({config.secret_refs[slot_name] for slot_name in selected_secret_slots}))
        rows = connection.execute(
            select(environment_secrets, environment_secret_payloads.c.ciphertext)
            .join(
                environment_secret_payloads,
                environment_secret_payloads.c.secret_version_id == environment_secrets.c.secret_version_id,
            )
            .where(
                environment_secrets.c.project_id == effective_project_id,
                environment_secrets.c.binding_id == effective_binding_id,
                environment_secrets.c.revoked_at.is_(None),
                environment_secrets.c.secret_ref.in_(refs),
            )
        ).mappings().all()
        by_ref = {row["secret_ref"]: row for row in rows}
        for slot_name in selected_secret_slots:
            ref = config.secret_refs[slot_name]
            row = by_ref.get(ref)
            if row is None:
                raise TaskBoundaryError("deployment_secret_reference_unavailable")
            expected_sha = expected_digests.get(slot_name)
            if expected_sha and row["content_sha256"] != expected_sha:
                raise TaskBoundaryError("deployment_secret_reference_unavailable")
            plaintext = open_envelope(
                bytes(row["ciphertext"]),
                kek=kek,
                aad=_secret_aad(effective_project_id, effective_binding_id, row["name"], int(row["version"]), row["kind"]),
                tag_prefix=_TAG_PREFIX,
                failed_code="delivery_secret_decryption_failed",
            )
            actual_sha = "sha256:" + hashlib.sha256(plaintext).hexdigest()
            if actual_sha != row["content_sha256"]:
                raise TaskBoundaryError("delivery_secret_decryption_failed")
            secret_items.append(RemoteSecretBundleItem(
                slot=slot_name,
                secret_ref=ref,
                kind=row["kind"],
                content_sha256=actual_sha,
                content_base64=base64.b64encode(plaintext).decode("ascii"),
            ))

    config_items: list[RemoteConfigFileBundleItem] = []
    if selected_config_slots:
        ids = tuple(sorted({config.config_files[slot_name].file_version_id for slot_name in selected_config_slots}))
        rows = connection.execute(
            select(environment_config_files).where(
                environment_config_files.c.project_id == effective_project_id,
                environment_config_files.c.binding_id == effective_binding_id,
                environment_config_files.c.file_version_id.in_(ids),
            )
        ).mappings().all()
        by_id = {row["file_version_id"]: row for row in rows}
        for slot_name in selected_config_slots:
            file_ref = config.config_files[slot_name]
            row = by_id.get(file_ref.file_version_id)
            if row is None or row["content_sha256"] != file_ref.content_sha256:
                raise TaskBoundaryError("deployment_config_file_unavailable")
            actual_sha = "sha256:" + hashlib.sha256(row["content_utf8"].encode("utf-8")).hexdigest()
            if actual_sha != file_ref.content_sha256:
                raise TaskBoundaryError("deployment_config_file_unavailable")
            config_items.append(RemoteConfigFileBundleItem(
                slot=slot_name,
                file_version_id=file_ref.file_version_id,
                content_sha256=actual_sha,
                content_utf8=row["content_utf8"],
            ))

    registry_items: list[RemoteRegistryCredentialItem] = []
    if include_registry:
        cred_hosts: dict[str, set[str]] = {}
        for source in plan.registry_sources:
            if source.credential_id is not None:
                cred_hosts.setdefault(source.credential_id, set()).add(source.registry_host.lower())

        if cred_hosts:
            if kek is None:
                kek = _read_delivery_master_key()
            cred_ids = tuple(sorted(cred_hosts))
            rows = connection.execute(
                select(registry_credentials, registry_credential_payloads.c.ciphertext)
                .join(
                    registry_credential_payloads,
                    registry_credential_payloads.c.credential_id == registry_credentials.c.credential_id,
                )
                .where(
                    registry_credentials.c.project_id == effective_project_id,
                    registry_credentials.c.credential_id.in_(cred_ids),
                    registry_credentials.c.status == "active",
                    registry_credentials.c.revoked_at.is_(None),
                )
            ).mappings().all()
            by_cred = {row["credential_id"]: row for row in rows}
            for cred_id in cred_ids:
                row = by_cred.get(cred_id)
                if row is None:
                    raise TaskBoundaryError("registry_credential_unavailable")
                stored_host = row["registry_host"].lower()
                if any(host != stored_host for host in cred_hosts[cred_id]):
                    raise TaskBoundaryError("registry_credential_host_mismatch", status_code=422)
                plaintext = open_envelope(
                    bytes(row["ciphertext"]),
                    kek=kek,
                    aad=_registry_aad(effective_project_id, cred_id, stored_host, row["auth_kind"]),
                    tag_prefix=_REGISTRY_TAG_PREFIX,
                    failed_code="delivery_secret_decryption_failed",
                )
                actual_sha = "sha256:" + hashlib.sha256(plaintext).hexdigest()
                if actual_sha != row["secret_sha256"]:
                    raise TaskBoundaryError("delivery_secret_decryption_failed")
                registry_items.append(RemoteRegistryCredentialItem(
                    credential_id=cred_id,
                    registry_host=stored_host,
                    auth_kind=row["auth_kind"],
                    username=row["username"],
                    secret_sha256=actual_sha,
                    secret_base64=base64.b64encode(plaintext).decode("ascii"),
                ))

    return RemoteBundleInputs(
        operation_id=effective_operation_id,
        plan_digest=effective_plan_digest,
        secrets=tuple(secret_items),
        config_files=tuple(config_items),
        registry_credentials=tuple(registry_items),
    )
