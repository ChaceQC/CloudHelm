"""One-step deployment plan preparation, compatibility derivation, and persisted L3 readiness."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
from modules.delivery.release_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig, ComposeParameterSlot
from packages.contracts.p1.delivery_records import EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.p1.delivery_requests import (
    CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest, DeliveryCommandBody, DeliveryCommandResult,
)
from packages.contracts.p1.deployment_prepare import (
    MissingParameterSlot, MissingSecretSlot, PrepareDeploymentHttpResult, PrepareDeploymentRequest,
    PrepareDeploymentResult,
)
from packages.contracts.p1.deployment_readiness import DeploymentReadiness
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS

_PREPARE_SCHEMA = "p1-deployment-prepare-r1"
_READINESS_EVENT = "deployment.readiness_checked"
_READINESS_SCHEMA = "p1-deployment-readiness-r1"


@dataclass(frozen=True, slots=True)
class CompatibilityAnalysis:
    parameters: dict[str, str]
    secret_refs: dict[str, str]
    missing_parameters: tuple[MissingParameterSlot, ...]
    missing_secret_slots: tuple[MissingSecretSlot, ...]

    @property
    def compatible(self) -> bool:
        return not self.missing_parameters and not self.missing_secret_slots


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
        service=slot.service,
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
    available_secret_refs: Sequence[str],
    *,
    requested_parameters: Mapping[str, str] | None = None,
    requested_secret_refs: Mapping[str, str] | None = None,
) -> CompatibilityAnalysis:
    """Compare a Release runtime contract against prior environment config and explicit overrides."""
    req_params = dict(requested_parameters or {})
    req_secrets = dict(requested_secret_refs or {})
    param_contract = manifest.runtime.parameter_contract
    secret_contract = manifest.runtime.secret_reference_contract
    if set(req_params) - set(param_contract) or set(req_secrets) - set(secret_contract):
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

    avail_tuple = tuple(available_secret_refs)
    avail_set = set(avail_tuple)
    resolved_secrets: dict[str, str] = {}
    missing_secrets: list[MissingSecretSlot] = []
    used_refs: set[str] = set()

    for name in sorted(req_secrets):
        ref = req_secrets[name]
        slot = secret_contract[name]
        if ref in REFERENCE_DATABASE_REFS.values() and REFERENCE_DATABASE_REFS.get(name) != ref:
            raise TaskBoundaryError("deployment_database_reference_mismatch", status_code=422)
        if ref in used_refs:
            raise TaskBoundaryError("deployment_database_reference_mismatch", status_code=422)
        if ref not in avail_set:
            missing_secrets.append(MissingSecretSlot(
                name=name, service=slot.service, available_secret_refs=avail_tuple,
                reason="secret_reference_unavailable",
            ))
            continue
        resolved_secrets[name] = ref
        used_refs.add(ref)

    for name in sorted(secret_contract):
        if name in req_secrets:
            continue
        slot = secret_contract[name]
        if prev_config is not None:
            cand = prev_config.configuration.secret_refs.get(name)
        else:
            cand = manifest.verification_configuration.secret_refs.get(name) or REFERENCE_DATABASE_REFS.get(name)
        if cand is None:
            missing_secrets.append(MissingSecretSlot(
                name=name, service=slot.service, available_secret_refs=avail_tuple,
                reason="secret_slot_required",
            ))
            continue
        if cand in REFERENCE_DATABASE_REFS.values() and REFERENCE_DATABASE_REFS.get(name) != cand:
            missing_secrets.append(MissingSecretSlot(
                name=name, service=slot.service, available_secret_refs=avail_tuple,
                reason="deployment_database_reference_mismatch",
            ))
            continue
        if cand not in avail_set:
            missing_secrets.append(MissingSecretSlot(
                name=name, service=slot.service, available_secret_refs=avail_tuple,
                reason="secret_reference_unavailable",
            ))
            continue
        if cand in used_refs:
            missing_secrets.append(MissingSecretSlot(
                name=name, service=slot.service, available_secret_refs=avail_tuple,
                reason="secret_slot_required",
            ))
            continue
        resolved_secrets[name] = cand
        used_refs.add(cand)

    missing_secrets.sort(key=lambda item: item.name)
    return CompatibilityAnalysis(
        parameters=resolved_params,
        secret_refs=resolved_secrets,
        missing_parameters=tuple(missing_params),
        missing_secret_slots=tuple(missing_secrets),
    )


def _find_reusable_plan(
    connection, project_id: str, binding_id: str, release_id: str, config_revision_id: str,
    expected_state_digest: str, target, authorization, now, *, recovery_of, ghcr_approval,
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
        if (plan.configuration.configuration.config_revision_id == config_revision_id
                and plan.expected_state_digest == expected_state_digest
                and plan.executor_instance == target.executor_instance
                and plan.generation == target.generation
                and plan.docker_identity_kind == target.docker_identity_kind
                and plan.policy_revision == authorization.policy_revision
                and plan.authorization_revision == authorization.permission_revision
                and plan.recovery_of == recovery_of
                and plan.ghcr_approval == ghcr_approval
                and plan.start_before > now + timedelta(minutes=15)):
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


def _can_reuse_resources(prev_resources, target) -> bool:
    try:
        check_plan_resources(prev_resources, target)
    except TaskBoundaryError:
        return False
    return True


def _ensure_config_revision(context, row, binding_id: str, manifest: ReleaseManifest, prev_config, analysis, resources) -> str:
    contract_digest = parameter_contract_digest(manifest.runtime)
    if (prev_config is not None
            and prev_config.parameter_contract_digest == contract_digest
            and prev_config.configuration.parameters == analysis.parameters
            and prev_config.configuration.secret_refs == analysis.secret_refs
            and prev_config.resources == resources):
        return prev_config.configuration.config_revision_id
    sig = delivery_digest({
        "binding_id": binding_id,
        "revision": row["config_revision"] + 1,
        "contract": contract_digest,
        "parameters": analysis.parameters,
        "secret_refs": analysis.secret_refs,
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
    """Derive compatible config, create/reuse a DeploymentPlan, and persist L3 readiness."""
    from modules.delivery.deployment_application import delivery_context

    if type(request) is not PrepareDeploymentRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    with UnitOfWork(control_engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        manifest = read_object(uow.connection, project_id, "release", request.release_id).value
        if manifest.definition.database_mode == "none":
            raise TaskBoundaryError("static_site_deployment_unsupported", status_code=422)
        exists = uow.connection.scalar(select(environment_bindings.c.binding_id).where(
            environment_bindings.c.binding_id == binding_id,
            environment_bindings.c.project_id == project_id,
        ))
        if exists is None:
            raise TaskBoundaryError("environment_binding_not_found", status_code=404)

    checks = inspect_delivery(manifest, request.ghcr_approval)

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
                analysis = analyze_config_compatibility(
                    manifest, prev_config, observed.available_secret_refs,
                    requested_parameters=request.parameters,
                    requested_secret_refs=request.secret_refs,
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
                        available_secret_refs=observed.available_secret_refs,
                    )
                    _append_config_needed_event(uow, project_id, binding_id, result)
                    status = 200
                else:
                    resources = (
                        request.resources
                        if request.resources is not None
                        else (prev_config.resources
                              if prev_config is not None and _can_reuse_resources(prev_config.resources, target)
                              else target.capacity)
                    )
                    config_revision_id = _ensure_config_revision(
                        context, row, binding_id, manifest, prev_config, analysis, resources,
                    )
                    state_digest = delivery_digest(observed.state)
                    plan_obj = None
                    if request.start_before is None:
                        plan_obj = _find_reusable_plan(
                            uow.connection, project_id, binding_id, request.release_id, config_revision_id,
                            state_digest, target, context.authorization.envelope, now,
                            recovery_of=request.recovery_of, ghcr_approval=request.ghcr_approval,
                        )
                    created_new = plan_obj is None
                    if created_new:
                        plan_obj = create_plan(context, binding_id, CreateDeploymentPlanRequest(
                            release_id=request.release_id,
                            ghcr_approval=request.ghcr_approval,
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
                        available_secret_refs=observed.available_secret_refs,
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
