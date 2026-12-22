"""核对分析交付并复用任务完成命令。分析证据只适用于绑定的专项任务。"""

from datetime import UTC, datetime

from sqlalchemy import select, update

from modules.collaboration.command_support import persist_result, prepare_task_command
from modules.collaboration.completion_facts import AcceptanceFacts
from modules.collaboration.control_commands import complete_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import task_resource
from modules.collaboration.project_inputs import ANALYSIS_CHECKS
from modules.collaboration.records import contract_digest, read_registered_reference, reference_key
from modules.collaboration.reference_inputs import _archive, _ref
from modules.collaboration.tables import work_items
from modules.identity.authorization import authorize_current
from modules.projects.deployment_tables import deployment_analyses
from packages.contracts.p0.engineering_contracts import EvidenceRecord
from packages.contracts.p1.task_facts import CandidateMetadata, EnvironmentMetadata, EvidenceMetadata
from packages.contracts.p1.task_requests import CompleteTaskRequest


def complete_analysis(uow, actor, task, request, handoff, evidence):
    db, context = uow.connection, request.context
    project = task["project_id"]
    row = db.execute(select(deployment_analyses).where(
        deployment_analyses.c.task_id == task["task_id"], deployment_analyses.c.run_id == context.run_id,
    ).with_for_update()).one()
    archive = authorize_current(uow, actor, task_resource(task), "fact.archive")
    assets = read_registered_reference(db, project, context.acceptance_assets_ref)
    candidate = CandidateMetadata(source_ref=context.source_ref, input_set_ref=context.input_set_ref)
    digest = contract_digest(handoff)
    output = _ref("candidate", row.analysis_id, digest[7:], "integration", candidate)
    environment = EnvironmentMetadata(description="Hub Worker 读取登记的 Git 提交，独立检查部署分析。",
                                      support_scope=("deployment-analysis",))
    env = _ref("environment", "analysis-env-" + row.analysis_id, "1", "integration", environment)
    proof = EvidenceMetadata(role="work_item_acceptance", work_item_id=context.work_item_id,
        work_item_revision=context.work_item_revision + 1, acceptance_assets_ref=assets.reference,
        check_ids=ANALYSIS_CHECKS.check_ids, fact_digest=digest, evidence=EvidenceRecord(
            evidence_id="proof-" + row.analysis_id, subject_ref=output, input_set_ref=context.input_set_ref,
            method_ref=assets.metadata.method_ref, environment_ref=env, result="passed",
            observed_at=datetime.now(UTC), support_scope=environment.support_scope))
    proof_ref = _ref("evidence", proof.evidence.evidence_id, "1", "integration", proof)
    for ref, metadata in ((output, candidate), (env, environment), (proof_ref, proof)):
        _archive(uow, project, assets.source_id, ref, metadata, ref.object_id, archive)
    db.execute(update(deployment_analyses).where(deployment_analyses.c.analysis_id == row.analysis_id).values(
        handoff_json=handoff.model_dump(mode="json"), output_ref_json=output.model_dump(mode="json"),
        evidence_json={**evidence, "proof": proof_ref.model_dump(mode="json")}))
    db.execute(update(work_items).where(work_items.c.work_item_id == row.work_item_id).values(
        state="accepted", revision=proof.work_item_revision, accepted_input_set_key=reference_key(project, context.input_set_ref),
        acceptance_evidence_key=reference_key(project, proof_ref)))
    finish = CompleteTaskRequest(expected_version=task["version"], expected_control_revision=task["control_revision"],
                                 expected_input_validity_revision=task["input_validity_revision"])
    command, _ = prepare_task_command(uow, actor, task["task_id"], finish, "complete-" + row.analysis_id)
    result, status = complete_task(command, finish)
    if status != 200:
        raise TaskBoundaryError(result.code)
    persist_result(command, result, status)


def analysis_acceptance(reader, task, inputs):
    item = reader.connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.required.is_(True))).one_or_none()
    proof = reader.read(item.acceptance_evidence_key, "evidence") if item and item.state == "accepted" else None
    data = proof.metadata if proof else None
    if not (inputs.current and data and data.role == "work_item_acceptance"
            and item.declaration_id == task["declaration_id"] and data.work_item_id == item.work_item_id
            and data.work_item_revision == item.revision and item.accepted_input_set_key == inputs.row["input_set_key"]
            and data.evidence.subject_ref == inputs.candidate.reference
            and data.fact_digest == "sha256:" + inputs.candidate.reference.revision
            and data.evidence.input_set_ref == inputs.input_set.reference and data.evidence.result == "passed"
            and data.acceptance_assets_ref == inputs.acceptance.reference
            and data.evidence.method_ref == inputs.acceptance.metadata.method_ref
            and data.check_ids == inputs.acceptance.metadata.required_check_ids == ANALYSIS_CHECKS.check_ids):
        reader.block("required_acceptance_unsatisfied")
        return AcceptanceFacts(False, False, False, ())
    return AcceptanceFacts(True, True, True, (proof.reference,))
