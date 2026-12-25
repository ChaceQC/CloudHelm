"""汇总工程操作的阻塞原因，在最后一项操作结束后重新核对取消请求。"""

from sqlalchemy import and_, select

from database.commands import commands
from database.uow import require_transaction
from modules.collaboration.command_support import persist_result, prepare_task_command
from modules.collaboration.operation_projection import merge_operation_facts
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.sandboxes.cleanup import SandboxOperation, pending_preview_operations
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import CONTROL_WORKFLOW
from packages.contracts.p0.task_control_contracts import cancellation_readiness
from packages.contracts.p1.task_requests import ReconcileTaskRequest
from packages.contracts.p1.task_results import TaskBlocker


def operation_blocker(operation, code):
    environment_id = None
    if isinstance(operation, SandboxOperation):
        code, environment_id = operation.reason_code, operation.environment_id
    return TaskBlocker(code=code, object_kind="operation", object_id=operation.operation_ref.object_id,
                       environment_id=environment_id)


def enqueue_cancellation_if_ready(uow, client, task):
    """调用方已锁住任务。原控制命令会返回第一次检查的结果，阻塞解除后需要新的核对命令。"""
    if client is None or task["cancel_requested_at"] is None or task["state"] == "cancelled":
        return
    from modules.collaboration.control_commands import reconcile_task
    from modules.collaboration.facts import project_cancellation_facts, read_control_head

    binding, command = workflow_bindings.c, commands.c
    latest = uow.connection.execute(select(
        binding.command_id, command.result_json[("result", "outcome")].astext.label("outcome"),
    ).select_from(workflow_bindings.outerjoin(commands, and_(
        command.resource_kind == "workflow_binding", command.resource_id == binding.workflow_id,
    ))).where(
        binding.business_kind == "task", binding.business_id == task["task_id"],
        binding.workflow_name == CONTROL_WORKFLOW,
    ).order_by(binding.advance_revision.desc()).limit(1)).one()
    if latest.outcome != "blocked":
        return
    facts = project_cancellation_facts(uow.connection, task, read_control_head(uow.connection, task))
    if cancellation_readiness(facts).outcome != "cancellation_eligible":
        return
    request = ReconcileTaskRequest(expected_version=task["version"], expected_control_revision=task["control_revision"],
                                   purpose="cancellation")
    actor = actor_for_command(uow, task["cancel_command_id"])
    try:
        context, existing = prepare_task_command(
            uow, actor, task["task_id"], request, "cancel-after-stop-" + latest.command_id,
        )
    except IdentityError as error:
        # 原申请人已无权限时保留停止结果，等待有权限的用户重新核对。
        if error.code not in {"identity_not_current", "permission_denied"}:
            raise
        return
    if existing is None:
        persist_result(context, *reconcile_task(context, request, client))


def read_engineering_operation_blockers(connection, task_id):
    """Accepted/unknown physical work blocks completion and cancellation alike."""
    # Domain readers import Task mechanics; resolve them after module import.
    from modules.delivery.queries import pending_build_operations
    from modules.sandboxes.development_queries import pending_development_operations
    from modules.workspaces.operations import pending_workspace_operations
    from modules.workspaces.handoff_gates import pending_handoffs
    from modules.integration.merge_validity import pending_merges
    from modules.integration.verification_cleanup import pending_verification_operations

    require_transaction(connection)
    workspace = pending_workspace_operations(connection, task_id)
    builds = pending_build_operations(connection, task_id)
    development = pending_development_operations(connection, task_id)
    return merge_operation_facts(
        workspace, builds, development, pending_handoffs(connection, task_id), pending_merges(connection, task_id),
        pending_preview_operations(connection, task_id), pending_verification_operations(connection, task_id),
    )
