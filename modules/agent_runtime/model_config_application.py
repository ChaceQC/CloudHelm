"""Write and query application service for global and project-scoped model configs."""

from __future__ import annotations

import hashlib
import os
import time
from typing import Any
from uuid import uuid4

import rfc8785
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.commands import CommandConflict
from database.readiness import assert_runtime_ready
from database.request_trace import record_command_id
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_wait_conditions
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.identity.locking import check_request_session, lock_current_subject
from modules.identity.tables import role_bindings
from modules.projects.tables import projects
from modules.workflow.preflight import MODEL_PROBE_QUEUE, MODEL_PROBE_WORKFLOW
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION
from packages.contracts.agent.model_configs import (
    CreateModelSecretRequest,
    DeleteModelConfigRequest,
    ModelConfigCatalogView,
    ModelConfigCommandResult,
    ModelConfigTestResult,
    ModelSecretReceipt,
    SetDefaultModelConfigRequest,
    TestModelConfigRequest,
    UpsertModelConfigRequest,
    canonical_base_url_for_compare,
)
from .model_config_probe import probe_model_endpoint
from .model_config_store import (
    make_price_revision, read_catalog_in_uow, scope_key_for,
)
from .model_config_tables import (
    model_config_commands, model_config_defaults, model_config_revisions, model_config_secrets,
)
from .model_secrets import encrypt_api_key
from .operation_tables import agent_operation_waits
from .tables import agent_runs


def _lock_key(namespace: str, *parts: str) -> int:
    digest = hashlib.sha256(rfc8785.dumps([namespace, *parts])).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _request_digest(action: str, scope_key: str, payload) -> str:
    body = {"action": action, "scope_key": scope_key, "payload": payload.model_dump(mode="json")}
    return "sha256:" + hashlib.sha256(rfc8785.dumps(body)).hexdigest()


def _is_global_manager(uow: UnitOfWork, user_id: str) -> bool:
    owned = uow.connection.scalar(select(projects.c.project_id).where(
        projects.c.owner_user_id == user_id,
    ).limit(1))
    return owned is not None


def _is_project_manager(uow: UnitOfWork, user_id: str, project_id: str) -> bool:
    owner_id = uow.connection.scalar(select(projects.c.owner_user_id).where(
        projects.c.project_id == project_id,
    ))
    if owner_id == user_id:
        return True
    binding = uow.connection.scalar(select(role_bindings.c.binding_id).where(
        role_bindings.c.project_id == project_id,
        role_bindings.c.user_id == user_id,
        role_bindings.c.revoked_at.is_(None),
        role_bindings.c.actions.any("project.manage"),
    ).limit(1))
    return binding is not None


def _require_authenticated_human(uow: UnitOfWork, actor: AuthenticatedActor) -> str:
    validate_actor(actor)
    if not isinstance(actor, AuthenticatedActor):
        raise IdentityError("permission_denied")
    user_id = lock_current_subject(uow, actor)
    check_request_session(uow, actor)
    return user_id


def _require_scope_manage(uow: UnitOfWork, actor: AuthenticatedActor, project_id: str | None) -> str:
    user_id = _require_authenticated_human(uow, actor)
    if project_id is None:
        if not _is_global_manager(uow, user_id):
            raise IdentityError("permission_denied")
        return user_id
    authorize_current(
        uow, actor, AuthoritativeResource(project_id, "project", project_id), "project.manage",
    )
    return user_id


def _lock_idempotent_command(
    uow: UnitOfWork, *, scope_key: str, user_id: str, action: str, idempotency_key: str, digest: str,
) -> tuple[int, ModelConfigCommandResult] | None:
    uow.connection.execute(select(func.pg_advisory_xact_lock(
        _lock_key("cloudhelm.model_config.cmd.v1", scope_key, user_id, action, idempotency_key),
    )))
    c = model_config_commands.c
    previous = uow.connection.execute(select(model_config_commands).where(
        c.scope_key == scope_key, c.user_id == user_id,
        c.action == action, c.idempotency_key == idempotency_key,
    )).mappings().one_or_none()
    if previous is None:
        return None
    if previous["request_digest"] != digest:
        raise CommandConflict("idempotency_digest_conflict")
    record_command_id(str(previous["command_id"]))
    return int(previous["status_code"]), ModelConfigCommandResult.model_validate(previous["result_json"])


def _save_command_result(
    uow: UnitOfWork, *, command_id: str, scope_key: str, user_id: str, action: str,
    idempotency_key: str, digest: str, status_code: int, result: ModelConfigCommandResult,
) -> None:
    uow.connection.execute(insert(model_config_commands).values(
        command_id=command_id,
        scope_key=scope_key,
        user_id=user_id,
        action=action,
        idempotency_key=idempotency_key,
        request_digest=digest,
        status_code=status_code,
        result_json=result.model_dump(mode="json"),
    ))
    record_command_id(command_id)


class ModelConfigApplication:
    def __init__(self, engine, control_engine, client=None, *, probe_executor=None):
        self.engine = engine
        self.control_engine = control_engine
        self._client = client
        self._probe_executor = probe_executor

    def get_global_catalog(self, actor: AuthenticatedActor) -> ModelConfigCatalogView:
        with UnitOfWork(self.control_engine) as uow:
            user_id = _require_authenticated_human(uow, actor)
            can_global = _is_global_manager(uow, user_id)
            return read_catalog_in_uow(
                uow.connection,
                project_id=None,
                can_manage_global=can_global,
                can_manage_project=False,
            )

    def get_project_catalog(self, actor: AuthenticatedActor, project_id: str) -> ModelConfigCatalogView:
        with UnitOfWork(self.control_engine) as uow:
            user_id = _require_authenticated_human(uow, actor)
            authorize_current(
                uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read",
            )
            can_global = _is_global_manager(uow, user_id)
            can_project = _is_project_manager(uow, user_id, project_id)
            return read_catalog_in_uow(
                uow.connection,
                project_id=project_id,
                can_manage_global=can_global,
                can_manage_project=can_project,
            )

    def store_secret(
        self, actor: AuthenticatedActor, request: CreateModelSecretRequest, *, project_id: str | None = None,
    ) -> ModelSecretReceipt:
        """Encrypt and persist a write-only API key version; never enters command journals."""
        scope_kind = "global" if project_id is None else "project"
        with UnitOfWork(self.engine) as uow:
            assert_runtime_ready(uow.connection, role="api")
            user_id = _require_scope_manage(uow, actor, project_id)
            uow.connection.execute(select(func.pg_advisory_xact_lock(
                _lock_key("cloudhelm.model_config.id.v1", request.config_id),
            )))
            r = model_config_revisions.c
            existing = uow.connection.execute(select(r.scope_kind, r.project_id).where(
                r.config_id == request.config_id,
            ).limit(1)).mappings().one_or_none()
            if existing is not None and (
                existing["scope_kind"] != scope_kind or existing["project_id"] != project_id
            ):
                raise TaskBoundaryError("model_config_scope_conflict", status_code=409)
            secret_version_id = "model-secret-" + uuid4().hex
            encrypted = encrypt_api_key(
                request.api_key,
                scope_kind=scope_kind,
                project_id=project_id,
                config_id=request.config_id,
                secret_version_id=secret_version_id,
            )
            created_at = uow.connection.execute(insert(model_config_secrets).values(
                secret_version_id=secret_version_id,
                scope_kind=scope_kind,
                project_id=project_id,
                config_id=request.config_id,
                algorithm=encrypted.algorithm,
                nonce=encrypted.nonce,
                ciphertext=encrypted.ciphertext,
                tag=encrypted.tag,
                key_hint=encrypted.key_hint,
                status="active",
                created_by_user_id=user_id,
            ).returning(model_config_secrets.c.created_at)).scalar_one()
            return ModelSecretReceipt(
                secret_version_id=secret_version_id,
                scope_kind=scope_kind,
                project_id=project_id,
                config_id=request.config_id,
                key_hint=encrypted.key_hint,
                status="active",
                created_at=created_at,
            )

    def upsert_config(
        self, actor: AuthenticatedActor, request: UpsertModelConfigRequest, *,
        idempotency_key: str, project_id: str | None = None,
    ) -> tuple[int, ModelConfigCommandResult]:
        scope_kind = "global" if project_id is None else "project"
        scope_key = scope_key_for(project_id)
        action = "model_config.upsert"
        digest = _request_digest(action, scope_key, request)
        with UnitOfWork(self.engine) as uow:
            assert_runtime_ready(uow.connection, role="api")
            user_id = _require_scope_manage(uow, actor, project_id)
            previous = _lock_idempotent_command(
                uow, scope_key=scope_key, user_id=user_id, action=action,
                idempotency_key=idempotency_key, digest=digest,
            )
            if previous is not None:
                return previous
            command_id = uuid4().hex
            try:
                with uow.connection.begin_nested():
                    status_code, view = self._upsert_in_uow(
                        uow, user_id=user_id, command_id=command_id, request=request,
                        scope_kind=scope_kind, scope_key=scope_key, project_id=project_id,
                    )
                    default_id = uow.connection.scalar(select(model_config_defaults.c.config_id).where(
                        model_config_defaults.c.scope_key == scope_key,
                    ))
                    result = ModelConfigCommandResult(
                        command_id=command_id,
                        scope_kind=scope_kind,
                        project_id=project_id,
                        code="model_config_created" if status_code == 201 else "model_config_updated",
                        state="committed",
                        config=view,
                        default_config_id=default_id,
                    )
                    _save_command_result(
                        uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                        idempotency_key=idempotency_key, digest=digest, status_code=status_code, result=result,
                    )
                    return status_code, result
            except TaskBoundaryError as error:
                result = ModelConfigCommandResult(
                    command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                    code=error.code, state="rejected",
                )
                _save_command_result(
                    uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                    idempotency_key=idempotency_key, digest=digest, status_code=error.status_code, result=result,
                )
                return error.status_code, result

    def _upsert_in_uow(
        self, uow: UnitOfWork, *, user_id: str, command_id: str, request: UpsertModelConfigRequest,
        scope_kind: str, scope_key: str, project_id: str | None,
    ):
        uow.connection.execute(select(func.pg_advisory_xact_lock(
            _lock_key("cloudhelm.model_config.id.v1", request.config_id),
        )))
        r = model_config_revisions.c
        latest = uow.connection.execute(select(model_config_revisions).where(
            r.config_id == request.config_id,
        ).order_by(r.revision.desc()).limit(1)).mappings().one_or_none()
        if latest is not None:
            if latest["scope_kind"] != scope_kind or latest["project_id"] != project_id:
                raise TaskBoundaryError("model_config_scope_conflict", status_code=409)
            current_revision = int(latest["revision"])
            if request.expected_revision is not None and request.expected_revision != current_revision:
                raise TaskBoundaryError("resource_revision_conflict", status_code=409)
            next_revision = current_revision + 1
        else:
            if request.expected_revision not in (None, 0):
                raise TaskBoundaryError("resource_revision_conflict", status_code=409)
            next_revision = 1

        secret_version_id = request.secret_version_id
        if request.auth_mode == "secret_store":
            if (secret_version_id is None and latest is not None
                    and latest["deleted_at"] is None and latest["auth_mode"] == "secret_store"):
                secret_version_id = latest["secret_version_id"]
            if secret_version_id is None:
                raise TaskBoundaryError("model_secret_required", status_code=422)
            s = model_config_secrets.c
            secret_row = uow.connection.execute(select(
                s.secret_version_id, s.scope_kind, s.project_id, s.config_id, s.status,
            ).where(s.secret_version_id == secret_version_id)).mappings().one_or_none()
            if (secret_row is None or secret_row["status"] != "active"
                    or secret_row["scope_kind"] != scope_kind
                    or secret_row["project_id"] != project_id
                    or secret_row["config_id"] != request.config_id):
                raise TaskBoundaryError("model_secret_invalid_or_mismatch", status_code=422)
        else:
            secret_version_id = None

        price_revision = make_price_revision(request.config_id, next_revision)
        uow.connection.execute(insert(model_config_revisions).values(
            config_id=request.config_id,
            revision=next_revision,
            scope_kind=scope_kind,
            project_id=project_id,
            display_name=request.display_name,
            api_protocol=request.api_protocol,
            base_url=request.base_url,
            auth_mode=request.auth_mode,
            secret_version_id=secret_version_id,
            request_options_json=request.request_options.model_dump(mode="json"),
            models_json=[item.model_dump(mode="json") for item in request.models],
            default_model_name=request.default_model_name,
            price_revision=price_revision,
            enabled=request.enabled,
            created_by_user_id=user_id,
            source_command_id=command_id,
        ))
        if request.set_as_default:
            if not request.enabled:
                raise TaskBoundaryError("model_config_disabled_cannot_be_default", status_code=422)
            self._set_default_row(uow, scope_key=scope_key, scope_kind=scope_kind,
                                  project_id=project_id, config_id=request.config_id, user_id=user_id)
        elif not request.enabled:
            uow.connection.execute(delete(model_config_defaults).where(
                model_config_defaults.c.scope_key == scope_key,
                model_config_defaults.c.config_id == request.config_id,
            ))

        catalog = read_catalog_in_uow(uow.connection, project_id=project_id)
        views = catalog.global_configs if project_id is None else catalog.project_configs
        view = next(item for item in views if item.config_id == request.config_id)
        return (201 if next_revision == 1 else 200), view

    def _set_default_row(
        self, uow: UnitOfWork, *, scope_key: str, scope_kind: str,
        project_id: str | None, config_id: str, user_id: str,
    ) -> None:
        stmt = pg_insert(model_config_defaults).values(
            scope_key=scope_key,
            scope_kind=scope_kind,
            project_id=project_id,
            config_id=config_id,
            updated_by_user_id=user_id,
        ).on_conflict_do_update(
            index_elements=[model_config_defaults.c.scope_key],
            set_={"config_id": config_id, "updated_by_user_id": user_id, "updated_at": func.now()},
        )
        uow.connection.execute(stmt)

    def set_default(
        self, actor: AuthenticatedActor, request: SetDefaultModelConfigRequest, *,
        idempotency_key: str, project_id: str | None = None,
    ) -> tuple[int, ModelConfigCommandResult]:
        scope_kind = "global" if project_id is None else "project"
        scope_key = scope_key_for(project_id)
        action = "model_config.set_default"
        digest = _request_digest(action, scope_key, request)
        with UnitOfWork(self.engine) as uow:
            assert_runtime_ready(uow.connection, role="api")
            user_id = _require_scope_manage(uow, actor, project_id)
            previous = _lock_idempotent_command(
                uow, scope_key=scope_key, user_id=user_id, action=action,
                idempotency_key=idempotency_key, digest=digest,
            )
            if previous is not None:
                return previous
            command_id = uuid4().hex
            try:
                with uow.connection.begin_nested():
                    if request.config_id is None:
                        uow.connection.execute(delete(model_config_defaults).where(
                            model_config_defaults.c.scope_key == scope_key,
                        ))
                        result = ModelConfigCommandResult(
                            command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                            code="model_config_default_cleared", state="committed",
                            default_config_id=None,
                        )
                    else:
                        r = model_config_revisions.c
                        latest = uow.connection.execute(select(model_config_revisions).where(
                            r.config_id == request.config_id,
                        ).order_by(r.revision.desc()).limit(1)).mappings().one_or_none()
                        if (latest is None or latest["deleted_at"] is not None
                                or latest["scope_kind"] != scope_kind or latest["project_id"] != project_id):
                            raise TaskBoundaryError("agent_model_configuration_not_found", status_code=404)
                        if not latest["enabled"]:
                            raise TaskBoundaryError("model_config_disabled_cannot_be_default", status_code=422)
                        self._set_default_row(
                            uow, scope_key=scope_key, scope_kind=scope_kind,
                            project_id=project_id, config_id=request.config_id, user_id=user_id,
                        )
                        catalog = read_catalog_in_uow(uow.connection, project_id=project_id)
                        views = catalog.global_configs if project_id is None else catalog.project_configs
                        view = next(item for item in views if item.config_id == request.config_id)
                        result = ModelConfigCommandResult(
                            command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                            code="model_config_default_updated", state="committed",
                            config=view, default_config_id=request.config_id,
                        )
                    _save_command_result(
                        uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                        idempotency_key=idempotency_key, digest=digest, status_code=200, result=result,
                    )
                    return 200, result
            except TaskBoundaryError as error:
                result = ModelConfigCommandResult(
                    command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                    code=error.code, state="rejected",
                )
                _save_command_result(
                    uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                    idempotency_key=idempotency_key, digest=digest, status_code=error.status_code, result=result,
                )
                return error.status_code, result

    def delete_config(
        self, actor: AuthenticatedActor, config_id: str, request: DeleteModelConfigRequest, *,
        idempotency_key: str, project_id: str | None = None,
    ) -> tuple[int, ModelConfigCommandResult]:
        scope_kind = "global" if project_id is None else "project"
        scope_key = scope_key_for(project_id)
        action = "model_config.delete"
        digest = _request_digest(action, f"{scope_key}:{config_id}", request)
        with UnitOfWork(self.engine) as uow:
            assert_runtime_ready(uow.connection, role="api")
            user_id = _require_scope_manage(uow, actor, project_id)
            previous = _lock_idempotent_command(
                uow, scope_key=scope_key, user_id=user_id, action=action,
                idempotency_key=idempotency_key, digest=digest,
            )
            if previous is not None:
                return previous
            command_id = uuid4().hex
            try:
                with uow.connection.begin_nested():
                    uow.connection.execute(select(func.pg_advisory_xact_lock(
                        _lock_key("cloudhelm.model_config.id.v1", config_id),
                    )))
                    r = model_config_revisions.c
                    latest = uow.connection.execute(select(model_config_revisions).where(
                        r.config_id == config_id,
                    ).order_by(r.revision.desc()).limit(1)).mappings().one_or_none()
                    if (latest is None or latest["deleted_at"] is not None
                            or latest["scope_kind"] != scope_kind or latest["project_id"] != project_id):
                        raise TaskBoundaryError("agent_model_configuration_not_found", status_code=404)
                    current_revision = int(latest["revision"])
                    if request.expected_revision is not None and request.expected_revision != current_revision:
                        raise TaskBoundaryError("resource_revision_conflict", status_code=409)
                    # 等待结束后，新 Run 仍会沿用发起等待的 Run 的模型配置。
                    waits = agent_operation_waits.c
                    open_wait = select(waits.wait_condition_id).join(task_wait_conditions).where(
                        waits.from_run_id == agent_runs.c.run_id,
                        waits.continuation_run_id.is_(None),
                        task_wait_conditions.c.state != "closed",
                    ).exists()
                    in_use = uow.connection.scalar(select(agent_runs.c.run_id).where(
                        agent_runs.c.state.in_(("queued", "running")) | open_wait,
                        agent_runs.c.start_json["policy"]["model_config_id"].astext == config_id,
                    ).limit(1))
                    if in_use is not None:
                        raise TaskBoundaryError("model_config_in_use", status_code=409)

                    now = uow.connection.scalar(select(func.clock_timestamp()))
                    next_revision = current_revision + 1
                    uow.connection.execute(insert(model_config_revisions).values(
                        config_id=config_id,
                        revision=next_revision,
                        scope_kind=scope_kind,
                        project_id=project_id,
                        display_name=latest["display_name"],
                        api_protocol=latest["api_protocol"],
                        base_url=latest["base_url"],
                        auth_mode="none",
                        secret_version_id=None,
                        request_options_json=latest["request_options_json"],
                        models_json=latest["models_json"],
                        default_model_name=latest["default_model_name"],
                        price_revision=make_price_revision(config_id, next_revision),
                        enabled=False,
                        created_by_user_id=user_id,
                        source_command_id=command_id,
                        deleted_at=now,
                    ))
                    uow.connection.execute(delete(model_config_defaults).where(
                        model_config_defaults.c.scope_key == scope_key,
                        model_config_defaults.c.config_id == config_id,
                    ))
                    s = model_config_secrets.c
                    secret_filters = (
                        (s.scope_kind == "global", s.project_id.is_(None))
                        if project_id is None
                        else (s.scope_kind == "project", s.project_id == project_id)
                    )
                    uow.connection.execute(update(model_config_secrets).where(
                        *secret_filters, s.config_id == config_id, s.status == "active",
                    ).values(status="revoked"))
                    result = ModelConfigCommandResult(
                        command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                        code="model_config_deleted", state="committed",
                        default_config_id=uow.connection.scalar(select(model_config_defaults.c.config_id).where(
                            model_config_defaults.c.scope_key == scope_key,
                        )),
                    )
                    _save_command_result(
                        uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                        idempotency_key=idempotency_key, digest=digest, status_code=200, result=result,
                    )
                    return 200, result
            except TaskBoundaryError as error:
                result = ModelConfigCommandResult(
                    command_id=command_id, scope_kind=scope_kind, project_id=project_id,
                    code=error.code, state="rejected",
                )
                _save_command_result(
                    uow, command_id=command_id, scope_key=scope_key, user_id=user_id, action=action,
                    idempotency_key=idempotency_key, digest=digest, status_code=error.status_code, result=result,
                )
                return error.status_code, result

    def _resolve_saved_probe_target_in_uow(
        self,
        uow: UnitOfWork,
        request: TestModelConfigRequest,
        *,
        scope_kind: str,
        project_id: str | None,
    ) -> tuple[str, str, str] | ModelConfigTestResult:
        """Read non-secret metadata only (cloudhelm_api safe) to validate saved config and secret."""
        r = model_config_revisions.c
        s = model_config_secrets.c

        def _err(code: str, message: str) -> ModelConfigTestResult:
            return ModelConfigTestResult(
                ok=False,
                code=code,
                latency_ms=0,
                api_protocol=request.api_protocol,
                message=message,
            )

        if request.secret_version_id is not None:
            secret_row = uow.connection.execute(
                select(s.secret_version_id, s.scope_kind, s.project_id, s.config_id, s.status)
                .where(s.secret_version_id == request.secret_version_id)
            ).mappings().one_or_none()
            if (
                secret_row is None
                or secret_row["status"] != "active"
                or secret_row["scope_kind"] != scope_kind
                or secret_row["project_id"] != project_id
                or (request.config_id is not None and secret_row["config_id"] != request.config_id)
            ):
                return _err(
                    "model_secret_not_active",
                    "引用的模型密钥不存在、不属于当前配置或已撤销，请重新输入 API Key。",
                )
            resolved_config_id = secret_row["config_id"]
            resolved_secret_version_id = secret_row["secret_version_id"]
            latest = uow.connection.execute(
                select(r.config_id, r.scope_kind, r.project_id, r.base_url, r.deleted_at)
                .where(r.config_id == resolved_config_id)
                .order_by(r.revision.desc())
                .limit(1)
            ).mappings().one_or_none()
            if (
                latest is None
                or latest["deleted_at"] is not None
                or latest["scope_kind"] != scope_kind
                or latest["project_id"] != project_id
            ):
                return _err(
                    "model_config_not_found",
                    "未找到对应的有效模型配置，请先保存配置或直接输入 API Key 进行测试。",
                )
            return resolved_config_id, resolved_secret_version_id, latest["base_url"]

        latest = uow.connection.execute(
            select(r.config_id, r.scope_kind, r.project_id, r.base_url, r.secret_version_id, r.deleted_at)
            .where(r.config_id == request.config_id)
            .order_by(r.revision.desc())
            .limit(1)
        ).mappings().one_or_none()
        if (
            latest is None
            or latest["deleted_at"] is not None
            or latest["scope_kind"] != scope_kind
            or latest["project_id"] != project_id
        ):
            return _err("model_config_not_found", "未找到对应的有效模型配置。")
        resolved_secret_version_id = latest["secret_version_id"]
        if not resolved_secret_version_id:
            return _err("model_secret_not_active", "该配置当前没有可用的已存密钥，请先填写 API Key。")
        secret_row = uow.connection.execute(
            select(s.secret_version_id, s.scope_kind, s.project_id, s.config_id, s.status)
            .where(s.secret_version_id == resolved_secret_version_id)
        ).mappings().one_or_none()
        if (
            secret_row is None
            or secret_row["status"] != "active"
            or secret_row["scope_kind"] != scope_kind
            or secret_row["project_id"] != project_id
            or secret_row["config_id"] != latest["config_id"]
        ):
            return _err("model_secret_not_active", "该配置的已存密钥已撤销或不可用，请重新输入 API Key。")
        return latest["config_id"], resolved_secret_version_id, latest["base_url"]

    def _dispatch_worker_probe(
        self, request: TestModelConfigRequest, payload: dict[str, Any],
    ) -> ModelConfigTestResult:
        if self._probe_executor is not None:
            outcome = self._probe_executor(payload)
            if isinstance(outcome, ModelConfigTestResult):
                return outcome
            return ModelConfigTestResult.model_validate(outcome)

        if self._client is None:
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_worker_unavailable",
                latency_ms=0,
                api_protocol=request.api_protocol,
                message="当前服务未连接后台工作流 Worker，无法复用已存密文执行探测；请直接填写 API Key 测试。",
            )

        from dbos import WorkflowSerializationFormat

        workflow_id = "model-probe-" + uuid4().hex
        started = time.perf_counter()
        wait_budget = float(request.timeout_seconds + 15)
        try:
            handle = self._client.enqueue(
                {
                    "workflow_name": MODEL_PROBE_WORKFLOW,
                    "queue_name": MODEL_PROBE_QUEUE,
                    "workflow_id": workflow_id,
                    "workflow_id_reuse_policy": "reject",
                    "app_version": APPLICATION_VERSION,
                    "application_name": APPLICATION_NAME,
                    "serialization_type": WorkflowSerializationFormat.PORTABLE,
                    "workflow_timeout": wait_budget,
                },
                payload,
            )
        except Exception:
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_worker_unavailable",
                latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                api_protocol=request.api_protocol,
                message="无法向后台 Worker 派发模型连通性探测任务，请检查 Hub Worker 是否正在运行。",
            )

        deadline = started + wait_budget
        while True:
            try:
                status = handle.get_status()
            except Exception:
                status = None
            if status is not None:
                if status.status == "SUCCESS":
                    try:
                        output = status.output if status.output is not None else handle.get_result()
                        return ModelConfigTestResult.model_validate(output)
                    except Exception:
                        return ModelConfigTestResult(
                            ok=False,
                            code="model_probe_worker_unavailable",
                            latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                            api_protocol=request.api_protocol,
                            message="后台 Worker 返回了无效的探测结果，请稍后重试或直接填写 API Key 测试。",
                        )
                if status.status in {"ERROR", "CANCELLED", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"}:
                    return ModelConfigTestResult(
                        ok=False,
                        code="model_probe_worker_unavailable",
                        latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                        api_protocol=request.api_protocol,
                        message="后台 Worker 执行模型探测失败，请检查 Worker 状态或直接填写 API Key 测试。",
                    )
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                try:
                    self._client.cancel_workflow(workflow_id)
                except Exception:
                    pass
                return ModelConfigTestResult(
                    ok=False,
                    code="model_probe_worker_unavailable",
                    latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    api_protocol=request.api_protocol,
                    message="后台 Worker 未在限定时间内完成探测（可能未启动或队列繁忙），已取消本次探测。",
                )
            time.sleep(min(0.15, remaining))

    def test_connectivity(
        self, actor: AuthenticatedActor, request: TestModelConfigRequest, *, project_id: str | None = None,
    ) -> ModelConfigTestResult:
        """Verify management permission in a short transaction, then probe endpoint outside DB locks."""
        env_flag = os.environ.get("CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS")
        if project_id is not None:
            allow_private = env_flag == "1"
        else:
            allow_private = env_flag != "0"

        if request.auth_mode == "none" or request.api_key is not None or (
            request.config_id is None and request.secret_version_id is None
        ):
            with UnitOfWork(self.control_engine) as uow:
                _require_scope_manage(uow, actor, project_id)
            return probe_model_endpoint(request, allow_private_endpoints=allow_private)

        scope_kind = "global" if project_id is None else "project"
        with UnitOfWork(self.control_engine) as uow:
            _require_scope_manage(uow, actor, project_id)
            resolved = self._resolve_saved_probe_target_in_uow(
                uow, request, scope_kind=scope_kind, project_id=project_id,
            )
        if isinstance(resolved, ModelConfigTestResult):
            return resolved
        resolved_config_id, resolved_secret_version_id, saved_base_url = resolved
        try:
            url_matches = (
                canonical_base_url_for_compare(request.base_url)
                == canonical_base_url_for_compare(saved_base_url)
            )
        except ValueError:
            url_matches = False
        if not url_matches:
            return ModelConfigTestResult(
                ok=False,
                code="model_test_base_url_changed_requires_api_key",
                latency_ms=0,
                api_protocol=request.api_protocol,
                message="Base URL 已与已保存配置不同；为防止密钥外泄，修改端点地址后请重新输入 API Key 再测试。",
            )

        payload: dict[str, Any] = {
            "scope_kind": scope_kind,
            "project_id": project_id,
            "config_id": resolved_config_id,
            "secret_version_id": resolved_secret_version_id,
            "api_protocol": request.api_protocol,
            "base_url": request.base_url,
            "model_name": request.model_name,
            "request_options": request.request_options.model_dump(mode="json"),
            "verify_inference": request.verify_inference,
            "timeout_seconds": request.timeout_seconds,
            "allow_private": allow_private,
        }
        return self._dispatch_worker_probe(request, payload)
