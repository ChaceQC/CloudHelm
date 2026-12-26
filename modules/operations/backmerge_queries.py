"""按各自的任务、部署和故障记录展示进度。"""

from sqlalchemy import select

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
from packages.contracts.operations.repair import IncidentRepairProgress


def repair_progress(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        incident = read_incident(db, project_id, incident_id)
        fields = dict(incident_id=incident_id, status=incident.status, resolved_at=incident.resolved_at)
        repair = incident_repairs.c
        current = db.execute(select(repair.task_id, repair.maintenance_branch, tasks.c.state)
            .join(tasks, tasks.c.task_id == repair.task_id)
            .where(repair.project_id == project_id, repair.incident_id == incident_id)).one_or_none()
        if current is None:
            return IncidentRepairProgress(**fields)
        fields.update(repair_task_id=current.task_id, maintenance_branch=current.maintenance_branch,
                      repair_state=current.state)
        events, queue = event_log.c, merge_queue.c
        link = db.scalar(select(events.payload).join(merge_queue, queue.entry_id == events.aggregate_id)
            .where(events.project_id == project_id, events.event_type == "integration.backmerge_created",
                   queue.task_id == current.task_id).order_by(queue.position.desc()).limit(1))
        if link is None:
            return IncidentRepairProgress(**fields)

        backmerge = link["backmerge_task_id"]
        fields.update(integrated_commit=link["integrated_commit"], backmerge_task_id=backmerge,
            backmerge_state=db.scalar(select(tasks.c.state).where(tasks.c.task_id == backmerge)),
            backmerge_queue_state=db.scalar(select(queue.state).where(queue.task_id == backmerge)
                .order_by(queue.position.desc()).limit(1)))

        # 申请部署时已经登记了环境修订。只有目标机完成健康检查后才显示上线时间。
        revision, result, release = environment_revisions.c, remote_results.c, releases.c
        deployed = db.execute(select(revision.operation_id, release.release_id,
            result.value_json["observed_at"].astext.label("observed_at")).select_from(environment_revisions)
            .join(remote_results, result.operation_id == revision.operation_id)
            .join(releases, release.release_id == result.value_json["state"]["release_id"].astext)
            .where(revision.binding_id == incident.binding_id, result.step_id == "health_verify",
                   result.value_json["status"].astext == "succeeded", release.project_id == project_id,
                   release.task_id == current.task_id,
                   release.value_json["source_commit"].astext == link["integrated_commit"])
            .order_by(revision.environment_revision.desc()).limit(1)).first()
        if deployed:
            fields.update(deployment_id=deployed.operation_id, deployed_release_id=deployed.release_id,
                          deployed_at=deployed.observed_at)
        return IncidentRepairProgress(**fields)
