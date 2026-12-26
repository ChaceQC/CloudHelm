"""Original-operation receipts and human closeout for the pre-runtime scope."""

from sqlalchemy import func, select, update

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import (
    deployment_approvals, deployment_closeouts, environment_bindings, environment_revisions,
)
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_tables import remote_closeouts, remote_grants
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
        return (set(receipt.started_step_ids) == results.keys()
            and all(value.status in {"succeeded", "failed_known"} and value.grant_id in receipt.closed_grant_ids
                for value in results.values()))
    if results.keys() - {"artifact_prepare"}:
        return False
    archive = results.get("artifact_prepare")
    return (receipt.scope == "first_install_before_runtime" or archive is None
        or (archive.status in {"running", "unknown"} and archive.grant_id in receipt.closed_grant_ids))


def accept_remote_closeout(uow, credential, receipt):
    # The HTTP contract validates the receipt once before entering this application method.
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
    if (revision is None or revision["binding_id"] != binding.binding_id
            or revision["plan_id"] != plan.object_id or revision["environment_revision"] != receipt.environment_revision
            or row["active_operation_id"] != receipt.operation_id
            or row["environment_revision"] != receipt.environment_revision
            or row["release_id"] != plan.value.release_id
            or row["config_revision_id"] != approval.config_revision_id):
        raise TaskBoundaryError("remote_closeout_revision_mismatch")
    grants = connection.execute(select(remote_grants).where(
        remote_grants.c.id.in_(receipt.closed_grant_ids))).mappings().all()
    if (len(grants) != len(receipt.closed_grant_ids)
            or any(grant["operation_id"] != receipt.operation_id
                   or (not receipt.stopped_before_migration and receipt.scope == "upgrade_before_runtime"
                       and grant["step_id"] != "artifact_prepare")
                   or grant["digest"] != delivery_digest(grant["value_json"]) for grant in grants)):
        raise TaskBoundaryError("remote_closeout_grants_invalid")
    from modules.delivery.remote_store import save_projection, step_results

    if not closeout_matches_results(receipt, step_results(connection, receipt.operation_id)):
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
    if (revision is None or revision["binding_id"] != binding.binding_id or revision["plan_id"] != plan_id
            or revision["environment_revision"] != plan.value.expected_state.environment_revision + 1
            or receipt.environment_revision != revision["environment_revision"]
            or row["environment_revision"] != revision["environment_revision"]
            or row["active_operation_id"] != approval.operation_id
            or row["release_id"] != plan.value.release_id or row["config_revision_id"] != approval.config_revision_id):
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
    original = plan.value.expected_state
    changed = connection.execute(update(environment_bindings).where(
        environment_bindings.c.binding_id == binding.binding_id,
        environment_bindings.c.active_operation_id == approval.operation_id,
        environment_bindings.c.environment_revision == revision["environment_revision"],
    ).values(active_operation_id=None, release_id=original.release_id, config_revision_id=original.config_revision_id))
    if changed.rowcount != 1:
        raise TaskBoundaryError("deployment_closeout_revision_mismatch")
    return result
