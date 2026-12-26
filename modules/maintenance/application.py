"""维护模块统一远端通道分派入口，供 RemoteApplication 轻量调用。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import func, select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.remote_tables import remote_grants
from modules.delivery.target_facts import target_reconciliation_pending
from modules.maintenance.backup_remote import (
    issue_backup_permit,
    issue_restore_permit,
    poll_backup_or_restore,
    report_backup_result,
    report_restore_result,
)
from modules.maintenance.backups import parse_ts
from modules.maintenance.restart_remote import issue_restart, pending_restarts, report_restart
from modules.maintenance.tables import (
    environment_backups,
    environment_restarts,
    environment_restores,
)
from packages.contracts.nodes.remote_channel import RemoteOperationStatus, RemotePollResult


def poll_maintenance_work(uow, credential, target, *, now: datetime | None = None) -> RemotePollResult | None:
    """为目标节点选出一条待执行的维护作业；应急交还确认前返回 None。"""
    db = uow.connection if hasattr(uow, "connection") else uow
    if target_reconciliation_pending(db, target.installation_id):
        return None

    now_ts = now if now is not None else db.scalar(select(func.clock_timestamp()))
    restarts = pending_restarts(
        db,
        credential,
        now=now_ts,
        executor_instance=target.executor_instance,
        generation=target.generation,
    )
    backup_job, restore_job = poll_backup_or_restore(
        db,
        target.installation_id,
        project_id=credential["project_id"],
        target_id=credential["target_id"],
        executor_instance=target.executor_instance,
        generation=target.generation,
        now=now_ts,
    )

    # 先下发已签发许可或待核对的作业，再下发已批准等待取许可的新作业。
    for job in restarts:
        if job.grant_id is not None:
            return RemotePollResult(
                kind="restart",
                status="ready",
                code="restart_service",
                restart=job,
                issued_grant_ids=(job.grant_id,),
            )
    if restore_job is not None and restore_job.grant_id is not None:
        return RemotePollResult(
            kind="restore",
            status="ready",
            code="restore_environment",
            restore=restore_job,
            issued_grant_ids=(restore_job.grant_id,),
        )
    if backup_job is not None and backup_job.grant_id is not None:
        return RemotePollResult(
            kind="backup",
            status="ready",
            code="backup_environment",
            backup=backup_job,
            issued_grant_ids=(backup_job.grant_id,),
        )

    if restarts:
        return RemotePollResult(
            kind="restart",
            status="ready",
            code="restart_service",
            restart=restarts[0],
        )
    if restore_job is not None:
        return RemotePollResult(
            kind="restore",
            status="ready",
            code="restore_environment",
            restore=restore_job,
        )
    if backup_job is not None:
        return RemotePollResult(
            kind="backup",
            status="ready",
            code="backup_environment",
            backup=backup_job,
        )
    return None


def _expired(payload: Mapping | None, now_ts: datetime) -> bool:
    if not isinstance(payload, Mapping):
        return False
    plan = payload.get("plan") if isinstance(payload.get("plan"), Mapping) else {}
    deadlines: list[datetime] = []
    for raw in (
        plan.get("start_before"),
        plan.get("expires_at"),
        payload.get("start_before"),
        payload.get("expires_at"),
    ):
        if isinstance(raw, str):
            parsed = parse_ts(raw)
            if parsed is not None:
                deadlines.append(parsed)
    return bool(deadlines) and now_ts >= min(deadlines)


def _map_status(raw_status: str, payload: Mapping | None, now_ts: datetime) -> str:
    if raw_status in {"pending", "approved"}:
        return "expired" if _expired(payload, now_ts) else "active"
    if raw_status in {"issued", "running"}:
        return "active"
    if raw_status == "succeeded":
        return "succeeded"
    if raw_status == "failed":
        return "failed"
    if raw_status in {"not_started", "deleted"}:
        return "closed"
    if raw_status == "expired":
        return "expired"
    if raw_status == "invalidated":
        return "invalidated"
    return "unknown"


def _issued_grants_for_operation(db, operation_id: str, fallback_grant_id: str | None) -> tuple[str, ...]:
    grants = list(db.scalars(
        select(remote_grants.c.id)
        .where(remote_grants.c.operation_id == operation_id)
        .order_by(remote_grants.c.id.asc())
    ).all())
    if fallback_grant_id and fallback_grant_id not in grants:
        grants.append(fallback_grant_id)
    return tuple(grants)


def query_maintenance_operation_status(
    uow,
    credential,
    operation_id: str,
    *,
    plan_digest: str | None = None,
    now: datetime | None = None,
) -> RemoteOperationStatus | None:
    """供远端节点在断线重连后核对重启、备份或恢复操作的当前状态与已签发许可。"""
    db = uow.connection if hasattr(uow, "connection") else uow
    now_ts = now if now is not None else db.scalar(select(func.clock_timestamp()))
    bindings = environment_bindings.c

    candidates = (
        ("restart", environment_restarts, environment_restarts.c.value_json),
        ("backup", environment_backups, environment_backups.c.manifest_json),
        ("restore", environment_restores, environment_restores.c.plan_json),
    )
    for kind, table, payload_col in candidates:
        row = db.execute(
            select(
                table.c.operation_id,
                table.c.status,
                table.c.plan_digest,
                table.c.grant_id,
                payload_col.label("payload"),
                bindings.environment_revision,
            )
            .select_from(table.join(environment_bindings, table.c.binding_id == bindings.binding_id))
            .where(
                table.c.operation_id == operation_id,
                table.c.project_id == credential["project_id"],
                bindings.project_id == credential["project_id"],
                bindings.value_json["target_id"].astext == credential["target_id"],
                bindings.value_json["installation_id"].astext == credential["installation_id"],
            )
        ).mappings().one_or_none()
        if row is None:
            continue
        if plan_digest is not None and row["plan_digest"] and row["plan_digest"] != plan_digest:
            raise TaskBoundaryError("remote_plan_digest_mismatch")
        granted = _issued_grants_for_operation(db, operation_id, row["grant_id"])
        mapped = _map_status(row["status"], row["payload"], now_ts)
        ever_issued = bool(granted)
        can_discard = (not ever_issued) and mapped in {"expired", "invalidated", "closed", "failed"}
        return RemoteOperationStatus(
            operation_id=operation_id,
            kind=kind,
            status=mapped,
            plan_digest=row["plan_digest"],
            control_revision=row["environment_revision"],
            issued_grant_ids=granted,
            ever_issued_permit=ever_issued,
            can_discard_unissued=can_discard,
            code=row["status"],
        )
    return None


__all__ = [
    "issue_backup_permit",
    "issue_restart",
    "issue_restore_permit",
    "pending_restarts",
    "poll_backup_or_restore",
    "poll_maintenance_work",
    "query_maintenance_operation_status",
    "report_backup_result",
    "report_restart",
    "report_restore_result",
]
