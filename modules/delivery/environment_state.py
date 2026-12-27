"""由环境模块统一解释线上实际运行版本、逐服务来源与配置使用情况。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, tuple_

from database.json_access import json_int, json_path, json_text
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import (
    approval_delivery_id,
    approval_operation_id,
    plan_config_revision_id,
    plan_release_id,
    read_object,
)
from modules.delivery.deployment_tables import (
    delivery_targets,
    deployment_approvals,
    deployment_plans,
    environment_configs,
    environment_revisions,
    target_observations,
)
from modules.delivery.remote_tables import remote_results
from modules.delivery.target_facts import current_executor_observation
from modules.releases.tables import releases
from modules.releases.validation_recipe import delivery_digest, parameter_contract_digest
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
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.nodes.remote_channel import RemoteStepResult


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
    origin_bundles: Mapping[str, tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]]


def confirmed_plan_record(connection, binding_row: Mapping[str, Any]) -> DeliveryObject | None:
    """读取环境上次确认生效的只读部署计划；未确认上线时返回 None。"""
    plan_id = binding_row.get("confirmed_plan_id")
    if not plan_id:
        return None
    return read_object(connection, binding_row["project_id"], "plan", plan_id)


def resolve_plan_delivery_ids_batch(
    connection,
    project_id: str,
    entries: Sequence[tuple[str | None, str | None, str | None]],
) -> list[str | None]:
    """按 (plan_id, operation_id, release_id) 批量解析交付 ID。"""
    if not entries:
        return []
    if not any(plan_id or op_id or rel_id for plan_id, op_id, rel_id in entries):
        return [None] * len(entries)

    op_ids = tuple(dict.fromkeys(op for _, op, _ in entries if op))
    op_to_plan: dict[str, str] = {}
    op_to_app_delivery: dict[str, str] = {}
    if op_ids:
        da = deployment_approvals.c
        op_col = approval_operation_id()
        deliv_col = approval_delivery_id()
        for row in connection.execute(
            select(op_col.label("operation_id"), da.plan_id, deliv_col.label("delivery_id")).where(
                da.project_id == project_id,
                op_col.in_(op_ids),
            )
        ).mappings():
            if row["operation_id"]:
                op_to_plan[row["operation_id"]] = row["plan_id"]
                if row["delivery_id"]:
                    op_to_app_delivery[row["operation_id"]] = row["delivery_id"]

        missing_ops = tuple(op for op in op_ids if op not in op_to_plan)
        if missing_ops:
            er = environment_revisions.c
            for op_id, plan_id in connection.execute(
                select(er.operation_id, er.plan_id).where(er.operation_id.in_(missing_ops))
            ):
                op_to_plan[op_id] = plan_id

    all_plan_ids = tuple(
        dict.fromkeys(
            pid
            for plan_id, op_id, _ in entries
            if (pid := plan_id or (op_to_plan.get(op_id) if op_id else None))
        )
    )
    plan_delivery: dict[str, str | None] = {}
    plan_release: dict[str, str | None] = {}
    plan_app_delivery: dict[str, str | None] = {}
    if all_plan_ids:
        dp = deployment_plans.c
        for row in connection.execute(
            select(dp.plan_id, dp.delivery_id, plan_release_id().label("release_id")).where(
                dp.project_id == project_id,
                dp.plan_id.in_(all_plan_ids),
            )
        ).mappings():
            plan_delivery[row["plan_id"]] = row["delivery_id"]
            plan_release[row["plan_id"]] = row["release_id"]

        da = deployment_approvals.c
        deliv_col = approval_delivery_id()
        for row in connection.execute(
            select(da.plan_id, deliv_col.label("delivery_id")).where(
                da.project_id == project_id,
                da.plan_id.in_(all_plan_ids),
                deliv_col.is_not(None),
            )
        ).mappings():
            if row["delivery_id"]:
                plan_app_delivery[row["plan_id"]] = row["delivery_id"]

    all_release_ids = tuple(
        dict.fromkeys(
            rid
            for plan_id, op_id, release_id in entries
            if (
                rid := release_id
                or plan_release.get(plan_id or (op_to_plan.get(op_id) if op_id else ""))
            )
        )
    )
    release_delivery: dict[str, str] = {}
    if all_release_ids:
        for rel_id, del_id in connection.execute(
            select(releases.c.release_id, releases.c.delivery_id).where(
                releases.c.project_id == project_id,
                releases.c.release_id.in_(all_release_ids),
                releases.c.delivery_id.is_not(None),
            )
        ):
            release_delivery[rel_id] = del_id

    resolved: list[str | None] = []
    for plan_id, op_id, release_id in entries:
        eff_plan = plan_id or (op_to_plan.get(op_id) if op_id else None)
        delivery_id = plan_delivery.get(eff_plan) if eff_plan else None
        if not delivery_id and op_id:
            delivery_id = op_to_app_delivery.get(op_id)
        if not delivery_id and eff_plan:
            delivery_id = plan_app_delivery.get(eff_plan)
        if not delivery_id:
            eff_release = release_id or (plan_release.get(eff_plan) if eff_plan else None)
            if eff_release:
                delivery_id = release_delivery.get(eff_release)
        resolved.append(delivery_id)
    return resolved


def resolve_plan_delivery_id(
    connection,
    project_id: str,
    *,
    plan_id: str | None = None,
    operation_id: str | None = None,
    release_id: str | None = None,
) -> str | None:
    """按部署计划、审批记录和发布记录的顺序解析交付 ID。"""
    return resolve_plan_delivery_ids_batch(
        connection, project_id, ((plan_id, operation_id, release_id),),
    )[0]


def _adopted_config_revision_ids_batch(
    connection,
    project_id: str,
    binding_rows: Sequence[Mapping[str, Any]],
) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    need_lookup: dict[str, int] = {}
    for row in binding_rows:
        bid = row["binding_id"]
        adopted_id = row.get("adopted_config_revision_id")
        if adopted_id:
            result[bid] = adopted_id
            continue
        adopted_rev = int(row.get("config_revision") or 0)
        if adopted_rev <= 0:
            result[bid] = None
        else:
            need_lookup[bid] = adopted_rev

    if need_lookup:
        cfg = environment_configs.c
        bid_expr = json_text(cfg.value_json, "binding_id")
        rev_expr = json_int(cfg.value_json, "revision")
        pairs = tuple((bid, rev) for bid, rev in need_lookup.items())
        for row in connection.execute(
            select(bid_expr.label("binding_id"), cfg.config_revision_id)
            .where(
                cfg.project_id == project_id,
                tuple_(bid_expr, rev_expr).in_(pairs),
            )
            .distinct(bid_expr)
            .order_by(bid_expr, cfg.created_at.desc(), cfg.config_revision_id.desc())
        ).mappings():
            result[row["binding_id"]] = row["config_revision_id"]
        for bid in need_lookup:
            result.setdefault(bid, None)
    return result


def _adopted_config_revision_id(connection, binding_row: Mapping[str, Any]) -> str | None:
    return _adopted_config_revision_ids_batch(
        connection, binding_row["project_id"], (binding_row,),
    ).get(binding_row["binding_id"])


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


def _parse_target_registration(row: Mapping[str, Any]) -> TargetRegistration | None:
    try:
        value = TargetRegistration.model_validate(row["registration_json"])
    except ValueError:
        return None
    if (
        value.target_id != row["target_id"]
        or value.installation_id != row["installation_id"]
        or value.physical_host_id != row["physical_host_id"]
        or delivery_digest(value) != row["digest"]
    ):
        return None
    return value


def _parse_observation_row(row: Mapping[str, Any], binding_id: str) -> TargetObservation:
    value = TargetObservation.model_validate(row["value_json"])
    if delivery_digest(value) != row["digest"] or value.binding_id != binding_id:
        raise TaskBoundaryError("target_observation_invalid")
    return value.model_copy(update={"observed_at": row["observed_at"]})


def _load_active_interrupted_batch(
    connection,
    project_id: str,
    active_operation_ids: Sequence[str],
) -> set[str]:
    unique_ops = tuple(dict.fromkeys(op for op in active_operation_ids if op))
    if not unique_ops:
        return set()

    interrupted: set[str] = set()
    ev = event_log.c
    cancel_status_by_op: dict[str, str] = {}
    stopped_ops: set[str] = set()
    for row in connection.execute(
        select(
            ev.aggregate_id,
            ev.event_type,
            json_text(ev.payload, "status").label("status"),
        ).where(
            ev.project_id == project_id,
            ev.aggregate_kind == "deployment",
            ev.aggregate_id.in_(unique_ops),
            ev.event_type.in_(("deployment.cancel_requested", "deployment.stopped")),
        )
    ).mappings():
        op_id = row["aggregate_id"]
        if row["event_type"] == "deployment.stopped":
            stopped_ops.add(op_id)
        elif row["status"]:
            cancel_status_by_op[op_id] = row["status"]

    for op_id, cstatus in cancel_status_by_op.items():
        effective = "stopped" if (cstatus == "cancel_requested" and op_id in stopped_ops) else cstatus
        if effective in {"cancel_requested", "stopped"}:
            interrupted.add(op_id)

    remaining = tuple(op for op in unique_ops if op not in interrupted)
    if not remaining:
        return interrupted

    rr = remote_results.c
    grouped: dict[str, list[RemoteStepResult]] = {}
    for op_id, raw in connection.execute(
        select(rr.operation_id, rr.value_json).where(rr.operation_id.in_(remaining))
    ):
        if op_id:
            grouped.setdefault(op_id, []).append(RemoteStepResult.model_validate(raw))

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


def _load_emergency_handback_states_batch(
    connection,
    project_id: str,
    binding_rows: Sequence[Mapping[str, Any]],
) -> dict[str, EnvironmentState]:
    op_to_bindings: dict[str, list[Mapping[str, Any]]] = {}
    for row in binding_rows:
        if row.get("confirmed_state_source") == "emergency_handback" and row.get("confirmed_operation_id"):
            op_to_bindings.setdefault(row["confirmed_operation_id"], []).append(row)
    if not op_to_bindings:
        return {}

    ev = event_log.c
    rec_op_expr = json_text(ev.payload, "report", "gate", "recovery_operation_id")
    raw_by_op: dict[str, Any] = {}
    for row in connection.execute(
        select(
            rec_op_expr.label("recovery_operation_id"),
            json_path(ev.payload, "report", "state").label("state_json"),
        )
        .where(
            ev.project_id == project_id,
            ev.event_type == "maintenance.reported",
            rec_op_expr.in_(tuple(op_to_bindings.keys())),
        )
        .distinct(rec_op_expr)
        .order_by(rec_op_expr, ev.created_at.desc())
    ).mappings():
        if row["state_json"] is not None:
            raw_by_op[row["recovery_operation_id"]] = row["state_json"]

    states: dict[str, EnvironmentState] = {}
    for op_id, rows in op_to_bindings.items():
        raw = raw_by_op.get(op_id)
        if raw is None:
            continue
        parsed = EnvironmentState.model_validate(raw)
        for binding_row in rows:
            states[binding_row["binding_id"]] = parsed.model_copy(
                update={"environment_revision": int(binding_row["environment_revision"])}
            )
    return states


def _load_immutable_objects_batch(
    connection,
    project_id: str,
    table,
    key_col_name: str,
    schema,
    object_ids: Sequence[str],
    *,
    is_configuration: bool = False,
) -> dict[str, Any]:
    unique_ids = tuple(dict.fromkeys(oid for oid in object_ids if oid))
    if not unique_ids:
        return {}
    key_col = table.c[key_col_name]
    loaded: dict[str, Any] = {}
    for row in connection.execute(
        select(key_col, table.c.digest, table.c.value_json).where(
            table.c.project_id == project_id,
            key_col.in_(unique_ids),
        )
    ).mappings():
        oid = row[key_col_name]
        try:
            value = schema.model_validate(row["value_json"])
            expected_id = value.configuration.config_revision_id if is_configuration else getattr(value, key_col_name)
            if expected_id != oid or delivery_digest(value) != row["digest"]:
                continue
            loaded[oid] = value
        except ValueError:
            continue
    return loaded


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


def _evaluate_environment_runtime(
    inputs: _EnvironmentRuntimeInputs,
    now: datetime,
) -> EnvironmentRuntimeState:
    base_fields = dict(inputs.base_fields)
    confirmed_plan_id = base_fields["confirmed_plan_id"]
    confirmed_operation_id = base_fields["confirmed_operation_id"]
    confirmed_release_id = base_fields["confirmed_release_id"]
    confirmed_config_revision_id = base_fields["confirmed_config_revision_id"]
    confirmed_state_source = base_fields["confirmed_state_source"]
    active_operation_id = base_fields["active_operation_id"]

    target = inputs.target
    if target is None:
        return EnvironmentRuntimeState(
            **base_fields,
            version_status="unknown",
            observation_status="missing",
            observation_issues=("delivery_target_unavailable",),
            can_mutate_from_live_source=False,
        )

    prev_obs = inputs.prev_obs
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

    current_obs = inputs.current_obs
    # 换了新执行器或正在重新登记且尚未收到新执行器观测：旧观测仅追溯，绝不冒充当前现场。
    if inputs.recon_pending or (current_obs is None and prev_obs is not None):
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

    if inputs.confirmed_plan_unavailable:
        _add_issue("confirmed_plan_unavailable")

    confirmed_plan = inputs.confirmed_plan
    confirmed_manifest = inputs.confirmed_manifest
    target_plan = inputs.target_plan
    active_interrupted = inputs.active_interrupted
    handback_state = inputs.handback_state
    bundles = inputs.origin_bundles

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
            inputs.binding, target.docker_identity_kind, role, live, bundles,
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


def resolve_environment_runtimes_batch(
    connection,
    project_id: str,
    binding_rows: Sequence[Mapping[str, Any]],
    now: datetime,
) -> dict[str, EnvironmentRuntimeState]:
    """批量预加载项目环境的绑定、目标登记、应急维护与现场观测，并统一评估实际运行状态。"""
    if not binding_rows:
        return {}

    parsed_bindings: list[tuple[Mapping[str, Any], EnvironmentBinding]] = [
        (row, EnvironmentBinding.model_validate(row["value_json"]))
        for row in binding_rows
    ]
    adopted_cfg_ids = _adopted_config_revision_ids_batch(connection, project_id, binding_rows)

    delivery_queries: list[tuple[str | None, str | None, str | None]] = []
    for row, _ in parsed_bindings:
        if row.get("active_operation_id") is not None:
            delivery_queries.append(
                (row.get("target_plan_id"), row.get("active_operation_id"), row.get("target_release_id"))
            )
        else:
            delivery_queries.append((None, None, None))
        if row.get("confirmed_plan_id") is not None or row.get("confirmed_operation_id") is not None:
            delivery_queries.append(
                (row.get("confirmed_plan_id"), row.get("confirmed_operation_id"), row.get("confirmed_release_id"))
            )
        else:
            delivery_queries.append((None, None, None))
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    inst_ids = tuple(dict.fromkeys(b.installation_id for _, b in parsed_bindings))

    # 1. 批量读取目标登记与执行器换代挂起状态（含同 installation_id 跨项目挂起检查）
    dt = delivery_targets.c
    target_rows = connection.execute(
        select(delivery_targets).where(
            or_(dt.project_id == project_id, dt.installation_id.in_(inst_ids))
        )
    ).mappings().all()
    targets_by_key: dict[tuple[str, str], TargetRegistration] = {}
    pending_recon_insts: set[str] = set()
    for trow in target_rows:
        recon = trow["executor_reconciliation"]
        if isinstance(recon, Mapping) and recon.get("pending") is not None:
            pending_recon_insts.add(trow["installation_id"])
        if trow["project_id"] == project_id:
            parsed_target = _parse_target_registration(trow)
            if parsed_target is not None:
                targets_by_key[(trow["target_id"], trow["installation_id"])] = parsed_target

    # 2. 批量查未解锁的本机应急维护事件（按同一维护聚合 ID 判断，不拼 event_id）
    if inst_ids:
        ev = event_log.c
        unlocked = event_log.alias("unlocked_maint")
        inst_expr = json_text(ev.payload, "report", "gate", "installation_id")
        for inst_id in connection.scalars(
            select(inst_expr).where(
                ev.event_type == "maintenance.reported",
                inst_expr.in_(inst_ids),
                ~select(unlocked.c.event_id)
                .where(
                    unlocked.c.project_id == ev.project_id,
                    unlocked.c.aggregate_kind == ev.aggregate_kind,
                    unlocked.c.aggregate_id == ev.aggregate_id,
                    unlocked.c.event_type == "maintenance.unlocked",
                )
                .exists(),
            )
        ):
            if inst_id:
                pending_recon_insts.add(inst_id)

    targets_by_binding: dict[str, TargetRegistration] = {}
    for _, binding in parsed_bindings:
        target = targets_by_key.get((binding.target_id, binding.installation_id))
        if target is not None:
            targets_by_binding[binding.binding_id] = target

    # 3. 批量拉取当前执行器最新观测与旧执行器最新观测
    current_obs_by_binding: dict[str, TargetObservation] = {}
    prev_obs_by_binding: dict[str, TargetObservation] = {}
    valid_binding_ids = tuple(targets_by_binding.keys())
    if valid_binding_ids:
        obs = target_observations.c
        for orow in connection.execute(
            select(target_observations)
            .select_from(target_observations.join(delivery_targets, current_executor_observation(project_id)))
            .where(
                obs.binding_id.in_(valid_binding_ids),
                json_text(dt.executor_reconciliation, "pending").is_(None),
            )
            .distinct(obs.binding_id)
            .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
        ).mappings():
            bid = orow["binding_id"]
            current_obs_by_binding[bid] = _parse_observation_row(orow, bid)

        prev_conds = [
            and_(
                obs.binding_id == bid,
                or_(
                    json_text(obs.value_json, "executor_instance") != target.executor_instance,
                    json_text(obs.value_json, "generation") != str(target.generation),
                ),
            )
            for bid, target in targets_by_binding.items()
        ]
        for orow in connection.execute(
            select(target_observations)
            .where(or_(*prev_conds))
            .distinct(obs.binding_id)
            .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
        ).mappings():
            bid = orow["binding_id"]
            prev_obs_by_binding[bid] = _parse_observation_row(orow, bid)

        fallback_prev_ids = tuple(
            binding.binding_id
            for _, binding in parsed_bindings
            if binding.binding_id in targets_by_binding
            and binding.installation_id in pending_recon_insts
            and binding.binding_id not in prev_obs_by_binding
        )
        if fallback_prev_ids:
            for orow in connection.execute(
                select(target_observations)
                .where(obs.binding_id.in_(fallback_prev_ids))
                .distinct(obs.binding_id)
                .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
            ).mappings():
                bid = orow["binding_id"]
                prev_obs_by_binding[bid] = _parse_observation_row(orow, bid)

    # 4. 仅为已有当前执行器观测且未处于换代/维护阻塞的环境按需预加载计划、来源与中断信息
    live_rows: list[tuple[Mapping[str, Any], EnvironmentBinding, TargetObservation]] = []
    for row, binding in parsed_bindings:
        bid = binding.binding_id
        if bid not in targets_by_binding or binding.installation_id in pending_recon_insts:
            continue
        c_obs = current_obs_by_binding.get(bid)
        if c_obs is not None:
            live_rows.append((row, binding, c_obs))

    active_ops: list[str] = []
    missing_target_plan_pairs: list[tuple[str, str]] = []
    svc_op_pairs: list[tuple[str, str]] = []
    need_plan_ids: list[str] = []
    need_release_ids: list[str] = []

    for row, binding, c_obs in live_rows:
        if row.get("confirmed_plan_id"):
            need_plan_ids.append(row["confirmed_plan_id"])
            if row.get("confirmed_release_id"):
                need_release_ids.append(row["confirmed_release_id"])
        active_op = row.get("active_operation_id")
        if active_op:
            active_ops.append(active_op)
            if row.get("target_plan_id"):
                need_plan_ids.append(row["target_plan_id"])
            else:
                missing_target_plan_pairs.append((binding.binding_id, active_op))
        for svc in c_obs.state.services.values():
            if svc.operation_id:
                svc_op_pairs.append((binding.binding_id, svc.operation_id))

    rev_plan_by_binding_op: dict[tuple[str, str], str] = {}
    all_rev_pairs = tuple(dict.fromkeys((*missing_target_plan_pairs, *svc_op_pairs)))
    if all_rev_pairs:
        revs = environment_revisions.c
        for bid, op_id, plan_id in connection.execute(
            select(revs.binding_id, revs.operation_id, revs.plan_id).where(
                tuple_(revs.binding_id, revs.operation_id).in_(all_rev_pairs)
            )
        ):
            rev_plan_by_binding_op[(bid, op_id)] = plan_id
            need_plan_ids.append(plan_id)

    origin_plan_ids = tuple(
        dict.fromkeys(
            rev_plan_by_binding_op[pair]
            for pair in svc_op_pairs
            if pair in rev_plan_by_binding_op
        )
    )
    approvals_by_plan = _load_immutable_objects_batch(
        connection, project_id, deployment_approvals, "plan_id", DeploymentApproval, origin_plan_ids,
    )
    plans_by_id = _load_immutable_objects_batch(
        connection, project_id, deployment_plans, "plan_id", DeploymentPlan, need_plan_ids,
    )

    need_config_ids: list[str] = []
    for plan_id in origin_plan_ids:
        plan = plans_by_id.get(plan_id)
        approval = approvals_by_plan.get(plan_id)
        if plan is not None and approval is not None:
            need_release_ids.append(plan.release_id)
            need_config_ids.append(approval.config_revision_id)

    manifests_by_id = _load_immutable_objects_batch(
        connection, project_id, releases, "release_id", ReleaseManifest, need_release_ids,
    )
    configs_by_id = _load_immutable_objects_batch(
        connection, project_id, environment_configs, "config_revision_id", EnvironmentConfigRevision,
        need_config_ids, is_configuration=True,
    )
    interrupted_ops = _load_active_interrupted_batch(connection, project_id, active_ops)
    handback_by_binding = _load_emergency_handback_states_batch(
        connection, project_id, [row for row, _, _ in live_rows],
    )

    results: dict[str, EnvironmentRuntimeState] = {}
    for idx, (row, binding) in enumerate(parsed_bindings):
        bid = binding.binding_id
        confirmed_plan_id = row.get("confirmed_plan_id")
        confirmed_release_id = row.get("confirmed_release_id")
        active_operation_id = row.get("active_operation_id")
        target_plan_id = row.get("target_plan_id")

        base_fields = {
            "confirmed_plan_id": confirmed_plan_id,
            "confirmed_operation_id": row.get("confirmed_operation_id"),
            "confirmed_release_id": confirmed_release_id,
            "confirmed_config_revision_id": row.get("confirmed_config_revision_id"),
            "confirmed_delivery_id": (
                resolved_deliveries[idx * 2 + 1]
                if (confirmed_plan_id is not None or row.get("confirmed_operation_id") is not None)
                else None
            ),
            "confirmed_at": row.get("confirmed_at"),
            "confirmed_state_source": row.get("confirmed_state_source") or "none",
            "adopted_config_revision": int(row.get("config_revision") or 0),
            "adopted_config_revision_id": adopted_cfg_ids.get(bid),
            "active_operation_id": active_operation_id,
            "active_delivery_id": resolved_deliveries[idx * 2] if active_operation_id is not None else None,
            "target_plan_id": target_plan_id,
            "target_release_id": row.get("target_release_id"),
            "target_config_revision_id": row.get("target_config_revision_id"),
        }

        confirmed_plan: DeploymentPlan | None = None
        confirmed_manifest: ReleaseManifest | None = None
        confirmed_plan_unavailable = False
        if confirmed_plan_id:
            confirmed_plan = plans_by_id.get(confirmed_plan_id)
            if confirmed_plan is None:
                confirmed_plan_unavailable = True
            elif confirmed_release_id:
                confirmed_manifest = manifests_by_id.get(confirmed_release_id)
                if confirmed_manifest is None:
                    confirmed_plan_unavailable = True

        target_plan: DeploymentPlan | None = None
        if active_operation_id:
            eff_target_plan_id = target_plan_id or rev_plan_by_binding_op.get((bid, active_operation_id))
            if eff_target_plan_id:
                target_plan = plans_by_id.get(eff_target_plan_id)

        bundles: dict[str, tuple[DeploymentPlan, DeploymentApproval, ReleaseManifest, EnvironmentConfigRevision]] = {}
        c_obs = current_obs_by_binding.get(bid)
        if c_obs is not None:
            for svc in c_obs.state.services.values():
                op_id = svc.operation_id
                if not op_id or op_id in bundles:
                    continue
                origin_pid = rev_plan_by_binding_op.get((bid, op_id))
                if not origin_pid:
                    continue
                o_plan = plans_by_id.get(origin_pid)
                o_app = approvals_by_plan.get(origin_pid)
                if o_plan is None or o_app is None or o_app.operation_id != op_id:
                    continue
                o_manifest = manifests_by_id.get(o_plan.release_id)
                o_config = configs_by_id.get(o_app.config_revision_id)
                if o_manifest is not None and o_config is not None:
                    bundles[op_id] = (o_plan, o_app, o_manifest, o_config)

        results[bid] = _evaluate_environment_runtime(
            _EnvironmentRuntimeInputs(
                binding_row=row,
                binding=binding,
                base_fields=base_fields,
                target=targets_by_binding.get(bid),
                recon_pending=binding.installation_id in pending_recon_insts,
                current_obs=c_obs,
                prev_obs=prev_obs_by_binding.get(bid),
                confirmed_plan=confirmed_plan,
                confirmed_manifest=confirmed_manifest,
                confirmed_plan_unavailable=confirmed_plan_unavailable,
                target_plan=target_plan,
                active_interrupted=bool(active_operation_id and active_operation_id in interrupted_ops),
                handback_state=handback_by_binding.get(bid),
                origin_bundles=bundles,
            ),
            now,
        )
    return results


def resolve_environment_runtime(
    connection,
    project_id: str,
    binding_row: Mapping[str, Any],
    now: datetime,
) -> EnvironmentRuntimeState:
    """结合环境绑定三类字段、当前执行器观测与部署计划，统一解释环境实际运行状态。"""
    return resolve_environment_runtimes_batch(
        connection, project_id, (binding_row,), now,
    )[binding_row["binding_id"]]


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
    matched_plan_release_id = connection.scalar(
        select(plan_release_id())
        .where(
            deployment_plans.c.project_id == project_id,
            plan_config_revision_id() == config.configuration.config_revision_id,
        )
        .order_by(deployment_plans.c.created_at.desc())
        .limit(1)
    )
    if matched_plan_release_id:
        try:
            return read_object(connection, project_id, "release", matched_plan_release_id).value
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
