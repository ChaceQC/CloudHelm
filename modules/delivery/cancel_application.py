"""原部署的取消和停止核对，与签发许可共用环境绑定行锁。"""

from uuid import uuid4

from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.closeout_application import operation_closed, original_deployment, original_remote_operation
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.target_facts import read_target
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.remote_tables import remote_grants
from modules.execution.operation_index import read_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.cancellation import DeploymentCancellation, RemoteStopReceipt
from packages.contracts.deployments.requests import DeliveryCommandBody, DeliveryCommandResult
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, ResourceScope, request_digest


def cancellation_status(connection, operation_id):
    status = connection.scalar(select(event_log.c.payload["status"].astext).where(
        event_log.c.event_id == "deployment-cancel-" + operation_id))
    if status == "cancel_requested" and connection.scalar(select(event_log.c.event_id).where(
            event_log.c.event_id == "deployment-stop-" + operation_id)):
        return "stopped"
    return status


def stop_receipt(connection, operation_id) -> RemoteStopReceipt | None:
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.event_id == "deployment-stop-" + operation_id))
    return RemoteStopReceipt.model_validate(payload) if payload is not None else None


def request_stop(connection, plan, operation_id, command_id, code, *, active):
    # 首次许可与执行登记在同一事务提交。尚未登记的操作没有可启动的许可。
    result = DeploymentCancellation(command_id=command_id, operation_id=operation_id, plan_digest=plan.digest,
        control_revision=plan.value.expected_state.environment_revision + 2,
        status="cancel_requested" if active else "stopped", code=code)
    append_event(connection, command_id=command_id, project_id=plan.value.project_id,
        aggregate_kind="deployment", aggregate_id=operation_id, aggregate_version=result.control_revision,
        event_id="deployment-cancel-" + operation_id, event_type="deployment.cancel_requested",
        schema_version="deployment-cancel-r1", payload=result)
    return result


def cancel_deployment(engine, actor, project_id, operation_id, request, *, idempotency_key, autopilot_client=None):
    from modules.delivery.deployment_application import delivery_context

    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_cancel_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        connection = uow.connection
        delivery_context(uow, actor, project_id, "resource.read")
        operation = read_operation(connection, operation_id, project_id=project_id)
        if (operation is None or operation["kind"] != "deployment" or operation["owner_kind"] != "environment"
                or operation_id == operation["record_id"]):
            raise TaskBoundaryError("deployment_operation_not_found", status_code=404)
        resource = AuthoritativeResource(
            project_id, "environment", operation["owner_id"],
            target=ResourceScope(project_id=project_id, resource_kind="operation", resource_id=operation_id),
        )
        decision = authorize_current(uow, actor, resource, "deployment.approve").envelope
        intent = CommandIntent(request_schema_revision="deployment-cancel-r1", caller=actor.principal,
            scope=decision.scope, target=decision.target, action=decision.action,
            expected_resource_revision=request.expected_control_revision)
        body = DeliveryCommandBody(target_id=operation_id, request=request.model_dump(mode="json"))
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
            request_digest=request_digest(intent, body))
        if previous := lock_and_get(connection, command):
            if previous.status_code == 202:
                return DeploymentCancellation.model_validate(previous.result)
            raise TaskBoundaryError(previous.result["code"], status_code=previous.status_code)

        _, plan, approval = original_deployment(connection, project_id, operation_id)
        if approval.binding_id != operation["owner_id"] or approval.plan_id != operation["record_id"]:
            raise TaskBoundaryError("deployment_approval_digest_mismatch")
        row, _ = lock_binding(connection, project_id, approval.binding_id)
        active = row["active_operation_id"] == operation_id
        has_issued_grants = (
            connection.scalar(
                select(remote_grants.c.id)
                .where(remote_grants.c.operation_id == operation_id)
                .limit(1)
            )
            is not None
        )
        if request.plan_digest != plan.digest:
            code, status = "deployment_approval_digest_mismatch", 422
        elif operation_closed(connection, operation_id) or (not active and connection.scalar(
                select(environment_revisions.c.operation_id).where(environment_revisions.c.operation_id == operation_id))):
            code, status = "deployment_operation_closed", 409
        elif (request.expected_control_revision != plan.value.expected_state.environment_revision + 1
                or cancellation_status(connection, operation_id)):
            code, status = "deployment_control_revision_conflict", 409
        else:
            result = request_stop(
                connection,
                plan,
                operation_id,
                command.command_id,
                "deployment_cancel_requested",
                active=active or has_issued_grants,
            )
            save_result(connection, command, result, status_code=202, authorization=decision)
            if result.status == "stopped" and autopilot_client is not None:
                from modules.delivery.waking import wake_environment_waiters_in_uow

                wake_environment_waiters_in_uow(
                    uow,
                    project_id,
                    approval.binding_id,
                    f"cancel-{operation_id}",
                    client=autopilot_client,
                )
            return result
        rejected = DeliveryCommandResult(command_id=command.command_id, project_id=project_id, operation_id=operation_id,
            outcome="rejected", code=code)
        save_result(connection, command, rejected, status_code=status, authorization=decision)
    raise TaskBoundaryError(code, status_code=status)


def accept_remote_stop(connection, credential, receipt, *, client=None):
    from modules.delivery.remote_store import step_results

    operation = receipt.operation_id
    _, plan, approval = original_remote_operation(connection, credential, operation)
    row, binding = lock_binding(connection, credential["project_id"], approval.binding_id)
    cancellation = connection.scalar(select(event_log.c.payload).where(
        event_log.c.event_id == "deployment-cancel-" + operation))
    if (not cancellation or cancellation["status"] != "cancel_requested"
            or receipt.control_revision != cancellation["control_revision"]
            or receipt.plan_digest != plan.digest or receipt.executor_instance != plan.value.executor_instance
            or receipt.generation != plan.value.generation):
        raise TaskBoundaryError("remote_stop_binding_invalid")
    response = {"digest": delivery_digest(receipt), "status": "received"}
    if saved := stop_receipt(connection, operation):
        if saved != receipt:
            raise TaskBoundaryError("remote_message_identity_conflict")
        return response
    if (row["active_operation_id"] != operation or operation_closed(connection, operation)
            or row["environment_revision"] != receipt.control_revision - 1):
        raise TaskBoundaryError("remote_stop_binding_invalid")

    grants = connection.execute(select(remote_grants).where(remote_grants.c.operation_id == operation)).mappings().all()
    if not grants or any(grant["credential_id"] != credential["credential_id"]
            or grant["digest"] != delivery_digest(grant["value_json"]) for grant in grants):
        raise TaskBoundaryError("remote_stop_binding_invalid")
    issued = {grant["id"] for grant in grants}
    results = step_results(connection, operation)
    started = {result.grant_id for result in results.values()}
    if (not started <= issued or set(receipt.closed_grant_ids) != issued - started
            or len(receipt.closed_grant_ids) != len(issued - started)
            or receipt.state.unregistered_resources
            or any(result.status not in {"succeeded", "failed_known"} for result in results.values())
            or receipt.result_digests != {step: delivery_digest(result) for step, result in results.items()}):
        raise TaskBoundaryError("remote_stop_unconfirmed")

    # 部分更新仍需核对实际版本并审批恢复方案。只有最终健康验证成功且现场一致才能确认生效并解除占用。
    released_active = False
    if all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps):
        from modules.delivery.deployment_control import confirm_deployment_in_uow

        last_result = results[plan.value.steps[-1].step_id]
        if receipt.state != last_result.state:
            raise TaskBoundaryError("remote_stop_unconfirmed")
        confirm_deployment_in_uow(
            connection,
            binding.binding_id,
            plan.value,
            approval,
            confirmed_at=last_result.observed_at,
        )
        released_active = True
    append_event(connection, command_id=cancellation["command_id"], project_id=credential["project_id"],
        aggregate_kind="deployment", aggregate_id=operation, aggregate_version=receipt.control_revision,
        event_id="deployment-stop-" + operation, event_type="deployment.stopped",
        schema_version="deployment-stop-r1", payload=receipt)
    if client is not None:
        if released_active:
            from modules.delivery.waking import wake_host_capacity_waiters_in_uow

            target = read_target(connection, credential["project_id"], binding.target_id, binding.installation_id)
            wake_host_capacity_waiters_in_uow(
                connection, target.physical_host_id, f"stop-{operation}", client=client,
            )
        else:
            from modules.delivery.waking import wake_environment_waiters_in_uow

            wake_environment_waiters_in_uow(
                connection,
                credential["project_id"],
                binding.binding_id,
                f"stop-{operation}",
                client=client,
                wake_deliveries=False,
                wake_incidents=True,
            )
    return response
