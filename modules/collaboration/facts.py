"""Task control projection from a complete, bounded same-transaction database view."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from pydantic import ValidationError
from sqlalchemy import exists, select
from sqlalchemy.engine import Connection

from modules.collaboration.completion_facts import read_acceptance_facts, read_completion_inputs
from modules.collaboration.engineering_operations import operation_blocker, read_engineering_operation_blockers
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.fact_reads import FactReader, bounded_rows
from modules.collaboration.guards import read_task
from modules.collaboration.human_facts import read_human_fact
from modules.collaboration.operation_facts import read_operation_facts
from modules.collaboration.operation_projection import merge_operation_facts
from modules.collaboration.records import contract_digest, reference_key
from modules.collaboration.resource_facts import merge_resource_operation_blockers
from modules.collaboration.tables import (
    task_completion_reports, task_declarations, task_run_links, task_wait_conditions,
)
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import Principal
from packages.contracts.tasks.control import (
    CancellationIntent,
    CompletionBasis,
    OperationClosureFact,
    TaskCompletionReport,
    TaskControlFacts,
)
from packages.contracts.tasks.facts import EvidenceMetadata
from packages.contracts.tasks.requests import TaskDeclaration
from packages.contracts.tasks.results import TaskBlocker


@dataclass(frozen=True)
class TaskControlSnapshot:
    task: Mapping[str, Any]
    declaration: TaskDeclaration
    facts: TaskControlFacts
    blockers: tuple[TaskBlocker, ...]


_OPERATION_SOURCE_SCOPE_ERRORS = frozenset({
    "operation_projection_scope_too_large", "engineering_operation_scope_too_large",
    "workspace_operation_scope_too_large", "build_operation_scope_too_large",
    "workspace_development_operation_scope_too_large", "resource_operation_scope_too_large",
})


def read_declaration(connection: Connection, task: Mapping[str, Any]) -> TaskDeclaration:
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
    if contract_digest(declaration) != row["declaration_digest"]:
        raise TaskBoundaryError("task_declaration_invalid")
    return declaration


def read_completion_report(
    connection: Connection, task: Mapping[str, Any],
) -> TaskCompletionReport | None:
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
            or contract_digest(report) != row["report_digest"]):
        raise TaskBoundaryError("completion_report_invalid")
    return report


def read_control_head(connection: Connection, task: Mapping[str, Any]) -> TaskControlFacts:
    """Read only fixed history before dedupe/terminal branches; do not re-evaluate evidence."""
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


def _waits_satisfied(reader: FactReader, input_set_ref) -> bool:
    waits = bounded_rows(reader.connection, select(task_wait_conditions).where(
        task_wait_conditions.c.task_id == reader.task_id,
        task_wait_conditions.c.required_for_completion.is_(True),
    ), "wait_projection_scope_too_large")
    ready = True
    key = reference_key(reader.project_id, input_set_ref) if input_set_ref else None
    for wait in waits:
        proof = reader.read(wait["conclusion_evidence_key"], "evidence")
        data = proof.metadata if proof else None
        if (wait["state"] != "satisfied" or key is None or wait["input_set_key"] != key
                or not isinstance(data, EvidenceMetadata) or data.evidence.result != "passed"
                or data.evidence.input_set_ref != input_set_ref):
            ready = False
            reader.block("required_waits_unresolved", wait["wait_condition_id"], "wait_condition")
    return ready


def _run_history(reader: FactReader, task: Mapping[str, Any]) -> tuple[bool, bool]:
    runs = bounded_rows(reader.connection, select(task_run_links).where(
        task_run_links.c.task_id == task["task_id"],
    ), "run_projection_scope_too_large")
    fenced = bool(task["ordinary_progress_closed"])
    for run in runs:
        history = reader.read(run["history_key"], "run_history")
        if (history is None or history.metadata.run_id != run["run_id"]
                or history.metadata.run_revision != run["run_revision"]
                or run["fenced_control_revision"] is None
                or run["fenced_control_revision"] < task["control_revision"]):
            fenced = False
    from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
    from modules.agent_runtime.billing import model_request_unknown
    scope = agent_runs.join(agent_sessions)
    unsafe = reader.connection.scalar(select(exists(select(1).select_from(scope).where(
        agent_sessions.c.task_id == task["task_id"],
        (agent_runs.c.result_json.is_(None) | agent_runs.c.state.in_(("queued", "running")))))))
    usage_unknown = reader.connection.scalar(select(exists(select(1).select_from(
        agent_model_requests.join(agent_runs).join(agent_sessions)).where(
        agent_sessions.c.task_id == task["task_id"], model_request_unknown()))))
    # Legacy links still lack a fee-domain projection. New requests project the
    # associated supplier results without mutating their original reservations.
    return fenced and not unsafe, bool(runs) or usage_unknown


def _read_task_operation_projection(
    connection: Connection, task: Mapping[str, Any], input_set_ref: EngineeringRef | None, *,
    for_cancellation: bool = False,
) -> tuple[OperationClosureFact, ...]:
    """Combine Task, engineering and Task-owned resource facts under one bound."""
    try:
        task_operations = read_operation_facts(
            connection, task, input_set_ref, for_cancellation=for_cancellation,
        )
        engineering_operations = read_engineering_operation_blockers(connection, task["task_id"])
        operations = merge_operation_facts(task_operations, engineering_operations)
        return merge_resource_operation_blockers(connection, task["task_id"], operations)
    except TaskBoundaryError as error:
        if error.code in _OPERATION_SOURCE_SCOPE_ERRORS:
            raise TaskBoundaryError("task_fact_projection_scope_too_large") from None
        raise


def _completion_basis(reader: FactReader, inputs, acceptance, human, operations, revision: int):
    if not inputs.current or not acceptance.evidence_refs:
        return None
    refs = {reference_key(reader.project_id, ref): ref for ref in acceptance.evidence_refs}
    for operation in operations:
        if operation.affects_completion and operation.closure_evidence_ref is not None:
            refs[reference_key(reader.project_id, operation.closure_evidence_ref)] = operation.closure_evidence_ref
    if human.is_completion_gate and human.conclusion_evidence_ref is not None:
        refs[reference_key(reader.project_id, human.conclusion_evidence_ref)] = human.conclusion_evidence_ref
    if len(refs) > 128:
        raise TaskBoundaryError("completion_evidence_scope_too_large")
    return CompletionBasis(
        requirement_ref=inputs.requirement.reference, acceptance_assets_ref=inputs.acceptance.reference,
        final_candidate_ref=inputs.candidate.reference, integrated_source_ref=inputs.source.reference,
        input_set_ref=inputs.input_set.reference, input_validity_revision=revision,
        required_check_ids=inputs.acceptance.metadata.required_check_ids,
        required_evidence_refs=tuple(refs[key] for key in sorted(refs)), human_test=human,
    )


def load_task_control_facts(connection: Connection, task_id: str) -> TaskControlSnapshot:
    """Call after identity/policy locks and only for a genuinely new transition.

    Same-key results and a completed Task use read_control_head first. This function
    may reject an oversized/incomplete live projection; it must not replace those
    fixed-response paths with a new verification attempt.
    """
    task = read_task(connection, task_id, for_update=True)
    declaration = read_declaration(connection, task)
    return project_task_control_facts(connection, task, declaration, read_control_head(connection, task))


def project_task_control_facts(
    connection: Connection, task: Mapping[str, Any], declaration: TaskDeclaration, head: TaskControlFacts,
) -> TaskControlSnapshot:
    """Reuse inputs read under this transaction's Task lock; always read live facts anew.

    The caller must keep the same row lock and versions, with no intervening writes.
    These inputs belong to this call, never a request or workflow-step cache.
    """
    task_id = task["task_id"]
    reader = FactReader(connection, task["project_id"], task_id)
    inputs = read_completion_inputs(reader, task, declaration)
    acceptance = read_acceptance_facts(reader, task, inputs)
    input_ref = inputs.input_set.reference if inputs.input_set else None
    operations = _read_task_operation_projection(connection, task, input_ref)
    human = read_human_fact(reader, inputs, declaration)
    waits_ready = _waits_satisfied(reader, input_ref)
    history_fenced, usage_unknown = _run_history(reader, task)
    for operation in operations:
        if operation.affects_completion and (operation.closure not in {
            "closed_unstarted", "ended_reconciled", "safely_stopped",
        } or not operation.effects_recorded or operation.closure_evidence_ref is None):
            reader.blockers.append(operation_blocker(operation, "writes_unsettled"))
    if len(reader.blockers) > 128:
        raise TaskBoundaryError("task_fact_projection_scope_too_large")
    basis = _completion_basis(reader, inputs, acceptance, human, operations, task["input_validity_revision"])
    data = head.model_dump()
    data.update(
        basis=basis, input_current=inputs.current,
        required_work_items_accepted=acceptance.required_work_items_accepted,
        required_acceptance_satisfied=acceptance.required_acceptance_satisfied,
        evidence_current=acceptance.evidence_current, required_waits_satisfied=waits_ready,
        # The Task row lock serializes every admitted intent/link and its revision.
        # The bounded query enumerated the entire set; unknown receipts remain in it.
        operation_set_current=True, operations=operations,
        run_history_saved_and_fenced=history_fenced, unknown_model_usage_present=usage_unknown,
    )
    return TaskControlSnapshot(task, declaration, TaskControlFacts.model_validate(data), tuple(reader.blockers))


def load_cancellation_facts(connection: Connection, task_id: str) -> TaskControlFacts:
    """Cancellation needs physical closure and history, not a completed delivery input."""
    task = read_task(connection, task_id, for_update=True)
    return project_cancellation_facts(connection, task, read_control_head(connection, task))


def cancellation_blockers(facts, decision):
    pending = set(decision.blocking_operation_ids)
    return tuple(operation_blocker(op, decision.code) for op in facts.operations
                 if op.operation_ref.object_id in pending) or (TaskBlocker(code=decision.code, object_id=facts.task_id),)


def project_cancellation_facts(
    connection: Connection, task: Mapping[str, Any], head: TaskControlFacts,
) -> TaskControlFacts:
    """Reuse the same locked row/control head only; re-read physical closure and history."""
    task_id = task["task_id"]
    reader = FactReader(connection, task["project_id"], task_id)
    operations = _read_task_operation_projection(connection, task, None, for_cancellation=True)
    history_fenced, usage_unknown = _run_history(reader, task)
    data = head.model_dump()
    data.update(operation_set_current=True, operations=operations,
                run_history_saved_and_fenced=history_fenced, unknown_model_usage_present=usage_unknown)
    return TaskControlFacts.model_validate(data)


_SETTLED_OPERATION_CLOSURES = frozenset({"closed_unstarted", "ended_reconciled", "safely_stopped"})


def project_merged_stage_blockers(
    connection: Connection,
    project_id: str,
    merged_tasks: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[TaskBlocker, ...]]:
    """统一计算已合入活跃任务的阻塞项：阻塞返工、人工测试门禁、预览占用与未结束写操作。"""
    if not merged_tasks:
        return {}

    from modules.collaboration.rework_records import unresolved_rework

    declarations_by_id: dict[str, TaskDeclaration] = {}
    missing_decl_ids: list[str] = []
    for task in merged_tasks:
        decl_id = task["declaration_id"]
        if decl_id in declarations_by_id:
            continue
        raw_decl = task.get("declaration_json")
        if raw_decl is not None:
            try:
                declarations_by_id[decl_id] = TaskDeclaration.model_validate(raw_decl)
                continue
            except ValidationError:
                pass
        missing_decl_ids.append(decl_id)

    if missing_decl_ids:
        for row in connection.execute(
            select(task_declarations.c.declaration_id, task_declarations.c.declaration_json).where(
                task_declarations.c.project_id == project_id,
                task_declarations.c.declaration_id.in_(tuple(dict.fromkeys(missing_decl_ids))),
            )
        ).mappings():
            try:
                declarations_by_id[row["declaration_id"]] = TaskDeclaration.model_validate(row["declaration_json"])
            except ValidationError:
                continue

    result: dict[str, tuple[TaskBlocker, ...]] = {}
    for task in merged_tasks:
        task_id = task["task_id"]
        blockers: list[TaskBlocker] = []

        # 1. 阻塞返工项（复用 resolution_is_current 校验）
        try:
            for issue in unresolved_rework(connection, task):
                if issue.get("severity") == "blocking":
                    blockers.append(
                        TaskBlocker(
                            code="rework_unresolved",
                            object_kind="rework_issue",
                            object_id=issue.get("issue_id"),
                        )
                    )
        except TaskBoundaryError:
            blockers.append(TaskBlocker(code="rework_unresolved", object_kind="task", object_id=task_id))

        # 2. 人工测试门禁（复用 human_facts 的当前性、返工拒绝、跳过策略与授权校验）
        declaration = declarations_by_id.get(task["declaration_id"])
        input_ref: EngineeringRef | None = None
        if declaration is not None:
            reader = FactReader(connection, project_id, task_id)
            inputs = read_completion_inputs(reader, task, declaration)
            input_ref = inputs.input_set.reference if inputs.input_set else None
            before_human = len(reader.blockers)
            read_human_fact(reader, inputs, declaration)
            blockers.extend(reader.blockers[before_human:])

        # 3. 预览环境占用与未结束/结果未确认的写操作
        try:
            operations = _read_task_operation_projection(connection, task, input_ref)
            for operation in operations:
                if operation.affects_completion and (
                    operation.closure not in _SETTLED_OPERATION_CLOSURES
                    or not operation.effects_recorded
                    or operation.closure_evidence_ref is None
                ):
                    blockers.append(operation_blocker(operation, "writes_unsettled"))
        except TaskBoundaryError:
            blockers.append(TaskBlocker(code="writes_unsettled", object_kind="task", object_id=task_id))

        result[task_id] = tuple(dict.fromkeys(blockers))
    return result
