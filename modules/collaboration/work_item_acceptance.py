"""基于当前已合入的最终验收报告、已验证构建或轻量代码/候选证据接受工作项产出。"""

from sqlalchemy import select

from modules.tasks.command_support import TaskCommandContext, command_result, update_task
from modules.collaboration.completion_facts import read_completion_inputs
from modules.common.errors import TaskBoundaryError
from modules.tasks.fact_reads import FactReader
from modules.tasks.guards import read_declaration
from modules.tasks.guards import MAX_REVISION, require_ordinary_progress
from modules.tasks.records import (
    contract_digest,
    read_registered_reference,
    reference_key,
    register_build_work_item_acceptance,
    register_work_item_acceptance,
    store_reference_in_uow,
)
from modules.tasks.rework_records import unresolved_rework
from modules.tasks.store import insert_evidence_link_in_uow, update_work_item_by_id_in_uow
from modules.tasks.tables import task_reference_records, work_items
from modules.integration.candidates import candidate_operation_access
from modules.sync.events import append_event
from modules.workspaces.operations import read_workspace_row
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.facts import EvidenceMetadata, InputSetMetadata, RegisteredReference
from packages.contracts.tasks.requests import AcceptWorkItemResultRequest
from packages.contracts.tasks.results import WorkItemAcceptedEvent


def _register_lightweight_work_item_acceptance(
    connection,
    projection,
    acceptance: RegisteredReference,
    *,
    task_id: str,
    authorization,
    acceptance_id: str,
    work_item_id: str,
    work_item_revision: int,
) -> tuple[str, str]:
    """幂等登记轻量代码合并/仅保留候选证据及对应工作项接受记录，满足外键约束。"""
    project_id = acceptance.project_id
    if (
        not authorization.allowed
        or authorization.action != "task.command"
        or authorization.scope.project_id != project_id
        or authorization.target.project_id != project_id
        or authorization.target.resource_kind != "task"
        or authorization.target.resource_id != task_id
    ):
        raise TaskBoundaryError("work_item_acceptance_fact_binding_mismatch")

    observed_at = projection.evidence_metadata.evidence.observed_at
    entries = (
        ("lightweight-env-reg-", projection.environment_ref, projection.environment_metadata),
        ("lightweight-input-reg-", projection.input_set_ref, InputSetMetadata(input_set=projection.input_set)),
        ("lightweight-ev-reg-", projection.evidence_ref, projection.evidence_metadata),
    )
    keys: list[str] = []
    for prefix, ref, metadata in entries:
        key = reference_key(project_id, ref)
        if connection.scalar(select(task_reference_records.c.reference_key).where(
            task_reference_records.c.reference_key == key,
        )) is None:
            reg_id = prefix + key[7:]
            record = RegisteredReference(
                project_id=project_id, registration_id=reg_id, source_id=acceptance.source_id,
                source_record_id=reg_id, reference=ref, metadata=metadata, observed_at_utc=observed_at,
            )
            store_reference_in_uow(connection, record, ref.digest, authorization)
        elif read_registered_reference(connection, project_id, ref).metadata != metadata:
            raise TaskBoundaryError("reference_identity_conflict")
        keys.append(key)

    metadata = EvidenceMetadata(
        evidence=projection.evidence_metadata.evidence.model_copy(update={"evidence_id": acceptance_id}),
        role="work_item_acceptance",
        check_ids=projection.check_ids,
        acceptance_assets_ref=acceptance.reference,
        work_item_id=work_item_id,
        work_item_revision=work_item_revision,
        fact_digest=projection.evidence_ref.digest,
    )
    evidence_digest = contract_digest(metadata)
    evidence_ref = EngineeringRef(
        kind="evidence", object_id=acceptance_id, revision="work-item-accept-r1",
        authority="integration", digest=evidence_digest, digest_algorithm="sha256",
    )
    record = RegisteredReference(
        project_id=project_id, registration_id=acceptance_id, source_id=acceptance.source_id,
        source_record_id=acceptance_id, reference=evidence_ref, metadata=metadata, observed_at_utc=observed_at,
    )
    return keys[1], store_reference_in_uow(connection, record, evidence_digest, authorization)


def accept_work_item(context: TaskCommandContext, request: AcceptWorkItemResultRequest):
    from modules.integration.merge_validity import current_merge_candidates

    connection, task = context.uow.connection, context.task
    require_ordinary_progress(connection, task["task_id"], expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    item = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.work_item_id == request.work_item_id,
    ).with_for_update()).mappings().one_or_none()
    if item is None:
        raise TaskBoundaryError("work_item_not_found", status_code=404)
    if item["revision"] != request.expected_work_item_revision:
        raise TaskBoundaryError("work_item_revision_conflict")
    if item["state"] != "submitted" or item["declaration_id"] != task["declaration_id"]:
        raise TaskBoundaryError("work_item_not_submitted")
    if item["revision"] == MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")

    declaration = read_declaration(connection, task)
    reader = FactReader(connection, task["project_id"], task["task_id"])
    inputs = read_completion_inputs(reader, task, declaration)
    view, merge, assets = inputs.verification, inputs.merge, inputs.acceptance
    build_evidence, lightweight = inputs.build_evidence, inputs.lightweight_evidence

    mode = "report"
    effective_input_set_ref = request.input_set_ref
    if request.report_id is not None:
        if view is None or view.report.report_id != request.report_id:
            raise TaskBoundaryError("work_item_acceptance_report_not_selected")
        report = view.report
        candidate_operation_access(context.uow, context.actor, task, report.build_operation_id)
        if not inputs.current or merge is None or assets is None:
            raise TaskBoundaryError("work_item_acceptance_evidence_not_current")
        if report.evidence.input_set_ref != request.input_set_ref:
            raise TaskBoundaryError("work_item_acceptance_input_mismatch")
    elif (request.build_operation_id is not None
            and build_evidence is not None
            and assets is not None
            and assets.metadata.acceptance_mode == "none"
            and build_evidence.build_operation_id == request.build_operation_id):
        mode = "build"
        candidate_operation_access(context.uow, context.actor, task, request.build_operation_id)
        if not inputs.current or merge is None:
            raise TaskBoundaryError("work_item_acceptance_evidence_not_current")
        if build_evidence.input_set_ref != request.input_set_ref:
            raise TaskBoundaryError("work_item_acceptance_input_mismatch")
    elif (request.merge_attempt_id is not None
            and declaration.workflow.skips_build
            and inputs.completion_stage == "merged_code_only"
            and lightweight is not None
            and merge is not None
            and assets is not None
            and merge.attempt_id == request.merge_attempt_id):
        mode = "merged_code_only"
        if not inputs.current:
            raise TaskBoundaryError("work_item_acceptance_evidence_not_current")
        if request.input_set_ref not in {lightweight.input_set_ref, lightweight.source_input_set_ref}:
            raise TaskBoundaryError("work_item_acceptance_input_mismatch")
        effective_input_set_ref = lightweight.input_set_ref
    elif (request.candidate_only
            and declaration.workflow.keeps_candidate
            and inputs.completion_stage == "candidate_only"
            and lightweight is not None
            and inputs.candidate_map is not None
            and assets is not None):
        mode = "candidate_only"
        if not inputs.current:
            raise TaskBoundaryError("work_item_acceptance_evidence_not_current")
        if request.input_set_ref not in {lightweight.input_set_ref, lightweight.source_input_set_ref}:
            raise TaskBoundaryError("work_item_acceptance_input_mismatch")
        effective_input_set_ref = lightweight.input_set_ref
    else:
        raise TaskBoundaryError("work_item_acceptance_report_not_selected")

    if mode == "candidate_only":
        candidate = inputs.candidate_map.get(item["work_item_id"])
    else:
        candidate = current_merge_candidates(connection, task, merge.candidate).get(item["work_item_id"])
    if candidate is None or candidate.candidate_id != request.expected_candidate_id:
        raise TaskBoundaryError("work_item_acceptance_candidate_mismatch")
    if mode in {"merged_code_only", "candidate_only"} or item["run_requirements_json"].get("assignment"):
        # 核对操作人对本工作项冻结记录的读取权。
        candidate_operation_access(context.uow, context.actor, task, candidate.freeze_operation_id)
    if not item["run_requirements_json"].get("assignment"):
        binding = candidate.binding
        workspace = read_workspace_row(connection, binding.workspace_id)
        if (workspace["workspace_revision"], workspace["write_generation"]) != (
            binding.workspace_revision, binding.write_generation,
        ):
            raise TaskBoundaryError("work_item_acceptance_candidate_stale")

    if mode == "report":
        proof = reader.read(view.evidence_ref, "evidence")
        if (proof is None or report.acceptance_assets_ref != assets.reference
                or report.evidence.method_ref != assets.metadata.method_ref
                or not set(assets.metadata.required_check_ids).issubset(report.passed_check_ids)):
            raise TaskBoundaryError("work_item_acceptance_checks_unsatisfied")

    if any(issue["severity"] == "blocking" for issue in unresolved_rework(
        connection, task, work_item_id=item["work_item_id"],
    )):
        raise TaskBoundaryError("rework_unresolved")

    update_task(context)
    revision = item["revision"] + 1
    acceptance_id = "work-item-acceptance-" + context.envelope.command_id
    if mode == "build":
        input_key, evidence_key = register_build_work_item_acceptance(
            connection, build_evidence, assets, task_id=task["task_id"],
            authorization=context.authorization.envelope, acceptance_id=acceptance_id,
            work_item_id=item["work_item_id"], work_item_revision=revision,
        )
        event_evidence_ref = build_evidence.evidence_ref
        rule_id = "final-integration-build-work-item-acceptance"
    elif mode in {"merged_code_only", "candidate_only"}:
        input_key, evidence_key = _register_lightweight_work_item_acceptance(
            connection, lightweight, assets, task_id=task["task_id"],
            authorization=context.authorization.envelope, acceptance_id=acceptance_id,
            work_item_id=item["work_item_id"], work_item_revision=revision,
        )
        event_evidence_ref = lightweight.evidence_ref
        rule_id = (
            "code-merge-work-item-acceptance"
            if mode == "merged_code_only"
            else "candidate-only-work-item-acceptance"
        )
    else:
        input_key, evidence_key = register_work_item_acceptance(
            connection, view, proof, authorization=context.authorization.envelope,
            acceptance_id=acceptance_id, work_item_id=item["work_item_id"], work_item_revision=revision,
        )
        event_evidence_ref = view.evidence_ref
        rule_id = "final-integration-work-item-acceptance"

    insert_evidence_link_in_uow(connection, {
        "task_id": task["task_id"], "evidence_key": evidence_key,
        "input_validity_revision": task["input_validity_revision"], "input_set_key": input_key,
        "applicability": "valid", "rule_id": rule_id, "rule_revision": "r1", "reason_code": "exact_verified_inputs",
    })
    update_work_item_by_id_in_uow(connection, item["work_item_id"], {
        "state": "accepted", "revision": revision, "blocked_reason": None,
        "accepted_input_set_key": input_key, "acceptance_evidence_key": evidence_key,
    })
    result = command_result(context, "work_item_accepted", "work_item_accepted")
    append_event(connection, command_id=context.envelope.command_id, project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=result.version,
        event_type="task.work_item_accepted", schema_version="work-item-accepted-event-r1",
        payload=WorkItemAcceptedEvent(result=result, work_item_id=item["work_item_id"], work_item_revision=revision,
            input_set_ref=effective_input_set_ref, report_evidence_ref=event_evidence_ref))
    return result, 200
