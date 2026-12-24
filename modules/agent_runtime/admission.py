"""Fresh Task, identity and spending admission for every actual outbound attempt."""

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import exists, func, insert, select, update

from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_ordinary_progress, task_resource
from modules.identity.actors import actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.operations.budget_tables import emergency_budgets
from modules.operations.repair_tables import incident_repairs
from modules.operations.tables import incidents
from modules.sync.events import append_event
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import AgentRunEventPayload
from .billing import minimum_reservation, model_request_cost
from .context import ContextReadSpec, check_context_binding_in_uow
from .input_scope import request_for_current_input
from .model_config_store import ResolvedModelBinding, effective_request_options, load_binding_for_policy
from .model_config_tables import model_config_revisions
from .tables import agent_model_requests, agent_runs, agent_sessions


class RunDisqualified(TaskBoundaryError):
    """Current Run is no longer live/authorized/fenced and must stop immediately."""

    _stop_run = True


def current_run(uow, run_id, *, receiving_reply=False):
    """Identity/policy -> Task -> Session/Run, in the existing lock order."""
    assert_runtime_ready(uow.connection, role="worker")
    source, start = uow.connection.execute(select(agent_runs.c.source_command_id, agent_runs.c.start_json).where(
        agent_runs.c.run_id == run_id)).one()
    request = RuntimeStartRequest.model_validate(start)
    incoming = request.runtime_input
    try:
        actor = actor_for_command(uow, source)
        task, authorization = lock_task_access(uow, actor, incoming.task_id, "task.command")
        if request.policy.role == "deployment_planner":
            authorize_current(uow, actor, task_resource(task), "project.manage")
            authorize_current(uow, actor, task_resource(task), "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
        if request.policy.role == "operator":
            authorize_current(uow, actor, task_resource(task), "incident.respond")
            authorize_current(uow, actor, task_resource(task), "operation.query")
    except IdentityError as error:
        raise RunDisqualified(error.code, status_code=error.status_code) from None
    if request.context.permission_revision != authorization.envelope.permission_revision:
        raise RunDisqualified("agent_context_permission_changed")
    try:
        # 先检查整个任务能否继续，再按工作项核对原 Run 的输入版本。
        check_ordinary_progress(task, expected_version=task["version"],
            allowed_states=("active", "paused") if receiving_reply else ("active",),
            expected_control_revision=incoming.expected_task_control_revision,
            expected_input_validity_revision=task["input_validity_revision"])
        request = request_for_current_input(uow.connection, task, request)
    except TaskBoundaryError as error:
        raise RunDisqualified(error.code, status_code=error.status_code) from None
    from modules.workspaces.handoff_gates import require_agent_workspace

    if request.policy.role == "developer":
        try:
            require_agent_workspace(uow.connection, incoming.task_id, request.context.work_item_id)
        except TaskBoundaryError as error:
            raise RunDisqualified(error.code, status_code=error.status_code) from None
    session = uow.connection.execute(select(agent_sessions).where(
        agent_sessions.c.session_id == incoming.session_id).with_for_update()).mappings().one()
    run = uow.connection.execute(select(agent_runs).where(
        agent_runs.c.run_id == run_id).with_for_update()).mappings().one()
    if session.get("deleted_at") is not None:
        raise RunDisqualified("agent_run_not_current")
    if run.get("cancel_requested_at") is not None:
        raise RunDisqualified("agent_run_cancelled")
    if task["state"] == "paused" and run["state"] != "running":
        raise RunDisqualified("task_paused")
    if (session["version"] != incoming.expected_session_version
            or session["history_key"] != incoming.committed_history.digest
            or session["task_id"] != incoming.task_id or run["state"] not in {"queued", "running"}):
        raise RunDisqualified("agent_run_not_current")
    now = uow.connection.scalar(select(func.clock_timestamp()))
    return task, session, run, request, now


def _check_config_deletion(connection, binding: ResolvedModelBinding) -> None:
    # 同 ID 重建配置后，删除前的修订仍只用于历史查询和计费。
    r = model_config_revisions.c
    if connection.scalar(select(exists().where(
        r.config_id == binding.config_id,
        r.revision >= int(binding.config_revision),
        r.deleted_at.is_not(None),
    ))):
        raise TaskBoundaryError("agent_model_configuration_disabled")


def check_new_run_budget(
    connection, task, budget, policy, *, item, assignment, context_limit=None,
    binding: ResolvedModelBinding | None = None,
):
    """新 Run 只检查可用额度，真正发请求时按请求大小重新检查并预留。"""
    _request_budget(connection, task, budget, policy, item["work_item_id"], assignment,
                    binding=binding, context_limit=context_limit)


def _request_budget(connection, task, budget, policy, item_id, assignment, *, context_limit,
                    binding=None, run_id=None, body_bytes=0):
    # 任务锁一直持有到请求登记提交，审批和结算也使用这把锁。
    resolved = binding if binding is not None else load_binding_for_policy(
        connection, policy, project_id=task["project_id"],
    )
    _check_config_deletion(connection, resolved)
    pricing = resolved.model.pricing
    if pricing.basis in {"custom", "official_snapshot"} and pricing.currency != budget.currency:
        raise TaskBoundaryError("agent_budget_currency_unsupported")
    if pricing.basis == "free":
        return Decimal(0), None
    incident_id = connection.scalar(select(incident_repairs.c.incident_id).where(
        incident_repairs.c.task_id == task["task_id"]))
    reserved = Decimal(0)
    if incident_id or assignment is not None or policy.role in {"coordinator", "operator", "deployment_planner"}:
        reserved = minimum_reservation(resolved.model, body_bytes, policy.max_output_tokens,
            service_tier=effective_request_options(resolved, policy).service_tier)
        if reserved is None:
            raise TaskBoundaryError("model_pricing_unavailable")
    cost = model_request_cost(budget.currency)
    budget_limit = Decimal(budget.amount)
    if run_id is None and context_limit is not None:
        budget_limit = min(budget_limit, context_limit)
    remaining = [budget_limit - func.coalesce(func.sum(cost), 0)]
    if run_id is not None:
        same_run = agent_model_requests.c.run_id == run_id
        remaining.append(context_limit - func.coalesce(func.sum(cost).filter(same_run), 0))
    if assignment is not None and assignment.budget_limit is not None and policy.role != "coordinator":
        start = agent_runs.c.start_json
        same_item = ((start["context"]["work_item_id"].astext == item_id)
                     & (start["policy"]["role"].astext != "coordinator"))
        remaining.append(Decimal(assignment.budget_limit) - func.coalesce(func.sum(cost).filter(same_item), 0))
    available = connection.scalar(select(func.least(*remaining))
        .select_from(agent_model_requests.join(agent_runs).join(agent_sessions))
        .where(agent_sessions.c.task_id == task["task_id"], agent_model_requests.c.emergency_budget_id.is_(None)))
    if available > 0 and reserved <= available:
        return reserved, None
    if incident_id:
        # 一次请求只用一笔授权，先选足够支付且最早到期的那笔。
        fund = emergency_budgets.c
        balance = fund.amount - func.coalesce(func.sum(cost), 0)
        budget_id = connection.scalar(select(fund.budget_id)
            .select_from(emergency_budgets.join(incidents, incidents.c.incident_id == fund.incident_id)
                         .outerjoin(agent_model_requests))
            .where(fund.task_id == task["task_id"], fund.incident_id == incident_id,
                   incidents.c.status.in_(("investigating", "observing")),
                   fund.status == "approved", fund.currency == budget.currency, fund.expires_at > func.clock_timestamp())
            .group_by(fund.budget_id).having(balance > 0, balance >= reserved)
            .order_by(fund.expires_at, fund.budget_id).limit(1))
        if budget_id:
            return reserved, budget_id
    raise TaskBoundaryError("model_budget_exhausted")


class RuntimeAdmission:
    def __init__(self, engine, run_id):
        self.engine, self.run_id = engine, run_id

    async def model_request(self, body_digest: str, body_bytes: int, *, read_spec: ContextReadSpec) -> str:
        with UnitOfWork(self.engine) as uow:
            task, _, run, request, _ = current_run(uow, self.run_id)
            check_context_binding_in_uow(uow, task, run, read_spec)
            policy, context = request.policy, request.context
            declaration = read_declaration(uow.connection, task)
            if context.budget_currency != declaration.budget.currency:
                raise TaskBoundaryError("agent_budget_currency_unsupported")
            reserved, budget_id = _request_budget(
                uow.connection, task, declaration.budget, policy, context.work_item_id,
                context.work_item_spec.assignment if context.work_item_spec else None,
                context_limit=context.budget_limit, run_id=self.run_id, body_bytes=body_bytes,
            )
            record_id = "request-" + uuid4().hex
            next_count = run["request_count"] + 1
            uow.connection.execute(insert(agent_model_requests).values(
                request_record_id=record_id, run_id=self.run_id, emergency_budget_id=budget_id,
                request_sequence=next_count, body_digest=body_digest,
                body_bytes=body_bytes, reserved_cost=reserved, state="unknown"))
            uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == self.run_id).values(
                request_count=next_count, reserved_cost=run["reserved_cost"] + reserved))
            append_event(uow.connection, command_id=run["source_command_id"], project_id=task["project_id"],
                aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1 + next_count,
                event_id="agent-run-req-" + record_id, event_type="agent_run.model_request_admitted",
                schema_version="p2-agent-run-event-r1", payload=AgentRunEventPayload(
                    run_id=self.run_id, session_id=request.runtime_input.session_id,
                    task_id=task["task_id"], state="running"))
        return record_id

    async def tool(self, name: str) -> None:
        from modules.tool_gateway.web_tools import (
            read_project_web_policy_in_uow,
            task_has_web_read_capability_in_uow,
        )
        from packages.contracts.p2.web_tools import WEB_TOOL_ACTIONS

        with UnitOfWork(self.engine) as uow:
            task, _, _, request, _ = current_run(uow, self.run_id)
            if name not in request.context.tool_names:
                raise TaskBoundaryError("agent_tool_not_allowed")
            if name in WEB_TOOL_ACTIONS:
                web_enabled, _ = read_project_web_policy_in_uow(uow.connection, task["project_id"])
                if not web_enabled or not task_has_web_read_capability_in_uow(uow.connection, task):
                    raise TaskBoundaryError("agent_tool_not_allowed")

    def begin(self):
        with UnitOfWork(self.engine) as uow:
            task, session, run, request, now = current_run(uow, self.run_id)
            # A missing step checkpoint cannot prove that an admitted request was
            # unsent. Preserve the original Run and its reservations for reconciliation.
            if run["request_count"]:
                raise TaskBoundaryError("model_request_reconciliation_required")
            if run["started_at"] is None:
                uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == self.run_id).values(
                    state="running", started_at=now, deadline_at=None))
                uow.connection.execute(update(agent_sessions).where(
                    agent_sessions.c.session_id == session["session_id"]).values(state="running"))
                append_event(uow.connection, command_id=run["source_command_id"], project_id=task["project_id"],
                    aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1,
                    event_id="agent-run-started-" + self.run_id, event_type="agent_run.started",
                    schema_version="p2-agent-run-event-r1", payload=AgentRunEventPayload(
                        run_id=self.run_id, session_id=session["session_id"],
                        task_id=task["task_id"], state="running"))
            spec = request.context.work_item_spec
            return request, spec.goal if spec is not None else read_declaration(uow.connection, task).goal, None
