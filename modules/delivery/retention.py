"""在调用方事务内按批次清理过期的目标观测记录与远端采样记录。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, exists, select
from sqlalchemy.engine import Connection
from sqlalchemy.sql import ColumnElement

from database.uow import require_transaction
from modules.delivery.deployment_tables import target_observations
from modules.delivery.remote_tables import remote_samples


def prune_target_observations_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
    exclude_predicates: Sequence[ColumnElement[bool]] = (),
) -> int:
    """删除一批早于截止时间、非各环境最新且未被外部引用的目标观测记录，返回删除行数。"""
    require_transaction(connection)
    obs = target_observations.c
    obs_latest = target_observations.alias("obs_latest_src")
    latest = (
        select(obs_latest.c.observation_id)
        .distinct(obs_latest.c.binding_id)
        .order_by(
            obs_latest.c.binding_id,
            obs_latest.c.observed_at.desc(),
            obs_latest.c.observation_id.desc(),
        )
        .subquery("latest_observations")
    )
    is_latest = exists(
        select(1).select_from(latest).where(latest.c.observation_id == obs.observation_id)
    )
    target_ids = (
        select(obs.observation_id)
        .where(
            obs.observed_at < cutoff,
            ~is_latest,
            *(~predicate for predicate in exclude_predicates),
        )
        .order_by(obs.observed_at.asc(), obs.observation_id.asc())
        .limit(batch_size)
    )
    return connection.execute(
        delete(target_observations).where(obs.observation_id.in_(target_ids))
    ).rowcount


def prune_remote_samples_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
) -> int:
    """删除一批早于截止时间的远端采样记录，返回删除行数。"""
    require_transaction(connection)
    rs = remote_samples.c
    target_ids = (
        select(rs.id)
        .where(rs.created_at < cutoff)
        .order_by(rs.created_at.asc(), rs.id.asc())
        .limit(batch_size)
    )
    return connection.execute(delete(remote_samples).where(rs.id.in_(target_ids))).rowcount
