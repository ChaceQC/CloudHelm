"""查询配置了机外探针策略或存在待执行机外试跑的环境绑定列表，并按到期时间排序。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Boolean, and_, func, or_, select

from modules.operations.tables import probe_policies, probe_schedules, probe_trials
from packages.contracts.operations.probes import TRIAL_SECONDS

EXTERNAL_PROBE_SOURCES = ("external_http", "external_tcp")


def external_probe_binding_ids(
    connection,
    *,
    now: datetime | None = None,
    due_only: bool = False,
) -> tuple[str, ...]:
    """返回启用机外探针策略或存在待执行机外试跑的环境绑定编号，按最早到期时间升序排列。"""
    current_time = now if now is not None else connection.scalar(select(func.clock_timestamp()))
    p, ps = probe_policies.c, probe_schedules.c
    latest_policies = (
        select(
            p.policy_id,
            p.binding_id,
            p.probe_key,
            p.source,
            p.settings_json,
            p.created_at,
        )
        .distinct(p.binding_id, p.probe_key)
        .order_by(p.binding_id, p.probe_key, p.revision.desc())
        .subquery("latest_probe_policies")
    )
    enabled_expr = func.coalesce(
        latest_policies.c.settings_json["enabled"].astext.cast(Boolean),
        True,
    )
    due_at_expr = func.coalesce(ps.next_scheduled_at, latest_policies.c.created_at)
    policy_query = (
        select(
            latest_policies.c.binding_id,
            func.min(due_at_expr).label("earliest_due_at"),
        )
        .select_from(
            latest_policies.outerjoin(
                probe_schedules,
                ps.policy_id == latest_policies.c.policy_id,
            )
        )
        .where(
            latest_policies.c.source.in_(EXTERNAL_PROBE_SOURCES),
            enabled_expr.is_(True),
            or_(ps.policy_id.is_(None), ps.enabled.is_(True)),
        )
    )
    if due_only:
        policy_query = policy_query.where(
            due_at_expr <= current_time,
            or_(
                ps.policy_id.is_(None),
                ps.inflight_sequence.is_(None),
                ps.inflight_expires_at.is_(None),
                ps.inflight_expires_at <= current_time,
            ),
        )
    policy_query = policy_query.group_by(latest_policies.c.binding_id)

    due_by_binding: dict[str, datetime] = {}
    for row in connection.execute(policy_query):
        earliest = row.earliest_due_at if row.earliest_due_at is not None else current_time
        due_by_binding[row.binding_id] = earliest

    t = probe_trials.c
    trial_cutoff = current_time - timedelta(seconds=TRIAL_SECONDS)
    trial_query = (
        select(
            t.binding_id,
            func.min(t.created_at).label("earliest_due_at"),
        )
        .where(
            and_(
                t.source.in_(EXTERNAL_PROBE_SOURCES),
                t.result_json.is_(None),
                t.created_at > trial_cutoff,
            )
        )
        .group_by(t.binding_id)
    )
    for row in connection.execute(trial_query):
        earliest = row.earliest_due_at if row.earliest_due_at is not None else current_time
        prev = due_by_binding.get(row.binding_id)
        if prev is None or earliest < prev:
            due_by_binding[row.binding_id] = earliest

    ordered = sorted(due_by_binding.items(), key=lambda item: (item[1], item[0]))
    return tuple(binding_id for binding_id, _ in ordered)
