"""由环境模块统一解释线上实际运行版本、逐服务来源与配置使用情况。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, cast, select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_plans,
    environment_configs,
    environment_revisions,
)
from modules.delivery.target_facts import (
    latest_observation,
    latest_previous_executor_observation,
    read_target,
    target_reconciliation_pending,
)
from modules.releases.tables import releases
from modules.releases.validation_recipe import parameter_contract_digest
from modules.sync.tables import event_log
from packages.contracts.deployments.records import (
    DeliveryObject,
    DeploymentApproval,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentConfigRevision,
    EnvironmentRuntimeState,
    EnvironmentState,
    ObservedService,
    PreviousExecutorObservation,
    ReleaseManifest,
    ServiceRuntimeOrigin,
)


def confirmed_plan_record(connection, binding_row: Mapping[str, Any]) -> DeliveryObject | None:
    """读取环境上次确认生效的只读部署计划；未确认上线时返回 None。"""
    plan_id = binding_row.get("confirmed_plan_id")
    if not plan_id:
        return None
    return read_object(connection, binding_row["project_id"], "plan", plan_id)


def resolve_plan_delivery_id(
    connection,
    project_id: str,
    *,
    plan_id: str | None = None,
    operation_id: str | None = None,
    release_id: str | None = None,
) -> str | None:
    """按部署计划、审批记录和发布记录的顺序解析交付 ID。"""
    resolved_plan_id = plan_id
    approval_delivery_id: str | None = None

    if operation_id is not None:
        app_row = connection.execute(
            select(
                deployment_approvals.c.plan_id,
                deployment_approvals.c.value_json["delivery_id"].astext.label("delivery_id"),
            ).where(
                deployment_approvals.c.project_id == project_id,
                deployment_approvals.c.value_json["operation_id"].astext == operation_id,
            )
        ).one_or_none()
        if app_row is not None:
            resolved_plan_id = resolved_plan_id or app_row.plan_id
            approval_delivery_id = app_row.delivery_id
        elif resolved_plan_id is None:
            resolved_plan_id = connection.scalar(
                select(environment_revisions.c.plan_id).where(
                    environment_revisions.c.operation_id == operation_id,
                )
            )

    resolved_release_id = release_id
    if resolved_plan_id is not None:
        plan_row = connection.execute(
            select(
                deployment_plans.c.delivery_id,
                deployment_plans.c.value_json["release_id"].astext.label("release_id"),
            ).where(
                deployment_plans.c.project_id == project_id,
                deployment_plans.c.plan_id == resolved_plan_id,
            )
        ).one_or_none()
        if plan_row is not None:
            if plan_row.delivery_id:
                return plan_row.delivery_id
            resolved_release_id = resolved_release_id or plan_row.release_id
        if approval_delivery_id is None:
            approval_delivery_id = connection.scalar(
                select(deployment_approvals.c.value_json["delivery_id"].astext).where(
                    deployment_approvals.c.project_id == project_id,
                    deployment_approvals.c.plan_id == resolved_plan_id,
                )
            )

    if approval_delivery_id:
        return approval_delivery_id
    if resolved_release_id is not None:
        return connection.scalar(
            select(releases.c.delivery_id).where(
                releases.c.project_id == project_id,
                releases.c.release_id == resolved_release_id,
            )
        )
    return None


def _adopted_config_revision_id(connection, binding_row: Mapping[str, Any]) -> str | None:
    adopted_id = binding_row.get("adopted_config_revision_id")
    if adopted_id:
        return adopted_id
    adopted_rev = int(binding_row.get("config_revision") or 0)
    if adopted_rev <= 0:
        return None
    cfg = environment_configs.c
    return connection.scalar(
        select(cfg.config_revision_id)
        .where(
            cfg.project_id == binding_row["project_id"],
            cfg.value_json["binding_id"].astext == binding_row["binding_id"],
            cast(cfg.value_json["revision"].astext, BigInteger) == adopted_rev,
        )
        .order_by(cfg.created_at.desc(), cfg.config_revision_id.desc())
        .limit(1)
    )


def _service_inputs_from_origin(
    manifest: ReleaseManifest,
    config: EnvironmentConfigRevision,
    role: str,
) -> tuple[dict[str, str], dict[str, str]]:
    secret_refs: dict[str, str] = {}
    for slot_name, slot in sorted(manifest.runtime.secret_reference_contract.items()):
        if role in slot.services and slot_name in config.configuration.secret_refs:
            secret_refs[slot_name] = config.configuration.secret_refs[slot_name]
    config_files: dict[str, str] = {}
    for slot_name, slot in sorted(manifest.runtime.config_file_contract.items()):
        if role in slot.services and slot_name in config.configuration.config_files:
            config_files[slot_name] = config.configuration.config_files[slot_name].file_version_id
    return secret_refs, config_files


def _emergency_handback_state(connection, project_id: str, binding_row: Mapping[str, Any]) -> EnvironmentState | None:
    if binding_row.get("confirmed_state_source") != "emergency_handback":
        return None
    op_id = binding_row.get("confirmed_operation_id")
    if not op_id:
        return None
    raw = connection.scalar(
        select(event_log.c.payload["report"]["state"])
        .where(
            event_log.c.project_id == project_id,
            event_log.c.event_type == "maintenance.reported",
            event_log.c.payload["report"]["gate"]["recovery_operation_id"].astext == op_id,
        )
        .order_by(event_log.c.created_at.desc())
        .limit(1)
    )
    if raw is None:
        return None
    return EnvironmentState.model_validate(raw).model_copy(
        update={"environment_revision": int(binding_row["environment_revision"])}
    )


def _active_operation_interrupted(connection, active_operation_id: str | None) -> bool:
    if not active_operation_id:
        return False
    from modules.delivery.cancel_application import cancellation_status
    from modules.delivery.remote_store import step_results

    if cancellation_status(connection, active_operation_id) in {"cancel_requested", "stopped"}:
        return True
    results = step_results(connection, active_operation_id)
    return any(res.status in {"failed_known", "unknown"} for res in results.values())


def _normalize_issue_code(raw: str) -> str:
    if raw == "database-revision-unavailable":
        return "database_revision_unavailable"
    if raw == "database-revision-invalid":
        return "database_revision_invalid"
    if raw.startswith("unregistered-"):
        return "unregistered_resources_present"
    if raw.startswith("configuration-drift-"):
        return "service_configuration_drifted"
    if raw.startswith("retained-service-drift-"):
        return "retained_service_drifted"
    if raw.startswith("drift-"):
        return "service_image_drifted"
    return raw.replace("-", "_")[:160]


def _load_origin_bundle(
    connection,
    project_id: str,
    binding_id: str,
    operation_ids: set[str],
) -> dict[str, tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]]:
    if not operation_ids:
        return {}
    revs = environment_revisions.c
    plan_by_op = dict(
        connection.execute(
            select(revs.operation_id, revs.plan_id).where(
                revs.binding_id == binding_id,
                revs.operation_id.in_(tuple(operation_ids)),
            )
        ).tuples().all()
    )
    bundles: dict[str, tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]] = {}
    manifest_cache: dict[str, ReleaseManifest] = {}
    config_cache: dict[str, EnvironmentConfigRevision] = {}
    for op_id, plan_id in plan_by_op.items():
        try:
            plan = read_object(connection, project_id, "plan", plan_id).value
            approved = connection.scalar(
                select(deployment_approvals.c.plan_id).where(
                    deployment_approvals.c.project_id == project_id,
                    deployment_approvals.c.plan_id == plan_id,
                )
            )
            if approved is None:
                continue
            approval = read_object(connection, project_id, "approval", plan_id).value
            if approval.operation_id != op_id:
                continue
            if plan.release_id not in manifest_cache:
                manifest_cache[plan.release_id] = read_object(connection, project_id, "release", plan.release_id).value
            cfg_id = approval.config_revision_id
            if cfg_id not in config_cache:
                config_cache[cfg_id] = read_object(connection, project_id, "configuration", cfg_id).value
            bundles[op_id] = (plan, approval, manifest_cache[plan.release_id], config_cache[cfg_id])
        except TaskBoundaryError:
            continue
    return bundles


def _verify_service_origin(
    binding: EnvironmentBinding,
    docker_identity_kind: str,
    role: str,
    live: ObservedService,
    bundles: Mapping[str, tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]],
) -> tuple[bool, DeploymentPlan | None, ReleaseManifest | None, EnvironmentConfigRevision | None]:
    if not live.operation_id or not live.release_id or not live.config_revision_id:
        return False, None, None, None
    bundle = bundles.get(live.operation_id)
    if bundle is None:
        return False, None, None, None
    origin_plan, origin_approval, origin_manifest, origin_config = bundle
    update_inputs = origin_plan.step_inputs.get("service_update") or {}
    expected_image = (update_inputs.get("expected_loaded_image_ids") or {}).get(role)
    expected_cfg_digest = (update_inputs.get("expected_config_digests") or {}).get(role)
    artifact = next((item for item in origin_manifest.artifacts if item.role == role), None)
    if (
        origin_plan.binding != binding
        or origin_plan.release_id != live.release_id
        or origin_approval.config_revision_id != live.config_revision_id
        or live.docker_identity_kind != docker_identity_kind
        or artifact is None
        or live.manifest_digest != artifact.manifest_digest
        or live.config_digest != artifact.config_digest
        or expected_image != live.loaded_image_id
        or expected_cfg_digest != live.config_digest
    ):
        return False, None, None, None
    return True, origin_plan, origin_manifest, origin_config


def _database_matches_confirmed(
    confirmed_plan: DeploymentPlan,
    confirmed_manifest: ReleaseManifest,
    observed_db_rev: str | None,
) -> bool:
    health = confirmed_plan.step_inputs.get("health_verify") or {}
    expected_db_rev = health.get("database_revision")
    if expected_db_rev is not None:
        return observed_db_rev == expected_db_rev
    if confirmed_plan.rollback_skip_migrations:
        return observed_db_rev is None
    if confirmed_manifest.definition.has_migrations:
        migrations = confirmed_manifest.definition.deployment_migrations()
        if migrations:
            return observed_db_rev == migrations[-1].revision
        return True
    return observed_db_rev is None


def resolve_environment_runtime(
    connection,
    project_id: str,
    binding_row: Mapping[str, Any],
    now: datetime,
) -> EnvironmentRuntimeState:
    """结合环境绑定三类字段、当前执行器观测与部署计划，统一解释环境实际运行状态。"""
    binding = EnvironmentBinding.model_validate(binding_row["value_json"])
    confirmed_plan_id = binding_row.get("confirmed_plan_id")
    confirmed_operation_id = binding_row.get("confirmed_operation_id")
    confirmed_release_id = binding_row.get("confirmed_release_id")
    confirmed_config_revision_id = binding_row.get("confirmed_config_revision_id")
    confirmed_at = binding_row.get("confirmed_at")
    confirmed_state_source = binding_row.get("confirmed_state_source") or "none"
    adopted_config_revision = int(binding_row.get("config_revision") or 0)
    adopted_config_revision_id = _adopted_config_revision_id(connection, binding_row)
    active_operation_id = binding_row.get("active_operation_id")
    target_plan_id = binding_row.get("target_plan_id")
    target_release_id = binding_row.get("target_release_id")
    target_config_revision_id = binding_row.get("target_config_revision_id")
    active_delivery_id = (
        resolve_plan_delivery_id(
            connection,
            project_id,
            plan_id=target_plan_id,
            operation_id=active_operation_id,
            release_id=target_release_id,
        )
        if active_operation_id is not None
        else None
    )
    confirmed_delivery_id = (
        resolve_plan_delivery_id(
            connection,
            project_id,
            plan_id=confirmed_plan_id,
            operation_id=confirmed_operation_id,
            release_id=confirmed_release_id,
        )
        if (confirmed_plan_id is not None or confirmed_operation_id is not None)
        else None
    )

    base_fields: dict[str, Any] = dict(
        confirmed_plan_id=confirmed_plan_id,
        confirmed_operation_id=confirmed_operation_id,
        confirmed_release_id=confirmed_release_id,
        confirmed_config_revision_id=confirmed_config_revision_id,
        confirmed_delivery_id=confirmed_delivery_id,
        confirmed_at=confirmed_at,
        confirmed_state_source=confirmed_state_source,
        adopted_config_revision=adopted_config_revision,
        adopted_config_revision_id=adopted_config_revision_id,
        active_operation_id=active_operation_id,
        active_delivery_id=active_delivery_id,
        target_plan_id=target_plan_id,
        target_release_id=target_release_id,
        target_config_revision_id=target_config_revision_id,
    )

    try:
        target = read_target(connection, project_id, binding.target_id, binding.installation_id)
    except TaskBoundaryError:
        return EnvironmentRuntimeState(
            **base_fields,
            version_status="unknown",
            observation_status="missing",
            observation_issues=("delivery_target_unavailable",),
            can_mutate_from_live_source=False,
        )

    recon_pending = bool(target_reconciliation_pending(connection, binding.installation_id))
    current_obs = latest_observation(connection, binding, current_only=True)
    prev_obs = latest_previous_executor_observation(
        connection,
        binding,
        current_executor=target.executor_instance,
        current_generation=target.generation,
    )
    if prev_obs is None and recon_pending:
        prev_obs = latest_observation(connection, binding, current_only=False)

    previous_executor_summary = (
        PreviousExecutorObservation(
            observation_id=prev_obs.observation_id,
            executor_instance=prev_obs.executor_instance,
            generation=prev_obs.generation,
            observed_at=prev_obs.observed_at,
            release_id=prev_obs.state.release_id,
            config_revision_id=prev_obs.state.config_revision_id,
        )
        if prev_obs is not None
        else None
    )

    # 换了新执行器或正在重新登记且尚未收到新执行器观测：旧观测仅追溯，绝不冒充当前现场。
    if recon_pending or (current_obs is None and prev_obs is not None):
        return EnvironmentRuntimeState(
            **base_fields,
            version_status="unknown",
            executor_instance=target.executor_instance,
            generation=target.generation,
            observation_status="executor_takeover_pending",
            observation_issues=("executor_takeover_observation_pending",),
            previous_executor_observation=previous_executor_summary,
            can_mutate_from_live_source=False,
        )

    if current_obs is None:
        uninitialized = (
            confirmed_plan_id is None
            and confirmed_release_id is None
            and confirmed_state_source == "none"
            and active_operation_id is None
        )
        return EnvironmentRuntimeState(
            **base_fields,
            version_status="uninitialized" if uninitialized else "unknown",
            executor_instance=target.executor_instance,
            generation=target.generation,
            observation_status="missing",
            observation_issues=("target_observation_missing",),
            previous_executor_observation=previous_executor_summary,
            can_mutate_from_live_source=False,
        )

    issues: list[str] = []

    def _add_issue(code: str) -> None:
        if code and code not in issues and len(issues) < 32:
            issues.append(code)

    fresh = current_obs.observed_at <= now < current_obs.observed_at + timedelta(seconds=60)
    if not current_obs.reconciled:
        observation_status = "unknown"
        _add_issue("target_state_unknown")
        if not fresh:
            _add_issue("target_observation_stale")
    elif fresh:
        observation_status = "current"
    else:
        observation_status = "stale"
        _add_issue("target_observation_stale")

    for raw_unreg in current_obs.state.unregistered_resources:
        _add_issue(_normalize_issue_code(raw_unreg))

    confirmed_plan: DeploymentPlan | None = None
    confirmed_manifest: ReleaseManifest | None = None
    if confirmed_plan_id:
        try:
            confirmed_plan = read_object(connection, project_id, "plan", confirmed_plan_id).value
            if confirmed_release_id:
                confirmed_manifest = read_object(connection, project_id, "release", confirmed_release_id).value
        except TaskBoundaryError:
            _add_issue("confirmed_plan_unavailable")

    target_plan: DeploymentPlan | None = None
    if active_operation_id:
        effective_target_plan_id = target_plan_id or connection.scalar(
            select(environment_revisions.c.plan_id).where(
                environment_revisions.c.binding_id == binding.binding_id,
                environment_revisions.c.operation_id == active_operation_id,
            )
        )
        if effective_target_plan_id:
            try:
                target_plan = read_object(connection, project_id, "plan", effective_target_plan_id).value
            except TaskBoundaryError:
                target_plan = None

    active_interrupted = _active_operation_interrupted(connection, active_operation_id)
    handback_state = _emergency_handback_state(connection, project_id, binding_row)

    op_ids = {
        svc.operation_id
        for svc in current_obs.state.services.values()
        if svc.operation_id
    }
    bundles = _load_origin_bundle(connection, project_id, binding.binding_id, op_ids)

    confirmed_downtime = (
        set((confirmed_plan.step_inputs.get("service_update") or {}).get("downtime_services") or ())
        if confirmed_plan is not None
        else set()
    )
    target_downtime = (
        set((target_plan.step_inputs.get("service_update") or {}).get("downtime_services") or ())
        if target_plan is not None
        else set()
    )
    confirmed_expected_images = (
        (confirmed_plan.step_inputs.get("service_update") or {}).get("expected_loaded_image_ids") or {}
        if confirmed_plan is not None
        else {}
    )

    services: dict[str, ServiceRuntimeOrigin] = {}
    any_unverified = False
    any_drifted = False
    any_transitioning = False
    any_partial = False

    for role in sorted(current_obs.state.services):
        live = current_obs.state.services[role]
        verified, origin_plan, origin_manifest, origin_config = _verify_service_origin(
            binding, target.docker_identity_kind, role, live, bundles,
        )
        if not verified or origin_plan is None or origin_manifest is None or origin_config is None:
            any_unverified = True
            _add_issue("service_origin_unverified")
            services[role] = ServiceRuntimeOrigin(
                service=role,
                state=live.state,
                status="unverified",
                loaded_image_id=live.loaded_image_id,
                manifest_digest=live.manifest_digest,
                config_digest=live.config_digest,
                service_config_digest=live.service_config_digest,
                origin_operation_id=live.operation_id,
                origin_plan_id=None,
                origin_release_id=live.release_id,
                origin_config_revision_id=live.config_revision_id,
                issue_codes=("service_origin_unverified",),
            )
            continue

        svc_secrets, svc_files = _service_inputs_from_origin(origin_manifest, origin_config, role)
        svc_issues: list[str] = []

        if active_operation_id and live.operation_id == active_operation_id:
            svc_status = "partial_interrupted" if active_interrupted else "transitioning"
            if active_interrupted:
                any_partial = True
            else:
                any_transitioning = True
        elif confirmed_plan is not None:
            matches_confirmed_image = (
                role in confirmed_plan.normalized_spec.services
                and confirmed_expected_images.get(role) == live.loaded_image_id
            )
            if (
                matches_confirmed_image
                and confirmed_release_id is not None
                and live.operation_id == confirmed_operation_id
                and live.release_id == confirmed_release_id
                and live.config_revision_id == confirmed_config_revision_id
            ):
                svc_status = "matched"
            elif (
                matches_confirmed_image
                and role not in confirmed_downtime
                and role in confirmed_plan.expected_state.services
                and confirmed_plan.expected_state.services[role].operation_id == live.operation_id
                and confirmed_plan.expected_state.services[role].release_id == live.release_id
                and confirmed_plan.expected_state.services[role].config_revision_id == live.config_revision_id
                and confirmed_plan.expected_state.services[role].loaded_image_id == live.loaded_image_id
            ):
                svc_status = "retained"
            elif (
                handback_state is not None
                and role in handback_state.services
                and handback_state.services[role].operation_id == live.operation_id
                and handback_state.services[role].release_id == live.release_id
                and handback_state.services[role].config_revision_id == live.config_revision_id
                and handback_state.services[role].loaded_image_id == live.loaded_image_id
            ):
                svc_status = "partial_interrupted"
                any_partial = True
            else:
                svc_status = "drifted"
                any_drifted = True
                svc_issues.append("service_version_drifted")
        else:
            svc_status = "drifted"
            any_drifted = True
            svc_issues.append("unexpected_service_present")

        services[role] = ServiceRuntimeOrigin(
            service=role,
            state=live.state,
            status=svc_status,
            loaded_image_id=live.loaded_image_id,
            manifest_digest=live.manifest_digest,
            config_digest=live.config_digest,
            service_config_digest=live.service_config_digest,
            origin_operation_id=live.operation_id,
            origin_plan_id=origin_plan.plan_id,
            origin_release_id=live.release_id,
            origin_config_revision_id=live.config_revision_id,
            secret_refs=svc_secrets,
            config_files=svc_files,
            issue_codes=tuple(svc_issues),
        )

    # 补充上次确认计划中声明但现场缺失的服务。
    missing_confirmed_service = False
    if confirmed_plan is not None:
        for role in sorted(confirmed_plan.normalized_spec.services):
            if role in services:
                continue
            missing_confirmed_service = True
            if active_operation_id and role in target_downtime:
                miss_status = "partial_interrupted" if active_interrupted else "transitioning"
                if active_interrupted:
                    any_partial = True
                else:
                    any_transitioning = True
            else:
                miss_status = "drifted"
                any_drifted = True
            services[role] = ServiceRuntimeOrigin(
                service=role,
                state="missing",
                status=miss_status,
                issue_codes=("service_missing",),
            )

    if any_drifted:
        _add_issue("environment_state_drifted")

    observed_db_rev = current_obs.state.database_revision

    # 综合判定整套环境版本状态与有效版本引用
    effective_plan_id: str | None = None
    effective_operation_id: str | None = None
    effective_release_id: str | None = None
    effective_config_revision_id: str | None = None

    has_live_services = bool(current_obs.state.services)
    db_matches_confirmed = (
        _database_matches_confirmed(confirmed_plan, confirmed_manifest, observed_db_rev)
        if (confirmed_plan is not None and confirmed_manifest is not None)
        else False
    )

    if (
        not has_live_services
        and confirmed_plan_id is None
        and confirmed_release_id is None
        and confirmed_state_source == "none"
        and observed_db_rev is None
        and not current_obs.state.unregistered_resources
    ):
        version_status = "uninitialized" if observation_status == "current" else "unknown"
    elif (
        observation_status == "current"
        and not current_obs.state.unregistered_resources
        and not any_unverified
        and not any_drifted
        and not any_transitioning
        and not any_partial
        and not missing_confirmed_service
        and confirmed_plan is not None
        and confirmed_manifest is not None
        and confirmed_release_id is not None
        and confirmed_config_revision_id is not None
        and set(current_obs.state.services) == set(confirmed_plan.normalized_spec.services)
        and db_matches_confirmed
    ):
        # 含替换容器前中断：即使存在 active_operation_id，现场所有服务及数据库仍完整属于已确认版本 A。
        version_status = "confirmed"
        effective_plan_id = confirmed_plan_id
        effective_operation_id = confirmed_operation_id
        effective_release_id = confirmed_release_id
        effective_config_revision_id = confirmed_config_revision_id
    elif (
        not any_unverified
        and not any_drifted
        and has_live_services
        and (
            any_transitioning
            or any_partial
            or (confirmed_state_source == "emergency_handback" and confirmed_release_id is None)
            or (confirmed_plan is not None and not db_matches_confirmed)
        )
    ):
        # 部分服务已换成新版或应急交还后处于已知混合态：逐服务保留各自来源，整套版本留空。
        version_status = "mixed"
    else:
        version_status = "unknown"
        if not issues:
            _add_issue("environment_version_unverified")

    can_mutate = (
        observation_status == "current"
        and not issues
        and not any_unverified
        and not any_drifted
        and version_status in {"uninitialized", "confirmed", "mixed"}
    )

    return EnvironmentRuntimeState(
        **base_fields,
        version_status=version_status,
        effective_plan_id=effective_plan_id,
        effective_operation_id=effective_operation_id,
        effective_release_id=effective_release_id,
        effective_config_revision_id=effective_config_revision_id,
        observation_id=current_obs.observation_id,
        observed_at=current_obs.observed_at,
        executor_instance=current_obs.executor_instance,
        generation=current_obs.generation,
        observation_status=observation_status,
        observation_issues=tuple(issues),
        previous_executor_observation=previous_executor_summary,
        can_mutate_from_live_source=can_mutate,
        database_revision=observed_db_rev,
        services=services,
    )


def require_live_source_ready(runtime: EnvironmentRuntimeState) -> None:
    """确认当前环境具备可核实的最新现场来源，否则抛带具体缺口原因码的边界异常。"""
    if runtime.can_mutate_from_live_source:
        return
    if runtime.observation_status == "executor_takeover_pending":
        raise TaskBoundaryError(
            "executor_takeover_observation_pending",
            object_ids=runtime.observation_issues or ("executor_takeover_observation_pending",),
        )
    if runtime.observation_status == "missing":
        raise TaskBoundaryError(
            "target_observation_missing",
            object_ids=runtime.observation_issues or ("target_observation_missing",),
        )
    if runtime.observation_status == "stale":
        raise TaskBoundaryError(
            "target_observation_stale",
            object_ids=runtime.observation_issues or ("target_observation_stale",),
        )
    if runtime.observation_issues:
        raise TaskBoundaryError(runtime.observation_issues[0], object_ids=runtime.observation_issues)
    raise TaskBoundaryError("target_state_unknown")


def live_service_secret_and_file_usage(
    runtime: EnvironmentRuntimeState,
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """汇总当前线上实际生效的服务密钥引用与配置文件版本映射（按服务名排序）。"""
    secret_services: dict[str, set[str]] = {}
    file_services: dict[str, set[str]] = {}
    for role, svc in runtime.services.items():
        if svc.status == "unverified" or svc.state == "missing":
            continue
        for secret_ref in svc.secret_refs.values():
            secret_services.setdefault(secret_ref, set()).add(role)
        for file_version_id in svc.config_files.values():
            file_services.setdefault(file_version_id, set()).add(role)
    return (
        {ref: tuple(sorted(roles)) for ref, roles in secret_services.items()},
        {fid: tuple(sorted(roles)) for fid, roles in file_services.items()},
    )


def _manifest_for_adopted_config(
    connection,
    project_id: str,
    config: EnvironmentConfigRevision,
    *,
    preferred_release_ids: tuple[str | None, ...],
) -> ReleaseManifest | None:
    target_digest = config.parameter_contract_digest
    for release_id in preferred_release_ids:
        if not release_id:
            continue
        try:
            manifest = read_object(connection, project_id, "release", release_id).value
        except TaskBoundaryError:
            continue
        if parameter_contract_digest(manifest.runtime) == target_digest:
            return manifest
    plan_release_id = connection.scalar(
        select(deployment_plans.c.value_json["release_id"].astext)
        .where(
            deployment_plans.c.project_id == project_id,
            deployment_plans.c.value_json["configuration"]["configuration"]["config_revision_id"].astext
            == config.configuration.config_revision_id,
        )
        .order_by(deployment_plans.c.created_at.desc())
        .limit(1)
    )
    if plan_release_id:
        try:
            return read_object(connection, project_id, "release", plan_release_id).value
        except TaskBoundaryError:
            pass
    rows = connection.execute(
        select(releases.c.value_json)
        .where(releases.c.project_id == project_id)
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
        .limit(64)
    ).scalars().all()
    for raw in rows:
        try:
            manifest = ReleaseManifest.model_validate(raw)
        except ValueError:
            continue
        if parameter_contract_digest(manifest.runtime) == target_digest:
            return manifest
    return None


def adopted_service_secret_and_file_usage(
    connection,
    binding_row: Mapping[str, Any],
    runtime_release_id: str | None = None,
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """汇总环境当前已采用配置修订中计划下发给各服务的密钥引用与配置文件版本映射。"""
    adopted_id = _adopted_config_revision_id(connection, binding_row)
    if not adopted_id:
        return {}, {}
    project_id = binding_row["project_id"]
    try:
        config = read_object(connection, project_id, "configuration", adopted_id).value
    except TaskBoundaryError:
        return {}, {}
    manifest = _manifest_for_adopted_config(
        connection,
        project_id,
        config,
        preferred_release_ids=(
            runtime_release_id,
            binding_row.get("confirmed_release_id"),
            binding_row.get("target_release_id"),
        ),
    )
    if manifest is None:
        return {}, {}
    secret_services: dict[str, set[str]] = {}
    for slot_name, slot in manifest.runtime.secret_reference_contract.items():
        ref = config.configuration.secret_refs.get(slot_name)
        if ref:
            secret_services.setdefault(ref, set()).update(slot.services)
    file_services: dict[str, set[str]] = {}
    for slot_name, slot in manifest.runtime.config_file_contract.items():
        file_ref = config.configuration.config_files.get(slot_name)
        if file_ref is not None:
            file_services.setdefault(file_ref.file_version_id, set()).update(slot.services)
    return (
        {ref: tuple(sorted(roles)) for ref, roles in secret_services.items()},
        {fid: tuple(sorted(roles)) for fid, roles in file_services.items()},
    )
