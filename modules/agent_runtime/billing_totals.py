"""任务、工作项、Run 和应急预算按每次请求的最新结算记录汇总。"""

from sqlalchemy import Select, Subquery, case, func, select, true

from .billing_tables import agent_model_request_results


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
