"""按任务、工作项、分析或故障追溯每次请求的最新费用。"""

from decimal import Decimal

from sqlalchemy import Select, Subquery, case, func, select, true

from packages.contracts.p0.identity_contracts import canonical_decimal
from packages.contracts.p2.task_agent import TaskAgentBudgetSummary
from .billing_tables import agent_model_request_results
from .tables import agent_model_requests, agent_runs, agent_sessions


def readonly_totals(connection, analysis_id, incident_id, currency):
    owner = (agent_sessions.c.analysis_id == analysis_id if analysis_id
             else agent_sessions.c.incident_id == incident_id)
    requests = select(
        agent_model_requests.c.request_record_id, agent_model_requests.c.reserved_cost,
    ).select_from(agent_model_requests.join(agent_runs).join(agent_sessions)).where(owner).subquery()
    return connection.execute(fee_totals(requests, currency)).one()


def amount(value: Decimal) -> str:
    return canonical_decimal(format(value, "f"))


def budget_summary(row, currency, limit, *, task_remaining=None):
    used = row.effective_budget_cost if row else Decimal(0)
    calculated = row.known_calculated_cost if row else None
    billed = row.known_billed_cost if row else None
    remaining = task_remaining
    if limit is not None:
        limit = Decimal(limit)
        available = max(Decimal(0), limit - used)
        remaining = min(available, task_remaining) if task_remaining is not None else available

    return TaskAgentBudgetSummary(
        currency=currency, budget_limit=amount(limit) if limit is not None else None, effective_budget_cost=amount(used),
        known_calculated_cost=amount(calculated) if calculated is not None else None,
        known_billed_cost=amount(billed) if billed is not None else None,
        remaining_budget=amount(remaining), unknown_request_count=row.unknown_request_count if row else 0,
        unknown_reserved_cost=amount(row.unknown_reserved_cost) if row else "0",
    )


def fee_totals(requests: Subquery, currency) -> Select:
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
