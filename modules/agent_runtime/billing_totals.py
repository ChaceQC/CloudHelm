"""按任务、工作项、分析或故障追溯每次请求的最新费用。"""

from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import BigInteger, Select, Subquery, case, cast, func, select, true
from sqlalchemy.engine import Connection

from packages.contracts.agent.sessions import AgentSessionCumulativeUsage, TaskAgentBudgetSummary
from packages.contracts.identity.auth import canonical_decimal
from packages.contracts.tasks.requests import TaskBudget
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


def read_task_budgets(
    connection: Connection,
    task_id: str,
    budget: TaskBudget,
    limits: dict[str, str | None],
) -> tuple[TaskAgentBudgetSummary, dict[str, TaskAgentBudgetSummary]]:
    """汇总任务总预算与各开发工作项已使用费用及剩余额度。"""
    start = agent_runs.c.start_json
    requests = select(
        agent_model_requests.c.request_record_id,
        agent_model_requests.c.reserved_cost,
        start["context"]["work_item_id"].astext.label("work_item_id"),
    ).select_from(agent_model_requests.join(agent_runs).join(agent_sessions)).where(
        agent_sessions.c.task_id == task_id,
        agent_model_requests.c.emergency_budget_id.is_(None),
    ).subquery()
    item = requests.c.work_item_id
    totals = fee_totals(requests, budget.currency).add_columns(item).group_by(func.rollup(item)).having(
        (func.grouping(item) == 1) | item.in_(list(limits)),
    )
    by_item = {row.work_item_id: row for row in connection.execute(totals)}
    task_summary = budget_summary(by_item[None], budget.currency, budget.amount)
    remaining = Decimal(task_summary.remaining_budget)
    return task_summary, {
        key: budget_summary(by_item.get(key), budget.currency, limit, task_remaining=remaining)
        for key, limit in limits.items()
    }


def read_session_token_totals(
    connection: Connection,
    session_ids: Sequence[str],
) -> dict[str, AgentSessionCumulativeUsage]:
    """按 session_id 聚合跨 Run 最新观察的 Token 用量；缺少用量的请求单独计数，不自行估算。"""
    unique_ids = list(dict.fromkeys(sid for sid in session_ids if isinstance(sid, str) and sid))
    if not unique_ids:
        return {}

    req = agent_model_requests.c
    run = agent_runs.c
    obs = agent_model_request_results.c
    requests = (
        select(
            run.session_id.label("session_id"),
            req.request_record_id.label("request_record_id"),
        )
        .select_from(agent_model_requests.join(agent_runs, req.run_id == run.run_id))
        .where(run.session_id.in_(unique_ids))
        .subquery("session_model_requests")
    )
    latest = (
        select(obs.result_json)
        .where(obs.request_record_id == requests.c.request_record_id)
        .order_by(obs.revision.desc())
        .limit(1)
        .lateral("latest_session_token_obs")
    )
    usage_json = latest.c.result_json["usage"]

    def _nonneg_usage_int(field_name: str):
        node = usage_json[field_name]
        numeric_text = case(
            (func.jsonb_typeof(node) == "number", node.astext),
            else_=None,
        )
        value = cast(numeric_text, BigInteger)
        return case((value >= 0, value), else_=None)

    in_tok = _nonneg_usage_int("input_tokens")
    cached_tok = _nonneg_usage_int("cached_input_tokens")
    cache_write_tok = _nonneg_usage_int("cache_write_tokens")
    out_tok = _nonneg_usage_int("output_tokens")
    known_usage = in_tok.is_not(None) & out_tok.is_not(None)

    rows = connection.execute(
        select(
            requests.c.session_id,
            func.count().label("request_count"),
            func.count().filter(known_usage).label("known_usage_request_count"),
            func.count().filter(~known_usage).label("unknown_usage_request_count"),
            func.coalesce(func.sum(in_tok), 0).label("input_tokens"),
            func.coalesce(func.sum(cached_tok), 0).label("cached_input_tokens"),
            func.coalesce(func.sum(cache_write_tok), 0).label("cache_write_tokens"),
            func.coalesce(func.sum(out_tok), 0).label("output_tokens"),
        )
        .select_from(requests.outerjoin(latest, true()))
        .group_by(requests.c.session_id)
    ).mappings().all()

    totals: dict[str, AgentSessionCumulativeUsage] = {
        sid: AgentSessionCumulativeUsage() for sid in unique_ids
    }
    for row in rows:
        input_tokens = int(row["input_tokens"] or 0)
        output_tokens = int(row["output_tokens"] or 0)
        totals[str(row["session_id"])] = AgentSessionCumulativeUsage(
            request_count=int(row["request_count"] or 0),
            known_usage_request_count=int(row["known_usage_request_count"] or 0),
            unknown_usage_request_count=int(row["unknown_usage_request_count"] or 0),
            input_tokens=input_tokens,
            cached_input_tokens=int(row["cached_input_tokens"] or 0),
            cache_write_tokens=int(row["cache_write_tokens"] or 0),
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        )
    return totals
