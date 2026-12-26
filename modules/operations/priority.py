"""支持同事故多条修复任务的优先排队审批与总览。每个正常排队的队首最多被越过两次。"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, insert, select

from database.commands import commands, lock_and_get, save_result
from database.uow import UnitOfWork
from modules.builds.tables import build_runs
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.delivery.deployment_application import delivery_context
from modules.execution.operation_index import engineering_operations
from modules.execution.tables import resource_reservations
from modules.identity.tables import project_policies, role_bindings
from modules.integration.merge_options import eligible_build_operation_ids, eligible_report_ids
from modules.integration.merge_records import queue_head, read_attempt
from modules.operations.application import read_incident
from modules.operations.priority_tables import priority_decisions, priority_grants
from modules.operations.repair_tables import incident_repairs
from modules.operations.tables import incidents
from modules.sandboxes.preview_access_tables import preview_environments
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.version import PREVIEW_WORKFLOW
from packages.contracts.common.primitives import Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.operations.controls import (
    EmergencyPriority,
    HeavyOccupant,
    PriorityApproval,
    PriorityOverview,
)


class _Approval(PriorityApproval):
    incident_id: Identifier


def approve_priority(engine, actor, project_id, incident_id, body, key):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "incident.approve").authorization.envelope
        db = uow.connection
        intent = CommandIntent(
            request_schema_revision="priority-r1",
            caller=actor.principal,
            scope=auth.scope,
            target=auth.target,
            action="incident.approve",
            expected_resource_revision=0,
        )
        command = CommandEnvelope(
            **intent.model_dump(),
            idempotency_key=key,
            command_id=uuid4().hex,
            request_digest=request_digest(intent, _Approval(incident_id=incident_id, **body.model_dump())),
        )
        if replay := lock_and_get(db, command):
            return EmergencyPriority.model_validate(replay.result)
        item = read_incident(db, project_id, incident_id)
        repair = incident_repairs.c
        linked = db.scalar(
            select(repair.task_id)
            .join(tasks, repair.task_id == tasks.c.task_id)
            .where(
                repair.project_id == project_id,
                repair.incident_id == incident_id,
                repair.task_id == body.task_id,
                tasks.c.ordinary_progress_closed.is_(False),
            )
        )
        if item.status not in ("investigating", "observing") or linked is None:
            raise TaskBoundaryError("incident_repair_not_active")
        now = db.scalar(select(func.clock_timestamp()))
        grant = EmergencyPriority(
            **body.model_dump(),
            incident_id=incident_id,
            command_id=command.command_id,
            approved_by=actor.principal.subject_id,
            approved_at=now,
            expires_at=now + timedelta(minutes=body.minutes),
            permission_revision=auth.permission_revision,
        )
        db.execute(
            insert(priority_grants).values(
                **grant.model_dump(exclude={"approved_by", "reason", "minutes"}),
                value_json=grant.model_dump(mode="json"),
            )
        )
        append_event(
            db,
            command_id=command.command_id,
            project_id=project_id,
            aggregate_kind="emergency_priority",
            aggregate_id=command.command_id,
            aggregate_version=1,
            event_type="incident.priority_approved",
            schema_version="priority-r1",
            payload=grant,
        )
        save_result(db, command, grant, status_code=201, authorization=auth)
        return grant


def _grant(db, task_id):
    row = db.scalar(
        select(priority_grants.c.value_json)
        .where(priority_grants.c.task_id == task_id)
        .order_by(priority_grants.c.approved_at.desc())
        .limit(1)
    )
    return EmergencyPriority.model_validate(row) if row else None


def _active(db, grant):
    policy = project_policies.c
    return (
        db.scalar(
            select(incidents.c.incident_id)
            .join(project_policies, policy.project_id == incidents.c.project_id)
            .where(
                incidents.c.incident_id == grant.incident_id,
                incidents.c.status.in_(("investigating", "observing")),
                policy.authorization_revision == grant.permission_revision,
                func.clock_timestamp() < grant.expires_at,
            )
        )
        is not None
    )


def prioritize(db, client, dispatch, queue):
    # 构建、预览和候选组合入队时，命令结果还没保存。直接从同一事务已登记的业务记录取任务。
    if dispatch.business_kind == "build":
        task_id = select(build_runs.c.task_id).where(build_runs.c.operation_id == dispatch.operation_id)
    elif dispatch.workflow_name == PREVIEW_WORKFLOW:
        task_id = select(preview_environments.c.task_id).where(
            preview_environments.c.environment_id == dispatch.business_id
        )
    elif dispatch.workflow_name == "integration.compose.v1":
        task_id = select(event_log.c.aggregate_id).where(
            event_log.c.event_id == dispatch.operation_id,
            event_log.c.event_type == "task.composition_queued",
        )
    else:
        task_id = select(commands.c.resource_id).where(
            commands.c.command_id == dispatch.command_id,
            commands.c.resource_kind == "task",
        )
    resolved_task_id = db.scalar(task_id)
    if resolved_task_id is None:
        return False
    grant = _grant(db, resolved_task_id)
    if not grant or not _active(db, grant):
        return False
    # 只在有批准的任务入队时查 DBOS。普通任务的队首不变，新的批准也不能重置连续插队次数。
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("priority-queue-" + queue))))
    pending = client.list_workflows(
        queue_name=queue,
        status="ENQUEUED",
        attributes={"class": "normal"},
        limit=1,
        sort_desc=False,
        load_input=False,
        load_output=False,
    )
    waiting = pending[0].workflow_id if pending else None
    cuts = (
        db.scalar(
            select(func.count())
            .select_from(priority_decisions)
            .where(
                priority_decisions.c.waiting_workflow_id == waiting,
                priority_decisions.c.decision == "emergency",
            )
        )
        if waiting
        else 0
    )
    promote = cuts < 2
    db.execute(
        insert(priority_decisions).values(
            workflow_id=dispatch.workflow_id,
            command_id=grant.command_id,
            waiting_workflow_id=waiting,
            decision="emergency" if promote else "normal_after_limit",
            decided_at=func.clock_timestamp(),
        )
    )
    return promote


def build_deadline(db, record):
    decision = priority_decisions.c
    expires = db.scalar(
        select(priority_grants.c.expires_at)
        .join(priority_decisions)
        .where(
            decision.workflow_id == "engineering-" + record.operation_id,
            decision.decision == "emergency",
        )
    )
    return expires or record.accepted_at + timedelta(hours=2)


def _occupants(db, project_id, can_stop):
    r, op = resource_reservations.c, engineering_operations.c
    rows = db.execute(
        select(
            r.host_resource_pool_id,
            op.task_id,
            r.operation_id,
            r.allocation_json,
            r.request_json,
            op.project_id,
            op.owner_kind,
            tasks.c.cancel_requested_at,
            build_runs.c.build_run_id,
        )
        .select_from(resource_reservations.join(engineering_operations))
        .outerjoin(tasks, tasks.c.task_id == op.task_id)
        .outerjoin(build_runs, build_runs.c.operation_id == r.operation_id)
        .where(
            r.allocation_json["state"].astext != "released",
            r.allocation_json["accounted_vector"]["heavy_slots"].as_integer() > 0,
        )
    )
    for row in rows:
        local = row.project_id == project_id
        state = row.allocation_json["state"]
        option = "wait"
        if state in ("releasing", "orphaned"):
            option = "reconcile"
        elif local and can_stop and row.owner_kind == "task" and row.build_run_id and not row.cancel_requested_at:
            option = "request_stop"
        yield HeavyOccupant(
            pool_id=row.host_resource_pool_id,
            task_id=row.task_id if local else None,
            operation_id=row.operation_id if local else None,
            state=state,
            expires_at=row.request_json["expires_at_utc"],
            option=option,
        )


def _select_repair_for_overview(db, project_id: str, incident_id: str, task_id: str | None):
    repair = incident_repairs.c
    if task_id is not None:
        selected = db.execute(
            select(repair.task_id, repair.repository_id, repair.maintenance_branch).where(
                repair.project_id == project_id,
                repair.incident_id == incident_id,
                repair.task_id == task_id,
            )
        ).one_or_none()
        if selected is None:
            raise TaskBoundaryError("incident_repair_not_found", status_code=404)
        return selected

    active_repair = db.execute(
        select(repair.task_id, repair.repository_id, repair.maintenance_branch)
        .join(tasks, repair.task_id == tasks.c.task_id)
        .where(
            repair.project_id == project_id,
            repair.incident_id == incident_id,
            tasks.c.ordinary_progress_closed.is_(False),
        )
        .order_by(repair.created_at.desc(), repair.response_id.desc())
        .limit(1)
    ).one_or_none()
    if active_repair is not None:
        return active_repair

    return db.execute(
        select(repair.task_id, repair.repository_id, repair.maintenance_branch)
        .where(repair.project_id == project_id, repair.incident_id == incident_id)
        .order_by(repair.created_at.desc(), repair.response_id.desc())
        .limit(1)
    ).one_or_none()


def priority_overview(engine, actor, project_id, incident_id, *, task_id: str | None = None):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        read_incident(db, project_id, incident_id)
        repair = _select_repair_for_overview(db, project_id, incident_id, task_id)
        selected_task_id = repair.task_id if repair is not None else None
        grant = _grant(db, selected_task_id) if selected_task_id else None
        if repair is not None:
            head = queue_head(db, project_id, repair.repository_id, repair.maintenance_branch)
        else:
            head = queue_head(db, project_id)
        waiting = False
        if head and head.state == "awaiting_evidence" and not head.review_id:
            task = db.execute(select(tasks).where(tasks.c.task_id == head.task_id)).mappings().one()
            attempt = read_attempt(db, head.attempt_id)
            waiting = bool(
                eligible_report_ids(db, task, head, attempt)
                or (head.acceptance_mode == "none" and eligible_build_operation_ids(db, task, head, attempt))
            )
        decision = priority_decisions.c
        latest = (
            db.scalar(
                select(decision.decision)
                .where(decision.command_id == grant.command_id)
                .order_by(decision.decided_at.desc())
                .limit(1)
            )
            if grant
            else None
        )
        role = role_bindings.c
        stop = auth.role == "project_owner" or any(
            "task.cancel" in actions
            for actions in db.scalars(
                select(role.actions).where(
                    role.project_id == project_id,
                    role.user_id == actor.principal.subject_id,
                    role.revoked_at.is_(None),
                )
            )
        )
        return PriorityOverview(
            approval=grant,
            active=bool(grant and _active(db, grant)),
            queue_head_task_id=head.task_id if head else None,
            queue_head_state=head.state if head else None,
            waiting_for_review=waiting,
            occupants=tuple(_occupants(db, project_id, stop)),
            last_decision=latest,
        )
