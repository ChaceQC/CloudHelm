"""应用版本回滚的目标筛选、数据库迁移兼容性核对与配置输入整理。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select

from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_compatibility import (
    CompatibilityAnalysis,
    _parameter_error,
    resolve_manifest_for_config,
    adopted_binding_config,
    analyze_config_compatibility,
    deployment_resources,
    live_binding_config,
)
from modules.compose.step_planning import release_migrations as _release_migrations
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.environment_state import require_live_source_ready, resolve_environment_runtime
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.releases.validity import check_release_validity, require_release_valid
from modules.workflow.hooks import require_hook
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.deployments.rollback import CreateRollbackPlanRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.compose import EnvironmentConfigFileRef

_INVALID_SHA256 = "sha256:" + ("0" * 64)


@dataclass(frozen=True, slots=True)
class SafeRollbackTarget:
    deployment_id: str
    plan_id: str
    release_id: str
    environment_revision: int


@dataclass(slots=True)
class RollbackProgressState:
    target_release_id: str | None
    source_deployment_id: str | None
    current_db_rev: str | None = None
    target_db_rev: str | None = None


@dataclass(frozen=True, slots=True)
class RollbackTargetContext:
    row: Any
    binding: EnvironmentBinding
    target: Any
    observed: Any
    now: Any
    runtime: Any
    current_release: ReleaseManifest
    target_release: ReleaseManifest
    target_release_id: str
    source_deployment_id: str | None
    current_db_rev: str | None
    target_db_rev: str | None
    needs_risk_ack: bool
    risk_summary: str | None
    suggested_params: dict[str, str]
    suggested_cfg_id: str | None


def select_safe_rollback_target(
    connection,
    project_id: str,
    binding_id: str,
) -> SafeRollbackTarget | None:
    """筛选最近一次可安全回滚的历史成功部署，排除当前故障版本、已撤销或无效 Release 和非成功部署。"""
    from modules.delivery.cancel_application import cancellation_status
    from modules.delivery.closeout_application import operation_closed

    binding_row = connection.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if binding_row is None:
        return None
    now = connection.scalar(select(func.clock_timestamp()))
    runtime = resolve_environment_runtime(connection, project_id, binding_row, now)
    if runtime.version_status != "confirmed":
        return None
    current_release_id = (
        runtime.effective_release_id
        or runtime.confirmed_release_id
        or binding_row["confirmed_release_id"]
    )
    if not current_release_id:
        return None

    revs = environment_revisions.c
    rows = connection.execute(
        select(revs.operation_id, revs.plan_id, revs.environment_revision)
        .where(revs.binding_id == binding_id)
        .order_by(revs.environment_revision.desc())
        .limit(64)
    ).all()
    for rev in rows:
        try:
            plan = read_object(connection, project_id, "plan", rev.plan_id).value
        except TaskBoundaryError:
            continue
        if plan.project_id != project_id or plan.binding.binding_id != binding_id:
            continue
        if plan.release_id == current_release_id:
            continue
        if operation_closed(connection, rev.operation_id) or cancellation_status(connection, rev.operation_id):
            continue
        if not check_release_validity(connection, project_id, plan.release_id).valid:
            continue
        results = step_results(connection, rev.operation_id)
        if not plan.steps or not all(
            step.step_id in results and results[step.step_id].status == "succeeded"
            for step in plan.steps
        ):
            continue
        return SafeRollbackTarget(
            deployment_id=rev.operation_id,
            plan_id=rev.plan_id,
            release_id=plan.release_id,
            environment_revision=int(rev.environment_revision),
        )
    return None


def _resolve_historical_deployment(db, project_id: str, binding_id: str, deployment_id: str):
    revs = environment_revisions.c
    rev = db.execute(
        select(revs.operation_id, revs.plan_id, revs.environment_revision)
        .where(
            revs.binding_id == binding_id,
            or_(revs.operation_id == deployment_id, revs.plan_id == deployment_id),
        )
        .order_by(revs.environment_revision.desc())
        .limit(1)
    ).one_or_none()
    if rev is None:
        raise TaskBoundaryError("rollback_deployment_not_found", status_code=404)
    hist_plan = read_object(db, project_id, "plan", rev.plan_id).value
    if hist_plan.binding.binding_id != binding_id or hist_plan.project_id != project_id:
        raise TaskBoundaryError("rollback_deployment_not_found", status_code=404)
    results = step_results(db, rev.operation_id)
    if not all(step.step_id in results and results[step.step_id].status == "succeeded" for step in hist_plan.steps):
        raise TaskBoundaryError("rollback_deployment_not_succeeded", status_code=409)
    health_res = results.get("health_verify")
    hist_db_rev = (
        health_res.state.database_revision
        if health_res is not None
        else (hist_plan.step_inputs.get("health_verify") or {}).get("database_revision")
    )
    return rev.operation_id, hist_plan, hist_db_rev


def _latest_successful_deployment_for_release(db, project_id: str, binding_id: str, release_id: str):
    revs = environment_revisions.c
    rows = db.execute(
        select(revs.operation_id, revs.plan_id)
        .where(revs.binding_id == binding_id)
        .order_by(revs.environment_revision.desc())
        .limit(64)
    ).all()
    for rev in rows:
        plan = read_object(db, project_id, "plan", rev.plan_id).value
        if plan.release_id != release_id:
            continue
        results = step_results(db, rev.operation_id)
        if all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
            health_res = results.get("health_verify")
            db_rev = (
                health_res.state.database_revision
                if health_res is not None
                else (plan.step_inputs.get("health_verify") or {}).get("database_revision")
            )
            return rev.operation_id, plan, db_rev
    return None, None, None


def _evaluate_database_compatibility(
    current_release,
    target_release,
    current_db_rev: str | None,
    historical_target_db_rev: str | None,
) -> tuple[bool, str | None, str | None]:
    """核对线上数据库版本与目标 Release 迁移链的关系。"""
    current_chain = _release_migrations(current_release)
    target_chain = _release_migrations(target_release)
    has_any_migrations = bool(
        current_chain
        or target_chain
        or current_release.definition.has_migrations
        or target_release.definition.has_migrations
    )
    target_db_rev = target_chain[-1].revision if target_chain else historical_target_db_rev

    if not has_any_migrations and current_db_rev is None:
        return False, None, None
    if has_any_migrations and current_db_rev is None:
        raise TaskBoundaryError("rollback_database_revision_unverified", status_code=409)

    current_revs = [item.revision for item in current_chain]
    target_revs = [item.revision for item in target_chain]

    if target_chain:
        if current_db_rev in target_revs:
            pos = target_revs.index(current_db_rev)
            if pos == len(target_revs) - 1:
                return False, target_db_rev, None
            raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)
        if current_chain and current_db_rev in current_revs:
            live_prefix = current_chain[: current_revs.index(current_db_rev) + 1]
            if len(target_chain) < len(live_prefix) and live_prefix[: len(target_chain)] == target_chain:
                summary = (
                    f"当前线上数据库迁移版本为 {current_db_rev}，领先于目标版本 {target_db_rev}。"
                    "应用版本回滚不会修改或回退业务数据库，旧版代码连接当前数据库结构可能存在不兼容风险；"
                    "如需还原业务数据，请使用环境的数据恢复入口。"
                )
                return True, target_db_rev, summary
        raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)

    if target_release.definition.has_migrations:
        if target_db_rev is None:
            raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)
        if target_db_rev == current_db_rev:
            return False, target_db_rev, None
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本对应数据库版本为 {target_db_rev}。"
            "应用版本回滚不会修改或回退业务数据库，如需还原业务数据请走数据恢复入口。"
        )
        return True, target_db_rev, summary

    if current_db_rev is not None:
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本不包含数据库迁移。"
            "应用版本回滚不会修改或回退业务数据库，如需还原业务数据请走数据恢复入口。"
        )
        return True, None, summary
    return False, None, None


def _normalize_requested_parameters(raw: Mapping[str, object] | None) -> dict[str, str]:
    if not raw:
        return {}
    normalized: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(value, bool):
            normalized[key] = "true" if value else "false"
        elif isinstance(value, (int, float)):
            normalized[key] = str(value)
        elif isinstance(value, str):
            normalized[key] = value
        else:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
    return normalized


def _normalize_requested_config_files(
    raw: Mapping[str, str | EnvironmentConfigFileRef] | None,
    available_files: Mapping[str, object],
) -> dict[str, EnvironmentConfigFileRef]:
    if not raw:
        return {}
    normalized: dict[str, EnvironmentConfigFileRef] = {}
    for slot_name, value in raw.items():
        if isinstance(value, EnvironmentConfigFileRef):
            normalized[slot_name] = value
        elif isinstance(value, str):
            found = available_files.get(value)
            if found is not None:
                normalized[slot_name] = EnvironmentConfigFileRef(
                    file_version_id=found.file_version_id,
                    content_sha256=found.content_sha256,
                )
            else:
                normalized[slot_name] = EnvironmentConfigFileRef(
                    file_version_id=value,
                    content_sha256=_INVALID_SHA256,
                )
        else:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
    return normalized


def _extract_suggested_parameters(target_release, hist_plan) -> dict[str, str]:
    """仅提取历史部署中的合法普通参数作为建议值，不提取或恢复旧密钥。"""
    if hist_plan is None:
        return {}
    contract = target_release.runtime.parameter_contract
    hist_params = hist_plan.configuration.configuration.parameters
    suggested: dict[str, str] = {}
    for name in sorted(contract):
        if name not in hist_params:
            continue
        val = hist_params[name]
        if _parameter_error(contract[name], val) is None:
            suggested[name] = val
    return suggested


def _merge_suggested_parameters(
    target_release,
    requested_params: dict[str, str],
    suggested_params: dict[str, str],
    adopted_cfg,
    live_cfg,
) -> dict[str, str]:
    """历史普通参数仅在用户未传且当前已采用或线上无合法值时填入。"""
    merged = dict(requested_params)
    contract = target_release.runtime.parameter_contract
    for name, suggested_val in suggested_params.items():
        if name in merged:
            continue
        slot = contract[name]
        if adopted_cfg is not None and name in adopted_cfg.configuration.parameters:
            if _parameter_error(slot, adopted_cfg.configuration.parameters[name]) is None:
                continue
        if live_cfg is not None and name in live_cfg.configuration.parameters:
            if _parameter_error(slot, live_cfg.configuration.parameters[name]) is None:
                continue
        merged[name] = suggested_val
    return merged


def validate_rollback_target(
    db,
    project_id: str,
    binding_id: str,
    request: CreateRollbackPlanRequest,
    progress: RollbackProgressState,
) -> RollbackTargetContext:
    """锁定环境绑定并校验目标节点、运行态、历史部署及数据库迁移兼容性。"""
    row, binding = lock_binding(db, project_id, binding_id)
    if request.incident_id is not None:
        incident = require_hook("operations.read_incident")(db, project_id, request.incident_id)
        if incident.binding_id != binding_id:
            raise TaskBoundaryError("rollback_incident_mismatch", status_code=409)
    if target_reconciliation_pending(db, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending", status_code=409)
    target, observed, now = fresh_target(db, binding)
    if require_hook("maintenance.environment_operation_conflict")(
        db, binding_id, active_deployment_operation_id=row["active_operation_id"], now=now,
    ) is not None:
        raise TaskBoundaryError("environment_execution_pending", status_code=409)

    runtime = resolve_environment_runtime(db, project_id, row, now)
    require_live_source_ready(runtime)
    if runtime.version_status == "uninitialized":
        raise TaskBoundaryError("rollback_environment_not_deployed", status_code=409)
    if runtime.version_status != "confirmed" or not runtime.effective_release_id:
        raise TaskBoundaryError("rollback_environment_state_unverified", status_code=409)

    current_release = read_object(db, project_id, "release", runtime.effective_release_id).value
    progress.current_db_rev = observed.state.database_revision

    if request.target_deployment_id is not None:
        source_deployment_id, hist_plan, hist_db_rev = _resolve_historical_deployment(
            db, project_id, binding_id, request.target_deployment_id,
        )
        progress.source_deployment_id = source_deployment_id
        if request.target_release_id is not None and request.target_release_id != hist_plan.release_id:
            raise TaskBoundaryError("rollback_target_mismatch", status_code=422)
        target_release_id = hist_plan.release_id
        progress.target_release_id = target_release_id
    else:
        assert progress.target_release_id is not None
        target_release_id = progress.target_release_id
        source_deployment_id, hist_plan, hist_db_rev = _latest_successful_deployment_for_release(
            db, project_id, binding_id, target_release_id,
        )
        progress.source_deployment_id = source_deployment_id

    target_release = read_object(db, project_id, "release", target_release_id).value
    require_release_valid(db, project_id, target_release_id)
    needs_risk_ack, target_db_rev, risk_summary = _evaluate_database_compatibility(
        current_release, target_release, progress.current_db_rev, hist_db_rev,
    )
    progress.target_db_rev = target_db_rev
    return RollbackTargetContext(
        row=row,
        binding=binding,
        target=target,
        observed=observed,
        now=now,
        runtime=runtime,
        current_release=current_release,
        target_release=target_release,
        target_release_id=target_release_id,
        source_deployment_id=source_deployment_id,
        current_db_rev=progress.current_db_rev,
        target_db_rev=target_db_rev,
        needs_risk_ack=needs_risk_ack,
        risk_summary=risk_summary,
        suggested_params=_extract_suggested_parameters(target_release, hist_plan),
        suggested_cfg_id=hist_plan.configuration.configuration.config_revision_id if hist_plan is not None else None,
    )


def analyze_rollback_configuration(
    db,
    project_id: str,
    binding_id: str,
    request: CreateRollbackPlanRequest,
    ctx: RollbackTargetContext,
) -> tuple[EnvironmentConfigRevision | None, CompatibilityAnalysis, ResourceVector | None]:
    """核对回滚目标 Release 的参数、密钥、配置文件与资源配额。"""
    if request.config_revision_id is not None:
        adopted_cfg = read_object(db, project_id, "configuration", request.config_revision_id).value
        if adopted_cfg.binding_id != binding_id:
            raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    else:
        adopted_cfg = adopted_binding_config(
            db, project_id, binding_id, int(ctx.row["config_revision"]),
            config_revision_id=ctx.row["adopted_config_revision_id"],
        )
    live_cfg = live_binding_config(db, project_id, ctx.runtime.effective_config_revision_id)
    adopted_manifest = resolve_manifest_for_config(
        db, project_id, adopted_cfg,
        target_manifest=ctx.target_release,
        live_release_id=ctx.runtime.effective_release_id,
        live_config_id=ctx.runtime.effective_config_revision_id,
    )
    hub_secrets = active_binding_secrets(db, project_id, binding_id)
    hub_config_files = binding_config_files(db, project_id, binding_id)
    effective_req_params = _merge_suggested_parameters(
        ctx.target_release,
        _normalize_requested_parameters(request.parameters),
        ctx.suggested_params,
        adopted_cfg,
        live_cfg,
    )
    analysis = analyze_config_compatibility(
        ctx.target_release,
        adopted_cfg,
        hub_secrets,
        hub_config_files,
        live_config=live_cfg,
        adopted_manifest=adopted_manifest,
        live_manifest=ctx.current_release,
        requested_parameters=effective_req_params,
        requested_secret_refs=request.secret_refs,
        requested_config_files=_normalize_requested_config_files(request.config_files, hub_config_files),
        clear_config_files=request.clear_config_files,
    )
    resources = request.resources or deployment_resources(db, project_id, adopted_cfg or live_cfg)
    return adopted_cfg, analysis, resources
