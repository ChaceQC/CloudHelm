"""独立 Runner 只能领取本机预留对应的步骤，回报按原请求核对。"""

from sqlalchemy import select, update

from modules.collaboration.command_support import lock_task_access
from modules.execution.runner_auth import RunnerChannelError
from modules.execution.tables import resource_reservations, runner_check_steps as steps
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.integration.merge_validity import (
    require_merged_build, require_merged_report, task_acceptance_mode,
)
from modules.integration.product_checks import last_check
from modules.integration.validity import require_verified_report
from modules.sync.tables import event_log
from packages.contracts.p1.runner_checks import NodeCheckJob, NodeCheckPoll, NodeCheckReport, NodeClosed, NodeFailure, NodeRuntime
from packages.contracts.p2.product_checks import FinalCheckRequest


def poll_check(connection, binding):
    row = connection.scalar(select(steps.c.job_json).join(resource_reservations).where(
        resource_reservations.c.executor_instance_id == binding.executor_instance_id,
        steps.c.report_json.is_(None)).order_by(steps.c.run_id).limit(1))
    if row is None:
        return NodeCheckPoll()
    job = NodeCheckJob.model_validate(row)
    if job.step.binding != binding:
        raise RunnerChannelError("runner_executor_stale")
    return NodeCheckPoll(job=job)


def check_authority(uow, reference, *, required):
    from modules.integration.final_verification import _head_revisions

    data = uow.connection.scalar(select(steps.c.job_json).where(
        steps.c.reservation_id == reference.reservation_id, steps.c.step_key.in_(("open", "runtime"))))
    if data is None and not required:
        return
    if data is None:
        raise RunnerChannelError("runner_dispatch_not_found", status_code=404)
    job = NodeCheckJob.model_validate(data)
    step = job.step
    run = last_check(uow.connection, event_log.c.command_id == step.run_id)
    if (step.binding != reference.binding or run is None or run.state != "running" or run.stage == "cleanup"
            or run.build_operation_id != step.build_operation_id):
        raise RunnerChannelError("runner_gate_closed")
    project = AuthoritativeResource(run.project_id, "project", run.project_id)
    project_actor = actor_for_command(uow, run.command_id + "-project")
    authorize_current(uow, project_actor, project, "project.manage")
    authorize_current(uow, project_actor, project, "fact.archive")
    actor = actor_for_command(uow, run.command_id)
    task, _ = lock_task_access(uow, actor, run.task_id, "operation.query")
    if isinstance(run.request, FinalCheckRequest):
        _head_revisions(uow.connection, job.build.record, run.request.entry_id)
    elif run.report_id is not None:
        view = require_verified_report(uow.connection, task, run.report_id, build_operation_id=step.build_operation_id)
        require_merged_report(uow.connection, task, view)
    elif task_acceptance_mode(uow.connection, task) == "none":
        require_merged_build(uow.connection, task, step.build_operation_id)
    else:
        raise RunnerChannelError("runner_gate_closed")


def record_report(connection, report):
    step = report.step
    key = (steps.c.reservation_id == step.reservation_id, steps.c.step_key == step.key)
    row = connection.execute(select(steps).where(*key).with_for_update()).mappings().one_or_none()
    if row is None or NodeCheckJob.model_validate(row["job_json"]).step != step:
        raise RunnerChannelError("runner_dispatch_identity_conflict")
    if row["report_json"] is not None:
        if NodeCheckReport.model_validate(row["report_json"]) != report:
            raise RunnerChannelError("runner_dispatch_identity_conflict")
        return
    if isinstance(report.outcome, (NodeClosed, NodeRuntime, NodeFailure)):
        # 停止记录可能还在补报。Runner 会按相同步骤再次交回本地保存的结果。
        state = connection.scalar(select(resource_reservations.c.allocation_json["state"].astext).where(
            resource_reservations.c.reservation_id == step.reservation_id))
        if state != "released":
            raise RunnerChannelError("runner_gate_closed")
    connection.execute(update(steps).where(*key).values(report_json=report.model_dump(mode="json")))
