"""Worker 按已合入的正式报告验证本次构建的归档，返回创建 Release 所需的输入。"""

from datetime import UTC, datetime, timedelta
from importlib import import_module

from database.uow import DatabaseFailure, UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import register_fact_source
from modules.collaboration.reference_inputs import _archive as archive_reference
from modules.delivery.node_runtime import runtime_recipe, verify_node_runtime
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_commands import _verification
from modules.delivery.release_human import check_release_human
from modules.delivery.release_recipe import runtime_verification_digest, variant_digest
from modules.execution.errors import ResourceError
from modules.execution.node_checks import NodeChecks, node_runner
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.authorization import authorize_current
from modules.integration.candidates import _operation_access, _ref
from modules.integration.merge_validity import require_merged_report
from modules.integration.validity import require_verified_report
from modules.sync.events import append_event
from packages.contracts.p0.decision_common import Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EvidenceRecord
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_requests import CreateReleaseRequest
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS
from packages.contracts.p1.runner_checks import NodeRuntime
from packages.contracts.p1.task_facts import EvidenceMetadata, MethodMetadata, TaskFactSource

SCHEMA = "artifact-runtime-r1"


class ArtifactRuntimeObservation(NodeRuntime):
    operation_id: Identifier
    report_id: Identifier
    resource_task_id: Identifier
    reservation_id: Identifier
    reservation_digest: Digest
    stop_sequence: Revision
    runtime_verification_digest: Digest
    release_request: CreateReleaseRequest


def _authorized_build(uow, actor, project_actor, build_id):
    task, _ = lock_task_access(uow, actor, actor.source_scope.resource_id, "resource.read")
    project_id = task["project_id"]
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, project_actor, project, "project.manage")
    archive = authorize_current(uow, project_actor, project, "fact.archive")
    row, record = read_build_intent(uow.connection, build_id)
    if record.task_id != task["task_id"] or record.project_id != project_id:
        raise TaskBoundaryError("build_not_found", status_code=404)
    _operation_access(uow, actor, task, build_id)
    build = build_view(uow.connection, record)
    if build.state != "succeeded" or not build.content.applicable or not build.execution.applicable:
        raise TaskBoundaryError("release_build_not_verified")
    return task, row, build, manage, archive


def _stop(group):
    resource = group.request.resources
    try:
        group.stop()
        receipt = group.dispatcher.runner.query(resource.identity.reservation_id)
    except (OSError, ValueError, ResourceError, DatabaseFailure):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed") from None
    if receipt is None or receipt.identity != resource.identity or receipt.request_digest != resource.request_digest:
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    if receipt.state == "closed_unstarted":
        raise TaskBoundaryError("release_validation_start_rejected")
    if (receipt.state != "stopped" or receipt.process_binding != group.binding
            or not receipt.disk_reclaimed or receipt.disk_remaining_bytes != 0
            or not all(receipt.evidence.get(key) is True for key in
                       ("process_group_removed", "runtime_tmpfs_reclaimed", "backing_owner_retained"))):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    return receipt


def _execute_local(runtime, resource_actor, operation_id, build, configuration, progress):
    executor = import_module("services.remote-agent.release_validation")
    resources = runtime.resources
    task_id = resource_actor.source_scope.resource_id
    with runtime.registry.admit(0) as storage:
        binding = dict(key="release-validation:" + operation_id, task_id=task_id,
            command_id=resource_actor.command_id, deadline=datetime.now(UTC) + timedelta(hours=1), storage=storage)
        if resources.binding(**binding, start=False) is not None:
            raise TaskBoundaryError("release_validation_reconciliation_required")
        group = None
        try:
            group = resources.binding(**binding, start=True)
            result = executor.run(resources, storage, group, operation_id, build, configuration, progress)
        finally:
            # 启动或写进度中断时，也要按同一操作找到预留，确认执行器已停止。
            group = group or resources.binding(**binding, start=False)
            if group is not None:
                receipt = _stop(group)
    return result, receipt


def _archive(uow, project_actor, operation_id, row, build, view, manage, archive, configuration, facts):
    report = view.report
    digest = runtime_verification_digest(build.record, build.content.artifacts, configuration)
    observed_at = datetime.now(UTC)
    event_id = "artifact-runtime-" + operation_id
    scope = _runtime_scope(build.record.fixed_inputs.definition)
    method = MethodMetadata(description=(
        "在开发 Runner 中加载无库项目的归档，按源 Compose 启动并逐服务检查。" if scope != "reference_http" else
        "在开发 Runner 中加载便签的三份 OCI 归档，执行迁移和后置检查并启动三个服务。"
    ) + f"连续检查健康状态并核对资源回收结果。运行记录为 {event_id}。")
    method_ref = _ref("method", "runtime-method-" + operation_id, SCHEMA, "integration", method)
    source = TaskFactSource(project_id=report.project_id, source_id="runtime-source-" + operation_id,
        producer_domain="integration", authority="integration", principal=project_actor.principal,
        purpose="product", method_ref=method_ref)
    register_fact_source(uow.connection, source, authorization=manage.envelope)
    basis = report.evidence
    proof = EvidenceMetadata(role="verification", check_ids=("artifact_runtime",), fact_digest=digest,
        acceptance_assets_ref=report.acceptance_assets_ref, evidence=EvidenceRecord(
            evidence_id=event_id, subject_ref=basis.subject_ref, input_set_ref=basis.input_set_ref,
            environment_ref=basis.environment_ref, method_ref=method_ref, observed_at=observed_at,
            support_scope=(scope,), result="passed"))
    evidence_ref = _ref("evidence", event_id, SCHEMA, "integration", proof)
    for ref, metadata in ((method_ref, method), (evidence_ref, proof)):
        archive_reference(uow, report.project_id, source.source_id, ref, metadata, ref.digest, archive)
    request = CreateReleaseRequest(build_operation_id=build.record.operation_id, variant_digest=variant_digest(build.record),
        verification_refs=(view.evidence_ref, evidence_ref), verification_configuration=configuration)
    # 在同一短事务按创建 Release 的规则复核两条证据，报告失效时一起撤销归档。
    _verification(uow.connection, row, build.record, request.verification_refs, digest)
    observation = ArtifactRuntimeObservation(operation_id=operation_id, report_id=report.report_id,
        runtime_verification_digest=digest, release_request=request, **facts)
    append_event(uow.connection, project_id=report.project_id, command_id=project_actor.command_id,
        event_id=event_id, aggregate_kind="artifact_runtime", aggregate_id=operation_id, aggregate_version=1,
        event_type="release.runtime_verified", schema_version=SCHEMA, payload=observation)
    return request


def _runtime_scope(definition):
    if definition.database_mode != "none":
        return "reference_http"
    return "node_pair_http" if definition.delivery else "site_edge"


def validate_release(runtime, *, actor: RecordedCommandActor, project_actor: RecordedCommandActor,
                     resource_actor: RecordedCommandActor, operation_id: str, build_operation_id: str,
                     report_id: str, progress, nginx_workers: str = "1") -> CreateReleaseRequest:
    progress("checking_inputs")
    if (actor.principal != project_actor.principal or actor.principal != resource_actor.principal
            or resource_actor.source_scope.project_id != actor.source_scope.project_id
            or resource_actor.source_scope.resource_kind != "task"):
        raise TaskBoundaryError("release_validation_resource_scope_invalid", status_code=403)
    with UnitOfWork(runtime.control_engine) as uow:
        task, _, build, _, _ = _authorized_build(uow, actor, project_actor, build_operation_id)
        site = build.record.fixed_inputs.definition.database_mode == "none"
        view = require_verified_report(uow.connection, task, report_id, build_operation_id=build_operation_id)
        require_merged_report(uow.connection, task, view)
        if (view.report.acceptance_assets_ref != build.record.fixed_inputs.definition.acceptance_assets_ref
                or view.report.source_input_set_ref != build.record.fixed_inputs.source_input_set_ref
                or task["input_validity_revision"] != build.record.input_validity_revision
                or _runtime_scope(build.record.fixed_inputs.definition) not in view.report.evidence.support_scope):
            raise TaskBoundaryError("release_evidence_not_applicable")
        check_release_human(uow.connection, task, read_declaration(uow.connection, task), view.report.evidence.subject_ref)
        process = node_runner(uow.connection, build)

    def start_step(stage):
        progress(stage)
        if stage in {"database_migrate", "service_update"}:
            with UnitOfWork(runtime.control_engine) as uow:
                current, _ = lock_task_access(uow, actor, build.record.task_id, "operation.query")
                project = AuthoritativeResource(current["project_id"], "project", current["project_id"])
                authorize_current(uow, project_actor, project, "project.manage")
                require_verified_report(uow.connection, current, report_id, build_operation_id=build_operation_id)

    configuration = ComposeEnvironmentConfig(config_revision_id="validation-" + operation_id,
        parameters={} if site else {"NGINX_WORKER_PROCESSES": nginx_workers},
        secret_refs={} if site else REFERENCE_DATABASE_REFS)
    progress("reserving_resources")
    task_id = resource_actor.source_scope.resource_id
    if process is None:
        result, receipt = _execute_local(runtime, resource_actor, operation_id, build, configuration, start_step)
    else:
        checks = NodeChecks(runtime.resources, process, build, operation_id, task_id=task_id,
            command_id=resource_actor.command_id, configuration=configuration)
        progress("node_runtime")
        result = checks.send("runtime")
        verify_node_runtime(runtime_recipe(operation_id, build, configuration, checks.request.resources), result)
        receipt = checks.receipt
    facts = dict(result, resource_task_id=task_id, reservation_id=receipt.identity.reservation_id,
        reservation_digest=receipt.request_digest, stop_sequence=receipt.sequence)
    progress("recording_evidence")
    with UnitOfWork(runtime.engine) as uow:
        _, row, current, manage, archive = _authorized_build(uow, actor, project_actor, build_operation_id)
        if current != build:
            raise TaskBoundaryError("release_evidence_not_applicable")
        return _archive(uow, project_actor, operation_id, row, build, view, manage, archive, configuration, facts)
