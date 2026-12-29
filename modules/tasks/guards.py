"""Task row serialization and ordinary progress guards within the caller's UoW."""

from collections.abc import Collection, Mapping
from datetime import UTC
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.identity.actors import AuthoritativeResource
from modules.tasks.records import (
    completion_report_digest_matches,
    declaration_digest_matches,
)
from modules.tasks.tables import task_completion_reports, task_declarations, tasks
from packages.contracts.identity.auth import Principal
from packages.contracts.tasks.control import CancellationIntent, TaskCompletionReport, TaskControlFacts
from packages.contracts.tasks.requests import TaskDeclaration

MAX_REVISION = 9007199254740991


def read_task(
    connection: Connection, task_id: str, *, for_update: bool = False, include_deleted: bool = False,
) -> Mapping[str, Any]:
    require_transaction(connection)
    statement = select(tasks).where(tasks.c.task_id == task_id)
    if not include_deleted:
        statement = statement.where(tasks.c.deleted_at.is_(None))
    if for_update:
        statement = statement.with_for_update()
    row = connection.execute(statement).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("task_not_found", status_code=404)
    return row


def read_declaration(connection: Connection, task: Mapping[str, Any]) -> TaskDeclaration:
    """读取并校验当前任务的声明记录及其规范化摘要。"""
    row = connection.execute(select(task_declarations).where(
        task_declarations.c.declaration_id == task["declaration_id"],
        task_declarations.c.project_id == task["project_id"],
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("task_declaration_missing")
    try:
        declaration = TaskDeclaration.model_validate(row["declaration_json"])
    except ValidationError:
        raise TaskBoundaryError("task_declaration_invalid") from None
    if not declaration_digest_matches(row["declaration_json"], declaration, row["declaration_digest"]):
        raise TaskBoundaryError("task_declaration_invalid")
    return declaration


def read_completion_report(
    connection: Connection, task: Mapping[str, Any],
) -> TaskCompletionReport | None:
    """读取并校验已完成任务的只读完成报告。"""
    if task["completion_report_id"] is None:
        return None
    row = connection.execute(select(task_completion_reports).where(
        task_completion_reports.c.report_id == task["completion_report_id"],
        task_completion_reports.c.task_id == task["task_id"],
    )).mappings().one_or_none()
    if row is None:
        return None
    try:
        report = TaskCompletionReport.model_validate(row["report_json"])
    except ValidationError:
        raise TaskBoundaryError("completion_report_invalid") from None
    if (report.task_id != task["task_id"] or report.report_id != row["report_id"]
            or report.completion_command.envelope.command_id != row["command_id"]
            or not completion_report_digest_matches(row["report_json"], report, row["report_digest"])):
        raise TaskBoundaryError("completion_report_invalid")
    return report


def read_control_head(connection: Connection, task: Mapping[str, Any]) -> TaskControlFacts:
    """只读取任务头部状态、取消请求与已完成报告，不重算实时证据。"""
    cancellation = None
    if task["cancel_requested_at"] is not None:
        cancellation = CancellationIntent(
            command_id=task["cancel_command_id"],
            cancel_requested_at=task["cancel_requested_at"].astimezone(UTC),
            cancel_requested_by=Principal.model_validate(task["cancel_requested_by"]),
            cancel_reason=task["cancel_reason"], control_revision=task["cancel_control_revision"],
        )
    return TaskControlFacts(
        task_id=task["task_id"], state=task["state"], version=task["version"],
        control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
        cancellation=cancellation, ordinary_progress_closed=task["ordinary_progress_closed"],
        completion_report=read_completion_report(connection, task),
    )


def task_resource(task: Mapping[str, Any]) -> AuthoritativeResource:
    return AuthoritativeResource(task["project_id"], "task", task["task_id"],
                                 revision=task["version"], task_id=task["task_id"])


def check_task_revisions(
    task: Mapping[str, Any], *, expected_version: int, expected_control_revision: int,
    expected_input_validity_revision: int | None = None,
) -> None:
    """Call only after fresh authorization, dedupe and fixed terminal-result branches."""
    revisions = [("version", expected_version, "resource_revision_conflict"),
                 ("control_revision", expected_control_revision, "control_revision_conflict")]
    if expected_input_validity_revision is not None:
        revisions.append(("input_validity_revision", expected_input_validity_revision,
                          "input_validity_revision_conflict"))
    for field, expected, code in revisions:
        if type(expected) is not int or not 0 <= expected <= MAX_REVISION:
            raise TaskBoundaryError("revision_invalid", status_code=422)
        if task[field] != expected:
            raise TaskBoundaryError(code)


def require_ordinary_progress(
    connection: Connection, task_id: str, *, expected_version: int,
    expected_control_revision: int, expected_input_validity_revision: int,
    allowed_states: Collection[str] = ("active",),
) -> Mapping[str, Any]:
    """Caller holds identity/policy locks; this guard acquires the next Task row lock.

    It grants no authentication, model/physical budget, resource or executor capability.
    New intents and input invalidation must retain this lock until their Task version
    condition and owned records commit together through the caller's UnitOfWork.
    """
    task = read_task(connection, task_id, for_update=True)
    check_ordinary_progress(task, expected_version=expected_version,
                            expected_control_revision=expected_control_revision,
                            expected_input_validity_revision=expected_input_validity_revision,
                            allowed_states=allowed_states)
    return task


def check_ordinary_progress(
    task: Mapping[str, Any], *, expected_version: int, expected_control_revision: int,
    expected_input_validity_revision: int, allowed_states: Collection[str] = ("active",),
) -> None:
    """Admission for a Task row already locked by the authorized command."""
    if (task["state"] in {"completed", "cancelled"} or task["cancel_requested_at"] is not None
            or task["ordinary_progress_closed"]):
        raise TaskBoundaryError("task_progress_closed")
    if task["state"] == "paused" and "paused" not in allowed_states:
        raise TaskBoundaryError("task_paused")
    if task["state"] not in allowed_states:
        raise TaskBoundaryError("task_source_not_allowed")
    check_task_revisions(task, expected_version=expected_version,
                         expected_control_revision=expected_control_revision,
                         expected_input_validity_revision=expected_input_validity_revision)
    if task["input_status"] != "valid":
        raise TaskBoundaryError("input_not_current")
    if max(task["version"], task["control_revision"], task["input_validity_revision"]) == MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")
