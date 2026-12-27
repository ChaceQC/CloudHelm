"""工程执行资源预留读取、待回收判定与节点检查步骤写入原语。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import insert, or_, select, update

from database.uow import require_transaction
from modules.execution.tables import resource_reservations, runner_check_steps
from packages.contracts.common.primitives import Identifier
from packages.contracts.execution.protocol import engineering_reservation_id
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.tasks.control import OperationClosureFact


class SandboxOperation(OperationClosureFact):
    environment_id: Identifier | None
    reason_code: Identifier


def engineering_storage_reservation_id(
    operation_id: str,
    storage: DevelopmentStorageRef,
) -> str:
    """按操作编号和共享开发盘引用生成稳定的资源预留编号。"""
    return engineering_reservation_id(operation_id, storage)


def read_reservation(uow, reservation_id: str):
    """按预留编号读取资源预留记录，不存在时抛出 ValueError。"""
    row = uow.connection.execute(select(resource_reservations).where(
        resource_reservations.c.reservation_id == reservation_id,
    )).mappings().one_or_none()
    if row is None:
        raise ValueError("resource_reservation_not_found")
    return row


def release_pending():
    """返回资源预留尚未完全释放或磁盘尚未回收的 SQL 条件表达式。"""
    resource = resource_reservations.c
    return or_(
        resource.allocation_json["state"].astext.is_distinct_from("released"),
        resource.receipt_json["state"].astext.not_in(("stopped", "closed_unstarted")),
        resource.receipt_json["disk_reclaimed"].astext.is_distinct_from("true"),
    )


def insert_runner_check_step_in_uow(
    connection,
    *,
    reservation_id: str,
    run_id: str,
    step_key: str,
    job_json: dict[str, Any],
) -> None:
    """在调用方事务内写入一条节点检查步骤记录。"""
    require_transaction(connection)
    connection.execute(insert(runner_check_steps).values(
        reservation_id=reservation_id,
        run_id=run_id,
        step_key=step_key,
        job_json=job_json,
    ))


def update_runner_check_step_report_in_uow(
    connection,
    *,
    reservation_id: str,
    step_key: str,
    report_json: dict[str, Any],
) -> None:
    """在调用方事务内写入节点检查步骤的执行报告。"""
    require_transaction(connection)
    connection.execute(update(runner_check_steps).where(
        runner_check_steps.c.reservation_id == reservation_id,
        runner_check_steps.c.step_key == step_key,
    ).values(report_json=report_json))
