"""跳过镜像构建直接合入与仅保留候选模式下的证据校验与确定性投影。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.engine import Connection

from modules.common.errors import TaskBoundaryError
from modules.integration.candidates import current_candidate_input
from modules.integration.developer_candidate import read_developer_candidate
from modules.integration.merge_records import read_attempt, read_review
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import current_merge_candidates, merge_composition
from modules.sync.tables import event_log
from modules.tasks.guards import read_completion_report, read_declaration
from modules.tasks.records import contract_digest, read_registered_reference, reference_key
from modules.tasks.tables import work_items
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.common.references import EngineeringRef, EvidenceRecord, InputSet, input_set_digest
from packages.contracts.integration.merge_queue import IntegrationAttempt, MergeQueueEntry
from packages.contracts.releases.build_records import build_digest
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    CANDIDATE_FROZEN_CHECK_ID,
    CODE_MERGED_CHECK_ID,
    EnvironmentMetadata,
    EvidenceMetadata,
    InputSetMetadata,
    RegisteredReference,
    SourceMetadata,
)
from packages.contracts.workspaces.git import CandidateSnapshot

CODE_MERGED_REVISION = "code-merged-r1"
CANDIDATE_ONLY_REVISION = "candidate-only-r1"


@dataclass(frozen=True)
class LightweightEvidenceProjection:
    """无镜像构建/无正式验收报告路径下的确定性完成证据投影。"""

    completion_stage: Literal["merged_code_only", "candidate_only"]
    commit: str
    source_input_set_ref: EngineeringRef
    candidate_ref: EngineeringRef
    source_ref: EngineeringRef
    environment_ref: EngineeringRef
    environment_metadata: EnvironmentMetadata
    input_set: InputSet
    input_set_ref: EngineeringRef
    check_ids: tuple[str, ...]
    evidence_metadata: EvidenceMetadata
    evidence_ref: EngineeringRef
    merge_attempt_id: str | None = None
    candidate_id: str | None = None


def workflow_skips_build(connection: Connection, task) -> bool:
    """判断任务流程策略是否跳过镜像构建与正式验收。"""
    return read_declaration(connection, task).workflow.skips_build


def _dedupe_refs(raw_refs: tuple[EngineeringRef, ...]) -> tuple[EngineeringRef, ...]:
    deduped: list[EngineeringRef] = []
    seen: set[tuple[str | None, str, str]] = set()
    for ref in raw_refs:
        identity = (ref.authority, ref.kind, ref.object_id)
        if identity not in seen:
            seen.add(identity)
            deduped.append(ref)
    return tuple(deduped)


def _read_source_input_set(connection: Connection, project_id: str, ref: EngineeringRef) -> InputSet:
    registered = read_registered_reference(connection, project_id, ref)
    if not isinstance(registered.metadata, InputSetMetadata):
        raise TaskBoundaryError("input_not_current")
    return registered.metadata.input_set


def verified_code_only_merge(
    connection: Connection, task, entry: MergeQueueEntry,
) -> IntegrationAttempt:
    """校验跳过构建模式下的合并尝试当前有效；普通 full 模式严禁进入此路径。"""
    declaration = read_declaration(connection, task)
    if not declaration.workflow.skips_build:
        raise TaskBoundaryError("integration_final_evidence_required")
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    if not isinstance(acceptance.metadata, AcceptanceMetadata) or acceptance.metadata.acceptance_mode != "none":
        raise TaskBoundaryError("integration_final_evidence_required")
    if entry.acceptance_mode != "none":
        raise TaskBoundaryError("integration_final_evidence_required")
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("integration_final_evidence_required")

    attempt = read_attempt(connection, entry.attempt_id)
    if attempt is None or attempt.state != "prepared" or attempt.snapshot is None:
        raise TaskBoundaryError("integration_final_candidate_required")

    control_ok = entry.control_revision == task["control_revision"]
    effective_task = task
    if task["state"] == "completed":
        completion = read_completion_report(connection, task)
        control_ok = bool(
            completion is not None
            and completion.basis.integrated_source_ref.revision == attempt.snapshot.candidate_commit
            and completion.basis.input_validity_revision == entry.input_validity_revision
        )
        if control_ok:
            effective_task = {**task, "control_revision": entry.control_revision}
    if (
        not control_ok
        or entry.project_id != task["project_id"]
        or entry.task_id != task["task_id"]
        or entry.input_validity_revision != task["input_validity_revision"]
        or current_candidate_input(connection, task) != reference_key(task["project_id"], entry.source_input_set_ref)
    ):
        raise TaskBoundaryError("integration_final_evidence_required")
    current_merge_candidates(connection, effective_task, entry.candidate)
    return attempt


def require_merged_code_only(
    connection: Connection, task,
) -> tuple[MergeQueueEntry, IntegrationAttempt]:
    """校验任务最新合并条目已合入且满足跳过构建直接合入的全部前置条件。"""
    raw = connection.scalar(
        select(merge_queue.c.record_json)
        .where(merge_queue.c.task_id == task["task_id"])
        .order_by(merge_queue.c.position.desc())
        .limit(1)
    )
    if raw is None:
        raise TaskBoundaryError("project_integration_required")
    entry = MergeQueueEntry.model_validate(raw)
    if entry.state != "merged" or entry.verification_report_id is not None or entry.build_operation_id is not None:
        raise TaskBoundaryError("project_integration_required")
    if task["rework_base_commit"] and entry.candidate.parent_commit != task["rework_base_commit"]:
        raise TaskBoundaryError("project_integration_not_accepted")
    attempt = verified_code_only_merge(connection, task, entry)
    review = read_review(connection, entry.review_id)
    if review is not None and review.attempt_id == attempt.attempt_id and review.conclusion != "approved":
        raise TaskBoundaryError("project_integration_not_accepted")
    return entry, attempt


def code_merge_completion_projection(
    connection: Connection,
    entry: MergeQueueEntry,
    attempt: IntegrationAttempt,
    acceptance: RegisteredReference,
) -> LightweightEvidenceProjection:
    """为跳过镜像构建直接合入的合并条目构造确定性完成证据投影。"""
    if attempt.snapshot is None or not isinstance(acceptance.metadata, AcceptanceMetadata):
        raise TaskBoundaryError("integration_final_evidence_required")
    snapshot = attempt.snapshot
    commit = snapshot.candidate_commit
    source_input_set = _read_source_input_set(connection, entry.project_id, entry.source_input_set_ref)
    check_ids = tuple(dict.fromkeys((*acceptance.metadata.required_check_ids, CODE_MERGED_CHECK_ID)))

    source_meta = SourceMetadata(commit=commit)
    source_ref = EngineeringRef(
        kind="source",
        object_id="code-merge-source-" + entry.attempt_id,
        revision=commit,
        authority="integration",
        digest=contract_digest(source_meta),
        digest_algorithm="sha256",
    )
    candidate_ref = EngineeringRef(
        kind="candidate",
        object_id=snapshot.candidate_id,
        revision=commit,
        authority="integration",
        digest=build_digest(snapshot),
        digest_algorithm="sha256",
    )
    env_meta = EnvironmentMetadata(
        description=(
            f"代码直接合入检查环境：合并条目 {entry.entry_id}，尝试 {entry.attempt_id}，"
            f"合入提交 {commit}。"
        ),
        support_scope=check_ids,
    )
    env_ref = EngineeringRef(
        kind="environment",
        object_id="code-merge-env-" + entry.attempt_id,
        revision=CODE_MERGED_REVISION,
        authority="integration",
        digest=contract_digest(env_meta),
        digest_algorithm="sha256",
    )
    refs = _dedupe_refs((*source_input_set.references, candidate_ref, source_ref, env_ref))
    digest = input_set_digest(refs)
    input_set = InputSet(
        input_set_id="code-merged-inputs-" + digest[7:],
        references=refs,
        set_digest=digest,
    )
    input_set_ref = EngineeringRef(
        kind="input_set",
        object_id=input_set.input_set_id,
        revision=CODE_MERGED_REVISION,
        authority="integration",
        digest=contract_digest(input_set),
        digest_algorithm="sha256",
    )
    evidence_record = EvidenceRecord(
        evidence_id="code-merged-" + entry.attempt_id,
        subject_ref=candidate_ref,
        input_set_ref=input_set_ref,
        method_ref=acceptance.metadata.method_ref,
        environment_ref=env_ref,
        result="passed",
        observed_at=entry.created_at,
        support_scope=check_ids,
    )
    evidence_meta = EvidenceMetadata(
        evidence=evidence_record,
        role="verification",
        check_ids=check_ids,
        acceptance_assets_ref=acceptance.reference,
        fact_digest=build_digest(attempt),
    )
    evidence_ref = EngineeringRef(
        kind="evidence",
        object_id=evidence_record.evidence_id,
        revision=CODE_MERGED_REVISION,
        authority="integration",
        digest=contract_digest(evidence_meta),
        digest_algorithm="sha256",
    )
    return LightweightEvidenceProjection(
        completion_stage="merged_code_only",
        commit=commit,
        source_input_set_ref=entry.source_input_set_ref,
        candidate_ref=candidate_ref,
        source_ref=source_ref,
        environment_ref=env_ref,
        environment_metadata=env_meta,
        input_set=input_set,
        input_set_ref=input_set_ref,
        check_ids=check_ids,
        evidence_metadata=evidence_meta,
        evidence_ref=evidence_ref,
        merge_attempt_id=entry.attempt_id,
        candidate_id=snapshot.candidate_id,
    )


def _current_workspace_candidate_row(connection: Connection, task_id: str, item_id: str):
    cand = workspace_candidates.c
    return connection.execute(
        select(cand.candidate_id, cand.created_at)
        .join(workspaces, workspaces.c.workspace_id == cand.workspace_id)
        .join(event_log, event_log.c.event_id == "workspace-receipt-" + cand.created_by_command_id)
        .where(
            cand.task_id == task_id,
            cand.work_item_id == item_id,
            cand.workspace_revision == workspaces.c.workspace_revision,
            cand.write_generation == workspaces.c.write_generation,
            event_log.c.payload["applicable"].as_boolean().is_(True),
        )
        .order_by(cand.created_at.desc(), cand.candidate_id.desc())
        .limit(1)
    ).mappings().one_or_none()


def read_current_candidate_only_selection(
    connection: Connection, task,
) -> tuple[CandidateSnapshot, dict[str, CandidateSnapshot], EngineeringRef, datetime]:
    """校验 keep_candidate 任务的当前冻结候选集合与工作区一致性，无需合并队列条目。"""
    declaration = read_declaration(connection, task)
    if not declaration.workflow.keeps_candidate:
        raise TaskBoundaryError("project_integration_required")
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("input_not_current")

    effective_task = task
    if task["state"] == "completed":
        completion = read_completion_report(connection, task)
        if completion is None:
            raise TaskBoundaryError("completion_report_invalid")
        effective_task = {**task, "control_revision": completion.committed_control_revision - 1}

    composition = merge_composition(connection, effective_task)
    if composition is not None:
        candidate, _, source_input_set_ref, by_item = composition
        if task["rework_base_commit"] and candidate.parent_commit != task["rework_base_commit"]:
            raise TaskBoundaryError("candidate_not_current")
        created_at = connection.scalar(
            select(workspace_candidates.c.created_at).where(
                workspace_candidates.c.project_id == task["project_id"],
                workspace_candidates.c.candidate_id == candidate.candidate_id,
            )
        )
        if created_at is None:
            raise TaskBoundaryError("candidate_not_current")
        return candidate, by_item, source_input_set_ref, created_at.astimezone(UTC)

    required_rows = connection.execute(
        select(work_items.c.work_item_id, work_items.c.state)
        .where(
            work_items.c.task_id == task["task_id"],
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.required.is_(True),
            work_items.c.state != "cancelled",
        )
        .order_by(work_items.c.work_item_id)
    ).mappings().all()
    if len(required_rows) != 1 or required_rows[0]["state"] not in {"submitted", "accepted"}:
        raise TaskBoundaryError("candidate_not_current")

    item_id = required_rows[0]["work_item_id"]
    cand_row = _current_workspace_candidate_row(connection, task["task_id"], item_id)
    if cand_row is None:
        raise TaskBoundaryError("candidate_not_current")
    candidate, _, source_input_set_ref = read_developer_candidate(
        connection, effective_task, cand_row["candidate_id"],
    )
    if task["rework_base_commit"] and candidate.parent_commit != task["rework_base_commit"]:
        raise TaskBoundaryError("candidate_not_current")
    if current_candidate_input(connection, task) != reference_key(task["project_id"], source_input_set_ref):
        raise TaskBoundaryError("input_not_current")
    return candidate, {item_id: candidate}, source_input_set_ref, cand_row["created_at"].astimezone(UTC)


def candidate_only_completion_projection(
    connection: Connection,
    project_id: str,
    candidate: CandidateSnapshot,
    source_input_set_ref: EngineeringRef,
    acceptance: RegisteredReference,
    observed_at: datetime,
) -> LightweightEvidenceProjection:
    """为 keep_candidate 任务的当前冻结候选构造确定性完成证据投影。"""
    if not isinstance(acceptance.metadata, AcceptanceMetadata):
        raise TaskBoundaryError("declaration_reference_kind_mismatch")
    commit = candidate.candidate_commit
    source_input_set = _read_source_input_set(connection, project_id, source_input_set_ref)
    check_ids = tuple(dict.fromkeys((*acceptance.metadata.required_check_ids, CANDIDATE_FROZEN_CHECK_ID)))

    source_meta = SourceMetadata(commit=commit)
    source_ref = EngineeringRef(
        kind="source",
        object_id="candidate-only-source-" + candidate.candidate_id,
        revision=commit,
        authority="integration",
        digest=contract_digest(source_meta),
        digest_algorithm="sha256",
    )
    candidate_ref = EngineeringRef(
        kind="candidate",
        object_id=candidate.candidate_id,
        revision=commit,
        authority="integration",
        digest=build_digest(candidate),
        digest_algorithm="sha256",
    )
    env_meta = EnvironmentMetadata(
        description=(
            f"仅保留候选检查环境：候选 {candidate.candidate_id}，提交 {commit}。"
        ),
        support_scope=check_ids,
    )
    env_ref = EngineeringRef(
        kind="environment",
        object_id="candidate-only-env-" + candidate.candidate_id,
        revision=CANDIDATE_ONLY_REVISION,
        authority="integration",
        digest=contract_digest(env_meta),
        digest_algorithm="sha256",
    )
    refs = _dedupe_refs((*source_input_set.references, candidate_ref, source_ref, env_ref))
    digest = input_set_digest(refs)
    input_set = InputSet(
        input_set_id="candidate-only-inputs-" + digest[7:],
        references=refs,
        set_digest=digest,
    )
    input_set_ref = EngineeringRef(
        kind="input_set",
        object_id=input_set.input_set_id,
        revision=CANDIDATE_ONLY_REVISION,
        authority="integration",
        digest=contract_digest(input_set),
        digest_algorithm="sha256",
    )
    evidence_record = EvidenceRecord(
        evidence_id="candidate-only-" + candidate.candidate_id,
        subject_ref=candidate_ref,
        input_set_ref=input_set_ref,
        method_ref=acceptance.metadata.method_ref,
        environment_ref=env_ref,
        result="passed",
        observed_at=observed_at.astimezone(UTC),
        support_scope=check_ids,
    )
    evidence_meta = EvidenceMetadata(
        evidence=evidence_record,
        role="verification",
        check_ids=check_ids,
        acceptance_assets_ref=acceptance.reference,
        fact_digest=build_digest(candidate),
    )
    evidence_ref = EngineeringRef(
        kind="evidence",
        object_id=evidence_record.evidence_id,
        revision=CANDIDATE_ONLY_REVISION,
        authority="integration",
        digest=contract_digest(evidence_meta),
        digest_algorithm="sha256",
    )
    return LightweightEvidenceProjection(
        completion_stage="candidate_only",
        commit=commit,
        source_input_set_ref=source_input_set_ref,
        candidate_ref=candidate_ref,
        source_ref=source_ref,
        environment_ref=env_ref,
        environment_metadata=env_meta,
        input_set=input_set,
        input_set_ref=input_set_ref,
        check_ids=check_ids,
        evidence_metadata=evidence_meta,
        evidence_ref=evidence_ref,
        merge_attempt_id=None,
        candidate_id=candidate.candidate_id,
    )
