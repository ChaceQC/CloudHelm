"""仅允许已成功且具备有效独立验收或构建证据的集成构建发布 Release。"""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import read_fact_source, read_registered_reference
from modules.collaboration.tables import task_inputs
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_store import write_object
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_recipe import (
    build_runtime, build_variant, delivery_digest, runtime_verification_digest, variant_digest,
)
from modules.delivery.runner_dispatch import node_executor
from modules.integration.merge_validity import (
    build_completion_projection, require_merged_build, require_merged_report, verified_final_build,
)
from modules.integration.validity import require_verification_evidence
from packages.contracts.p1.delivery_records import ReleaseManifest
from packages.contracts.p1.task_facts import AcceptanceMetadata, EvidenceMetadata


def _verification(connection, row, record, references, runtime_digest):
    task = read_task(connection, record.task_id, for_update=True)
    current = connection.execute(select(task_inputs).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).mappings().one_or_none()
    if (task["input_status"] != "valid" or task["cancel_requested_at"] is not None
            or current is None or current["input_set_key"] != row["input_set_key"]
            or task["input_validity_revision"] != record.input_validity_revision):
        raise TaskBoundaryError("release_build_input_not_current")
    acceptance_ref = record.fixed_inputs.definition.acceptance_assets_ref
    acceptance = read_registered_reference(connection, record.project_id, acceptance_ref)
    if (not isinstance(acceptance.metadata, AcceptanceMetadata)
            or read_fact_source(connection, record.project_id, acceptance.source_id).purpose != "product"):
        raise TaskBoundaryError("release_acceptance_assets_invalid")
    verified_basis = None
    evidence = []
    expected, covered = set(acceptance.metadata.required_check_ids), set()
    if len({ref.model_dump_json() for ref in references}) != len(references):
        raise TaskBoundaryError("release_duplicate_evidence", status_code=422)
    is_none_mode = acceptance.metadata.acceptance_mode == "none"
    build_proj = None
    for ref in references:
        registered = read_registered_reference(connection, record.project_id, ref)
        if read_fact_source(connection, record.project_id, registered.source_id).purpose != "product":
            raise TaskBoundaryError("release_product_evidence_required")
        data = registered.metadata
        if (not isinstance(data, EvidenceMetadata) or data.role != "verification"
                or data.acceptance_assets_ref != acceptance_ref or data.evidence.result != "passed"):
            raise TaskBoundaryError("release_evidence_not_applicable")
        evidence.append(data)
        if expected.intersection(data.check_ids):
            try:
                view = require_verification_evidence(connection, task, ref, data, build_operation_id=record.operation_id)
                require_merged_report(connection, task, view)
                if verified_basis is None:
                    verified_basis = view.report.evidence
                covered.update(view.report.passed_check_ids)
            except TaskBoundaryError:
                if not is_none_mode:
                    raise
                if build_proj is None:
                    entry = require_merged_build(connection, task, record.operation_id)
                    bview = verified_final_build(connection, task, entry, record.operation_id)
                    build_proj = build_completion_projection(bview, entry, acceptance)
                if ref != build_proj.evidence_ref or data != build_proj.evidence_metadata:
                    raise TaskBoundaryError("release_evidence_not_applicable") from None
                if verified_basis is None:
                    verified_basis = data.evidence
                covered.update(data.check_ids)
    if verified_basis is None or not expected <= covered:
        raise TaskBoundaryError("release_verification_incomplete")
    basis = verified_basis
    runtime_verified = False
    for data in evidence:
        environment = read_registered_reference(connection, record.project_id, data.evidence.environment_ref)
        method = read_registered_reference(connection, record.project_id, data.evidence.method_ref)
        if (data.evidence.subject_ref != basis.subject_ref or data.evidence.input_set_ref != basis.input_set_ref
                or data.evidence.environment_ref != basis.environment_ref
                or not set(data.evidence.support_scope) <= set(environment.metadata.support_scope)
                or any(read_fact_source(connection, record.project_id, item.source_id).purpose != "product"
                       for item in (environment, method))):
            raise TaskBoundaryError("release_evidence_not_applicable")
        runtime_verified |= data.fact_digest == runtime_digest and "artifact_runtime" in data.check_ids
    if not runtime_verified:
        raise TaskBoundaryError("release_verification_incomplete")
    # 可选人工测试仍由任务策略和其已登记的结论事实决定。
    from modules.collaboration.facts import read_declaration
    declaration = read_declaration(connection, task)
    from modules.delivery.release_human import check_release_human

    check_release_human(connection, task, declaration, basis.subject_ref)


def create_release(context, request):
    row, record = read_build_intent(context.uow.connection, request.build_operation_id)
    if record.project_id != context.project_id:
        raise TaskBoundaryError("build_not_found", status_code=404)
    if request.variant_digest != variant_digest(record):
        raise TaskBoundaryError("release_variant_mismatch", status_code=422)
    view = build_view(context.uow.connection, record)
    if (view.state != "succeeded" or not view.content.applicable or not view.execution.applicable):
        raise TaskBoundaryError("release_build_not_verified")
    observation = view.execution.observation
    executor = node_executor(context.uow.connection, view)
    node_runner_id = executor.executor_instance_id if executor else None
    artifacts = tuple(sorted(view.content.artifacts, key=lambda item: item.role))
    definition = record.fixed_inputs.definition
    runtime = build_runtime(definition, artifacts)
    bind_environment_config(runtime, request.verification_configuration)
    _verification(context.uow.connection, row, record, request.verification_refs,
        runtime_verification_digest(record, artifacts, request.verification_configuration, runtime=runtime))
    identity = delivery_digest({"project_id": context.project_id, "build": record.build_input_digest,
        "operation": record.operation_id, "runtime": runtime.release_digest,
        "test_configuration": request.verification_configuration.model_dump(mode="json"),
        "verification": [ref.model_dump(mode="json") for ref in sorted(request.verification_refs, key=lambda ref: ref.model_dump_json())]})
    manifest = ReleaseManifest(release_id="release-" + identity[7:], project_id=context.project_id,
        task_id=record.task_id, build_run_id=record.build_run_id, build_operation_id=record.operation_id,
        build_input_digest=record.build_input_digest, source_commit=record.fixed_inputs.candidate.candidate_commit,
        input_set=record.fixed_inputs.input_set, definition=definition, variant=build_variant(definition),
        variant_digest=request.variant_digest,
        node_runner_id=node_runner_id, archive_store_id=view.content.archive_store_id,
        artifacts=artifacts, runtime=runtime, build_observation_id=observation.observation_id,
        build_method_ref=observation.method_ref, verification_configuration=request.verification_configuration,
        verification_refs=tuple(sorted(request.verification_refs, key=lambda ref: ref.model_dump_json())))
    return write_object(context, "release", manifest.release_id, manifest)
