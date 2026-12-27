"""纯内存环境运行态、逐服务来源与数据库迁移版本评估。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from modules.common.errors import TaskBoundaryError
from modules.compose.validation_recipe import delivery_digest
from packages.contracts.deployments.records import (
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
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.nodes.remote_channel import RemoteStepResult

OriginBundle = tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]


@dataclass(frozen=True, slots=True)
class _EnvironmentRuntimeInputs:
    binding_row: Mapping[str, Any]
    binding: EnvironmentBinding
    base_fields: Mapping[str, Any]
    target: TargetRegistration | None
    recon_pending: bool
    current_obs: TargetObservation | None
    prev_obs: TargetObservation | None
    confirmed_plan: DeploymentPlan | None
    confirmed_manifest: ReleaseManifest | None
    confirmed_plan_unavailable: bool
    target_plan: DeploymentPlan | None
    active_interrupted: bool
    handback_state: EnvironmentState | None
    origin_bundles: Mapping[str, OriginBundle]


@dataclass(frozen=True, slots=True)
class _LiveRuntimeArtifacts:
    rev_plan_by_binding_op: Mapping[tuple[str, str], str]
    approvals_by_plan: Mapping[str, DeploymentApproval]
    plans_by_id: Mapping[str, DeploymentPlan]
    manifests_by_id: Mapping[str, ReleaseManifest]
    configs_by_id: Mapping[str, EnvironmentConfigRevision]
    interrupted_ops: set[str]
    handback_by_binding: Mapping[str, EnvironmentState]


@dataclass(frozen=True, slots=True)
class _ServiceEvalSummary:
    services: dict[str, ServiceRuntimeOrigin]
    any_unverified: bool
    any_drifted: bool
    any_transitioning: bool
    any_partial: bool
    missing_confirmed_service: bool


def _interrupted_ops_from_step_reports(grouped: Mapping[str, Sequence[RemoteStepResult]]) -> set[str]:
    interrupted: set[str] = set()
    for op_id, reports in grouped.items():
        latest: dict[str, RemoteStepResult] = {}
        for report in sorted(reports, key=lambda item: (item.observed_at, delivery_digest(item))):
            prev = latest.get(report.step_id)
            if prev is not None and prev.status in {"succeeded", "failed_known"}:
                continue
            if prev is not None and prev.status == "unknown" and report.status == "running":
                continue
            latest[report.step_id] = report
        if any(res.status in {"failed_known", "unknown"} for res in latest.values()):
            interrupted.add(op_id)
    return interrupted


def _service_inputs_from_origin(
    manifest: ReleaseManifest, config: EnvironmentConfigRevision, role: str,
) -> tuple[dict[str, str], dict[str, str]]:
    secret_refs = {
        slot_name: config.configuration.secret_refs[slot_name]
        for slot_name, slot in sorted(manifest.runtime.secret_reference_contract.items())
        if role in slot.services and slot_name in config.configuration.secret_refs
    }
    config_files = {
        slot_name: config.configuration.config_files[slot_name].file_version_id
        for slot_name, slot in sorted(manifest.runtime.config_file_contract.items())
        if role in slot.services and slot_name in config.configuration.config_files
    }
    return secret_refs, config_files


def _normalize_issue_code(raw: str) -> str:
    exact = {
        "database-revision-unavailable": "database_revision_unavailable",
        "database-revision-invalid": "database_revision_invalid",
    }
    if raw in exact:
        return exact[raw]
    for prefix, mapped in (
        ("unregistered-", "unregistered_resources_present"),
        ("configuration-drift-", "service_configuration_drifted"),
        ("retained-service-drift-", "retained_service_drifted"),
        ("drift-", "service_image_drifted"),
    ):
        if raw.startswith(prefix):
            return mapped
    return raw.replace("-", "_")[:160]


def _verify_service_origin(
    binding: EnvironmentBinding,
    docker_identity_kind: str,
    role: str,
    live: ObservedService,
    bundles: Mapping[str, OriginBundle],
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
    confirmed_plan: DeploymentPlan, confirmed_manifest: ReleaseManifest, observed_db_rev: str | None,
) -> bool:
    health = confirmed_plan.step_inputs.get("health_verify") or {}
    expected_db_rev = health.get("database_revision")
    if expected_db_rev is not None:
        return observed_db_rev == expected_db_rev
    if confirmed_plan.rollback_skip_migrations:
        return observed_db_rev is None
    if confirmed_manifest.definition.has_migrations:
        migrations = confirmed_manifest.definition.deployment_migrations()
        return observed_db_rev == migrations[-1].revision if migrations else True
    return observed_db_rev is None


def _add_issue(issues: list[str], code: str) -> None:
    if code and code not in issues and len(issues) < 32:
        issues.append(code)


def _previous_executor_summary(prev_obs: TargetObservation | None) -> PreviousExecutorObservation | None:
    if prev_obs is None:
        return None
    return PreviousExecutorObservation(
        observation_id=prev_obs.observation_id, executor_instance=prev_obs.executor_instance,
        generation=prev_obs.generation, observed_at=prev_obs.observed_at,
        release_id=prev_obs.state.release_id, config_revision_id=prev_obs.state.config_revision_id,
    )


def _evaluate_missing_or_takeover(
    inputs: _EnvironmentRuntimeInputs,
    base_fields: Mapping[str, Any],
    previous_summary: PreviousExecutorObservation | None,
) -> EnvironmentRuntimeState | None:
    target = inputs.target
    if target is None:
        return EnvironmentRuntimeState(
            **base_fields, version_status="unknown", observation_status="missing",
            observation_issues=("delivery_target_unavailable",), can_mutate_from_live_source=False,
        )
    if inputs.recon_pending or (inputs.current_obs is None and inputs.prev_obs is not None):
        return EnvironmentRuntimeState(
            **base_fields, version_status="unknown",
            executor_instance=target.executor_instance, generation=target.generation,
            observation_status="executor_takeover_pending",
            observation_issues=("executor_takeover_observation_pending",),
            previous_executor_observation=previous_summary, can_mutate_from_live_source=False,
        )
    if inputs.current_obs is None:
        uninitialized = (
            base_fields["confirmed_plan_id"] is None
            and base_fields["confirmed_release_id"] is None
            and base_fields["confirmed_state_source"] == "none"
            and base_fields["active_operation_id"] is None
        )
        return EnvironmentRuntimeState(
            **base_fields, version_status="uninitialized" if uninitialized else "unknown",
            executor_instance=target.executor_instance, generation=target.generation,
            observation_status="missing", observation_issues=("target_observation_missing",),
            previous_executor_observation=previous_summary, can_mutate_from_live_source=False,
        )
    return None


def _evaluate_observation_freshness(
    current_obs: TargetObservation, now: datetime, confirmed_plan_unavailable: bool,
) -> tuple[str, list[str]]:
    issues: list[str] = []
    fresh = current_obs.observed_at <= now < current_obs.observed_at + timedelta(seconds=60)
    if not current_obs.reconciled:
        observation_status = "unknown"
        _add_issue(issues, "target_state_unknown")
        if not fresh:
            _add_issue(issues, "target_observation_stale")
    elif fresh:
        observation_status = "current"
    else:
        observation_status = "stale"
        _add_issue(issues, "target_observation_stale")
    for raw_unreg in current_obs.state.unregistered_resources:
        _add_issue(issues, _normalize_issue_code(raw_unreg))
    if confirmed_plan_unavailable:
        _add_issue(issues, "confirmed_plan_unavailable")
    return observation_status, issues


def _same_service_snapshot(live: ObservedService, ref_svc: ObservedService | None) -> bool:
    return (
        ref_svc is not None
        and ref_svc.operation_id == live.operation_id
        and ref_svc.release_id == live.release_id
        and ref_svc.config_revision_id == live.config_revision_id
        and ref_svc.loaded_image_id == live.loaded_image_id
    )


def _classify_live_service(
    role: str, live: ObservedService, inputs: _EnvironmentRuntimeInputs,
    base_fields: Mapping[str, Any], confirmed_expected_images: Mapping[str, Any], confirmed_downtime: set[str],
) -> tuple[str, tuple[str, ...]]:
    active_operation_id = base_fields["active_operation_id"]
    if active_operation_id and live.operation_id == active_operation_id:
        return ("partial_interrupted" if inputs.active_interrupted else "transitioning"), ()

    confirmed_plan = inputs.confirmed_plan
    if confirmed_plan is None:
        return "drifted", ("unexpected_service_present",)

    matches_image = (
        role in confirmed_plan.normalized_spec.services
        and confirmed_expected_images.get(role) == live.loaded_image_id
    )
    if (
        matches_image
        and base_fields["confirmed_release_id"] is not None
        and live.operation_id == base_fields["confirmed_operation_id"]
        and live.release_id == base_fields["confirmed_release_id"]
        and live.config_revision_id == base_fields["confirmed_config_revision_id"]
    ):
        return "matched", ()
    if matches_image and role not in confirmed_downtime and _same_service_snapshot(
        live, confirmed_plan.expected_state.services.get(role),
    ):
        return "retained", ()
    if inputs.handback_state is not None and _same_service_snapshot(live, inputs.handback_state.services.get(role)):
        return "partial_interrupted", ()
    return "drifted", ("service_version_drifted",)


def _append_missing_confirmed_services(
    services: dict[str, ServiceRuntimeOrigin],
    inputs: _EnvironmentRuntimeInputs,
    active_operation_id: str | None,
) -> tuple[bool, bool, bool, bool]:
    missing = any_drifted = any_transitioning = any_partial = False
    confirmed_plan = inputs.confirmed_plan
    if confirmed_plan is None:
        return missing, any_drifted, any_transitioning, any_partial
    target_downtime = (
        set((inputs.target_plan.step_inputs.get("service_update") or {}).get("downtime_services") or ())
        if inputs.target_plan is not None
        else set()
    )
    for role in sorted(confirmed_plan.normalized_spec.services):
        if role in services:
            continue
        missing = True
        if active_operation_id and role in target_downtime:
            miss_status = "partial_interrupted" if inputs.active_interrupted else "transitioning"
            any_partial = any_partial or inputs.active_interrupted
            any_transitioning = any_transitioning or not inputs.active_interrupted
        else:
            miss_status = "drifted"
            any_drifted = True
        services[role] = ServiceRuntimeOrigin(
            service=role, state="missing", status=miss_status, issue_codes=("service_missing",),
        )
    return missing, any_drifted, any_transitioning, any_partial


def _service_origin_record(
    role: str, live: ObservedService, status: str, issue_codes: tuple[str, ...],
    *, origin_plan_id: str | None = None, secret_refs: dict[str, str] | None = None,
    config_files: dict[str, str] | None = None,
) -> ServiceRuntimeOrigin:
    return ServiceRuntimeOrigin(
        service=role, state=live.state, status=status, loaded_image_id=live.loaded_image_id,
        manifest_digest=live.manifest_digest, config_digest=live.config_digest,
        service_config_digest=live.service_config_digest, origin_operation_id=live.operation_id,
        origin_plan_id=origin_plan_id, origin_release_id=live.release_id,
        origin_config_revision_id=live.config_revision_id,
        secret_refs=secret_refs or {}, config_files=config_files or {}, issue_codes=issue_codes,
    )


def _evaluate_observed_services(
    inputs: _EnvironmentRuntimeInputs, base_fields: Mapping[str, Any],
    target: TargetRegistration, current_obs: TargetObservation, issues: list[str],
) -> _ServiceEvalSummary:
    confirmed_plan = inputs.confirmed_plan
    update_inputs = (confirmed_plan.step_inputs.get("service_update") or {}) if confirmed_plan is not None else {}
    confirmed_downtime = set(update_inputs.get("downtime_services") or ())
    confirmed_expected_images = update_inputs.get("expected_loaded_image_ids") or {}

    services: dict[str, ServiceRuntimeOrigin] = {}
    any_unverified = any_drifted = any_transitioning = any_partial = False
    for role in sorted(current_obs.state.services):
        live = current_obs.state.services[role]
        verified, origin_plan, origin_manifest, origin_config = _verify_service_origin(
            inputs.binding, target.docker_identity_kind, role, live, inputs.origin_bundles,
        )
        if not verified or origin_plan is None or origin_manifest is None or origin_config is None:
            any_unverified = True
            _add_issue(issues, "service_origin_unverified")
            services[role] = _service_origin_record(role, live, "unverified", ("service_origin_unverified",))
            continue

        svc_secrets, svc_files = _service_inputs_from_origin(origin_manifest, origin_config, role)
        svc_status, svc_issues = _classify_live_service(
            role, live, inputs, base_fields, confirmed_expected_images, confirmed_downtime,
        )
        any_partial = any_partial or svc_status == "partial_interrupted"
        any_transitioning = any_transitioning or svc_status == "transitioning"
        any_drifted = any_drifted or svc_status == "drifted"
        services[role] = _service_origin_record(
            role, live, svc_status, svc_issues,
            origin_plan_id=origin_plan.plan_id, secret_refs=svc_secrets, config_files=svc_files,
        )

    missing, miss_drift, miss_trans, miss_part = _append_missing_confirmed_services(
        services, inputs, base_fields["active_operation_id"],
    )
    any_drifted, any_transitioning, any_partial = (
        any_drifted or miss_drift, any_transitioning or miss_trans, any_partial or miss_part,
    )
    if any_drifted:
        _add_issue(issues, "environment_state_drifted")
    return _ServiceEvalSummary(services, any_unverified, any_drifted, any_transitioning, any_partial, missing)


def _resolve_version_status(
    inputs: _EnvironmentRuntimeInputs,
    base_fields: Mapping[str, Any],
    current_obs: TargetObservation,
    observation_status: str,
    svc_eval: _ServiceEvalSummary,
    issues: list[str],
) -> tuple[str, str | None, str | None, str | None, str | None]:
    confirmed_plan, confirmed_manifest = inputs.confirmed_plan, inputs.confirmed_manifest
    observed_db_rev = current_obs.state.database_revision
    has_live = bool(current_obs.state.services)
    db_matches = (
        _database_matches_confirmed(confirmed_plan, confirmed_manifest, observed_db_rev)
        if (confirmed_plan is not None and confirmed_manifest is not None)
        else False
    )

    if (
        not has_live
        and base_fields["confirmed_plan_id"] is None
        and base_fields["confirmed_release_id"] is None
        and base_fields["confirmed_state_source"] == "none"
        and observed_db_rev is None
        and not current_obs.state.unregistered_resources
    ):
        return ("uninitialized" if observation_status == "current" else "unknown"), None, None, None, None

    if (
        observation_status == "current"
        and not current_obs.state.unregistered_resources
        and not (svc_eval.any_unverified or svc_eval.any_drifted or svc_eval.any_transitioning or svc_eval.any_partial or svc_eval.missing_confirmed_service)
        and confirmed_plan is not None
        and confirmed_manifest is not None
        and base_fields["confirmed_release_id"] is not None
        and base_fields["confirmed_config_revision_id"] is not None
        and set(current_obs.state.services) == set(confirmed_plan.normalized_spec.services)
        and db_matches
    ):
        return (
            "confirmed", base_fields["confirmed_plan_id"], base_fields["confirmed_operation_id"],
            base_fields["confirmed_release_id"], base_fields["confirmed_config_revision_id"],
        )

    if (
        not svc_eval.any_unverified
        and not svc_eval.any_drifted
        and has_live
        and (
            svc_eval.any_transitioning
            or svc_eval.any_partial
            or (base_fields["confirmed_state_source"] == "emergency_handback" and base_fields["confirmed_release_id"] is None)
            or (confirmed_plan is not None and not db_matches)
        )
    ):
        return "mixed", None, None, None, None

    if not issues:
        _add_issue(issues, "environment_version_unverified")
    return "unknown", None, None, None, None


def _evaluate_environment_runtime(inputs: _EnvironmentRuntimeInputs, now: datetime) -> EnvironmentRuntimeState:
    """结合环境绑定字段、当前执行器观测与部署计划，计算环境实际运行状态。"""
    base_fields = dict(inputs.base_fields)
    previous_summary = _previous_executor_summary(inputs.prev_obs)
    early = _evaluate_missing_or_takeover(inputs, base_fields, previous_summary)
    if early is not None:
        return early

    assert inputs.target is not None and inputs.current_obs is not None
    current_obs = inputs.current_obs
    observation_status, issues = _evaluate_observation_freshness(current_obs, now, inputs.confirmed_plan_unavailable)
    svc_eval = _evaluate_observed_services(inputs, base_fields, inputs.target, current_obs, issues)
    version_status, eff_plan, eff_op, eff_release, eff_cfg = _resolve_version_status(
        inputs, base_fields, current_obs, observation_status, svc_eval, issues,
    )
    can_mutate = (
        observation_status == "current"
        and not issues
        and not svc_eval.any_unverified
        and not svc_eval.any_drifted
        and version_status in {"uninitialized", "confirmed", "mixed"}
    )
    return EnvironmentRuntimeState(
        **base_fields, version_status=version_status,
        effective_plan_id=eff_plan, effective_operation_id=eff_op,
        effective_release_id=eff_release, effective_config_revision_id=eff_cfg,
        observation_id=current_obs.observation_id, observed_at=current_obs.observed_at,
        executor_instance=current_obs.executor_instance, generation=current_obs.generation,
        observation_status=observation_status, observation_issues=tuple(issues),
        previous_executor_observation=previous_summary, can_mutate_from_live_source=can_mutate,
        database_revision=current_obs.state.database_revision, services=svc_eval.services,
    )


def _collect_origin_bundles(
    binding_id: str, c_obs: TargetObservation | None, artifacts: _LiveRuntimeArtifacts,
) -> dict[str, OriginBundle]:
    bundles: dict[str, OriginBundle] = {}
    if c_obs is None:
        return bundles
    for svc in c_obs.state.services.values():
        op_id = svc.operation_id
        if not op_id or op_id in bundles:
            continue
        origin_pid = artifacts.rev_plan_by_binding_op.get((binding_id, op_id))
        if not origin_pid:
            continue
        o_plan = artifacts.plans_by_id.get(origin_pid)
        o_app = artifacts.approvals_by_plan.get(origin_pid)
        if o_plan is None or o_app is None or o_app.operation_id != op_id:
            continue
        o_manifest = artifacts.manifests_by_id.get(o_plan.release_id)
        o_config = artifacts.configs_by_id.get(o_app.config_revision_id)
        if o_manifest is not None and o_config is not None:
            bundles[op_id] = (o_plan, o_app, o_manifest, o_config)
    return bundles


def _assemble_runtime_inputs(
    idx: int, row: Mapping[str, Any], binding: EnvironmentBinding,
    *, adopted_cfg_ids: Mapping[str, str | None], resolved_deliveries: Sequence[str | None],
    targets_by_binding: Mapping[str, TargetRegistration], pending_recon_insts: set[str],
    current_obs_by_binding: Mapping[str, TargetObservation], prev_obs_by_binding: Mapping[str, TargetObservation],
    artifacts: _LiveRuntimeArtifacts,
) -> _EnvironmentRuntimeInputs:
    bid = binding.binding_id
    confirmed_plan_id, confirmed_release_id = row.get("confirmed_plan_id"), row.get("confirmed_release_id")
    active_op_id, target_plan_id = row.get("active_operation_id"), row.get("target_plan_id")
    has_confirmed = confirmed_plan_id is not None or row.get("confirmed_operation_id") is not None
    base_fields = {
        "confirmed_plan_id": confirmed_plan_id, "confirmed_operation_id": row.get("confirmed_operation_id"),
        "confirmed_release_id": confirmed_release_id, "confirmed_config_revision_id": row.get("confirmed_config_revision_id"),
        "confirmed_delivery_id": resolved_deliveries[idx * 2 + 1] if has_confirmed else None,
        "confirmed_at": row.get("confirmed_at"), "confirmed_state_source": row.get("confirmed_state_source") or "none",
        "adopted_config_revision": int(row.get("config_revision") or 0),
        "adopted_config_revision_id": adopted_cfg_ids.get(bid),
        "active_operation_id": active_op_id,
        "active_delivery_id": resolved_deliveries[idx * 2] if active_op_id is not None else None,
        "target_plan_id": target_plan_id, "target_release_id": row.get("target_release_id"),
        "target_config_revision_id": row.get("target_config_revision_id"),
    }
    confirmed_plan = artifacts.plans_by_id.get(confirmed_plan_id) if confirmed_plan_id else None
    confirmed_manifest = (
        artifacts.manifests_by_id.get(confirmed_release_id) if (confirmed_plan is not None and confirmed_release_id) else None
    )
    confirmed_plan_unavailable = bool(
        confirmed_plan_id and (confirmed_plan is None or (confirmed_release_id and confirmed_manifest is None))
    )
    eff_target_plan_id = (target_plan_id or artifacts.rev_plan_by_binding_op.get((bid, active_op_id))) if active_op_id else None
    c_obs = current_obs_by_binding.get(bid)
    return _EnvironmentRuntimeInputs(
        binding_row=row, binding=binding, base_fields=base_fields,
        target=targets_by_binding.get(bid), recon_pending=binding.installation_id in pending_recon_insts,
        current_obs=c_obs, prev_obs=prev_obs_by_binding.get(bid),
        confirmed_plan=confirmed_plan, confirmed_manifest=confirmed_manifest,
        confirmed_plan_unavailable=confirmed_plan_unavailable,
        target_plan=artifacts.plans_by_id.get(eff_target_plan_id) if eff_target_plan_id else None,
        active_interrupted=bool(active_op_id and active_op_id in artifacts.interrupted_ops),
        handback_state=artifacts.handback_by_binding.get(bid),
        origin_bundles=_collect_origin_bundles(bid, c_obs, artifacts),
    )


def require_live_source_ready(runtime: EnvironmentRuntimeState) -> None:
    """确认当前环境具备可核实的最新现场来源，否则抛带具体原因码的边界异常。"""
    if runtime.can_mutate_from_live_source:
        return
    status_codes = {
        "executor_takeover_pending": "executor_takeover_observation_pending",
        "missing": "target_observation_missing",
        "stale": "target_observation_stale",
    }
    if runtime.observation_status in status_codes:
        code = status_codes[runtime.observation_status]
        raise TaskBoundaryError(code, object_ids=runtime.observation_issues or (code,))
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


def _adopted_usage_from_manifest(
    manifest: ReleaseManifest, config: EnvironmentConfigRevision,
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    secret_services: dict[str, set[str]] = {}
    for slot_name, slot in manifest.runtime.secret_reference_contract.items():
        if ref := config.configuration.secret_refs.get(slot_name):
            secret_services.setdefault(ref, set()).update(slot.services)
    file_services: dict[str, set[str]] = {}
    for slot_name, slot in manifest.runtime.config_file_contract.items():
        if (file_ref := config.configuration.config_files.get(slot_name)) is not None:
            file_services.setdefault(file_ref.file_version_id, set()).update(slot.services)
    return (
        {ref: tuple(sorted(roles)) for ref, roles in secret_services.items()},
        {fid: tuple(sorted(roles)) for fid, roles in file_services.items()},
    )
