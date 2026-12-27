"""环境与宿主机等待者的提交后两阶段精准唤醒。

阶段 1 在无锁只读短事务内筛选活跃等待的交付与故障，避免在环境绑定或资源池行锁内做重校验；
阶段 2 仅在存在待唤醒候选时开启极短写事务，复核当前状态后入队并去重。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, func, or_, select

from database.commands import commands
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.common.outcomes import make_bounded_dedupe_key
from modules.delivery.deployment_store import (
    approval_delivery_id,
    binding_installation_id,
    binding_target_id,
    plan_binding_id,
    plan_release_id,
    read_object,
)
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    delivery_targets as delivery_targets_table,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
)
from modules.delivery.target_facts import read_target, target_reconciliation_pending
from modules.maintenance.conflicts import environment_operation_conflict
from modules.operations.monitoring_activation import resolve_monitoring_policy
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import deployment_monitoring_observations, incidents
from modules.projects.deliveries import delivery_targets
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.releases.validity import check_release_validity
from modules.workflow.tables import autopilot_jobs

WakeTriggerKind = Literal[
    "observation",
    "host_capacity_released",
    "config_updated",
    "emergency_handed_back",
    "restore_finished",
    "executor_reconciled",
    "deployment_cancelled",
    "deployment_stopped",
    "backup_finished",
    "restart_finished",
]

_VALID_WAKE_TRIGGER_KINDS = frozenset({
    "observation",
    "host_capacity_released",
    "config_updated",
    "emergency_handed_back",
    "restore_finished",
    "executor_reconciled",
    "deployment_cancelled",
    "deployment_stopped",
    "backup_finished",
    "restart_finished",
})


@dataclass(frozen=True, slots=True)
class EnvironmentWakeRequest:
    project_id: str
    binding_id: str
    trigger_kind: WakeTriggerKind
    trigger_id: str
    wake_deliveries: bool = True
    wake_incidents: bool = True


@dataclass(frozen=True, slots=True)
class HostCapacityWakeRequest:
    host_id: str
    trigger_id: str


WakeRequest = EnvironmentWakeRequest | HostCapacityWakeRequest


@dataclass(frozen=True, slots=True)
class _DeliveryWakeCandidate:
    delivery_id: str
    release_id: str
    source_command_id: str


@dataclass(frozen=True, slots=True)
class _IncidentWakeCandidate:
    incident_id: str


def _validate_trigger_kind(trigger_kind: WakeTriggerKind) -> WakeTriggerKind:
    if trigger_kind not in _VALID_WAKE_TRIGGER_KINDS:
        raise ValueError("wake_trigger_kind_invalid")
    return trigger_kind


def _resolve_delivery_release_id(db, project_id: str, row) -> str | None:
    if row["release_id"] is not None:
        return row["release_id"]
    found = db.scalar(
        select(releases.c.release_id)
        .where(
            releases.c.project_id == project_id,
            releases.c.delivery_id == row["delivery_id"],
            releases.c.revoked_at.is_(None),
        )
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
        .limit(1)
    )
    if found is not None:
        return found
    if row["task_id"] is not None:
        return db.scalar(
            select(releases.c.release_id)
            .where(
                releases.c.project_id == project_id,
                releases.c.task_id == row["task_id"],
                releases.c.revoked_at.is_(None),
            )
            .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
            .limit(1)
        )
    return None


def _has_open_config_todo(db, project_id: str, delivery_id: str, binding_id: str, release_id: str) -> bool:
    t = delivery_config_todos.c
    found = db.scalar(
        select(t.todo_id)
        .where(
            t.project_id == project_id,
            t.binding_id == binding_id,
            t.release_id == release_id,
            t.state == "open",
            or_(t.delivery_id == delivery_id, t.delivery_id.is_(None)),
        )
        .limit(1)
    )
    return found is not None


def _has_attempted_deployment_for_binding(
    db, project_id: str, delivery_id: str, binding_id: str, release_id: str,
) -> bool:
    """若该交付在当前环境已进入过审批执行（无论曾成功、取消、关闭或失败），都不再自动重放。"""
    plans, approvals = deployment_plans.c, deployment_approvals.c
    found = db.scalar(
        select(approvals.plan_id)
        .join(deployment_plans, plans.plan_id == approvals.plan_id)
        .where(
            plans.project_id == project_id,
            plan_binding_id() == binding_id,
            plan_release_id() == release_id,
            or_(
                plans.delivery_id == delivery_id,
                approval_delivery_id() == delivery_id,
            ),
        )
        .limit(1)
    )
    return found is not None


def _has_current_pending_plan(
    db,
    project_id: str,
    binding_row,
    target_reg,
    delivery_id: str,
    release_id: str,
    now: datetime,
) -> bool:
    """若该交付在当前环境修订、配置和执行器代次下已有未过期的待审批计划，则无需重复唤醒。"""
    plans, approvals = deployment_plans.c, deployment_approvals.c
    plan_ids = db.scalars(
        select(plans.plan_id)
        .outerjoin(deployment_approvals, approvals.plan_id == plans.plan_id)
        .where(
            plans.project_id == project_id,
            approvals.plan_id.is_(None),
            plans.delivery_id == delivery_id,
            plan_binding_id() == binding_row["binding_id"],
            plan_release_id() == release_id,
        )
        .order_by(plans.created_at.desc(), plans.plan_id.desc())
        .limit(4)
    ).all()
    for plan_id in plan_ids:
        try:
            plan = read_object(db, project_id, "plan", plan_id).value
        except TaskBoundaryError:
            continue
        if (
            plan.expected_state.environment_revision == binding_row["environment_revision"]
            and plan.configuration.revision == binding_row["config_revision"]
            and plan.start_before > now
            and (
                target_reg is None
                or (
                    plan.executor_instance == target_reg.executor_instance
                    and plan.generation == target_reg.generation
                )
            )
        ):
            return True
    return False


def _valid_source_command_id(db, project_id: str, command_id: str | None) -> str | None:
    if not command_id:
        return None
    return db.scalar(
        select(commands.c.command_id).where(
            commands.c.command_id == command_id,
            commands.c.project_id == project_id,
            commands.c.status_code >= 200,
            commands.c.status_code < 300,
        )
    )


def _query_waiting_deliveries(db, project_id: str, binding_id: str):
    """只查询当前处于外部等待或首轮监测未闭环的活跃交付，跳过已删除、已取消及历史完成记录。"""
    d, t = project_deliveries.c, tasks.c
    aj = autopilot_jobs.c
    aj_latest = autopilot_jobs.alias("aj_latest").c
    mon = deployment_monitoring_observations.c

    aj_subject_match = or_(
        and_(aj.subject_kind == "delivery", aj.subject_id == d.delivery_id),
        and_(d.release_id.is_not(None), aj.subject_kind == "release", aj.subject_id == d.release_id),
    )
    aj_latest_subject_match = or_(
        and_(aj_latest.subject_kind == "delivery", aj_latest.subject_id == d.delivery_id),
        and_(
            d.release_id.is_not(None),
            aj_latest.subject_kind == "release",
            aj_latest.subject_id == d.release_id,
        ),
    )
    has_waiting_job = (
        select(aj.workflow_id)
        .where(
            aj.project_id == project_id,
            aj.action == "release.prepare_deployments",
            aj.state == "waiting_external",
            aj_subject_match,
        )
        .exists()
    )
    latest_prepare_state = (
        select(aj_latest.state)
        .where(
            aj_latest.project_id == project_id,
            aj_latest.action == "release.prepare_deployments",
            aj_latest_subject_match,
        )
        .order_by(
            aj_latest.created_at.desc(),
            aj_latest.finished_at.desc().nulls_first(),
            aj_latest.workflow_id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    has_pending_monitoring = (
        select(mon.operation_id)
        .where(
            mon.project_id == project_id,
            mon.status == "pending_first_sample",
            or_(
                mon.delivery_id == d.delivery_id,
                and_(d.release_id.is_not(None), mon.release_id == d.release_id),
            ),
        )
        .exists()
    )
    task_active = or_(
        d.task_id.is_(None),
        and_(
            t.task_id.is_not(None),
            t.deleted_at.is_(None),
            t.cancel_requested_at.is_(None),
            t.state.notin_(("cancelled", "failed")),
        ),
    )
    return db.execute(
        select(d.delivery_id, d.task_id, d.command_id, d.release_id, d.binding_ids)
        .select_from(project_deliveries.outerjoin(tasks, t.task_id == d.task_id))
        .where(
            d.project_id == project_id,
            d.binding_ids.contains([binding_id]),
            task_active,
            or_(
                and_(has_waiting_job, latest_prepare_state == "waiting_external"),
                has_pending_monitoring,
            ),
        )
        .order_by(d.created_at.desc(), d.delivery_id.desc())
        .limit(64)
    ).mappings().all()


def _collect_delivery_candidates(
    db,
    project_id: str,
    binding_id: str,
    *,
    trigger_kind: WakeTriggerKind,
    now: datetime,
) -> tuple[_DeliveryWakeCandidate, ...]:
    from modules.orchestration.delivery_handlers import (
        environment_release_gate as _environment_release_gate,
        has_approved_unstarted_plan as _has_approved_unstarted_plan,
    )

    target_row = db.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if target_row is None or target_row["active_operation_id"] is not None:
        return ()
    if environment_operation_conflict(db, binding_id, now=now) is not None:
        return ()
    installation_id = target_row["installation_id"]
    if target_reconciliation_pending(db, installation_id):
        return ()
    try:
        target_reg = read_target(db, project_id, target_row["target_id"], installation_id)
    except TaskBoundaryError:
        target_reg = None

    delivery_rows = _query_waiting_deliveries(db, project_id, binding_id)
    if not delivery_rows:
        return ()

    candidates: list[_DeliveryWakeCandidate] = []
    is_heartbeat = trigger_kind == "observation"
    for row in delivery_rows:
        delivery_id = row["delivery_id"]
        release_id = _resolve_delivery_release_id(db, project_id, row)
        if release_id is None:
            continue
        targets = delivery_targets(
            db, task_id=row["task_id"], delivery_id=delivery_id, release_id=release_id,
        )
        if binding_id not in targets:
            continue
        if not check_release_validity(db, project_id, release_id).valid:
            continue

        monitoring_policy = resolve_monitoring_policy(
            db, project_id, delivery_id=delivery_id, release_id=release_id, binding_id=binding_id,
        )
        passed_here, hold_here = _environment_release_gate(
            db, project_id, target_row, release_id, monitoring_policy=monitoring_policy,
        )
        if passed_here or hold_here is not None:
            continue
        if _has_attempted_deployment_for_binding(db, project_id, delivery_id, binding_id, release_id):
            continue
        if _has_approved_unstarted_plan(db, project_id, target_row, release_id, now):
            continue
        if is_heartbeat and _has_current_pending_plan(
            db, project_id, target_row, target_reg, delivery_id, release_id, now,
        ):
            continue

        idx = targets.index(binding_id)
        if idx > 0:
            prev_ids = targets[:idx]
            prev_rows = {
                item["binding_id"]: item
                for item in db.execute(
                    select(environment_bindings).where(
                        environment_bindings.c.project_id == project_id,
                        environment_bindings.c.binding_id.in_(prev_ids),
                    )
                ).mappings().all()
            }
            predecessors_ready = True
            for prev_id in prev_ids:
                prev_row = prev_rows.get(prev_id)
                if prev_row is None:
                    predecessors_ready = False
                    break
                prev_passed, _ = _environment_release_gate(
                    db, project_id, prev_row, release_id, monitoring_policy=monitoring_policy,
                )
                if not prev_passed:
                    predecessors_ready = False
                    break
            if not predecessors_ready:
                continue

        if _has_open_config_todo(db, project_id, delivery_id, binding_id, release_id):
            continue
        source_cmd = _valid_source_command_id(db, project_id, row["command_id"])
        if source_cmd is None:
            continue
        candidates.append(
            _DeliveryWakeCandidate(
                delivery_id=delivery_id,
                release_id=release_id,
                source_command_id=source_cmd,
            )
        )
    return tuple(candidates)


def _should_wake_incident(
    rem_status: str | None,
    pending_todo_kind: str | None,
    stop_reason: str | None,
    trigger_kind: WakeTriggerKind,
) -> bool:
    if rem_status is None or rem_status in {"stopped", "recovered"}:
        return False
    if rem_status == "waiting_observation":
        if pending_todo_kind == "monitoring_disconnected":
            return True
        if pending_todo_kind == "environment_busy":
            return trigger_kind != "observation"
        if pending_todo_kind == "waiting_host_capacity":
            return trigger_kind == "host_capacity_released"
        return False
    if rem_status == "waiting_human":
        if trigger_kind == "config_updated":
            return (
                pending_todo_kind == "deployment_configuration_required"
                or stop_reason == "deployment_configuration_required"
            )
        if trigger_kind == "emergency_handed_back":
            return (
                stop_reason == "emergency_maintenance_active"
                or pending_todo_kind == "manual_intervention_required"
            )
        if trigger_kind == "restore_finished":
            return stop_reason == "restore_result_unknown"
        return False
    if rem_status in {"active", "waiting_action", "running"}:
        if trigger_kind == "observation":
            return pending_todo_kind == "monitoring_disconnected"
        return True
    return False


def _collect_incident_candidates(
    db,
    project_id: str,
    binding_id: str,
    *,
    trigger_kind: WakeTriggerKind,
) -> tuple[_IncidentWakeCandidate, ...]:
    inc, rem = incidents.c, incident_remediation_states.c
    rows = db.execute(
        select(
            inc.incident_id,
            rem.status.label("rem_status"),
            rem.pending_todo_kind,
            rem.stop_reason,
        )
        .select_from(incidents.join(incident_remediation_states, rem.incident_id == inc.incident_id))
        .where(
            inc.project_id == project_id,
            inc.binding_id == binding_id,
            inc.status.in_(("investigating", "observing")),
            rem.status.in_(("waiting_observation", "waiting_human", "waiting_action", "active", "running")),
        )
        .order_by(inc.opened_at.asc(), inc.incident_id.asc())
        .limit(32)
    ).mappings().all()

    candidates: list[_IncidentWakeCandidate] = []
    for row in rows:
        if _should_wake_incident(
            row["rem_status"], row["pending_todo_kind"], row["stop_reason"], trigger_kind,
        ):
            candidates.append(_IncidentWakeCandidate(incident_id=row["incident_id"]))
    return tuple(candidates)


def _enqueue_environment_candidates_in_uow(
    uow: UnitOfWork,
    project_id: str,
    binding_id: str,
    *,
    trigger_kind: WakeTriggerKind,
    trigger_id: str,
    client,
    delivery_candidates: Sequence[_DeliveryWakeCandidate],
    incident_candidates: Sequence[_IncidentWakeCandidate],
    now: datetime,
) -> int:
    db = uow.connection
    woken = 0
    autopilot_trigger_kind = f"wake_{trigger_kind}"

    if delivery_candidates:
        eb = environment_bindings.c
        binding_row = db.execute(
            select(eb.active_operation_id, eb.installation_id).where(
                eb.project_id == project_id,
                eb.binding_id == binding_id,
            )
        ).mappings().one_or_none()
        env_clear = (
            binding_row is not None
            and binding_row["active_operation_id"] is None
            and environment_operation_conflict(db, binding_id, now=now) is None
            and not target_reconciliation_pending(db, binding_row["installation_id"])
        )
        if env_clear:
            for candidate in delivery_candidates:
                dedupe_key = make_bounded_dedupe_key(
                    "wake-env", candidate.delivery_id, binding_id, trigger_kind, trigger_id,
                )
                enqueue_delivery_advance(
                    uow,
                    client,
                    action="release.prepare_deployments",
                    delivery_id=candidate.delivery_id,
                    release_id=candidate.release_id,
                    project_id=project_id,
                    source_command_id=candidate.source_command_id,
                    dedupe_key=dedupe_key,
                    trigger_kind=autopilot_trigger_kind,
                    related_object_kind="environment",
                    related_object_id=binding_id,
                )
                woken += 1

    if incident_candidates:
        from modules.operations.remediation import enqueue_auto_remediation

        for candidate in incident_candidates:
            dedupe_key = make_bounded_dedupe_key("wake-inc", candidate.incident_id, trigger_kind, trigger_id)
            wf_id = enqueue_auto_remediation(
                db,
                client=client,
                project_id=project_id,
                incident_id=candidate.incident_id,
                trigger_key=f"{trigger_kind}-{trigger_id}",
                command_id=None,
                now=now,
                dedupe_key=dedupe_key,
                trigger_kind=autopilot_trigger_kind,
                related_object_kind="environment",
                related_object_id=binding_id,
            )
            if wf_id is not None:
                woken += 1
    return woken


def wake_environment_waiters(
    engine,
    project_id: str,
    binding_id: str,
    *,
    trigger_kind: WakeTriggerKind,
    trigger_id: str,
    client,
    wake_deliveries: bool = True,
    wake_incidents: bool = True,
) -> int:
    """在主事务提交后分两阶段唤醒环境等待者：无锁只读筛选候选，非空时再开极短写事务入队。"""
    if client is None:
        return 0
    _validate_trigger_kind(trigger_kind)

    with engine.connect() as db:
        now = db.scalar(select(func.clock_timestamp()))
        delivery_candidates = (
            _collect_delivery_candidates(db, project_id, binding_id, trigger_kind=trigger_kind, now=now)
            if wake_deliveries
            else ()
        )
        incident_candidates = (
            _collect_incident_candidates(db, project_id, binding_id, trigger_kind=trigger_kind)
            if wake_incidents
            else ()
        )

    if not delivery_candidates and not incident_candidates:
        return 0

    with UnitOfWork(engine) as uow:
        now_write = uow.connection.scalar(select(func.clock_timestamp()))
        return _enqueue_environment_candidates_in_uow(
            uow,
            project_id,
            binding_id,
            trigger_kind=trigger_kind,
            trigger_id=trigger_id,
            client=client,
            delivery_candidates=delivery_candidates,
            incident_candidates=incident_candidates,
            now=now_write,
        )


def wake_host_capacity_waiters(
    engine,
    host_id: str,
    *,
    trigger_id: str,
    client,
) -> int:
    """在主事务提交后根据物理宿主机找出关联环境，分两阶段唤醒因容量或环境占用等待的交付和事故。"""
    if client is None or not host_id:
        return 0

    trigger_kind: WakeTriggerKind = "host_capacity_released"
    pending_by_binding: list[
        tuple[str, str, tuple[_DeliveryWakeCandidate, ...], tuple[_IncidentWakeCandidate, ...]]
    ] = []

    with engine.connect() as db:
        dt, eb = delivery_targets_table.c, environment_bindings.c
        binding_pairs = db.execute(
            select(eb.project_id, eb.binding_id)
            .select_from(
                environment_bindings.join(
                    delivery_targets_table,
                    (dt.project_id == eb.project_id)
                    & (dt.target_id == binding_target_id())
                    & (dt.installation_id == binding_installation_id()),
                )
            )
            .where(dt.physical_host_id == host_id)
            .order_by(eb.project_id.asc(), eb.binding_id.asc())
            .distinct()
        ).all()
        if not binding_pairs:
            return 0
        now = db.scalar(select(func.clock_timestamp()))
        for project_id, binding_id in binding_pairs:
            delivery_candidates = _collect_delivery_candidates(
                db, project_id, binding_id, trigger_kind=trigger_kind, now=now,
            )
            incident_candidates = _collect_incident_candidates(
                db, project_id, binding_id, trigger_kind=trigger_kind,
            )
            if delivery_candidates or incident_candidates:
                pending_by_binding.append((project_id, binding_id, delivery_candidates, incident_candidates))

    if not pending_by_binding:
        return 0

    woken = 0
    with UnitOfWork(engine) as uow:
        now_write = uow.connection.scalar(select(func.clock_timestamp()))
        for project_id, binding_id, delivery_candidates, incident_candidates in pending_by_binding:
            woken += _enqueue_environment_candidates_in_uow(
                uow,
                project_id,
                binding_id,
                trigger_kind=trigger_kind,
                trigger_id=trigger_id,
                client=client,
                delivery_candidates=delivery_candidates,
                incident_candidates=incident_candidates,
                now=now_write,
            )
    return woken


def run_post_commit_wakes(engine, wakes: Sequence[WakeRequest], *, client) -> int:
    """在外层主写事务提交释放行锁后，依次执行已登记的唤醒请求。"""
    if client is None or not wakes:
        return 0
    total = 0
    for request in wakes:
        if isinstance(request, EnvironmentWakeRequest):
            total += wake_environment_waiters(
                engine,
                request.project_id,
                request.binding_id,
                trigger_kind=request.trigger_kind,
                trigger_id=request.trigger_id,
                client=client,
                wake_deliveries=request.wake_deliveries,
                wake_incidents=request.wake_incidents,
            )
        elif isinstance(request, HostCapacityWakeRequest):
            total += wake_host_capacity_waiters(
                engine,
                request.host_id,
                trigger_id=request.trigger_id,
                client=client,
            )
    return total
