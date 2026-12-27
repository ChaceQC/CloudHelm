"""独立 Runner 只能领取本机预留对应的步骤，回报按原请求核对。"""

from sqlalchemy import select

from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.execution.reservations import update_runner_check_step_report_in_uow
from modules.runner_gateway.runner_auth import RunnerChannelError
from modules.execution.tables import resource_reservations, runner_check_steps as steps
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.integration.product_checks import last_check
from modules.releases.tables import release_validations
from modules.releases.validation import require_release_validation_progress
from modules.sync.tables import event_log
from packages.contracts.integration.product_checks import FinalCheckRequest
from packages.contracts.nodes.runner_checks import (
    NodeCheckJob,
    NodeCheckPoll,
    NodeCheckReport,
    NodeClosed,
    NodeFailure,
    NodeRuntime,
)


def poll_check(connection, binding):
    row = connection.scalar(select(steps.c.job_json).join(resource_reservations).where(
        resource_reservations.c.executor_instance_id == binding.executor_instance_id,
        steps.c.report_json.is_(None),
    ).order_by(steps.c.run_id).limit(1))
    if row is None:
        return NodeCheckPoll()
    job = NodeCheckJob.model_validate(row)
    if job.step.binding != binding:
        raise RunnerChannelError("runner_executor_stale")
    return NodeCheckPoll(job=job)


def check_authority(uow, reference):
    data = uow.connection.scalar(select(steps.c.job_json).where(
        steps.c.reservation_id == reference.reservation_id,
        steps.c.step_key.in_(("open", "runtime")),
    ))
    if data is None:
        raise RunnerChannelError("runner_dispatch_not_found", status_code=404)
    job = NodeCheckJob.model_validate(data)
    step = job.step
    if step.binding != reference.binding:
        raise RunnerChannelError("runner_gate_closed")

    if step.action == "open":
        from modules.integration.final_verification import merge_head_revisions

        run = last_check(uow.connection, event_log.c.command_id == step.run_id)
        if (
            run is None
            or not isinstance(run.request, FinalCheckRequest)
            or run.state != "running"
            or run.stage == "cleanup"
            or run.build_operation_id != step.build_operation_id
        ):
            raise RunnerChannelError("runner_gate_closed")
        project = AuthoritativeResource(run.project_id, "project", run.project_id)
        project_actor = actor_for_command(uow, run.command_id + "-project")
        authorize_current(uow, project_actor, project, "project.manage")
        authorize_current(uow, project_actor, project, "fact.archive")
        lock_task_access(uow, actor_for_command(uow, run.command_id), run.task_id, "operation.query")
        merge_head_revisions(uow.connection, job.build.record, run.request.entry_id)
        return

    if step.action == "runtime":
        row = uow.connection.execute(select(
            release_validations.c.operation_id,
            release_validations.c.project_id,
        ).where(
            release_validations.c.command_id == step.run_id,
        )).mappings().one_or_none()
        if row is None or row["operation_id"] != "release-validation-" + step.run_id:
            raise RunnerChannelError("runner_gate_closed")
        try:
            validation = require_release_validation_progress(
                uow.connection, row["project_id"], row["operation_id"],
            )
        except TaskBoundaryError:
            raise RunnerChannelError("runner_gate_closed") from None
        if validation.build_operation_id != step.build_operation_id:
            raise RunnerChannelError("runner_gate_closed")
        project = AuthoritativeResource(validation.project_id, "project", validation.project_id)
        project_actor = actor_for_command(uow, validation.command_id)
        authorize_current(uow, project_actor, project, "project.manage")
        authorize_current(uow, project_actor, project, "resource.read")
        authorize_current(uow, project_actor, project, "fact.archive")
        return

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
            resource_reservations.c.reservation_id == step.reservation_id,
        ))
        if state != "released":
            raise RunnerChannelError("runner_gate_closed")
    update_runner_check_step_report_in_uow(
        connection,
        reservation_id=step.reservation_id,
        step_key=step.key,
        report_json=report.model_dump(mode="json"),
    )
