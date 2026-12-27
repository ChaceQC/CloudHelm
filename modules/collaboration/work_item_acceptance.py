"""基于当前已合入的最终验收报告或已验证构建接受工作项产出。"""

from sqlalchemy import insert, select, update

from modules.tasks.command_support import TaskCommandContext, command_result, update_task
from modules.collaboration.completion_facts import read_completion_inputs
from modules.common.errors import TaskBoundaryError
from modules.tasks.fact_reads import FactReader
from modules.tasks.guards import read_declaration
from modules.tasks.guards import MAX_REVISION, require_ordinary_progress
from modules.tasks.records import register_build_work_item_acceptance, register_work_item_acceptance
from modules.tasks.rework_records import unresolved_rework
from modules.tasks.store import insert_evidence_link_in_uow, update_work_item_by_id_in_uow
from modules.tasks.tables import task_evidence_links, work_items
from modules.integration.candidates import candidate_operation_access
from modules.sync.events import append_event
from modules.workspaces.operations import read_workspace_row
from packages.contracts.tasks.requests import AcceptWorkItemResultRequest
from packages.contracts.tasks.results import WorkItemAcceptedEvent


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

    reader = FactReader(connection, task["project_id"], task["task_id"])
    inputs = read_completion_inputs(reader, task, read_declaration(connection, task))
    view, merge, assets, build_evidence = inputs.verification, inputs.merge, inputs.acceptance, inputs.build_evidence
    use_build = False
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
        use_build = True
        candidate_operation_access(context.uow, context.actor, task, request.build_operation_id)
        if not inputs.current or merge is None:
            raise TaskBoundaryError("work_item_acceptance_evidence_not_current")
        if build_evidence.input_set_ref != request.input_set_ref:
            raise TaskBoundaryError("work_item_acceptance_input_mismatch")
    else:
        raise TaskBoundaryError("work_item_acceptance_report_not_selected")

    candidate = current_merge_candidates(connection, task, merge.candidate).get(item["work_item_id"])
    if candidate is None or candidate.candidate_id != request.expected_candidate_id:
        raise TaskBoundaryError("work_item_acceptance_candidate_mismatch")
    if item["run_requirements_json"].get("assignment"):
        # 组合来源已逐项核对冻结结果和当前工作区，此处校验操作人对本工作项冻结记录的读取权。
        candidate_operation_access(context.uow, context.actor, task, candidate.freeze_operation_id)
    else:
        binding = candidate.binding
        workspace = read_workspace_row(connection, binding.workspace_id)
        if (workspace["workspace_revision"], workspace["write_generation"]) != (
            binding.workspace_revision, binding.write_generation,
        ):
            raise TaskBoundaryError("work_item_acceptance_candidate_stale")

    if not use_build:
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
    if use_build:
        input_key, evidence_key = register_build_work_item_acceptance(
            connection, build_evidence, assets, task_id=task["task_id"],
            authorization=context.authorization.envelope, acceptance_id=acceptance_id,
            work_item_id=item["work_item_id"], work_item_revision=revision,
        )
        event_evidence_ref = build_evidence.evidence_ref
        rule_id = "final-integration-build-work-item-acceptance"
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
            input_set_ref=request.input_set_ref, report_evidence_ref=event_evidence_ref))
    return result, 200
