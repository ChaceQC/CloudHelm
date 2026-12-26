"""Original-operation receipts and human closeout for the pre-runtime scope."""

from sqlalchemy import func, select, update

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import (
    deployment_approvals, deployment_closeouts, environment_bindings, environment_revisions,
)
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_tables import remote_closeouts, remote_grants
from modules.delivery.target_facts import read_target
from modules.identity.actors import AuthenticatedActor
from packages.contracts.deployments.closeout import (
    DeploymentCloseout,
    RemoteCloseoutReceipt,
    archive_closeout_scope,
)


def original_deployment(connection, project_id, operation_id):
    row = connection.execute(select(deployment_approvals).where(
        deployment_approvals.c.project_id == project_id,
        deployment_approvals.c.value_json["operation_id"].astext == operation_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("deployment_operation_not_found", status_code=404)
    plan = read_object(connection, project_id, "plan", row["plan_id"])
    approval = read_object(connection, project_id, "approval", row["plan_id"]).value
    if (approval.operation_id != operation_id or approval.plan_id != plan.object_id
            or approval.plan_digest != plan.digest or approval.binding_id != plan.value.binding.binding_id
            or approval.config_revision_id != plan.value.configuration.configuration.config_revision_id):
        raise TaskBoundaryError("deployment_approval_digest_mismatch")
    return row, plan, approval


def original_remote_operation(connection, credential, operation_id):
    """Resolve the immutable original inputs without reviving the old approver."""
    row, plan, approval = original_deployment(connection, credential["project_id"], operation_id)
    binding = plan.value.binding
    if binding.target_id != credential["target_id"] or binding.installation_id != credential["installation_id"]:
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    return row, plan, approval


def operation_closed(connection, operation_id):
    return (connection.scalar(select(remote_closeouts.c.id).where(remote_closeouts.c.id == operation_id)) is not None
        or connection.scalar(select(deployment_closeouts.c.operation_id).where(
            deployment_closeouts.c.operation_id == operation_id)) is not None)


def require_open_operation(connection, operation_id):
    from modules.delivery.cancel_application import cancellation_status

    if operation_closed(connection, operation_id):
        raise TaskBoundaryError("deployment_operation_closed")
    if cancellation_status(connection, operation_id):
        raise TaskBoundaryError("deployment_cancel_requested")


def closeout_matches_results(receipt, results):
    if receipt.stopped_before_migration:
        return (
            set(receipt.started_step_ids) == results.keys()
            and all(
                value.status in {"succeeded", "failed_known"}
                and value.grant_id in receipt.closed_grant_ids
                for value in results.values()
            )
        )
    if results.keys() - {"artifact_prepare"}:
        return False
    archive = results.get("artifact_prepare")
    return archive is None or (
        archive.status in {"running", "unknown", "failed_known"}
        and archive.grant_id in receipt.closed_grant_ids
    )


def accept_remote_closeout(uow, credential, receipt):
    # HTTP 契约已在进入应用层前校验过回执结构。
    connection = uow.connection
    _, plan, approval = original_remote_operation(connection, credential, receipt.operation_id)
    row, binding = lock_binding(connection, credential["project_id"], plan.value.binding.binding_id)
    fence = {"operation_id": approval.operation_id, "plan_digest": plan.digest,
        "binding_id": binding.binding_id, "target_id": binding.target_id,
        "installation_id": binding.installation_id, "executor_instance": plan.value.executor_instance,
        "generation": plan.value.generation}
    if (any(getattr(receipt, key) != value for key, value in fence.items())
            or receipt.fence_digest != delivery_digest(fence)):
        raise TaskBoundaryError("remote_closeout_binding_invalid")
    digest = delivery_digest(receipt)
    previous = connection.execute(select(remote_closeouts).where(
        remote_closeouts.c.id == receipt.operation_id)).mappings().one_or_none()
    if previous is not None:
        if (previous["operation_id"] != receipt.operation_id or previous["digest"] != digest
                or previous["value_json"] != receipt.model_dump(mode="json")):
            raise TaskBoundaryError("remote_message_identity_conflict")
        return {"digest": digest, "status": "received"}
    state = plan.value.expected_state
    if receipt.stopped_before_migration:
        from modules.delivery.cancel_application import stop_receipt

        stopped = stop_receipt(connection, receipt.operation_id)
        if not stopped or stopped.state != state:
            raise TaskBoundaryError("remote_closeout_scope_invalid")
    if (receipt.scope != archive_closeout_scope(plan.value)
            or (receipt.scope == "upgrade_before_runtime" and receipt.retained_state_digest != plan.value.expected_state_digest)
            or receipt.environment_revision != state.environment_revision + 1
            or receipt.retained_resources.disk_bytes != plan.value.configuration.resources.disk_bytes):
        raise TaskBoundaryError("remote_closeout_scope_invalid")
    revision = connection.execute(select(environment_revisions).where(
        environment_revisions.c.operation_id == receipt.operation_id)).mappings().one_or_none()
    if (
        revision is None
        or revision["binding_id"] != binding.binding_id
        or revision["plan_id"] != plan.object_id
        or revision["environment_revision"] != receipt.environment_revision
        or row["active_operation_id"] != receipt.operation_id
        or row["environment_revision"] != receipt.environment_revision
        or row["target_plan_id"] != plan.object_id
        or row["target_release_id"] != plan.value.release_id
        or row["target_config_revision_id"] != approval.config_revision_id
    ):
        raise TaskBoundaryError("remote_closeout_revision_mismatch")
    all_grants = connection.execute(
        select(remote_grants).where(remote_grants.c.operation_id == receipt.operation_id)
    ).mappings().all()
    allowed_steps = (
        {"artifact_prepare", "runtime_input_check"}
        if receipt.stopped_before_migration
        else {"artifact_prepare"}
    )
    if any(grant["step_id"] not in allowed_steps for grant in all_grants):
        raise TaskBoundaryError("remote_closeout_runtime_started")
    if any(grant["digest"] != delivery_digest(grant["value_json"]) for grant in all_grants):
        raise TaskBoundaryError("remote_closeout_grants_invalid")
    all_grant_ids = {grant["id"] for grant in all_grants}
    closed_grant_ids = set(receipt.closed_grant_ids)
    if not closed_grant_ids <= all_grant_ids:
        raise TaskBoundaryError("remote_closeout_grants_invalid")
    from modules.delivery.remote_store import save_projection, step_results

    results = step_results(connection, receipt.operation_id)
    if results.keys() - allowed_steps:
        raise TaskBoundaryError("remote_closeout_runtime_started")
    if any(value.grant_id not in closed_grant_ids for value in results.values()):
        raise TaskBoundaryError("remote_closeout_grants_invalid")
    if not closeout_matches_results(receipt, results):
        raise TaskBoundaryError("remote_closeout_runtime_started")

    save_projection(connection, remote_closeouts, credential, receipt.operation_id, receipt, receipt.operation_id)
    return {"digest": digest, "status": "received"}


def close_deployment(context, plan_id, request):
    if not isinstance(context.actor, AuthenticatedActor) or context.actor.principal.kind != "human":
        raise TaskBoundaryError("deployment_closeout_requires_human", status_code=403)
    connection = context.uow.connection
    plan = read_object(connection, context.project_id, "plan", plan_id)
    approval = read_object(connection, context.project_id, "approval", plan_id).value
    if request.plan_digest != plan.digest or approval.plan_digest != plan.digest:
        raise TaskBoundaryError("deployment_approval_digest_mismatch", status_code=422)
    row, binding = lock_binding(connection, context.project_id, plan.value.binding.binding_id)
    receipt_row = connection.execute(select(remote_closeouts).where(
        remote_closeouts.c.id == approval.operation_id)).mappings().one_or_none()
    if receipt_row is None:
        raise TaskBoundaryError("remote_closeout_receipt_missing")
    receipt = RemoteCloseoutReceipt.model_validate(receipt_row["value_json"])
    if (receipt_row["operation_id"] != approval.operation_id or receipt.operation_id != approval.operation_id
            or receipt.plan_digest != plan.digest or receipt.binding_id != binding.binding_id
            or receipt_row["digest"] != delivery_digest(receipt) or request.receipt_digest != receipt_row["digest"]):
        raise TaskBoundaryError("remote_closeout_receipt_mismatch")
    previous_id = connection.scalar(select(deployment_closeouts.c.operation_id).where(
        deployment_closeouts.c.operation_id == approval.operation_id))
    if previous_id is not None:
        previous = read_object(connection, context.project_id, "closeout", previous_id)
        if (previous.value.plan_id != plan_id or previous.value.plan_digest != request.plan_digest
                or previous.value.receipt_digest != request.receipt_digest):
            raise TaskBoundaryError("deployment_closeout_identity_conflict")
        return previous
    revision = connection.execute(select(environment_revisions).where(
        environment_revisions.c.operation_id == approval.operation_id)).mappings().one_or_none()
    if (
        revision is None
        or revision["binding_id"] != binding.binding_id
        or revision["plan_id"] != plan_id
        or revision["environment_revision"] != plan.value.expected_state.environment_revision + 1
        or receipt.environment_revision != revision["environment_revision"]
        or row["environment_revision"] != revision["environment_revision"]
        or row["active_operation_id"] != approval.operation_id
        or row["target_plan_id"] != plan_id
        or row["target_release_id"] != plan.value.release_id
        or row["target_config_revision_id"] != approval.config_revision_id
    ):
        raise TaskBoundaryError("deployment_closeout_revision_mismatch")
    from modules.delivery.remote_store import step_results

    if not closeout_matches_results(receipt, step_results(connection, approval.operation_id)):
        raise TaskBoundaryError("remote_closeout_runtime_started")
    value = DeploymentCloseout(operation_id=approval.operation_id, plan_id=plan_id, plan_digest=plan.digest,
        binding_id=binding.binding_id, target_id=binding.target_id, installation_id=binding.installation_id,
        receipt_digest=receipt_row["digest"], retained_resources=receipt.retained_resources,
        environment_revision=revision["environment_revision"], closed_by_user_id=context.actor.principal.subject_id,
        closed_at=connection.scalar(select(func.clock_timestamp())))
    result = write_object(context, "closeout", approval.operation_id, value)
    changed = connection.execute(update(environment_bindings).where(
        environment_bindings.c.binding_id == binding.binding_id,
        environment_bindings.c.active_operation_id == approval.operation_id,
        environment_bindings.c.environment_revision == revision["environment_revision"],
    ).values(
        active_operation_id=None,
        target_plan_id=None,
        target_release_id=None,
        target_config_revision_id=None,
    ))
    if changed.rowcount != 1:
        raise TaskBoundaryError("deployment_closeout_revision_mismatch")
    autopilot_client = getattr(context, "autopilot_client", None)
    if autopilot_client is not None:
        def _wake_after_closeout() -> None:
            from modules.delivery.waking import wake_host_capacity_waiters_in_uow

            target = read_target(
                context.uow.connection, context.project_id, binding.target_id, binding.installation_id,
            )
            wake_host_capacity_waiters_in_uow(
                context.uow,
                target.physical_host_id,
                f"closeout-{approval.operation_id}",
                client=autopilot_client,
            )

        callbacks = getattr(context, "post_save_callbacks", None)
        if callbacks is not None:
            callbacks.append(_wake_after_closeout)
        else:
            _wake_after_closeout()
    return result
