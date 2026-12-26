"""汇总故障关联的全部修复任务、部署上线与回合并进度，顶层字段保持指向最新一条修复。"""

from __future__ import annotations

from sqlalchemy import or_, select

from database.uow import UnitOfWork
from modules.collaboration.tables import tasks
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.remote_tables import remote_results
from modules.integration.merge_tables import merge_queue
from modules.operations.application import read_incident
from modules.operations.repair_tables import incident_repairs
from modules.releases.tables import releases
from modules.sync.tables import event_log
from packages.contracts.operations.repair import IncidentRepairProgress, RepairProgressItem

_MAX_PROGRESS_ITEMS = 64


def _build_progress_item(db, project_id: str, binding_id: str, row) -> RepairProgressItem:
    events, queue = event_log.c, merge_queue.c
    link = db.scalar(
        select(events.payload)
        .join(merge_queue, queue.entry_id == events.aggregate_id)
        .where(
            events.project_id == project_id,
            events.event_type == "integration.backmerge_created",
            queue.task_id == row["task_id"],
        )
        .order_by(queue.position.desc())
        .limit(1)
    )

    integrated_commit = None
    backmerge_task_id = None
    backmerge_state = None
    backmerge_queue_state = None
    deployed_release_id = None
    deployment_id = None
    deployed_at = None

    if link is not None:
        integrated_commit = link["integrated_commit"]
        backmerge_task_id = link["backmerge_task_id"]
        backmerge_state = db.scalar(select(tasks.c.state).where(tasks.c.task_id == backmerge_task_id))
        backmerge_queue_state = db.scalar(
            select(queue.state)
            .where(queue.task_id == backmerge_task_id)
            .order_by(queue.position.desc())
            .limit(1)
        )

        # 申请部署时已经登记了环境修订。只有目标机完成健康检查后才显示上线时间。
        revision, result, release = environment_revisions.c, remote_results.c, releases.c
        owner_filter = (
            or_(release.task_id == row["task_id"], release.delivery_id == row["delivery_id"])
            if row["delivery_id"] is not None
            else (release.task_id == row["task_id"])
        )
        deployed = db.execute(
            select(
                revision.operation_id,
                release.release_id,
                result.value_json["observed_at"].astext.label("observed_at"),
            )
            .select_from(environment_revisions)
            .join(remote_results, result.operation_id == revision.operation_id)
            .join(releases, release.release_id == result.value_json["state"]["release_id"].astext)
            .where(
                revision.binding_id == binding_id,
                result.step_id == "health_verify",
                result.value_json["status"].astext == "succeeded",
                release.project_id == project_id,
                owner_filter,
                release.value_json["source_commit"].astext == integrated_commit,
            )
            .order_by(revision.environment_revision.desc())
            .limit(1)
        ).first()
        if deployed is not None:
            deployment_id = deployed.operation_id
            deployed_release_id = deployed.release_id
            deployed_at = deployed.observed_at

    return RepairProgressItem(
        response_id=row["response_id"],
        origin=row["origin"],
        repair_task_id=row["task_id"],
        repair_state=row["repair_state"],
        maintenance_branch=row["maintenance_branch"],
        delivery_id=row["delivery_id"],
        integrated_commit=integrated_commit,
        deployed_release_id=deployed_release_id,
        deployment_id=deployment_id,
        deployed_at=deployed_at,
        backmerge_task_id=backmerge_task_id,
        backmerge_state=backmerge_state,
        backmerge_queue_state=backmerge_queue_state,
        created_at=row["created_at"],
    )


def repair_progress(engine, actor, project_id, incident_id) -> IncidentRepairProgress:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        incident = read_incident(db, project_id, incident_id)
        repair = incident_repairs.c
        rows = db.execute(
            select(
                repair.response_id,
                repair.origin,
                repair.task_id,
                repair.maintenance_branch,
                repair.delivery_id,
                repair.created_at,
                tasks.c.state.label("repair_state"),
            )
            .join(tasks, tasks.c.task_id == repair.task_id)
            .where(repair.project_id == project_id, repair.incident_id == incident_id)
            .order_by(repair.created_at.asc(), repair.response_id.asc())
            .limit(_MAX_PROGRESS_ITEMS)
        ).mappings().all()

        if not rows:
            return IncidentRepairProgress(
                incident_id=incident_id,
                status=incident.status,
                resolved_at=incident.resolved_at,
                items=(),
            )

        items = tuple(_build_progress_item(db, project_id, incident.binding_id, row) for row in rows)
        latest = items[-1]
        return IncidentRepairProgress(
            incident_id=incident_id,
            status=incident.status,
            resolved_at=incident.resolved_at,
            repair_task_id=latest.repair_task_id,
            repair_state=latest.repair_state,
            maintenance_branch=latest.maintenance_branch,
            integrated_commit=latest.integrated_commit,
            deployed_release_id=latest.deployed_release_id,
            deployment_id=latest.deployment_id,
            deployed_at=latest.deployed_at,
            backmerge_task_id=latest.backmerge_task_id,
            backmerge_state=latest.backmerge_state,
            backmerge_queue_state=latest.backmerge_queue_state,
            items=items,
        )
