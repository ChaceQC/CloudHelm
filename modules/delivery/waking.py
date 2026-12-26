"""环境与宿主机等待者的事务内精准唤醒，按环境或宿主机范围触发续跑并去重。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import func, or_, select
from sqlalchemy.engine import Connection

from database.commands import commands
from database.uow import require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.delivery.autopilot import enqueue_delivery_advance, make_bounded_dedupe_key
from modules.delivery.deployment_store import read_object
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
from modules.operations.tables import incidents
from modules.projects.deliveries import delivery_targets
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.releases.validity import check_release_validity
from packages.contracts.deployments.records import EnvironmentBinding


def _connection_and_uow(uow):
    if isinstance(uow, Connection):
        db = uow
        uow_proxy = SimpleNamespace(connection=db)
    else:
        db = uow.connection
        uow_proxy = uow
    require_transaction(db)
    return db, uow_proxy


def _delivery_task_stopped(db, task_id: str | None) -> bool:
    if task_id is None:
        return False
    row = db.execute(
        select(tasks.c.state, tasks.c.deleted_at, tasks.c.cancel_requested_at).where(
            tasks.c.task_id == task_id,
        )
    ).one_or_none()
    if row is None:
        return True
    return (
        row.deleted_at is not None
        or row.cancel_requested_at is not None
        or row.state in {"cancelled", "failed"}
    )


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
            plans.value_json["binding"]["binding_id"].astext == binding_id,
            plans.value_json["release_id"].astext == release_id,
            or_(
                plans.delivery_id == delivery_id,
                approvals.value_json["delivery_id"].astext == delivery_id,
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
            plans.value_json["binding"]["binding_id"].astext == binding_row["binding_id"],
            plans.value_json["release_id"].astext == release_id,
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
    found = db.scalar(
        select(commands.c.command_id).where(
            commands.c.command_id == command_id,
            commands.c.project_id == project_id,
            commands.c.status_code >= 200,
            commands.c.status_code < 300,
        )
    )
    return found


def _wake_deliveries_for_binding(
    uow_proxy,
    db,
    project_id: str,
    binding_id: str,
    trigger_id: str,
    *,
    client,
    now: datetime,
) -> int:
    from modules.delivery.autopilot_handlers import _environment_release_gate, _has_approved_unstarted_plan

    target_row = db.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if target_row is None or target_row["active_operation_id"] is not None:
        return 0
    if environment_operation_conflict(db, binding_id, now=now) is not None:
        return 0
    target_binding = EnvironmentBinding.model_validate(target_row["value_json"])
    if target_reconciliation_pending(db, target_binding.installation_id):
        return 0
    try:
        target_reg = read_target(db, project_id, target_binding.target_id, target_binding.installation_id)
    except TaskBoundaryError:
        target_reg = None

    d = project_deliveries.c
    delivery_rows = db.execute(
        select(d.delivery_id, d.task_id, d.command_id, d.release_id, d.binding_ids)
        .where(
            d.project_id == project_id,
            d.binding_ids.contains([binding_id]),
        )
        .order_by(d.created_at.desc(), d.delivery_id.desc())
        .limit(64)
    ).mappings().all()
    if not delivery_rows:
        return 0

    woken = 0
    is_heartbeat = trigger_id.startswith("obs-")
    for row in delivery_rows:
        delivery_id = row["delivery_id"]
        if _delivery_task_stopped(db, row["task_id"]):
            continue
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

        dedupe_key = make_bounded_dedupe_key("wake-env", delivery_id, binding_id, trigger_id)
        enqueue_delivery_advance(
            uow_proxy,
            client,
            action="release.prepare_deployments",
            delivery_id=delivery_id,
            release_id=release_id,
            project_id=project_id,
            source_command_id=source_cmd,
            dedupe_key=dedupe_key,
        )
        woken += 1
    return woken


def _should_wake_incident(
    rem_status: str | None,
    pending_todo_kind: str | None,
    stop_reason: str | None,
    trigger_id: str,
) -> bool:
    if rem_status is None or rem_status in {"stopped", "recovered"}:
        return False
    if rem_status == "waiting_observation":
        if pending_todo_kind == "monitoring_disconnected":
            return True
        if pending_todo_kind == "environment_busy":
            return not trigger_id.startswith("obs-")
        if pending_todo_kind == "waiting_host_capacity":
            return trigger_id.startswith("cap-")
        return False
    if rem_status == "waiting_human":
        if trigger_id.startswith("cfg-"):
            return (
                pending_todo_kind == "deployment_configuration_required"
                or stop_reason == "deployment_configuration_required"
            )
        if trigger_id.startswith("emg-"):
            return (
                stop_reason == "emergency_maintenance_active"
                or pending_todo_kind == "manual_intervention_required"
            )
        if trigger_id.startswith("restore-"):
            return stop_reason == "restore_result_unknown"
        return False
    if rem_status in {"active", "waiting_action", "running"}:
        if trigger_id.startswith("obs-"):
            return pending_todo_kind == "monitoring_disconnected"
        return True
    return False


def _wake_incidents_for_binding(
    db,
    project_id: str,
    binding_id: str,
    trigger_id: str,
    *,
    client,
    now: datetime,
) -> int:
    from modules.operations.remediation import enqueue_auto_remediation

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

    woken = 0
    for row in rows:
        if not _should_wake_incident(
            row["rem_status"], row["pending_todo_kind"], row["stop_reason"], trigger_id,
        ):
            continue
        incident_id = row["incident_id"]
        dedupe_key = make_bounded_dedupe_key("wake-inc", incident_id, trigger_id)
        wf_id = enqueue_auto_remediation(
            db,
            client=client,
            project_id=project_id,
            incident_id=incident_id,
            trigger_key=trigger_id,
            command_id=None,
            now=now,
            dedupe_key=dedupe_key,
        )
        if wf_id is not None:
            woken += 1
    return woken


def wake_environment_waiters_in_uow(
    uow,
    project_id: str,
    binding_id: str,
    trigger_id: str,
    *,
    client,
    wake_deliveries: bool = True,
    wake_incidents: bool = True,
) -> int:
    """在当前事务内按环境精准唤醒满足推进条件的交付和活跃故障自动处置。"""
    if client is None:
        return 0
    db, uow_proxy = _connection_and_uow(uow)
    now = db.scalar(select(func.clock_timestamp()))
    woken = 0
    if wake_deliveries:
        woken += _wake_deliveries_for_binding(
            uow_proxy, db, project_id, binding_id, trigger_id, client=client, now=now,
        )
    if wake_incidents:
        woken += _wake_incidents_for_binding(
            db, project_id, binding_id, trigger_id, client=client, now=now,
        )
    return woken


def wake_host_capacity_waiters_in_uow(
    uow,
    host_id: str,
    trigger_id: str,
    *,
    client,
) -> int:
    """在当前事务内根据物理宿主机找出关联环境，逐一唤醒因容量或环境占用等待的交付和事故。"""
    if client is None or not host_id:
        return 0
    db, uow_proxy = _connection_and_uow(uow)
    dt, eb = delivery_targets_table.c, environment_bindings.c
    binding_pairs = db.execute(
        select(eb.project_id, eb.binding_id)
        .select_from(
            environment_bindings.join(
                delivery_targets_table,
                (dt.project_id == eb.project_id)
                & (dt.target_id == eb.value_json["target_id"].astext)
                & (dt.installation_id == eb.value_json["installation_id"].astext),
            )
        )
        .where(dt.physical_host_id == host_id)
        .order_by(eb.project_id.asc(), eb.binding_id.asc())
        .distinct()
    ).all()

    woken = 0
    cap_trigger = f"cap-{trigger_id}"
    for project_id, binding_id in binding_pairs:
        woken += wake_environment_waiters_in_uow(
            uow_proxy,
            project_id,
            binding_id,
            cap_trigger,
            client=client,
        )
    return woken
