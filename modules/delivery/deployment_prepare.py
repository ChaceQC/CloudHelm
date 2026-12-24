"""一步式部署计划准备、配置兼容性推导和部署预检持久化。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, timedelta
from uuid import uuid4

from sqlalchemy import BigInteger, cast, func, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError
from modules.delivery.compose_fields import validate_parameter_value
from modules.delivery.deployment_control import check_plan_resources
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import (
    deployment_approvals, deployment_plans, environment_bindings, environment_configs,
)
from modules.delivery.environment_commands import create_config
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.release_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.compose_contracts import (
    ComposeEnvironmentConfig, ComposeParameterSlot, EnvironmentConfigFileRef,
)
from packages.contracts.p1.delivery_records import EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.p1.delivery_requests import (
    CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest, DeliveryCommandBody, DeliveryCommandResult,
)
from packages.contracts.p1.deployment_prepare import (
    MissingConfigFileSlot, MissingParameterSlot, MissingSecretSlot,
    PrepareDeploymentHttpResult, PrepareDeploymentRequest, PrepareDeploymentResult,
)
from packages.contracts.p1.deployment_readiness import DeploymentReadiness
from packages.contracts.p1.environment_secrets import EnvironmentConfigFileView, EnvironmentSecretView

_PREPARE_SCHEMA = "p1-deployment-prepare-r1"
_READINESS_EVENT = "deployment.readiness_checked"
_READINESS_SCHEMA = "p1-deployment-readiness-r1"


@dataclass(frozen=True, slots=True)
class CompatibilityAnalysis:
    parameters: dict[str, str]
    secret_refs: dict[str, str]
    secret_digests: dict[str, str]
    config_files: dict[str, EnvironmentConfigFileRef]
    missing_parameters: tuple[MissingParameterSlot, ...]
    missing_secret_slots: tuple[MissingSecretSlot, ...]
    missing_config_files: tuple[MissingConfigFileSlot, ...]

    @property
    def compatible(self) -> bool:
        return not self.missing_parameters and not self.missing_secret_slots and not self.missing_config_files


def latest_plan_readiness(connection, project_id: str, plan_id: str) -> DeploymentReadiness | None:
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
        event_log.c.event_type == _READINESS_EVENT,
    ).order_by(event_log.c.aggregate_version.desc(), event_log.c.created_at.desc()).limit(1))
    return DeploymentReadiness.model_validate(payload) if payload is not None else None


def record_plan_readiness(
    uow: UnitOfWork, project_id: str, plan_id: str, command_id: str, readiness: DeploymentReadiness,
) -> None:
    current = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
    ))
    append_event(
        uow.connection,
        event_id="readiness-" + uuid4().hex,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="deployment_plan",
        aggregate_id=plan_id,
        aggregate_version=(current or 0) + 1,
        event_type=_READINESS_EVENT,
        schema_version=_READINESS_SCHEMA,
        payload=readiness,
    )


def latest_binding_config(
    connection, project_id: str, binding_id: str, current_config_id: str | None = None,
) -> EnvironmentConfigRevision | None:
    cfg = environment_configs.c
    latest_id = connection.scalar(select(cfg.config_revision_id).where(
        cfg.project_id == project_id,
        cfg.value_json["binding_id"].astext == binding_id,
    ).order_by(
        cast(cfg.value_json["revision"].astext, BigInteger).desc(),
        cfg.created_at.desc(),
    ).limit(1))
    target_id = latest_id or current_config_id
    if not target_id:
        return None
    return read_object(connection, project_id, "configuration", target_id).value


def _fail_compose(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _parameter_error(slot: ComposeParameterSlot, value: str) -> str | None:
    try:
        validate_parameter_value(slot, value, f"$.parameters.{slot.target}", _fail_compose)
    except ComposeParseError as error:
        return error.code
    return None


def _missing_parameter(name: str, slot: ComposeParameterSlot, reason: str) -> MissingParameterSlot:
    return MissingParameterSlot(
        name=name,
        services=slot.services,
        kind=slot.kind,
        allowed_values=slot.allowed_values,
        pattern=slot.pattern,
        min_length=slot.min_length,
        max_length=slot.max_length,
        min_value=slot.min_value,
        max_value=slot.max_value,
        allowed_schemes=slot.allowed_schemes,
        reason=reason,
    )


def analyze_config_compatibility(
    manifest: ReleaseManifest,
    prev_config: EnvironmentConfigRevision | None,
    available_secrets: Mapping[str, EnvironmentSecretView],
    available_config_files: Mapping[str, EnvironmentConfigFileView] = (),
    *,
    requested_parameters: Mapping[str, str] | None = None,
    requested_secret_refs: Mapping[str, str] | None = None,
    requested_config_files: Mapping[str, EnvironmentConfigFileRef] | None = None,
) -> CompatibilityAnalysis:
    """对照 Release 声明与 Hub 托管的当前环境密钥、配置文件，计算完整配置或缺失项。"""
    req_params = dict(requested_parameters or {})
    req_secrets = dict(requested_secret_refs or {})
    req_configs = dict(requested_config_files or {})
    config_file_map = dict(available_config_files) if isinstance(available_config_files, Mapping) else {}
    param_contract = manifest.runtime.parameter_contract
    secret_contract = manifest.runtime.secret_reference_contract
    config_contract = manifest.runtime.config_file_contract
    if (
        set(req_params) - set(param_contract)
        or set(req_secrets) - set(secret_contract)
        or set(req_configs) - set(config_contract)
    ):
        raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)

    resolved_params: dict[str, str] = {}
    missing_params: list[MissingParameterSlot] = []
    for name in sorted(param_contract):
        slot = param_contract[name]
        if name in req_params:
            if _parameter_error(slot, req_params[name]) is not None:
                raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
            resolved_params[name] = req_params[name]
        elif prev_config is not None:
            if name in prev_config.configuration.parameters:
                prev_val = prev_config.configuration.parameters[name]
                err = _parameter_error(slot, prev_val)
                if err is None:
                    resolved_params[name] = prev_val
                else:
                    missing_params.append(_missing_parameter(name, slot, err))
            elif slot.default is not None:
                resolved_params[name] = slot.default
            else:
                missing_params.append(_missing_parameter(name, slot, "parameter_required"))
        else:
            if slot.default is not None:
                resolved_params[name] = slot.default
            elif name in manifest.verification_configuration.parameters:
                default_val = manifest.verification_configuration.parameters[name]
                err = _parameter_error(slot, default_val)
                if err is None:
                    resolved_params[name] = default_val
                else:
                    missing_params.append(_missing_parameter(name, slot, err))
            else:
                missing_params.append(_missing_parameter(name, slot, "parameter_required"))

    latest_by_name_kind: dict[tuple[str, str], EnvironmentSecretView] = {}
    for item in available_secrets.values():
        key = (item.name, item.kind)
        existing = latest_by_name_kind.get(key)
        if existing is None or item.version > existing.version:
            latest_by_name_kind[key] = item

    def _matching_refs(kind: str) -> tuple[str, ...]:
        return tuple(ref for ref, item in available_secrets.items() if item.kind == kind)

    resolved_secrets: dict[str, str] = {}
    resolved_secret_digests: dict[str, str] = {}
    missing_secrets: list[MissingSecretSlot] = []

    for name in sorted(req_secrets):
        ref = req_secrets[name]
        slot = secret_contract[name]
        item = available_secrets.get(ref)
        if item is None:
            missing_secrets.append(MissingSecretSlot(
                name=name,
                services=slot.services,
                kind=slot.kind,
                target=slot.target,
                available_secret_refs=_matching_refs(slot.kind),
                reason="secret_reference_unavailable",
            ))
            continue
        if item.kind != slot.kind:
            raise TaskBoundaryError("deployment_secret_kind_mismatch", status_code=422)
        resolved_secrets[name] = ref
        resolved_secret_digests[name] = item.content_sha256

    for name in sorted(secret_contract):
        if name in req_secrets:
            continue
        slot = secret_contract[name]
        cand_ref = None
        if prev_config is not None:
            prev_ref = prev_config.configuration.secret_refs.get(name)
            if prev_ref and prev_ref in available_secrets and available_secrets[prev_ref].kind == slot.kind:
                cand_ref = prev_ref
        if cand_ref is None:
            auto = latest_by_name_kind.get((name, slot.kind))
            if auto is not None:
                cand_ref = auto.secret_ref
        if cand_ref is None:
            missing_secrets.append(MissingSecretSlot(
                name=name,
                services=slot.services,
                kind=slot.kind,
                target=slot.target,
                available_secret_refs=_matching_refs(slot.kind),
                reason="secret_slot_required",
            ))
            continue
        resolved_secrets[name] = cand_ref
        resolved_secret_digests[name] = available_secrets[cand_ref].content_sha256

    latest_file_by_slot: dict[str, EnvironmentConfigFileView] = {}
    for item in config_file_map.values():
        existing = latest_file_by_slot.get(item.slot_name)
        if existing is None or item.version > existing.version:
            latest_file_by_slot[item.slot_name] = item

    resolved_configs: dict[str, EnvironmentConfigFileRef] = {}
    missing_configs: list[MissingConfigFileSlot] = []
    for name in sorted(config_contract):
        slot = config_contract[name]
        matching_ids = tuple(
            item.file_version_id for item in config_file_map.values() if item.slot_name == name
        ) or tuple(config_file_map)
        if name in req_configs:
            ref = req_configs[name]
            item = config_file_map.get(ref.file_version_id)
            if item is None or item.content_sha256 != ref.content_sha256:
                missing_configs.append(MissingConfigFileSlot(
                    name=name,
                    services=slot.services,
                    target=slot.target,
                    mode=slot.mode,
                    available_file_version_ids=matching_ids,
                    reason="config_file_unavailable",
                ))
                continue
            resolved_configs[name] = ref
            continue
        chosen = None
        if prev_config is not None:
            prev_ref = prev_config.configuration.config_files.get(name)
            if prev_ref is not None:
                item = config_file_map.get(prev_ref.file_version_id)
                if item is not None and item.content_sha256 == prev_ref.content_sha256:
                    chosen = prev_ref
        if chosen is None and name in latest_file_by_slot:
            latest = latest_file_by_slot[name]
            chosen = EnvironmentConfigFileRef(
                file_version_id=latest.file_version_id,
                content_sha256=latest.content_sha256,
            )
        if chosen is not None:
            resolved_configs[name] = chosen
        elif slot.required:
            missing_configs.append(MissingConfigFileSlot(
                name=name,
                services=slot.services,
                target=slot.target,
                mode=slot.mode,
                available_file_version_ids=matching_ids,
                reason="config_file_required",
            ))

    missing_secrets.sort(key=lambda item: item.name)
    return CompatibilityAnalysis(
        parameters=resolved_params,
        secret_refs=resolved_secrets,
        secret_digests=resolved_secret_digests,
        config_files=resolved_configs,
        missing_parameters=tuple(missing_params),
        missing_secret_slots=tuple(missing_secrets),
        missing_config_files=tuple(missing_configs),
    )


def _find_reusable_plan(
    connection,
    project_id: str,
    binding_id: str,
    release_id: str,
    config_revision_id: str,
    expected_state_digest: str,
    target,
    authorization,
    now,
    *,
    recovery_of,
    registry_sources,
    allow_database_restart: bool,
):
    plans, approvals = deployment_plans.c, deployment_approvals.c
    plan_ids = connection.scalars(
        select(plans.plan_id)
        .outerjoin(deployment_approvals, approvals.plan_id == plans.plan_id)
        .where(
            plans.project_id == project_id,
            approvals.plan_id.is_(None),
            plans.value_json["binding"]["binding_id"].astext == binding_id,
            plans.value_json["release_id"].astext == release_id,
        )
        .order_by(plans.created_at.desc(), plans.plan_id.desc())
        .limit(8)
    ).all()
    for plan_id in plan_ids:
        plan_obj = read_object(connection, project_id, "plan", plan_id)
        plan = plan_obj.value
        if (
            plan.configuration.configuration.config_revision_id == config_revision_id
            and plan.expected_state_digest == expected_state_digest
            and plan.executor_instance == target.executor_instance
            and plan.generation == target.generation
            and plan.platform == target.platform
            and plan.docker_identity_kind == target.docker_identity_kind
            and plan.policy_revision == authorization.policy_revision
            and plan.authorization_revision == authorization.permission_revision
            and plan.recovery_of == recovery_of
            and plan.registry_sources == registry_sources
            and plan.allow_database_restart == allow_database_restart
            and plan.start_before > now + timedelta(minutes=15)
        ):
            return plan_obj
    return None


def _prepare_envelope(context, binding_id: str, request: PrepareDeploymentRequest, idempotency_key: str):
    from modules.identity.actors import AuthoritativeResource

    resource = AuthoritativeResource(context.project_id, "project", context.project_id)
    intent = CommandIntent(
        request_schema_revision=_PREPARE_SCHEMA,
        caller=context.actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action=context.authorization.envelope.action,
        expected_resource_revision=0,
    )
    context.envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(
            intent,
            DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json")),
        ),
    )
    existing = lock_and_get(context.uow.connection, context.envelope)
    if existing is not None:
        return PrepareDeploymentHttpResult(
            status_code=existing.status_code,
            body=PrepareDeploymentResult.model_validate(existing.result),
        )
    return None


def _can_reuse_resources(connection, prev_resources, target, binding_id: str) -> bool:
    try:
        check_plan_resources(prev_resources, target, connection=connection, exclude_binding_id=binding_id)
    except TaskBoundaryError:
        return False
    return True


def _ensure_config_revision(
    context, row, binding_id: str, manifest: ReleaseManifest, prev_config, analysis, resources,
) -> str:
    contract_digest = parameter_contract_digest(manifest.runtime)
    if (
        prev_config is not None
        and prev_config.parameter_contract_digest == contract_digest
        and prev_config.configuration.parameters == analysis.parameters
        and prev_config.configuration.secret_refs == analysis.secret_refs
        and prev_config.configuration.config_files == analysis.config_files
        and prev_config.secret_digests == analysis.secret_digests
        and prev_config.resources == resources
    ):
        return prev_config.configuration.config_revision_id
    sig = delivery_digest({
        "binding_id": binding_id,
        "revision": row["config_revision"] + 1,
        "contract": contract_digest,
        "parameters": analysis.parameters,
        "secret_refs": analysis.secret_refs,
        "secret_digests": analysis.secret_digests,
        "config_files": {k: v.model_dump(mode="json") for k, v in analysis.config_files.items()},
        "resources": resources.model_dump(mode="json"),
    })
    cfg_id = "cfg-" + sig[7:31]
    created = create_config(context, binding_id, CreateEnvironmentConfigRequest(
        release_id=manifest.release_id,
        expected_config_revision=row["config_revision"],
        configuration=ComposeEnvironmentConfig(
            config_revision_id=cfg_id,
            parameters=analysis.parameters,
            secret_refs=analysis.secret_refs,
            config_files=analysis.config_files,
        ),
        resources=resources,
    ))
    return created.object_id


def _append_config_needed_event(uow: UnitOfWork, project_id: str, binding_id: str, result: PrepareDeploymentResult) -> None:
    current = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "delivery_config",
        event_log.c.aggregate_id == binding_id,
    ))
    append_event(
        uow.connection,
        command_id=result.command_id,
        project_id=project_id,
        aggregate_kind="delivery_config",
        aggregate_id=binding_id,
        aggregate_version=(current or 0) + 1,
        event_type="delivery.config_needed",
        schema_version=_PREPARE_SCHEMA,
        payload=result,
    )


def prepare_deployment(
    engine, control_engine, actor, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, *, idempotency_key: str,
) -> PrepareDeploymentHttpResult:
    """按 Hub 托管密钥/配置文件推导兼容配置，生成或复用部署计划并持久化预检。"""
    from modules.delivery.deployment_application import delivery_context

    if type(request) is not PrepareDeploymentRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    with UnitOfWork(control_engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        manifest = read_object(uow.connection, project_id, "release", request.release_id).value
        exists = uow.connection.scalar(select(environment_bindings.c.binding_id).where(
            environment_bindings.c.binding_id == binding_id,
            environment_bindings.c.project_id == project_id,
        ))
        if exists is None:
            raise TaskBoundaryError("environment_binding_not_found", status_code=404)

    checks = inspect_delivery(manifest, request.registry_sources)

    with UnitOfWork(engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        try:
            with uow.connection.begin_nested():
                manifest = read_object(uow.connection, project_id, "release", request.release_id).value
                row, binding = lock_binding(uow.connection, project_id, binding_id)
                if request.recovery_of and target_reconciliation_pending(uow.connection, binding.installation_id):
                    raise TaskBoundaryError("target_executor_reconciliation_pending")
                target, observed, now = fresh_target(uow.connection, binding)
                prev_config = latest_binding_config(
                    uow.connection, project_id, binding_id, row["config_revision_id"],
                )
                hub_secrets = active_binding_secrets(uow.connection, project_id, binding_id)
                hub_config_files = binding_config_files(uow.connection, project_id, binding_id)
                analysis = analyze_config_compatibility(
                    manifest,
                    prev_config,
                    hub_secrets,
                    hub_config_files,
                    requested_parameters=request.parameters,
                    requested_secret_refs=request.secret_refs,
                    requested_config_files=request.config_files,
                )
                if not analysis.compatible:
                    result = PrepareDeploymentResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        outcome="config_needed",
                        code="deployment_configuration_required",
                        missing_parameters=analysis.missing_parameters,
                        missing_secret_slots=analysis.missing_secret_slots,
                        missing_config_files=analysis.missing_config_files,
                    )
                    _append_config_needed_event(uow, project_id, binding_id, result)
                    status = 200
                else:
                    if request.resources is not None:
                        resources = request.resources
                    elif prev_config is not None and _can_reuse_resources(
                        uow.connection, prev_config.resources, target, binding_id,
                    ):
                        resources = prev_config.resources
                    else:
                        remaining = remaining_target_capacity(
                            uow.connection, target=target, exclude_binding_id=binding_id,
                        )
                        if any(
                            getattr(remaining, key) <= 0
                            for key in ("memory_mib", "cpu_millicores", "disk_bytes", "pids")
                        ):
                            raise TaskBoundaryError("deployment_target_capacity_exceeded")
                        resources = remaining
                    config_revision_id = _ensure_config_revision(
                        context, row, binding_id, manifest, prev_config, analysis, resources,
                    )
                    state_digest = delivery_digest(observed.state)
                    plan_obj = None
                    if request.start_before is None:
                        plan_obj = _find_reusable_plan(
                            uow.connection,
                            project_id,
                            binding_id,
                            request.release_id,
                            config_revision_id,
                            state_digest,
                            target,
                            context.authorization.envelope,
                            now,
                            recovery_of=request.recovery_of,
                            registry_sources=request.registry_sources,
                            allow_database_restart=request.allow_database_restart,
                        )
                    created_new = plan_obj is None
                    if created_new:
                        plan_obj = create_plan(context, binding_id, CreateDeploymentPlanRequest(
                            release_id=request.release_id,
                            registry_sources=request.registry_sources,
                            allow_database_restart=request.allow_database_restart,
                            recovery_of=request.recovery_of,
                            config_revision_id=config_revision_id,
                            expected_environment_revision=row["environment_revision"],
                            expected_state_digest=state_digest,
                            start_before=request.start_before or (now + timedelta(hours=4)).astimezone(UTC),
                        ))
                        event_payload = DeliveryCommandResult(
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            outcome="created",
                            code="delivery_object_created",
                            object_id=plan_obj.object_id,
                            digest=plan_obj.digest,
                        )
                        append_event(
                            uow.connection,
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            aggregate_kind="delivery",
                            aggregate_id=plan_obj.object_id,
                            aggregate_version=1,
                            event_type="delivery.created",
                            schema_version="p1-delivery-event-r1",
                            payload=event_payload,
                        )
                    readiness = review_readiness(context, plan_obj, checks)
                    record_plan_readiness(uow, project_id, plan_obj.object_id, context.envelope.command_id, readiness)
                    result = PrepareDeploymentResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        outcome="planned",
                        code="deployment_plan_prepared",
                        config_revision_id=config_revision_id,
                        plan_id=plan_obj.object_id,
                        plan_digest=plan_obj.digest,
                        readiness=readiness,
                    )
                    status = 201 if created_new else 200
        except ComposeParseError:
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                release_id=request.release_id,
                outcome="rejected",
                code="deployment_configuration_invalid",
            )
            status = 422
        except TaskBoundaryError as error:
            if error.status_code not in {409, 422}:
                raise
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                release_id=request.release_id,
                outcome="rejected",
                code=error.code,
            )
            status = error.status_code
        save_result(uow.connection, context.envelope, result, status_code=status,
                    authorization=context.authorization.envelope)
        return PrepareDeploymentHttpResult(status_code=status, body=result)
