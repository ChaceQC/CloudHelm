"""Bounded immutable channel projections and original approved operation lookup."""

from sqlalchemy import DateTime, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from database.commands import get_by_id
from database.json_access import json_int, json_path, json_text
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.closeout_application import original_remote_operation
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import (
    approval_operation_id,
    binding_installation_id,
    binding_target_id,
    plan_binding_id,
    read_object,
)
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_authorizations,
    environment_bindings,
)
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_tables import remote_closeouts, remote_results
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.identity.tables import project_policies
from modules.sync.tables import event_log
from packages.contracts.nodes.remote_channel import RemotePlan, RemoteStepResult


def save_projection(connection, table, credential, key, value, operation=None, step=None):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    digest = delivery_digest(value)
    connection.execute(insert(table).values(id=key, credential_id=credential["credential_id"], operation_id=operation,
        step_id=step, digest=digest, value_json=value).on_conflict_do_nothing())
    saved = connection.execute(select(table).where(table.c.id == key)).mappings().one()
    if saved["digest"] != digest or saved["credential_id"] != credential["credential_id"]:
        raise TaskBoundaryError("remote_message_identity_conflict")


def pending_operations(connection, project_id, target):
    approvals, plans, bindings = deployment_approvals.c, deployment_plans.c, environment_bindings.c
    auth = environment_authorizations.c
    latest_auth = (
        select(
            auth.binding_id,
            auth.project_id,
            auth.revision,
            auth.command_id,
            auth.scope,
            auth.updated_by,
        )
        .distinct(auth.binding_id)
        .order_by(auth.binding_id, auth.revision.desc())
        .subquery("latest_env_auth")
    )
    approval, plan = approvals.value_json, plans.value_json
    operation_id = approval_operation_id()
    cancelled = select(event_log.c.event_id).where(
        event_log.c.project_id == approvals.project_id,
        event_log.c.aggregate_kind == "deployment",
        event_log.c.aggregate_id == operation_id,
        event_log.c.event_type == "deployment.cancel_requested",
    ).exists()
    stopped = select(event_log.c.event_id).where(
        event_log.c.project_id == approvals.project_id,
        event_log.c.aggregate_kind == "deployment",
        event_log.c.aggregate_id == operation_id,
        event_log.c.event_type == "deployment.stopped",
    ).exists()
    candidates = (select(operation_id, cancelled)
        .join(deployment_plans, and_(plans.plan_id == approvals.plan_id, plans.project_id == approvals.project_id))
        .join(environment_bindings, and_(
            bindings.binding_id == plan_binding_id(),
            bindings.binding_id == json_text(approval, "binding_id"),
            bindings.project_id == approvals.project_id,
        ))
        .join(project_policies, project_policies.c.project_id == approvals.project_id)
        .outerjoin(
            latest_auth,
            and_(
                latest_auth.c.binding_id == bindings.binding_id,
                latest_auth.c.project_id == approvals.project_id,
            ),
        )
        .where(approvals.project_id == project_id,
            bindings.value_json == json_path(plan, "binding"),
            binding_target_id() == target.target_id,
            binding_installation_id() == target.installation_id,
            json_text(plan, "executor_instance") == target.executor_instance,
            json_int(plan, "generation") == target.generation,
            ~select(remote_closeouts.c.id).where(remote_closeouts.c.id == operation_id).exists(),
            ~select(deployment_closeouts.c.operation_id).where(
                deployment_closeouts.c.operation_id == operation_id).exists()))
    unstarted = and_(~cancelled, bindings.active_operation_id.is_not_distinct_from(json_text(plan, "recovery_of")),
        json_int(plan, "expected_state", "environment_revision") == bindings.environment_revision)
    preauth_rev = json_text(approval, "preauthorization_revision")
    preauth_cmd = json_text(approval, "preauthorization_command_id")
    preauth_live = or_(
        preauth_rev.is_(None),
        and_(
            latest_auth.c.revision.is_not(None),
            latest_auth.c.scope.is_not(None),
            latest_auth.c.revision == json_int(approval, "preauthorization_revision"),
            latest_auth.c.updated_by == json_text(approval, "approver_user_id"),
            or_(preauth_cmd.is_(None), latest_auth.c.command_id == preauth_cmd),
            json_text(latest_auth.c.scope, "expires_at").cast(DateTime(timezone=True)) > func.now(),
        ),
    )
    live = and_(json_text(approval, "expires_at").cast(DateTime(timezone=True)) > func.now(),
        json_text(plan, "start_before").cast(DateTime(timezone=True)) > func.now(),
        json_int(approval, "authorization_revision") == project_policies.c.authorization_revision,
        json_int(approval, "policy_revision") == project_policies.c.policy_revision,
        preauth_live)
    # 许可过期后仍需核对原操作。停止已确认的操作由单独审批的恢复计划接替。
    active = and_(bindings.active_operation_id == operation_id, ~stopped)
    rows = connection.execute(candidates.where(or_(active, and_(unstarted, live)))
        .order_by(cancelled.desc(), approvals.created_at, approvals.plan_id).limit(129)).all()
    if len(rows) > 128:
        raise TaskBoundaryError("remote_plan_scope_exceeded")
    if not rows:
        # 没有可执行计划时只保留最近一次审批的诊断。
        rows = connection.execute(candidates.where(unstarted, ~live).order_by(
            approvals.created_at.desc(), approvals.plan_id.desc()).limit(1)).all()
    return rows


def approved_operation(uow, credential, operation):
    row, plan, approval = original_remote_operation(uow.connection, credential, operation)
    return approval_context(uow, row), plan, approval


def approval_context(uow, row):
    try:
        actor = actor_for_command(uow, row["command_id"])
        context = delivery_context(uow, actor, row["project_id"], "deployment.approve")
    except IdentityError:
        raise TaskBoundaryError("deployment_approval_credential_not_current") from None
    context.envelope = get_by_id(uow.connection, row["command_id"]).envelope
    return context


def package_plan(connection, plan, approval):
    manifest = read_object(connection, plan.value.project_id, "release", plan.value.release_id).value
    return RemotePlan(operation_id=approval.operation_id, plan_digest=plan.digest, plan=plan.value,
        manifest=manifest, approval=approval)


def _terminal_fact_payload(report: RemoteStepResult) -> dict:
    return report.model_dump(mode="json", exclude={"observed_at"})


def step_results(connection, operation):
    rows = connection.execute(select(remote_results.c.value_json).where(
        remote_results.c.operation_id == operation).limit(257)).scalars().all()
    if len(rows) > 256:
        raise TaskBoundaryError("remote_result_scope_exceeded")
    latest = {}
    # 优先保留终态结果，其次核对结果，最后是运行中回报；同一终态仅观测时间不同时视为幂等重放。
    reports = (RemoteStepResult.model_validate(row) for row in rows)
    for value in sorted(reports, key=lambda report: (report.observed_at, delivery_digest(report))):
        previous = latest.get(value.step_id)
        if previous is not None and (
            previous.operation_id != value.operation_id or previous.plan_digest != value.plan_digest
            or previous.input_digest != value.input_digest or previous.grant_id != value.grant_id
            or previous.executor_instance != value.executor_instance or previous.generation != value.generation
        ):
            raise TaskBoundaryError("remote_terminal_fact_conflict")
        if previous is not None and previous.status in {"succeeded", "failed_known"}:
            if (
                value.status in {"succeeded", "failed_known"}
                and _terminal_fact_payload(previous) != _terminal_fact_payload(value)
            ):
                raise TaskBoundaryError("remote_terminal_fact_conflict")
            continue
        if previous is not None and previous.status == "unknown" and value.status == "running":
            continue
        latest[value.step_id] = value
    return latest
