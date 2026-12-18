"""Bounded Task and Agent summary, without loading SDK history or prompts."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Select, Subquery, case, cast, func, select, true
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.collaboration.facts import read_declaration
from modules.collaboration.messages import task_messages
from modules.collaboration.tables import task_wait_conditions, work_items
from modules.identity.actors import Actor
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.tables import workspaces
from packages.contracts.p0.identity_contracts import canonical_decimal
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p2.task_agent import (
    TaskAgentBudgetSummary, TaskAgentFeeSummary, TaskAgentPolicySummary, TaskAgentRunSummary, TaskAgentSessionSummary,
    TaskAgentSummary, TaskAgentWait, TaskAgentWorkItemSummary,
)
from .billing_tables import agent_model_request_results
from .model_config_store import load_binding_for_policy
from .operation_tables import agent_operation_waits
from .source_context import safe_context_text
from .tables import agent_model_requests, agent_runs, agent_sessions
from .work_item_capabilities import project_work_items_capabilities_in_uow


_SESSION_LIMIT = 8
_RUN_LIMIT = 8
_WORK_ITEM_LIMIT = 32
_WAIT_LIMIT = 8


def _amount(value: Decimal) -> str:
    return canonical_decimal(format(value, "f"))


def _read_sessions(
    connection: Connection, task_id: str, project_id: str,
) -> tuple[tuple[TaskAgentSessionSummary, ...], bool]:
    session = agent_sessions.c
    rows = connection.execute(select(session.session_id, session.version, session.state).where(
        session.task_id == task_id,
        session.deleted_at.is_(None),
    ).order_by(session.created_at.desc(), session.session_id.desc()).limit(_SESSION_LIMIT + 1)).mappings().all()
    if not rows:
        return (), False
    truncated = len(rows) > _SESSION_LIMIT
    rows = rows[:_SESSION_LIMIT]
    by_session = {row["session_id"]: [] for row in rows}
    run = agent_runs.c
    context, policy = run.start_json["context"], run.start_json["policy"]
    recent = select(
        run.session_id, run.run_id, run.state, run.request_count, run.reserved_cost,
        run.created_at, run.started_at, run.deadline_at,
        context["work_item_id"].astext.label("work_item_id"),
        cast(context["work_item_revision"].astext, BigInteger).label("work_item_revision"),
        policy["tool_protocol_revision"].astext.label("tool_protocol_revision"),
        run.result_json["turn"]["reason_code"].astext.label("reason_code"),
        run.result_json["handoff"]["summary"].astext.label("handoff_summary"),
        policy["role"].astext.label("role"),
        policy["model_config_id"].astext.label("model_config_id"),
        policy["model_config_revision"].astext.label("model_config_revision"),
        policy["model_name"].astext.label("model_name"),
        policy["reasoning_effort"].astext.label("reasoning_effort"),
        policy["service_tier"].astext.label("service_tier"),
        policy["max_output_tokens"].as_integer().label("max_output_tokens"),
    ).where(run.session_id == session.session_id).correlate(agent_sessions).order_by(
        run.created_at.desc(), run.run_id.desc(),
    ).limit(_RUN_LIMIT + 1).lateral("recent_agent_runs")
    for row in connection.execute(select(recent).select_from(agent_sessions.join(recent, true())).where(
        session.session_id.in_(list(by_session)),
    ).order_by(recent.c.created_at.desc(), recent.c.run_id.desc())).mappings():
        by_session[row["session_id"]].append(row)

    binding_cache: dict[tuple[str, str, str], tuple[str, str, str | None]] = {}

    def _model_meta(row: Mapping[str, Any]) -> tuple[str, str, str | None]:
        key = (row["model_config_id"], row["model_config_revision"], row["model_name"])
        if key not in binding_cache:
            binding = load_binding_for_policy(
                connection,
                {"model_config_id": key[0], "model_config_revision": key[1], "model_name": key[2]},
                project_id=project_id,
            )
            pricing = binding.model.pricing
            currency = pricing.currency if pricing.basis in {"custom", "official_snapshot"} else None
            binding_cache[key] = (binding.api_protocol, pricing.basis, currency)
        return binding_cache[key]

    sessions = []
    for session_row in rows:
        run_rows = by_session[session_row["session_id"]]
        truncated |= len(run_rows) > _RUN_LIMIT
        latest = run_rows[0] if run_rows else None
        if latest is not None:
            api_protocol, pricing_basis, pricing_currency = _model_meta(latest)
            policy_summary = TaskAgentPolicySummary(
                role=latest["role"],
                model_config_id=latest["model_config_id"],
                model_config_revision=latest["model_config_revision"],
                model_name=latest["model_name"],
                api_protocol=api_protocol,
                pricing_basis=pricing_basis,
                pricing_currency=pricing_currency,
                reasoning_effort=latest["reasoning_effort"],
                service_tier=latest["service_tier"],
                max_output_tokens=latest["max_output_tokens"],
            )
        else:
            policy_summary = None
        sessions.append(TaskAgentSessionSummary(
            session_id=session_row["session_id"], version=session_row["version"], state=session_row["state"],
            work_item_id=latest["work_item_id"] if latest is not None else None,
            policy=policy_summary,
            runs=tuple(TaskAgentRunSummary(
                run_id=row["run_id"], work_item_id=row["work_item_id"], work_item_revision=row["work_item_revision"],
                state=row["state"], request_count=row["request_count"], reserved_cost=format(row["reserved_cost"], "f"),
                created_at=row["created_at"], started_at=row["started_at"], deadline_at=row["deadline_at"],
                tool_protocol_revision=row["tool_protocol_revision"], reason_code=row["reason_code"],
                handoff_summary=(
                    safe_context_text(row["handoff_summary"])[:240]
                    if isinstance(row["handoff_summary"], str) and row["handoff_summary"]
                    else None
                ),
            ) for row in run_rows[:_RUN_LIMIT]),
        ))
    return tuple(sessions), truncated


def _read_budgets(
    connection: Connection, task_id: str, budget: TaskBudget, limits: dict[str, str | None],
) -> tuple[TaskAgentBudgetSummary, dict[str, TaskAgentBudgetSummary]]:
    start = agent_runs.c.start_json
    # 协调者借用原工作项启动，费用只从任务预算扣除。
    requests = select(
        agent_model_requests.c.request_record_id, agent_model_requests.c.reserved_cost,
        case((start["policy"]["role"].astext != "coordinator",
              start["context"]["work_item_id"].astext)).label("work_item_id"),
    ).select_from(agent_model_requests.join(agent_runs).join(agent_sessions)).where(
        agent_sessions.c.task_id == task_id,
    ).subquery()
    # ROLLUP 在同一次汇总中保留整个任务的总额，只有工作项明细受列表限制。
    item = requests.c.work_item_id
    totals = _fee_totals(requests, budget.currency).add_columns(item).group_by(func.rollup(item)).having(
        (func.grouping(item) == 1) | item.in_(list(limits)),
    )
    by_item = {row.work_item_id: row for row in connection.execute(totals)}
    task_remaining = max(Decimal(0), Decimal(budget.amount) - by_item[None].effective_budget_cost)

    def summary(item_id: str | None, limit: str | None) -> TaskAgentBudgetSummary:
        row = by_item.get(item_id)
        used = row.effective_budget_cost if row else Decimal(0)
        calculated = row.known_calculated_cost if row else None
        billed = row.known_billed_cost if row else None
        remaining = task_remaining
        if item_id is not None and limit is not None:
            remaining = max(Decimal(0), min(remaining, Decimal(limit) - used))
        return TaskAgentBudgetSummary(
            currency=budget.currency, budget_limit=limit, effective_budget_cost=_amount(used),
            known_calculated_cost=_amount(calculated) if calculated is not None else None,
            known_billed_cost=_amount(billed) if billed is not None else None,
            remaining_budget=_amount(remaining), unknown_request_count=row.unknown_request_count if row else 0,
            unknown_reserved_cost=_amount(row.unknown_reserved_cost) if row else "0",
        )

    return summary(None, budget.amount), {key: summary(key, limit) for key, limit in limits.items()}


def _fee_totals(requests: Subquery, currency: str) -> Select:
    observation = agent_model_request_results.c
    latest = select(
        observation.calculated_cost,
        observation.billed_amount,
        observation.billed_currency,
    ).where(
        observation.request_record_id == requests.c.request_record_id,
    ).order_by(observation.revision.desc()).limit(1).lateral("latest_observation")
    unknown = latest.c.calculated_cost.is_(None)
    same_currency_billed = case((latest.c.billed_currency == currency, latest.c.billed_amount), else_=None)
    billed_or_zero = func.coalesce(same_currency_billed, 0)
    effective_per_request = case(
        (unknown, func.greatest(requests.c.reserved_cost, billed_or_zero)),
        else_=func.greatest(latest.c.calculated_cost, billed_or_zero),
    )
    return select(
        func.sum(latest.c.calculated_cost).label("known_calculated_cost"),
        func.sum(same_currency_billed).label("known_billed_cost"),
        func.count().filter(unknown).label("unknown_request_count"),
        func.coalesce(func.sum(requests.c.reserved_cost).filter(unknown), 0).label("unknown_reserved_cost"),
        func.coalesce(func.sum(effective_per_request), 0).label("effective_budget_cost"),
    ).select_from(requests.outerjoin(latest, true()))


def _read_fees(connection: Connection, currency: str, run_ids: list[str]) -> TaskAgentFeeSummary:
    request = agent_model_requests.c
    requests = select(request.request_record_id, request.reserved_cost).where(request.run_id.in_(run_ids)).subquery()
    row = connection.execute(_fee_totals(requests, currency)).mappings().one()
    known = row["known_calculated_cost"]
    known_billed = row["known_billed_cost"]
    return TaskAgentFeeSummary(
        scope="listed_runs",
        currency=currency,
        known_calculated_cost=_amount(known) if known is not None else None,
        known_billed_cost=_amount(known_billed) if known_billed is not None else None,
        unknown_request_count=row["unknown_request_count"],
        unknown_reserved_cost=_amount(row["unknown_reserved_cost"]),
        effective_budget_cost=_amount(row["effective_budget_cost"]),
    )


def query_agent_summary_in_uow(
    uow: UnitOfWork, actor: Actor, task: Mapping[str, Any], *, authorization_revision: int,
    engineering_registration, preview_installation, descriptors=None,
) -> TaskAgentSummary:
    """Project only persisted facts; the caller authorizes Task and operation reads."""
    connection, task_id = uow.connection, task["task_id"]
    item, handoff = work_items.c, workspace_handoffs.c
    latest = select(handoff.handoff_id, handoff.state.label("handoff_state")).where(
        handoff.task_id == task_id, handoff.workspace_id == workspaces.c.workspace_id,
    ).order_by(handoff.created_at.desc(), handoff.handoff_id.desc()).limit(1).lateral("latest_handoff")
    item_rows = connection.execute(select(
        item.work_item_id, item.revision, item.state, item.required, item.goal,
        item.owner_session_id, item.blocked_reason, item.run_requirements_json,
        item.run_requirements_json["assignment"]["budget_limit"].astext.label("budget_limit"),
        workspaces.c.workspace_id, workspaces.c.materialization_operation_id, latest.c.handoff_id, latest.c.handoff_state,
    ).select_from(work_items.outerjoin(workspaces).outerjoin(latest, true())).where(item.task_id == task_id)
        .order_by(item.work_item_id).limit(_WORK_ITEM_LIMIT + 1)).mappings().all()
    items = item_rows[:_WORK_ITEM_LIMIT]
    capabilities = project_work_items_capabilities_in_uow(uow, actor, task, items,
        authorization_revision=authorization_revision, engineering_registration=engineering_registration,
        preview_installation=preview_installation, descriptors=descriptors)
    sessions, sessions_truncated = _read_sessions(connection, task_id, task["project_id"])
    messages, messages_truncated = task_messages(connection, task_id)
    budget, item_budgets = _read_budgets(connection, task_id, read_declaration(connection, task).budget,
        {row["work_item_id"]: row["budget_limit"] for row in items})
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    waits = connection.execute(select(
        wait.wait_condition_id, wait.from_run_id, wait.tool_call_id, wait.operation_id, condition.state,
        wait.continuation_run_id, condition.required_for_completion, wait.reply_deadline, wait.timed_out_at,
    ).select_from(task_wait_conditions.join(agent_operation_waits)).where(
        condition.task_id == task_id, condition.state.in_(("waiting", "satisfied")),
        wait.continuation_run_id.is_(None),
    ).order_by(wait.wait_condition_id.desc()).limit(_WAIT_LIMIT + 1)).mappings().all()

    return TaskAgentSummary(task_id=task_id, project_id=task["project_id"], state=task["state"],
        version=task["version"], control_revision=task["control_revision"], input_status=task["input_status"],
        input_validity_revision=task["input_validity_revision"], ordinary_progress_closed=task["ordinary_progress_closed"],
        work_items=tuple(TaskAgentWorkItemSummary(
            work_item_id=row["work_item_id"], revision=row["revision"], state=row["state"], required=row["required"],
            goal=row["goal"], owner_session_id=row["owner_session_id"], blocked_reason=row["blocked_reason"],
            workspace_id=row["workspace_id"], materialization_operation_id=row["materialization_operation_id"],
            handoff_id=row["handoff_id"], handoff_state=row["handoff_state"],
            capabilities=capability, budget=item_budgets[row["work_item_id"]],
        ) for row, capability in zip(items, capabilities, strict=True)), sessions=sessions,
        waits=tuple(TaskAgentWait(**row) for row in waits[:_WAIT_LIMIT]), messages=messages,
        budget=budget, fees=_read_fees(connection, budget.currency, [run.run_id for session in sessions for run in session.runs]),
        truncated=messages_truncated or sessions_truncated or len(item_rows) > _WORK_ITEM_LIMIT or len(waits) > _WAIT_LIMIT)
