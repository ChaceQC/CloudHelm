"""由环境模块统一查询线上运行态、逐服务来源与配置使用情况。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select, tuple_

from database.json_access import json_int, json_path, json_text
from modules.common.errors import TaskBoundaryError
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
from modules.delivery.environment_runtime_eval import (
    _EnvironmentRuntimeInputs,
    _LiveRuntimeArtifacts,
    _adopted_usage_from_manifest,
    _assemble_runtime_inputs,
    _database_matches_confirmed,
    _evaluate_environment_runtime,
    _interrupted_ops_from_step_reports,
    _normalize_issue_code,
    _service_inputs_from_origin,
    _verify_service_origin,
    live_service_secret_and_file_usage,
    require_live_source_ready,
)
from modules.delivery.remote_tables import remote_results
from modules.delivery.target_facts import current_executor_observation
from modules.releases.tables import releases
from modules.compose.validation_recipe import delivery_digest, parameter_contract_digest
from modules.sync.tables import event_log
from packages.contracts.deployments.records import (
    DeliveryObject,
    DeploymentApproval,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentConfigRevision,
    EnvironmentRuntimeState,
    EnvironmentState,
    ReleaseManifest,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.nodes.remote_channel import RemoteStepResult


def confirmed_plan_record(connection, binding_row: Mapping[str, Any]) -> DeliveryObject | None:
    """读取环境上次确认生效的只读部署计划；未确认上线时返回 None。"""
    plan_id = binding_row.get("confirmed_plan_id")
    return read_object(connection, binding_row["project_id"], "plan", plan_id) if plan_id else None


def _load_operation_plan_links(
    connection, project_id: str, op_ids: Sequence[str],
) -> tuple[dict[str, str], dict[str, str]]:
    op_to_plan: dict[str, str] = {}
    op_to_app_delivery: dict[str, str] = {}
    if not op_ids:
        return op_to_plan, op_to_app_delivery
    da, op_col, deliv_col = deployment_approvals.c, approval_operation_id(), approval_delivery_id()
    for row in connection.execute(
        select(op_col.label("operation_id"), da.plan_id, deliv_col.label("delivery_id")).where(
            da.project_id == project_id, op_col.in_(op_ids),
        )
    ).mappings():
        if row["operation_id"]:
            op_to_plan[row["operation_id"]] = row["plan_id"]
            if row["delivery_id"]:
                op_to_app_delivery[row["operation_id"]] = row["delivery_id"]

    missing_ops = tuple(op for op in op_ids if op not in op_to_plan)
    if missing_ops:
        er = environment_revisions.c
        for op_id, plan_id in connection.execute(select(er.operation_id, er.plan_id).where(er.operation_id.in_(missing_ops))):
            op_to_plan[op_id] = plan_id
    return op_to_plan, op_to_app_delivery


def _load_plan_and_release_deliveries(
    connection, project_id: str, entries: Sequence[tuple[str | None, str | None, str | None]], op_to_plan: Mapping[str, str],
) -> tuple[dict[str, str | None], dict[str, str | None], dict[str, str | None], dict[str, str]]:
    all_plan_ids = tuple(dict.fromkeys(
        pid for plan_id, op_id, _ in entries if (pid := plan_id or (op_to_plan.get(op_id) if op_id else None))
    ))
    plan_delivery: dict[str, str | None] = {}
    plan_release: dict[str, str | None] = {}
    plan_app_delivery: dict[str, str | None] = {}
    if all_plan_ids:
        dp = deployment_plans.c
        for row in connection.execute(
            select(dp.plan_id, dp.delivery_id, plan_release_id().label("release_id")).where(
                dp.project_id == project_id, dp.plan_id.in_(all_plan_ids),
            )
        ).mappings():
            plan_delivery[row["plan_id"]] = row["delivery_id"]
            plan_release[row["plan_id"]] = row["release_id"]
        da, deliv_col = deployment_approvals.c, approval_delivery_id()
        for row in connection.execute(
            select(da.plan_id, deliv_col.label("delivery_id")).where(
                da.project_id == project_id, da.plan_id.in_(all_plan_ids), deliv_col.is_not(None),
            )
        ).mappings():
            if row["delivery_id"]:
                plan_app_delivery[row["plan_id"]] = row["delivery_id"]

    all_release_ids = tuple(dict.fromkeys(
        rid for plan_id, op_id, release_id in entries
        if (rid := release_id or plan_release.get(plan_id or (op_to_plan.get(op_id) if op_id else "")))
    ))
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
    return plan_delivery, plan_release, plan_app_delivery, release_delivery


def resolve_plan_delivery_ids_batch(
    connection, project_id: str, entries: Sequence[tuple[str | None, str | None, str | None]],
) -> list[str | None]:
    """按 (plan_id, operation_id, release_id) 批量解析交付 ID。"""
    if not entries:
        return []
    if not any(plan_id or op_id or rel_id for plan_id, op_id, rel_id in entries):
        return [None] * len(entries)

    op_ids = tuple(dict.fromkeys(op for _, op, _ in entries if op))
    op_to_plan, op_to_app_delivery = _load_operation_plan_links(connection, project_id, op_ids)
    plan_delivery, plan_release, plan_app_delivery, release_delivery = _load_plan_and_release_deliveries(
        connection, project_id, entries, op_to_plan,
    )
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
    connection, project_id: str,
    *, plan_id: str | None = None, operation_id: str | None = None, release_id: str | None = None,
) -> str | None:
    """按部署计划、审批记录和发布记录的顺序解析交付 ID。"""
    return resolve_plan_delivery_ids_batch(connection, project_id, ((plan_id, operation_id, release_id),))[0]


def _adopted_config_revision_ids_batch(
    connection, project_id: str, binding_rows: Sequence[Mapping[str, Any]],
) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    need_lookup: dict[str, int] = {}
    for row in binding_rows:
        bid = row["binding_id"]
        if row.get("adopted_config_revision_id"):
            result[bid] = row["adopted_config_revision_id"]
            continue
        adopted_rev = int(row.get("config_revision") or 0)
        if adopted_rev <= 0:
            result[bid] = None
        else:
            need_lookup[bid] = adopted_rev
    if need_lookup:
        cfg = environment_configs.c
        bid_expr, rev_expr = json_text(cfg.value_json, "binding_id"), json_int(cfg.value_json, "revision")
        for row in connection.execute(
            select(bid_expr.label("binding_id"), cfg.config_revision_id)
            .where(cfg.project_id == project_id, tuple_(bid_expr, rev_expr).in_(tuple(need_lookup.items())))
            .distinct(bid_expr)
            .order_by(bid_expr, cfg.created_at.desc(), cfg.config_revision_id.desc())
        ).mappings():
            result[row["binding_id"]] = row["config_revision_id"]
        for bid in need_lookup:
            result.setdefault(bid, None)
    return result


def _adopted_config_revision_id(connection, binding_row: Mapping[str, Any]) -> str | None:
    return _adopted_config_revision_ids_batch(connection, binding_row["project_id"], (binding_row,)).get(
        binding_row["binding_id"],
    )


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


def _load_active_interrupted_batch(connection, project_id: str, active_operation_ids: Sequence[str]) -> set[str]:
    unique_ops = tuple(dict.fromkeys(op for op in active_operation_ids if op))
    if not unique_ops:
        return set()
    interrupted: set[str] = set()
    ev = event_log.c
    cancel_status_by_op: dict[str, str] = {}
    stopped_ops: set[str] = set()
    for row in connection.execute(
        select(ev.aggregate_id, ev.event_type, json_text(ev.payload, "status").label("status")).where(
            ev.project_id == project_id, ev.aggregate_kind == "deployment", ev.aggregate_id.in_(unique_ops),
            ev.event_type.in_(("deployment.cancel_requested", "deployment.stopped")),
        )
    ).mappings():
        op_id = row["aggregate_id"]
        if row["event_type"] == "deployment.stopped":
            stopped_ops.add(op_id)
        elif row["status"]:
            cancel_status_by_op[op_id] = row["status"]
    for op_id, cstatus in cancel_status_by_op.items():
        if ("stopped" if (cstatus == "cancel_requested" and op_id in stopped_ops) else cstatus) in {"cancel_requested", "stopped"}:
            interrupted.add(op_id)
    remaining = tuple(op for op in unique_ops if op not in interrupted)
    if not remaining:
        return interrupted
    rr = remote_results.c
    grouped: dict[str, list[RemoteStepResult]] = {}
    for op_id, raw in connection.execute(select(rr.operation_id, rr.value_json).where(rr.operation_id.in_(remaining))):
        if op_id:
            grouped.setdefault(op_id, []).append(RemoteStepResult.model_validate(raw))
    interrupted.update(_interrupted_ops_from_step_reports(grouped))
    return interrupted


def _load_emergency_handback_states_batch(
    connection, project_id: str, binding_rows: Sequence[Mapping[str, Any]],
) -> dict[str, EnvironmentState]:
    op_to_bindings: dict[str, list[Mapping[str, Any]]] = {}
    for row in binding_rows:
        if row.get("confirmed_state_source") == "emergency_handback" and row.get("confirmed_operation_id"):
            op_to_bindings.setdefault(row["confirmed_operation_id"], []).append(row)
    if not op_to_bindings:
        return {}
    ev = event_log.c
    rec_op_expr = json_text(ev.payload, "report", "gate", "recovery_operation_id")
    raw_by_op = {
        row["recovery_operation_id"]: row["state_json"]
        for row in connection.execute(
            select(rec_op_expr.label("recovery_operation_id"), json_path(ev.payload, "report", "state").label("state_json"))
            .where(ev.project_id == project_id, ev.event_type == "maintenance.reported", rec_op_expr.in_(tuple(op_to_bindings)))
            .distinct(rec_op_expr).order_by(rec_op_expr, ev.created_at.desc())
        ).mappings()
        if row["state_json"] is not None
    }
    states: dict[str, EnvironmentState] = {}
    for op_id, rows in op_to_bindings.items():
        if (raw := raw_by_op.get(op_id)) is None:
            continue
        parsed = EnvironmentState.model_validate(raw)
        for binding_row in rows:
            states[binding_row["binding_id"]] = parsed.model_copy(
                update={"environment_revision": int(binding_row["environment_revision"])}
            )
    return states


def _load_immutable_objects_batch(
    connection, project_id: str, table, key_col_name: str, schema, object_ids: Sequence[str],
    *, is_configuration: bool = False,
) -> dict[str, Any]:
    unique_ids = tuple(dict.fromkeys(oid for oid in object_ids if oid))
    if not unique_ids:
        return {}
    key_col = table.c[key_col_name]
    loaded: dict[str, Any] = {}
    for row in connection.execute(
        select(key_col, table.c.digest, table.c.value_json).where(table.c.project_id == project_id, key_col.in_(unique_ids))
    ).mappings():
        oid = row[key_col_name]
        try:
            value = schema.model_validate(row["value_json"])
            expected_id = value.configuration.config_revision_id if is_configuration else getattr(value, key_col_name)
            if expected_id == oid and delivery_digest(value) == row["digest"]:
                loaded[oid] = value
        except ValueError:
            continue
    return loaded


def _load_targets_and_recon_batch(
    connection, project_id: str, parsed_bindings: Sequence[tuple[Mapping[str, Any], EnvironmentBinding]],
) -> tuple[dict[str, TargetRegistration], set[str]]:
    inst_ids = tuple(dict.fromkeys(b.installation_id for _, b in parsed_bindings))
    dt = delivery_targets.c
    targets_by_key: dict[tuple[str, str], TargetRegistration] = {}
    pending_recon_insts: set[str] = set()
    for trow in connection.execute(
        select(delivery_targets).where(or_(dt.project_id == project_id, dt.installation_id.in_(inst_ids)))
    ).mappings():
        recon = trow["executor_reconciliation"]
        if isinstance(recon, Mapping) and recon.get("pending") is not None:
            pending_recon_insts.add(trow["installation_id"])
        if trow["project_id"] == project_id and (parsed := _parse_target_registration(trow)) is not None:
            targets_by_key[(trow["target_id"], trow["installation_id"])] = parsed
    if inst_ids:
        ev, unlocked = event_log.c, event_log.alias("unlocked_maint")
        inst_expr = json_text(ev.payload, "report", "gate", "installation_id")
        for inst_id in connection.scalars(
            select(inst_expr).where(
                ev.event_type == "maintenance.reported", inst_expr.in_(inst_ids),
                ~select(unlocked.c.event_id).where(
                    unlocked.c.project_id == ev.project_id, unlocked.c.aggregate_kind == ev.aggregate_kind,
                    unlocked.c.aggregate_id == ev.aggregate_id, unlocked.c.event_type == "maintenance.unlocked",
                ).exists(),
            )
        ):
            if inst_id:
                pending_recon_insts.add(inst_id)
    targets_by_binding = {
        b.binding_id: target for _, b in parsed_bindings
        if (target := targets_by_key.get((b.target_id, b.installation_id))) is not None
    }
    return targets_by_binding, pending_recon_insts


def _load_observations_batch(
    connection, project_id: str,
    parsed_bindings: Sequence[tuple[Mapping[str, Any], EnvironmentBinding]],
    targets_by_binding: Mapping[str, TargetRegistration],
    pending_recon_insts: set[str],
) -> tuple[dict[str, TargetObservation], dict[str, TargetObservation]]:
    current_obs: dict[str, TargetObservation] = {}
    prev_obs: dict[str, TargetObservation] = {}
    valid_ids = tuple(targets_by_binding)
    if not valid_ids:
        return current_obs, prev_obs
    dt, obs = delivery_targets.c, target_observations.c
    order = (obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
    for orow in connection.execute(
        select(target_observations)
        .select_from(target_observations.join(delivery_targets, current_executor_observation(project_id)))
        .where(obs.binding_id.in_(valid_ids), json_text(dt.executor_reconciliation, "pending").is_(None))
        .distinct(obs.binding_id).order_by(*order)
    ).mappings():
        current_obs[orow["binding_id"]] = _parse_observation_row(orow, orow["binding_id"])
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
        select(target_observations).where(or_(*prev_conds)).distinct(obs.binding_id).order_by(*order)
    ).mappings():
        prev_obs[orow["binding_id"]] = _parse_observation_row(orow, orow["binding_id"])
    fallback_ids = tuple(
        b.binding_id for _, b in parsed_bindings
        if b.binding_id in targets_by_binding and b.installation_id in pending_recon_insts and b.binding_id not in prev_obs
    )
    if fallback_ids:
        for orow in connection.execute(
            select(target_observations).where(obs.binding_id.in_(fallback_ids)).distinct(obs.binding_id).order_by(*order)
        ).mappings():
            prev_obs[orow["binding_id"]] = _parse_observation_row(orow, orow["binding_id"])
    return current_obs, prev_obs


def _load_live_runtime_artifacts_batch(
    connection, project_id: str,
    live_rows: Sequence[tuple[Mapping[str, Any], EnvironmentBinding, TargetObservation]],
) -> _LiveRuntimeArtifacts:
    active_ops: list[str] = []
    missing_target_pairs: list[tuple[str, str]] = []
    svc_op_pairs: list[tuple[str, str]] = []
    need_plan_ids: list[str] = []
    need_release_ids: list[str] = []
    for row, binding, c_obs in live_rows:
        if row.get("confirmed_plan_id"):
            need_plan_ids.append(row["confirmed_plan_id"])
            if row.get("confirmed_release_id"):
                need_release_ids.append(row["confirmed_release_id"])
        if active_op := row.get("active_operation_id"):
            active_ops.append(active_op)
            if row.get("target_plan_id"):
                need_plan_ids.append(row["target_plan_id"])
            else:
                missing_target_pairs.append((binding.binding_id, active_op))
        for svc in c_obs.state.services.values():
            if svc.operation_id:
                svc_op_pairs.append((binding.binding_id, svc.operation_id))

    rev_plan_by_binding_op: dict[tuple[str, str], str] = {}
    all_rev_pairs = tuple(dict.fromkeys((*missing_target_pairs, *svc_op_pairs)))
    if all_rev_pairs:
        revs = environment_revisions.c
        for bid, op_id, plan_id in connection.execute(
            select(revs.binding_id, revs.operation_id, revs.plan_id).where(tuple_(revs.binding_id, revs.operation_id).in_(all_rev_pairs))
        ):
            rev_plan_by_binding_op[(bid, op_id)] = plan_id
            need_plan_ids.append(plan_id)

    origin_plan_ids = tuple(dict.fromkeys(rev_plan_by_binding_op[p] for p in svc_op_pairs if p in rev_plan_by_binding_op))
    approvals_by_plan = _load_immutable_objects_batch(connection, project_id, deployment_approvals, "plan_id", DeploymentApproval, origin_plan_ids)
    plans_by_id = _load_immutable_objects_batch(connection, project_id, deployment_plans, "plan_id", DeploymentPlan, need_plan_ids)
    need_config_ids: list[str] = []
    for plan_id in origin_plan_ids:
        plan, approval = plans_by_id.get(plan_id), approvals_by_plan.get(plan_id)
        if plan is not None and approval is not None:
            need_release_ids.append(plan.release_id)
            need_config_ids.append(approval.config_revision_id)

    return _LiveRuntimeArtifacts(
        rev_plan_by_binding_op=rev_plan_by_binding_op, approvals_by_plan=approvals_by_plan, plans_by_id=plans_by_id,
        manifests_by_id=_load_immutable_objects_batch(connection, project_id, releases, "release_id", ReleaseManifest, need_release_ids),
        configs_by_id=_load_immutable_objects_batch(
            connection, project_id, environment_configs, "config_revision_id", EnvironmentConfigRevision,
            need_config_ids, is_configuration=True,
        ),
        interrupted_ops=_load_active_interrupted_batch(connection, project_id, active_ops),
        handback_by_binding=_load_emergency_handback_states_batch(connection, project_id, [row for row, _, _ in live_rows]),
    )


def resolve_environment_runtimes_batch(
    connection, project_id: str, binding_rows: Sequence[Mapping[str, Any]], now: datetime,
) -> dict[str, EnvironmentRuntimeState]:
    """批量预加载项目环境的绑定、目标登记、应急维护与现场观测，并统一评估实际运行状态。"""
    if not binding_rows:
        return {}
    parsed_bindings = [(row, EnvironmentBinding.model_validate(row["value_json"])) for row in binding_rows]
    adopted_cfg_ids = _adopted_config_revision_ids_batch(connection, project_id, binding_rows)
    delivery_queries: list[tuple[str | None, str | None, str | None]] = []
    for row, _ in parsed_bindings:
        delivery_queries.append(
            (row.get("target_plan_id"), row.get("active_operation_id"), row.get("target_release_id"))
            if row.get("active_operation_id") is not None else (None, None, None)
        )
        delivery_queries.append(
            (row.get("confirmed_plan_id"), row.get("confirmed_operation_id"), row.get("confirmed_release_id"))
            if (row.get("confirmed_plan_id") is not None or row.get("confirmed_operation_id") is not None) else (None, None, None)
        )
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)
    targets_by_binding, pending_recon_insts = _load_targets_and_recon_batch(connection, project_id, parsed_bindings)
    current_obs, prev_obs = _load_observations_batch(
        connection, project_id, parsed_bindings, targets_by_binding, pending_recon_insts,
    )
    live_rows = [
        (row, binding, c_obs) for row, binding in parsed_bindings
        if binding.binding_id in targets_by_binding
        and binding.installation_id not in pending_recon_insts
        and (c_obs := current_obs.get(binding.binding_id)) is not None
    ]
    artifacts = _load_live_runtime_artifacts_batch(connection, project_id, live_rows)
    return {
        binding.binding_id: _evaluate_environment_runtime(
            _assemble_runtime_inputs(
                idx, row, binding, adopted_cfg_ids=adopted_cfg_ids, resolved_deliveries=resolved_deliveries,
                targets_by_binding=targets_by_binding, pending_recon_insts=pending_recon_insts,
                current_obs_by_binding=current_obs, prev_obs_by_binding=prev_obs, artifacts=artifacts,
            ),
            now,
        )
        for idx, (row, binding) in enumerate(parsed_bindings)
    }


def resolve_environment_runtime(
    connection, project_id: str, binding_row: Mapping[str, Any], now: datetime,
) -> EnvironmentRuntimeState:
    """结合环境绑定字段、当前执行器观测与部署计划，统一解释环境实际运行状态。"""
    return resolve_environment_runtimes_batch(connection, project_id, (binding_row,), now)[binding_row["binding_id"]]


def _manifest_for_adopted_config(
    connection, project_id: str, config: EnvironmentConfigRevision, *, preferred_release_ids: tuple[str | None, ...],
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
        .where(deployment_plans.c.project_id == project_id, plan_config_revision_id() == config.configuration.config_revision_id)
        .order_by(deployment_plans.c.created_at.desc()).limit(1)
    )
    if matched_plan_release_id:
        try:
            return read_object(connection, project_id, "release", matched_plan_release_id).value
        except TaskBoundaryError:
            pass
    for raw in connection.execute(
        select(releases.c.value_json).where(releases.c.project_id == project_id)
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc()).limit(64)
    ).scalars():
        try:
            manifest = ReleaseManifest.model_validate(raw)
        except ValueError:
            continue
        if parameter_contract_digest(manifest.runtime) == target_digest:
            return manifest
    return None


def adopted_service_secret_and_file_usage(
    connection, binding_row: Mapping[str, Any], runtime_release_id: str | None = None,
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
        connection, project_id, config,
        preferred_release_ids=(runtime_release_id, binding_row.get("confirmed_release_id"), binding_row.get("target_release_id")),
    )
    return _adopted_usage_from_manifest(manifest, config) if manifest is not None else ({}, {})


__all__ = [
    "_EnvironmentRuntimeInputs", "_database_matches_confirmed", "_evaluate_environment_runtime",
    "_normalize_issue_code", "_service_inputs_from_origin", "_verify_service_origin",
    "adopted_service_secret_and_file_usage", "confirmed_plan_record",
    "live_service_secret_and_file_usage", "require_live_source_ready",
    "resolve_environment_runtime", "resolve_environment_runtimes_batch",
    "resolve_plan_delivery_id", "resolve_plan_delivery_ids_batch",
]
