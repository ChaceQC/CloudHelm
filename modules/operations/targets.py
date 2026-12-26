"""查询所有配置了外部探针策略或存在待执行外部试跑的环境绑定列表。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Boolean, func, select

from modules.operations.tables import probe_policies, probe_trials
from packages.contracts.operations.probes import TRIAL_SECONDS

EXTERNAL_PROBE_SOURCES = ("external_http", "external_tcp")


def external_probe_binding_ids(connection, *, now: datetime | None = None) -> tuple[str, ...]:
    """返回当前拥有启用外部探针策略或待试跑外部探针的全部环境绑定编号。"""
    current_time = now if now is not None else connection.scalar(select(func.clock_timestamp()))
    p = probe_policies.c
    latest_policies = (
        select(
            p.binding_id,
            p.probe_key,
            p.source,
            p.settings_json,
        )
        .distinct(p.binding_id, p.probe_key)
        .order_by(p.binding_id, p.probe_key, p.revision.desc())
        .subquery("latest_probe_policies")
    )
    enabled_expr = func.coalesce(
        latest_policies.c.settings_json["enabled"].astext.cast(Boolean),
        True,
    )
    policy_bindings = connection.scalars(
        select(latest_policies.c.binding_id)
        .where(
            latest_policies.c.source.in_(EXTERNAL_PROBE_SOURCES),
            enabled_expr.is_(True),
        )
        .distinct()
    ).all()

    t = probe_trials.c
    trial_cutoff = current_time - timedelta(seconds=TRIAL_SECONDS)
    trial_bindings = connection.scalars(
        select(t.binding_id)
        .where(
            t.source.in_(EXTERNAL_PROBE_SOURCES),
            t.result_json.is_(None),
            t.created_at > trial_cutoff,
        )
        .distinct()
    ).all()

    return tuple(sorted(set(policy_bindings) | set(trial_bindings)))
