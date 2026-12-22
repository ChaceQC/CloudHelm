"""Read the original approval, execution revision and recorded executor observations."""

from datetime import timedelta

from sqlalchemy import and_, func, select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import closeout_matches_results
from modules.delivery.deployment_prepare import latest_plan_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import deployment_approvals, deployment_closeouts, environment_revisions, releases
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_tables import remote_closeouts, remote_grants
from modules.delivery.target_facts import latest_observation
from packages.contracts.p1.closeout_contracts import RemoteCloseoutReceipt
from packages.contracts.p1.delivery_records import DeploymentStepProgress, DeploymentView


def _execution(connection, project_id, plan, binding_row, approval):
    if approval is None:
        return "approval_pending", None, {}
    operation = approval.operation_id
    revisions, closed, receipts = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    revision = connection.execute(
        select(revisions.environment_revision, closed.operation_id.label("closed"), receipts.digest, receipts.value_json)
        .select_from(environment_revisions)
        .outerjoin(deployment_closeouts, and_(closed.operation_id == revisions.operation_id, closed.project_id == project_id))
        .outerjoin(remote_closeouts, receipts.id == revisions.operation_id)
        .where(revisions.operation_id == operation, revisions.plan_id == plan.plan_id,
               revisions.binding_id == plan.binding.binding_id)
    ).mappings().one_or_none()
    if revision is None:
        return "awaiting_remote_agent", None, {}

    from modules.delivery.remote_store import step_results

    results = step_results(connection, operation)
    if revision["closed"] is not None:
        status = "closed_retained"
    elif revision["value_json"] is not None:
        status = "closeout_pending"
    elif any(value.status == "unknown" for value in results.values()):
        status = "needs_reconciliation"
    elif "service_update" in results and results["service_update"].status == "failed_known":
        status = "partially_applied"
    elif any(value.status == "failed_known" for value in results.values()):
        status = "failed_known"
    elif all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
        status = "succeeded"
    elif binding_row is not None and binding_row["active_operation_id"] == operation:
        status = "execution_registered"
    else:
        status = "awaiting_remote_agent"
    return status, revision, results


def project_deployment_status(connection, project_id, plan_value, binding_row, approval):
    status = _execution(connection, project_id, plan_value, binding_row, approval)[0]
    if approval and status not in ("succeeded", "closeout_pending", "closed_retained"):
        return cancellation_status(connection, approval.operation_id) or status
    return status


def _step_progress(connection, steps, operation_id, results, receipt):
    issued = set()
    if operation_id and receipt is None and len(results) < len(steps):
        issued = set(connection.scalars(select(remote_grants.c.step_id).where(
            remote_grants.c.operation_id == operation_id).distinct()))
    for step in steps:
        result = results.get(step.step_id)
        status = "permit_issued" if step.step_id in issued else "not_started"
        reason = observed_at = None
        if result:
            status, reason, observed_at = result.status, result.reason_code, result.observed_at
        # A closeout proves the process stopped, never that the step succeeded or failed.
        if receipt and (status == "running" or status == "not_started" and step.step_id in receipt.started_step_ids):
            status, reason, observed_at = "unknown", "remote_step_result_unconfirmed", receipt.observed_at
        yield DeploymentStepProgress(step_id=step.step_id, status=status, reason_code=reason, observed_at=observed_at)


def deployment_view(connection, project_id, plan_id):
    plan = read_object(connection, project_id, "plan", plan_id)
    row, binding = lock_binding(connection, project_id, plan.value.binding.binding_id)
    approved = connection.scalar(select(deployment_approvals.c.plan_id).where(
        deployment_approvals.c.plan_id == plan_id, deployment_approvals.c.project_id == project_id))
    approval = read_object(connection, project_id, "approval", plan_id).value if approved else None
    operation_id = approval.operation_id if approval else None
    status, revision, results = _execution(connection, project_id, plan.value, row, approval)
    receipt = None
    if revision and revision["value_json"] is not None:
        receipt = RemoteCloseoutReceipt.model_validate(revision["value_json"])
        if (receipt.operation_id != operation_id or receipt.plan_digest != plan.digest
                or receipt.binding_id != binding.binding_id or receipt.environment_revision != revision["environment_revision"]
                or delivery_digest(receipt) != revision["digest"]):
            raise TaskBoundaryError("remote_closeout_receipt_mismatch")
    pending = (status == "closeout_pending"
               and row["active_operation_id"] == operation_id and row["environment_revision"] == receipt.environment_revision
               and closeout_matches_results(receipt, results))

    observation = latest_observation(connection, binding, current_only=True)
    state = "missing"
    if observation is not None:
        now = connection.scalar(select(func.clock_timestamp()))
        state = "current" if observation.observed_at <= now < observation.observed_at + timedelta(seconds=60) else "stale"
        if not observation.reconciled:
            state = "unknown"
    cancellation = cancellation_status(connection, operation_id) if operation_id else None
    if cancellation and receipt:
        cancellation = "stopped"
    recoverable = []
    if (cancellation == "stopped" and state == "current" and row["active_operation_id"] == operation_id
            and not receipt and not observation.state.unregistered_resources):
        from modules.delivery.deployment_planning import deployment_baseline

        for release_id in dict.fromkeys((plan.value.release_id, plan.value.expected_state.release_id)):
            if not release_id:
                continue
            manifest = read_object(connection, project_id, "release", release_id).value
            try:
                deployment_baseline(connection, project_id, row, observation, operation_id, manifest, plan.value.configuration)
            except TaskBoundaryError:
                continue
            recoverable.append(release_id)
    node_runner_id = connection.scalar(select(releases.c.value_json["node_runner_id"].astext).where(
        releases.c.project_id == project_id, releases.c.release_id == plan.value.release_id))
    return DeploymentView(plan=plan, approval=approval, operation_id=operation_id, status=status,
        node_runner_id=node_runner_id,
        observed_state=observation.state if observation else None, observed_at=observation.observed_at if observation else None,
        observed_state_digest=delivery_digest(observation.state) if observation else None,
        recovery_release_ids=tuple(recoverable),
        control_revision=plan.value.expected_state.environment_revision + 1 + int(bool(cancellation)) if approval else None,
        cancellation_status=cancellation,
        environment_revision=row["environment_revision"],
        execution_revision=revision["environment_revision"] if revision else None,
        observed_environment_revision=observation.state.environment_revision if observation else None,
        observation_status=state,
        step_progress=tuple(_step_progress(connection, plan.value.steps, operation_id, results, receipt)),
        closeout_receipt=receipt if pending else None,
        closeout_receipt_digest=revision["digest"] if pending else None,
        latest_readiness=latest_plan_readiness(connection, project_id, plan_id))
