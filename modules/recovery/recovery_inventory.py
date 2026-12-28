"""按领域核对离线库，只返回运维需要的标识、版本和状态。"""

from sqlalchemy import func, select

from database.commands import commands
from modules.agent_runtime.billing import model_request_unknown
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.collaboration.engineering_operations import read_engineering_operation_blockers
from modules.tasks.operation_facts import SETTLED, read_operation_facts
from modules.tasks.tables import task_wait_conditions, tasks
from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.builds.runner_tables import build_runner_dispatches
from modules.execution.tables import resource_pools, resource_reservations
from modules.integration.actions_tables import github_actions_operations
from modules.maintenance.tables import (
    environment_backups,
    environment_restarts,
    environment_restores,
)
from modules.operations.tables import notification_outbox
from modules.sync.tables import outbox
from modules.workflow.preflight import (
    EXTERNAL_PROBE_QUEUE,
    NOTIFICATIONS_QUEUE,
    workflow_inventory,
)
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from packages.contracts.workspaces.handoffs import WORKSPACE_HANDOFF_SCHEMA


def _rows(connection, statement):
    return [dict(row) for row in connection.execute(statement).mappings()]


def _operations(connection):
    handoffs = _rows(connection, select(
        workspace_handoffs.c.handoff_id, workspace_handoffs.c.task_id, workspace_handoffs.c.state,
    ).where(workspace_handoffs.c.state != "agent_owned").order_by(workspace_handoffs.c.handoff_id))
    human_owned = {row["handoff_id"] for row in handoffs if row["state"] == "human_owned"}
    pending = []
    for task in connection.execute(select(
        tasks.c.task_id,
        tasks.c.project_id,
        tasks.c.control_revision,
        tasks.c.cancel_requested_at,
    ).order_by(tasks.c.task_id)).mappings():
        # 复用原操作及执行结果的核对逻辑，保留已交给用户的工作区。
        facts = read_operation_facts(connection, task, None, for_cancellation=True)
        engineering = read_engineering_operation_blockers(connection, task["task_id"])
        for fact in (*facts, *engineering):
            ref = fact.operation_ref
            if ref.revision == WORKSPACE_HANDOFF_SCHEMA and ref.object_id in human_owned:
                continue
            if fact.closure not in SETTLED or not fact.effects_recorded or fact.closure_evidence_ref is None:
                pending.append({"task_id": task["task_id"], "operation_id": ref.object_id, "state": fact.closure})
    return handoffs, sorted(pending, key=lambda row: (row["task_id"], row["operation_id"]))


def _agents(connection, workflows):
    session, run, task = agent_sessions.c, agent_runs.c, tasks.c
    sessions = _rows(connection, select(
        session.session_id, session.task_id, session.work_item_id, session.analysis_id, session.incident_id,
        session.state, session.version, task.state.label("task_state"),
        task.control_revision, task.input_validity_revision, run.run_id, run.state.label("run_state"),
        run.workflow_id, run.request_count, (task.ordinary_progress_closed.is_(True) | task.deleted_at.is_not(None)
            | session.deleted_at.is_not(None) | run.cancel_requested_at.is_not(None)).label("closed"),
    ).select_from(agent_sessions.outerjoin(tasks).outerjoin(agent_runs, (run.session_id == session.session_id)
        & run.state.in_(("queued", "running")))).where(
        session.deleted_at.is_(None) | run.run_id.is_not(None),
    ).order_by(session.session_id))
    queued = {item["workflow_id"]: item["business_id"] for item in workflows
              if item["business_kind"] == "agent_run" and item["state"] == "ENQUEUED"}
    unresolved = []
    for row in sessions:
        if row["run_id"] is None and row["state"] not in {"queued", "running"}:
            continue
        if (row["state"] != "queued" or row["run_state"] != "queued"
                or (row["task_id"] and row["task_state"] != "active")
                or row["closed"] or row["request_count"] or queued.get(row["workflow_id"]) != row["run_id"]):
            unresolved.append(row["session_id"])
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    waits = _rows(connection, select(
        condition.wait_condition_id, condition.task_id, wait.session_id, wait.from_run_id,
        wait.operation_id, wait.control_revision, wait.input_validity_revision, wait.continuation_run_id,
    ).select_from(task_wait_conditions.outerjoin(agent_operation_waits)).where(
        condition.state == "waiting",
    ).order_by(condition.wait_condition_id))
    return sessions, waits, unresolved


def inspect_execution(connection, client, installation_id):
    inventory = workflow_inventory(connection, client, installation_id)
    handoffs, operations = _operations(connection)
    workflows = inventory["workflows"]
    sessions, waits, unresolved = _agents(connection, workflows)
    run_workflows = {row["workflow_id"] for row in sessions}
    pool, reservation = resource_pools.c, resource_reservations.c
    binding, target = environment_bindings.c, delivery_targets.c
    dispatch = build_runner_dispatches.c
    auth, preview = preview_authorizations.c, preview_environments.c
    requests = agent_model_requests.c
    actions = github_actions_operations.c
    blockers = {
        "incompatible": inventory["issues"],
        "operations": operations,
        "sessions": unresolved,
        "unmatched_agent_workflows": [item["workflow_id"] for item in workflows
            if item["queue"] == "models" and item["workflow_id"] not in run_workflows],
        "in_flight": [item["workflow_id"] for item in workflows if item["state"] == "PENDING"
                      and item["queue"] not in {"maintenance", EXTERNAL_PROBE_QUEUE, NOTIFICATIONS_QUEUE}],
        "deployments": sorted(connection.scalars(select(binding.active_operation_id).where(
            binding.active_operation_id.is_not(None)))),
        "unconfirmed_restarts": sorted(connection.scalars(select(environment_restarts.c.operation_id).where(
            environment_restarts.c.status.in_(("issued", "unknown"))))),
        "unconfirmed_backups": sorted(connection.scalars(select(environment_backups.c.operation_id).where(
            environment_backups.c.status.in_(("issued", "running", "unknown"))))),
        "unconfirmed_restores": sorted(connection.scalars(select(environment_restores.c.operation_id).where(
            environment_restores.c.status.in_(("issued", "running", "unknown"))))),
        "build_dispatches": sorted(connection.scalars(select(dispatch.operation_id).where(dispatch.state == "open"))),
        "reservations": _rows(connection, select(
            reservation.reservation_id, reservation.operation_id, reservation.executor_instance_id,
            reservation.allocation_json["state"].astext.label("state"),
        ).where(reservation.allocation_json["state"].astext.is_distinct_from("released"))
            .order_by(reservation.reservation_id)),
        "previews": sorted(connection.scalars(select(preview.environment_id).where(
            preview.state.in_(("preparing", "ready", "stopping"))))),
        "preview_authorizations": sorted(connection.scalars(select(auth.authorization_id).where(auth.state != "revoked"))),
    }
    return {
        "installation_id": installation_id, "workflows": workflows, "agent_sessions": sessions, "waits": waits,
        "workspace_handoffs": handoffs, "blockers": {key: value for key, value in blockers.items() if value},
        "unknown_model_costs": sorted(connection.scalars(select(requests.request_record_id).where(model_request_unknown()))),
        "commands": connection.scalar(select(func.count()).select_from(commands)),
        "pending_outbox": connection.scalar(select(func.count()).select_from(outbox).where(outbox.c.dispatched_at.is_(None))),
        "pending_notifications": _rows(connection, select(
            notification_outbox.c.notification_id, notification_outbox.c.incident_id, notification_outbox.c.status,
        ).where(notification_outbox.c.next_attempt_at.is_not(None)).order_by(notification_outbox.c.notification_id)),
        "pending_restarts": _rows(connection, select(
            environment_restarts.c.operation_id,
            environment_restarts.c.binding_id,
            environment_restarts.c.incident_id,
            environment_restarts.c.status,
        ).where(environment_restarts.c.status.in_(("pending", "approved", "issued", "unknown")))
            .order_by(environment_restarts.c.operation_id)),
        "pending_backups": _rows(connection, select(
            environment_backups.c.operation_id,
            environment_backups.c.backup_id,
            environment_backups.c.binding_id,
            environment_backups.c.status,
        ).where(environment_backups.c.status.in_(("pending", "approved", "issued", "running", "unknown")))
            .order_by(environment_backups.c.operation_id)),
        "pending_restores": _rows(connection, select(
            environment_restores.c.operation_id,
            environment_restores.c.restore_id,
            environment_restores.c.backup_id,
            environment_restores.c.binding_id,
            environment_restores.c.status,
        ).where(environment_restores.c.status.in_(("pending", "approved", "issued", "running", "unknown")))
            .order_by(environment_restores.c.operation_id)),
        "pending_actions": _rows(connection, select(
            actions.operation_id, actions.project_id, actions.record_json["target"].label("target"),
            actions.record_json["correlation_id"].astext.label("correlation_id"),
            actions.record_json["run_id"].label("run_id"),
            actions.record_json["result"].label("result"),
        ).where(actions.active_target.is_not(None)).order_by(actions.operation_id)),
        "runner_pools": _rows(connection, select(
            pool.host_resource_pool_id, pool.registration_json["hub_incarnation"].astext.label("hub_incarnation"),
            pool.registration_json["resource_generation"].label("resource_generation"),
        ).order_by(pool.host_resource_pool_id)),
        "remote_targets": _rows(connection, select(
            target.project_id, target.target_id, target.installation_id, target.digest,
            target.registration_json["generation"].as_integer().label("generation"),
        ).order_by(target.project_id, target.target_id)),
    }
