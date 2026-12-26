"""合入、任务完成与发布阶段共用的最终集成准入与构建证据校验。"""

from dataclasses import dataclass

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import contract_digest, read_registered_reference, reference_key
from modules.collaboration.tables import work_items
from modules.delivery.errors import BuildBoundaryError
from modules.delivery.queries import build_view, read_build_intent
from modules.integration.candidates import _current_input
from modules.integration.composition import current_selection, latest_composition
from modules.integration.developer_candidate import read_developer_candidate
from modules.integration.merge_records import IN_PROGRESS, entry_for_attempt, read_attempt, read_review
from modules.integration.merge_tables import merge_queue
from packages.contracts.common.references import EngineeringRef, EvidenceRecord, InputSet, input_set_digest
from packages.contracts.integration.merge_queue import AcceptanceMode, MergeQueueEntry
from packages.contracts.releases.build_records import BuildView, build_digest
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    BUILD_VERIFIED_CHECK_ID,
    EnvironmentMetadata,
    EvidenceMetadata,
    RegisteredReference,
    SourceMetadata,
)
from packages.contracts.workspaces.git import CandidateSnapshot

BUILD_VERIFIED_REVISION = "p2-build-verified-r1"


@dataclass(frozen=True)
class BuildEvidenceProjection:
    """acceptance_mode == 'none' 时，由已验证构建确定性生成的证据投影。"""

    build_operation_id: str
    commit: str
    source_input_set_ref: EngineeringRef
    candidate_ref: EngineeringRef
    source_ref: EngineeringRef
    environment_ref: EngineeringRef
    environment_metadata: EnvironmentMetadata
    input_set: InputSet
    input_set_ref: EngineeringRef
    artifact_refs: tuple[EngineeringRef, ...]
    evidence_metadata: EvidenceMetadata
    evidence_ref: EngineeringRef


def task_acceptance_mode(connection, task) -> AcceptanceMode:
    """从任务声明关联的 AcceptanceMetadata 读取验收模式。"""
    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    if not isinstance(acceptance.metadata, AcceptanceMetadata):
        raise TaskBoundaryError("declaration_reference_kind_mismatch")
    return acceptance.metadata.acceptance_mode


def build_completion_projection(
    view: BuildView,
    entry: MergeQueueEntry,
    acceptance: RegisteredReference,
) -> BuildEvidenceProjection:
    """基于已成功的集成构建和任务验收声明构造确定性的完成/人测/发布证据引用。"""
    if view.content is None or view.execution is None:
        raise TaskBoundaryError("integration_final_evidence_required")
    record = view.record
    snapshot = record.fixed_inputs.candidate
    observation = view.execution.observation
    artifacts = tuple(sorted(view.content.artifacts, key=lambda item: item.role))
    artifact_refs = tuple(item.content_ref for item in artifacts)

    source_meta = SourceMetadata(commit=snapshot.candidate_commit)
    source_ref = EngineeringRef(
        kind="source",
        object_id="build-source-" + record.operation_id,
        revision=snapshot.candidate_commit,
        authority="integration",
        digest=contract_digest(source_meta),
        digest_algorithm="sha256",
    )
    candidate_ref = EngineeringRef(
        kind="candidate",
        object_id=snapshot.candidate_id,
        revision=snapshot.candidate_commit,
        authority="integration",
        digest=build_digest(snapshot),
        digest_algorithm="sha256",
    )
    env_meta = EnvironmentMetadata(
        description=(
            f"已验证集成构建环境：执行器 {observation.executor_instance_id}，"
            f"构建 {record.operation_id}，提交 {snapshot.candidate_commit}。"
        ),
        support_scope=(BUILD_VERIFIED_CHECK_ID, "generic_acceptance", "reference_http", "node_pair_http", "site_edge"),
    )
    env_ref = EngineeringRef(
        kind="environment",
        object_id="build-env-" + record.operation_id,
        revision=BUILD_VERIFIED_REVISION,
        authority="integration",
        digest=contract_digest(env_meta),
        digest_algorithm="sha256",
    )
    build_ref = EngineeringRef(
        kind="build",
        object_id=record.build_run_id,
        revision="1",
        authority="delivery",
        digest=build_digest(record),
        digest_algorithm="sha256",
    )
    raw_refs = (
        *record.fixed_inputs.source_input_set.references,
        candidate_ref,
        source_ref,
        env_ref,
        build_ref,
        *artifact_refs,
    )
    deduped: list[EngineeringRef] = []
    seen_identities: set[tuple[str | None, str, str]] = set()
    for ref in raw_refs:
        identity = (ref.authority, ref.kind, ref.object_id)
        if identity not in seen_identities:
            seen_identities.add(identity)
            deduped.append(ref)
    refs = tuple(deduped)
    digest = input_set_digest(refs)
    input_set = InputSet(
        input_set_id="build-verified-inputs-" + digest[7:],
        references=refs,
        set_digest=digest,
    )
    input_set_ref = EngineeringRef(
        kind="input_set",
        object_id=input_set.input_set_id,
        revision=BUILD_VERIFIED_REVISION,
        authority="integration",
        digest=contract_digest(input_set),
        digest_algorithm="sha256",
    )
    evidence_record = EvidenceRecord(
        evidence_id="build-verified-" + record.operation_id,
        subject_ref=candidate_ref,
        input_set_ref=input_set_ref,
        method_ref=acceptance.metadata.method_ref,
        environment_ref=env_ref,
        result="passed",
        observed_at=observation.observed_at,
        support_scope=(BUILD_VERIFIED_CHECK_ID,),
    )
    evidence_meta = EvidenceMetadata(
        evidence=evidence_record,
        role="verification",
        check_ids=(BUILD_VERIFIED_CHECK_ID,),
        acceptance_assets_ref=acceptance.reference,
        fact_digest=build_digest(view.execution),
    )
    evidence_ref = EngineeringRef(
        kind="evidence",
        object_id=evidence_record.evidence_id,
        revision=BUILD_VERIFIED_REVISION,
        authority="integration",
        digest=contract_digest(evidence_meta),
        digest_algorithm="sha256",
    )
    return BuildEvidenceProjection(
        build_operation_id=record.operation_id,
        commit=snapshot.candidate_commit,
        source_input_set_ref=entry.source_input_set_ref,
        candidate_ref=candidate_ref,
        source_ref=source_ref,
        environment_ref=env_ref,
        environment_metadata=env_meta,
        input_set=input_set,
        input_set_ref=input_set_ref,
        artifact_refs=tuple(ref for ref in refs if ref.kind == "artifact" and ref.authority == "artifacts"),
        evidence_metadata=evidence_meta,
        evidence_ref=evidence_ref,
    )


def merge_composition(connection, task):
    """单人任务沿用工作区候选。有集成分工时，只认本次组合及其原始来源。"""
    item_id = connection.scalar(select(work_items.c.work_item_id).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.run_requirements_json["assignment"]["key"].astext == "integration"))
    if item_id is None:
        return None
    composition = latest_composition(connection, task)
    if (composition is None or composition.state != "ready" or not composition.candidate_id
            or composition.work_item_id != item_id or composition.control_revision != task["control_revision"]
            or composition.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("merge_inputs_not_current")

    selected = {item.key: item.candidate_id for item in composition.sources}
    try:
        row, plan, sources, selections, source, inputs = current_selection(connection, task, selected)
        candidate, registered, frozen_inputs = read_developer_candidate(connection, task, composition.candidate_id)
    except TaskBoundaryError:
        # Worker 用此错误码在写入分支前停止已经受理的合入。
        raise TaskBoundaryError("merge_inputs_not_current") from None
    if (row["state"] not in {"submitted", "accepted"} or plan.submitted_candidate_id != candidate.candidate_id
            or plan.dependency_candidates != selected or sources != composition.sources
            or plan.assignment.contract_revision != composition.contract_revision
            or candidate.binding.work_item_id != item_id or candidate.binding.workspace_id != composition.workspace_id
            or candidate.candidate_commit != composition.candidate_commit or candidate.parent_commit != composition.base_commit
            or inputs != composition.input_set_ref or frozen_inputs != inputs
            or registered != source or source.access_mode != "read_write"):
        raise TaskBoundaryError("merge_inputs_not_current")
    by_item = {snapshot.binding.work_item_id: snapshot for snapshot, _ in selections.values()}
    by_item[item_id] = candidate
    return candidate, source, inputs, by_item


def current_merge_candidates(connection, task, candidate: CandidateSnapshot) -> dict[str, CandidateSnapshot]:
    """按工作项查本条队列记录实际使用的工作区候选。"""
    composition = merge_composition(connection, task)
    if composition is None:
        return {candidate.binding.work_item_id: candidate}
    current, _, _, by_item = composition
    if current != candidate:
        raise TaskBoundaryError("merge_inputs_not_current")
    return by_item


def verified_final(connection, task, entry, report_id):
    from modules.integration.validity import require_verified_report

    if not report_id:
        raise TaskBoundaryError("integration_final_evidence_required")
    attempt = read_attempt(connection, entry.attempt_id)
    if attempt is None or attempt.state != "prepared" or attempt.snapshot is None:
        raise TaskBoundaryError("integration_final_candidate_required")
    view = require_verified_report(connection, task, report_id)
    if not view.usable or len(view.report.failed_check_ids) != 0:
        raise TaskBoundaryError("verification_not_applicable", object_ids=(report_id,))
    _, build = read_build_intent(connection, view.report.build_operation_id)
    if (build.fixed_inputs.candidate != attempt.snapshot
            or view.report.source_ref.revision != attempt.snapshot.candidate_commit
            or view.report.source_input_set_ref != entry.source_input_set_ref
            or entry.control_revision != view.report.control_revision
            or entry.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("integration_final_evidence_required")
    return attempt, view


def verified_final_build(connection, task, entry: MergeQueueEntry, build_operation_id: str | None) -> BuildView:
    """校验最终集成构建是否属于当前任务、绑定当前 attempt.snapshot、成功且输入版本未过期。"""
    if not build_operation_id:
        raise TaskBoundaryError("integration_final_evidence_required")
    attempt = read_attempt(connection, entry.attempt_id)
    if attempt is None or attempt.state != "prepared" or attempt.snapshot is None:
        raise TaskBoundaryError("integration_final_candidate_required")
    try:
        row, build = read_build_intent(connection, build_operation_id)
    except BuildBoundaryError:
        raise TaskBoundaryError("integration_final_evidence_required") from None
    if build.project_id != task["project_id"] or build.task_id != task["task_id"]:
        raise TaskBoundaryError("integration_final_evidence_required")
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("integration_final_evidence_required")
    control_ok = (
        entry.control_revision == build.control_revision
        and build.control_revision == task["control_revision"]
    )
    if task["state"] == "completed":
        from modules.collaboration.facts import read_completion_report

        completion = read_completion_report(connection, task)
        control_ok = bool(
            entry.control_revision == build.control_revision
            and completion is not None
            and completion.basis.integrated_source_ref.revision == attempt.snapshot.candidate_commit
            and completion.basis.input_validity_revision == build.input_validity_revision
        )
    if (not control_ok
            or build.fixed_inputs.candidate != attempt.snapshot
            or build.fixed_inputs.source_input_set_ref != entry.source_input_set_ref
            or entry.input_validity_revision != task["input_validity_revision"]
            or build.input_validity_revision != task["input_validity_revision"]
            or row["input_set_key"] != _current_input(connection, task)
            or _current_input(connection, task) != reference_key(task["project_id"], entry.source_input_set_ref)):
        raise TaskBoundaryError("integration_final_evidence_required")
    view = build_view(connection, build)
    if (view.state != "succeeded"
            or view.content is None or not view.content.applicable
            or view.execution is None or not view.execution.applicable):
        raise TaskBoundaryError("integration_final_evidence_required")
    return view


def require_merged_report(connection, task, view):
    """最终消费方不能绕过项目合并队列直接使用未合入候选。"""
    _, build = read_build_intent(connection, view.report.build_operation_id)
    snapshot = build.fixed_inputs.candidate
    if not snapshot.freeze_operation_id.startswith("merge-attempt-"):
        raise TaskBoundaryError("project_integration_required")
    entry = entry_for_attempt(connection, snapshot.freeze_operation_id)
    if task["rework_base_commit"] and entry.candidate.parent_commit != task["rework_base_commit"]:
        raise TaskBoundaryError("project_integration_not_accepted")
    attempt, checked = verified_final(connection, task, entry, view.report.report_id)
    review = read_review(connection, entry.review_id)
    review_rejected = (
        review is not None
        and review.attempt_id == attempt.attempt_id
        and review.conclusion != "approved"
    )
    if (entry.state != "merged" or entry.verification_report_id != checked.report.report_id
            or not checked.usable or len(checked.report.failed_check_ids) != 0
            or attempt.snapshot.candidate_commit != snapshot.candidate_commit
            or review_rejected):
        raise TaskBoundaryError("project_integration_not_accepted")
    return entry


def require_merged_build(connection, task, build_operation_id: str | None) -> MergeQueueEntry:
    """校验存在已合入的合并队列条目绑定该 build_operation_id 且其构建证据当前有效。"""
    if not build_operation_id:
        raise TaskBoundaryError("project_integration_required")
    _, build = read_build_intent(connection, build_operation_id)
    snapshot = build.fixed_inputs.candidate
    if not snapshot.freeze_operation_id.startswith("merge-attempt-"):
        raise TaskBoundaryError("project_integration_required")
    entry = entry_for_attempt(connection, snapshot.freeze_operation_id)
    if task["rework_base_commit"] and entry.candidate.parent_commit != task["rework_base_commit"]:
        raise TaskBoundaryError("project_integration_not_accepted")
    verified_final_build(connection, task, entry, build_operation_id)
    attempt = read_attempt(connection, entry.attempt_id)
    review = read_review(connection, entry.review_id)
    review_rejected = (
        review is not None
        and attempt is not None
        and review.attempt_id == attempt.attempt_id
        and review.conclusion != "approved"
    )
    if (entry.state != "merged"
            or entry.build_operation_id != build_operation_id
            or attempt is None or attempt.snapshot is None
            or attempt.snapshot.candidate_commit != snapshot.candidate_commit
            or review_rejected):
        raise TaskBoundaryError("project_integration_not_accepted")
    return entry


def latest_merged_build_entry(connection, task_id: str) -> MergeQueueEntry | None:
    """查询任务最新一条已合入且带有 build_operation_id 的队列记录。"""
    raw = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state == "merged",
    ).order_by(merge_queue.c.position.desc()).limit(1))
    if raw is None:
        return None
    entry = MergeQueueEntry.model_validate(raw)
    return entry if entry.build_operation_id is not None else None


def pending_merges(connection, task_id):
    from packages.contracts.common.references import EngineeringRef
    from packages.contracts.tasks.control import OperationClosureFact
    from packages.contracts.releases.build_records import build_digest
    from packages.contracts.integration.merge_queue import MERGE_SCHEMA

    statement = select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state.in_(IN_PROGRESS),
    ).order_by(merge_queue.c.position).execution_options(yield_per=128)
    facts = []
    with connection.execute(statement) as rows:
        for row in rows:
            entry = MergeQueueEntry.model_validate(row.record_json)
            facts.append(OperationClosureFact(
                operation_ref=EngineeringRef(
                    kind="operation", object_id=entry.entry_id, revision=MERGE_SCHEMA,
                    authority="integration", digest=build_digest(entry.candidate), digest_algorithm="sha256",
                ),
                owner_kind="task", owner_id=task_id, affects_completion=True, closure="unknown",
            ))
    return tuple(facts)
