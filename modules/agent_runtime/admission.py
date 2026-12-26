"""每次请求、重试和工具调用前重新核对所属对象、身份与额度。"""

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import exists, func, insert, select, update

from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_ordinary_progress
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.operations.budget_tables import emergency_budgets
from modules.operations.repair_tables import incident_repairs
from modules.operations.tables import incidents
from modules.sync.events import append_event
from packages.contracts.agent.runtime import ReadonlyRuntimeInput, RuntimeStartRequest
from packages.contracts.agent.sessions import AGENT_RUN_EVENT_SCHEMA, AgentRunEventPayload
from .billing import minimum_reservation, model_request_cost
from .billing_totals import readonly_totals
from .context import ContextReadSpec, check_context_binding_in_uow
from .input_scope import request_for_current_input
from .model_config_store import ResolvedModelBinding, effective_request_options, load_binding_for_policy
from .model_config_tables import model_config_revisions
from .readonly import readonly_owner
from .tables import agent_model_requests, agent_runs, agent_sessions


class RunDisqualified(TaskBoundaryError):
    """Current Run is no longer live/authorized/fenced and must stop immediately."""

    _stop_run = True


def current_run(uow, run_id, *, receiving_reply=False):
    """按业务对象、会话、Run 的顺序加锁。"""
    assert_runtime_ready(uow.connection, role="worker")
    source, start = uow.connection.execute(select(agent_runs.c.source_command_id, agent_runs.c.start_json).where(
        agent_runs.c.run_id == run_id)).one()
    request = RuntimeStartRequest.model_validate(start)
    incoming = request.runtime_input
    try:
        if isinstance(incoming, ReadonlyRuntimeInput):
            owner, context = readonly_owner(uow, source, incoming)
            if context != request.context:
                raise TaskBoundaryError("agent_context_not_current")
        else:
            actor = actor_for_command(uow, source)
            owner, authorization = lock_task_access(uow, actor, incoming.task_id, "task.command")
            if request.context.permission_revision != authorization.envelope.permission_revision:
                raise TaskBoundaryError("agent_context_permission_changed")
            check_ordinary_progress(owner, expected_version=owner["version"],
                allowed_states=("active", "paused") if receiving_reply else ("active",),
                expected_control_revision=incoming.expected_task_control_revision,
                expected_input_validity_revision=owner["input_validity_revision"])
            request = request_for_current_input(uow.connection, owner, request)
            if request.policy.role == "developer":
                from modules.workspaces.handoff_gates import require_agent_workspace

                require_agent_workspace(uow.connection, incoming.task_id, request.context.work_item_id)
    except (TaskBoundaryError, IdentityError) as error:
        raise RunDisqualified(error.code, status_code=error.status_code) from None
    session = uow.connection.execute(select(agent_sessions).where(
        agent_sessions.c.session_id == incoming.session_id).with_for_update()).mappings().one()
    run = uow.connection.execute(select(agent_runs).where(
        agent_runs.c.run_id == run_id).with_for_update()).mappings().one()
    if session.get("deleted_at") is not None:
        raise RunDisqualified("agent_run_not_current")
    if run.get("cancel_requested_at") is not None:
        raise RunDisqualified("agent_run_cancelled")
    if session["task_id"] and owner["state"] == "paused" and run["state"] != "running":
        raise RunDisqualified("task_paused")
    if (session["version"] != incoming.expected_session_version
            or session["history_key"] != incoming.committed_history.digest
            or any(session[key] != value for key, value in request.owner_ids.items())
            or session["task_id"] and session["work_item_id"] != request.context.work_item_id
            or run["session_id"] != incoming.session_id or run["state"] not in {"queued", "running"}):
        raise RunDisqualified("agent_run_not_current")
    now = uow.connection.scalar(select(func.clock_timestamp()))
    return owner, session, run, request, now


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


def check_readonly_budget(connection, request, *, binding=None, body_bytes=None, finishing=False):
    """业务行锁下汇总同一分析或故障的所有请求，包括此前的手动与自动调查。"""
    incoming, context, policy = request.runtime_input, request.context, request.policy
    totals = readonly_totals(connection, incoming.analysis_id, incoming.incident_id, context.budget_currency)
    if totals.unknown_request_count:
        raise TaskBoundaryError("model_request_reconciliation_required")
    remaining = context.budget_limit - totals.effective_budget_cost
    if remaining < 0:
        raise TaskBoundaryError("model_budget_exhausted")
    if finishing:
        return
    binding = binding or load_binding_for_policy(connection, policy, project_id=context.project_id, require_enabled=True)
    _check_config_deletion(connection, binding)
    pricing = binding.model.pricing
    if pricing.basis == "free":
        return Decimal(0)
    if pricing.basis == "unpriced":
        raise TaskBoundaryError("model_pricing_unavailable")
    if pricing.currency != context.budget_currency:
        raise TaskBoundaryError("agent_budget_currency_unsupported")
    reserved = Decimal(0)
    if body_bytes is not None:
        reserved = minimum_reservation(binding.model, body_bytes, policy.max_output_tokens,
            service_tier=effective_request_options(binding, policy).service_tier)
        if reserved is None:
            raise TaskBoundaryError("model_pricing_unavailable")
    if remaining <= 0 or reserved > remaining:
        raise TaskBoundaryError("model_budget_exhausted")
    return reserved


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
    if incident_id or assignment is not None or policy.role == "coordinator":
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

    async def model_request(self, body_digest: str, body_bytes: int, *, read_spec: ContextReadSpec | None) -> str:
        with UnitOfWork(self.engine) as uow:
            owner, _, run, request, _ = current_run(uow, self.run_id)
            policy, context = request.policy, request.context
            if isinstance(request.runtime_input, ReadonlyRuntimeInput):
                reserved = check_readonly_budget(uow.connection, request, body_bytes=body_bytes)
                budget_id = None
            else:
                check_context_binding_in_uow(uow, owner, run, read_spec)
                declaration = read_declaration(uow.connection, owner)
                if context.budget_currency != declaration.budget.currency:
                    raise TaskBoundaryError("agent_budget_currency_unsupported")
                reserved, budget_id = _request_budget(
                    uow.connection, owner, declaration.budget, policy, context.work_item_id,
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
            notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, self.run_id)
            append_event(uow.connection, command_id=run["source_command_id"], project_id=owner["project_id"],
                aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1 + next_count,
                event_id="agent-run-req-" + record_id, event_type="agent_run.model_request_admitted",
                schema_version=AGENT_RUN_EVENT_SCHEMA, payload=AgentRunEventPayload(
                    run_id=self.run_id, session_id=request.runtime_input.session_id,
                    **request.owner_ids, state="running"))
        return record_id

    async def tool(self, name: str) -> None:
        from modules.tool_gateway.web_tools import (
            read_project_web_policy_in_uow,
            task_has_web_read_capability_in_uow,
        )
        from packages.contracts.agent.web_tools import WEB_TOOL_ACTIONS

        with UnitOfWork(self.engine) as uow:
            owner, _, _, request, _ = current_run(uow, self.run_id)
            if name not in request.context.tool_names:
                raise TaskBoundaryError("agent_tool_not_allowed")
            if isinstance(request.runtime_input, ReadonlyRuntimeInput):
                check_readonly_budget(uow.connection, request)
                return
            if name in WEB_TOOL_ACTIONS:
                web_enabled, _ = read_project_web_policy_in_uow(uow.connection, owner["project_id"])
                if not web_enabled or not task_has_web_read_capability_in_uow(uow.connection, owner):
                    raise TaskBoundaryError("agent_tool_not_allowed")

    def begin(self):
        with UnitOfWork(self.engine) as uow:
            owner, session, run, request, now = current_run(uow, self.run_id)
            # A missing step checkpoint cannot prove that an admitted request was
            # unsent. Preserve the original Run and its reservations for reconciliation.
            if run["request_count"]:
                raise TaskBoundaryError("model_request_reconciliation_required")
            if isinstance(request.runtime_input, ReadonlyRuntimeInput):
                binding = load_binding_for_policy(uow.connection, request.policy,
                    project_id=owner["project_id"], require_enabled=True)
                check_readonly_budget(uow.connection, request, binding=binding, body_bytes=0)
            if run["started_at"] is None:
                uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == self.run_id).values(
                    state="running", started_at=now, deadline_at=None))
                uow.connection.execute(update(agent_sessions).where(
                    agent_sessions.c.session_id == session["session_id"]).values(state="running"))
                notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, self.run_id)
                append_event(uow.connection, command_id=run["source_command_id"], project_id=owner["project_id"],
                    aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1,
                    event_id="agent-run-started-" + self.run_id, event_type="agent_run.started",
                    schema_version=AGENT_RUN_EVENT_SCHEMA, payload=AgentRunEventPayload(
                        run_id=self.run_id, session_id=session["session_id"],
                        **request.owner_ids, state="running"))
            if isinstance(request.runtime_input, ReadonlyRuntimeInput):
                return request, owner, binding
            spec = request.context.work_item_spec
            return request, spec.goal if spec is not None else read_declaration(uow.connection, owner).goal, None
