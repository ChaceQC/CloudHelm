"""环境部署与维护操作（重启、备份、数据恢复）的统一互斥冲突检查。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import select, update

from database.uow import require_transaction
from modules.maintenance.tables import (
    environment_backups,
    environment_restarts,
    environment_restores,
)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _approved_expired(payload: dict | None, now: datetime | None) -> bool:
    if now is None or not isinstance(payload, dict):
        return False
    plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
    deadlines: list[datetime] = []
    for raw in (
        plan.get("start_before"),
        plan.get("expires_at"),
        payload.get("start_before"),
        payload.get("expires_at"),
    ):
        if isinstance(raw, str):
            parsed = _parse_ts(raw)
            if parsed is not None:
                deadlines.append(parsed)
    return bool(deadlines) and now >= min(deadlines)


def restart_unconfirmed(connection, binding_id: str) -> bool:
    records = environment_restarts.c
    return bool(connection.scalar(select(select(records.operation_id).where(
        records.binding_id == binding_id,
        records.status.in_(("issued", "unknown")),
    ).exists())))


def backup_unconfirmed(connection, binding_id: str) -> bool:
    records = environment_backups.c
    return bool(connection.scalar(select(select(records.operation_id).where(
        records.binding_id == binding_id,
        records.status.in_(("issued", "running", "unknown")),
    ).exists())))


def restore_unconfirmed(connection, binding_id: str) -> bool:
    records = environment_restores.c
    return bool(connection.scalar(select(select(records.operation_id).where(
        records.binding_id == binding_id,
        records.status.in_(("issued", "running", "unknown")),
    ).exists())))


def maintenance_unconfirmed(connection, binding_id: str) -> bool:
    return (
        restart_unconfirmed(connection, binding_id)
        or backup_unconfirmed(connection, binding_id)
        or restore_unconfirmed(connection, binding_id)
    )


def active_maintenance_operation(
    connection,
    binding_id: str,
    *,
    now: datetime | None = None,
    exclude_operation_id: str | None = None,
) -> tuple[str, str] | None:
    """检查环境上是否存在未结束或未过期的重启、备份或恢复操作。"""
    r = environment_restarts.c
    for row in connection.execute(select(r.operation_id, r.status, r.value_json).where(
        r.binding_id == binding_id,
        r.status.in_(("pending", "approved", "issued", "unknown")),
    )).mappings():
        if row["operation_id"] == exclude_operation_id:
            continue
        if row["status"] in {"pending", "approved"} and _approved_expired(row["value_json"], now):
            continue
        return ("restart", row["operation_id"])

    b = environment_backups.c
    for row in connection.execute(select(b.operation_id, b.status, b.manifest_json).where(
        b.binding_id == binding_id,
        b.status.in_(("pending", "approved", "issued", "running", "unknown")),
    )).mappings():
        if row["operation_id"] == exclude_operation_id:
            continue
        if row["status"] in {"pending", "approved"} and _approved_expired(row["manifest_json"], now):
            continue
        return ("backup", row["operation_id"])

    rs = environment_restores.c
    for row in connection.execute(select(rs.operation_id, rs.status, rs.plan_json).where(
        rs.binding_id == binding_id,
        rs.status.in_(("pending", "approved", "issued", "running", "unknown")),
    )).mappings():
        if row["operation_id"] == exclude_operation_id:
            continue
        if row["status"] in {"pending", "approved"} and _approved_expired(row["plan_json"], now):
            continue
        return ("restore", row["operation_id"])

    return None


def environment_operation_conflict(
    connection,
    binding_id: str,
    *,
    active_deployment_operation_id: str | None = None,
    now: datetime | None = None,
    exclude_operation_id: str | None = None,
) -> tuple[str, str] | None:
    """统一检查部署与三类维护操作冲突，返回 (kind, operation_id) 或 None。"""
    if active_deployment_operation_id and active_deployment_operation_id != exclude_operation_id:
        return ("deployment", active_deployment_operation_id)
    return active_maintenance_operation(
        connection, binding_id, now=now, exclude_operation_id=exclude_operation_id,
    )


def cancel_pending_maintenance_on_preauth_change_in_uow(
    connection,
    *,
    project_id: str,
    binding_id: str,
    allowed_actions: Collection[str],
    now: datetime,
) -> None:
    """预授权变更或撤销时，在同一事务内作废不再受覆盖的已批准待执行重启和备份。"""
    require_transaction(connection)
    if "restart" not in allowed_actions:
        r = environment_restarts.c
        connection.execute(
            update(environment_restarts)
            .where(
                r.project_id == project_id,
                r.binding_id == binding_id,
                r.status == "approved",
                r.preauthorization_revision.is_not(None),
            )
            .values(status="invalidated", updated_at=now)
        )
    if "backup" not in allowed_actions:
        b = environment_backups.c
        connection.execute(
            update(environment_backups)
            .where(
                b.project_id == project_id,
                b.binding_id == binding_id,
                b.status == "approved",
                b.preauthorization_revision.is_not(None),
            )
            .values(status="invalidated")
        )
