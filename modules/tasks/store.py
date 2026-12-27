"""任务核心数据表的同事务持久化原语，由上层协作与编排模块统一调用。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import case, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.tasks.fact_tables import task_evidence_links, task_fact_sources
from modules.tasks.guards import MAX_REVISION
from modules.tasks.proposal_tables import interface_change_notices, interface_change_proposals
from modules.tasks.tables import (
    task_completion_reports,
    task_declarations,
    task_inputs,
    task_run_links,
    task_wait_conditions,
    tasks,
    work_items,
)


def insert_task_declaration_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(task_declarations).values(**values))


def insert_task_row_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(tasks).values(**values))


def bump_task_version_in_uow(connection: Connection, task: Mapping[str, Any]) -> Mapping[str, Any]:
    require_transaction(connection)
    if task["version"] >= MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")
    updated = connection.execute(
        update(tasks)
        .where(
            tasks.c.task_id == task["task_id"],
            tasks.c.version == task["version"],
            tasks.c.control_revision == task["control_revision"],
            tasks.c.input_validity_revision == task["input_validity_revision"],
        )
        .values(version=task["version"] + 1)
        .returning(*tasks.c)
    ).mappings().one_or_none()
    if updated is None:
        raise TaskBoundaryError("resource_revision_conflict")
    return updated


def restore_task_completed_in_uow(
    connection: Connection,
    *,
    task_id: str,
    version: int,
    control_revision: int,
    completion_report_id: str,
) -> Mapping[str, Any]:
    require_transaction(connection)
    return connection.execute(
        update(tasks)
        .where(tasks.c.task_id == task_id)
        .values(
            version=version,
            control_revision=control_revision,
            state="completed",
            ordinary_progress_closed=True,
            completion_report_id=completion_report_id,
        )
        .returning(*tasks.c)
    ).mappings().one()


def insert_task_input_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(task_inputs).values(**values))


def insert_completion_report_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(task_completion_reports).values(**values))


def insert_evidence_link_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(task_evidence_links).values(**values))


def ensure_fact_source_row_in_uow(
    connection: Connection,
    *,
    project_id: str,
    source_id: str,
    source_json: dict[str, Any],
    source_digest: str,
    authorization_decision_id: str,
) -> str:
    require_transaction(connection)
    connection.execute(
        pg_insert(task_fact_sources)
        .values(
            project_id=project_id,
            source_id=source_id,
            source_json=source_json,
            source_digest=source_digest,
            authorization_decision_id=authorization_decision_id,
        )
        .on_conflict_do_nothing()
    )
    existing_digest = connection.scalar(
        select(task_fact_sources.c.source_digest).where(
            task_fact_sources.c.project_id == project_id,
            task_fact_sources.c.source_id == source_id,
        )
    )
    if existing_digest != source_digest:
        raise TaskBoundaryError("fact_source_conflict", object_ids=(source_id,))
    return source_id


def insert_work_item_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(insert(work_items).values(**values))


def insert_work_items_in_uow(connection: Connection, rows: Sequence[dict[str, Any]]) -> None:
    require_transaction(connection)
    if rows:
        connection.execute(insert(work_items), list(rows))


def update_work_item_by_id_in_uow(connection: Connection, work_item_id: str, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(update(work_items).where(work_items.c.work_item_id == work_item_id).values(**values))


def cancel_open_work_items_in_uow(connection: Connection, task_id: str) -> None:
    require_transaction(connection)
    connection.execute(
        update(work_items)
        .where(
            work_items.c.task_id == task_id,
            work_items.c.state.not_in(("accepted", "failed", "cancelled")),
        )
        .values(state="cancelled", blocked_reason=None, revision=work_items.c.revision + 1)
    )


def fence_task_dependents_in_uow(connection: Connection, task_id: str, control_revision: int) -> None:
    require_transaction(connection)
    connection.execute(
        update(task_run_links)
        .where(task_run_links.c.task_id == task_id)
        .values(fenced_control_revision=control_revision)
    )
    connection.execute(
        update(task_wait_conditions)
        .where(task_wait_conditions.c.task_id == task_id)
        .values(
            closed_control_revision=control_revision,
            state=case((task_wait_conditions.c.state == "waiting", "closed"), else_=task_wait_conditions.c.state),
        )
    )


def set_wait_resume_blocked_reason_in_uow(connection: Connection, wait_condition_id: str, reason: str) -> None:
    require_transaction(connection)
    connection.execute(
        update(task_wait_conditions)
        .where(
            task_wait_conditions.c.wait_condition_id == wait_condition_id,
            task_wait_conditions.c.state == "waiting",
        )
        .values(resume_blocked_reason=reason)
    )


def close_waiting_conditions_in_uow(
    connection: Connection,
    *,
    task_id: str,
    wait_condition_ids: Any,
    control_revision: int,
) -> None:
    require_transaction(connection)
    connection.execute(
        update(task_wait_conditions)
        .where(
            task_wait_conditions.c.task_id == task_id,
            task_wait_conditions.c.state == "waiting",
            task_wait_conditions.c.wait_condition_id.in_(wait_condition_ids),
        )
        .values(state="closed", closed_control_revision=control_revision)
    )


def mark_proposal_reviewing_in_uow(connection: Connection, proposal_id: str, coordinator_run_id: str | None) -> None:
    require_transaction(connection)
    p = interface_change_proposals.c
    connection.execute(
        update(interface_change_proposals)
        .where(p.proposal_id == proposal_id, p.state == "open")
        .values(state="reviewing", coordinator_run_id=coordinator_run_id, updated_at=func.clock_timestamp())
    )


def update_proposal_decision_in_uow(connection: Connection, proposal_id: str, values: dict[str, Any]) -> None:
    require_transaction(connection)
    connection.execute(
        update(interface_change_proposals)
        .where(interface_change_proposals.c.proposal_id == proposal_id)
        .values(**values)
    )


def insert_proposal_notices_in_uow(connection: Connection, notice_rows: Sequence[dict[str, Any]]) -> None:
    require_transaction(connection)
    if notice_rows:
        connection.execute(insert(interface_change_notices), list(notice_rows))
