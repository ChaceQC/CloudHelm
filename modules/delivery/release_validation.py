"""Worker 按已合入的正式验收报告或无验收模式构建证据验证制品归档，返回创建 Release 所需的输入。"""

from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module

from database.uow import DatabaseFailure, UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import (
    ensure_build_evidence_registered, read_registered_reference, register_fact_source,
)
from modules.delivery.compose import ComposeParseError
from modules.delivery.compose_fields import validate_parameter_value
from modules.delivery.node_runtime import runtime_recipe, validation_secret_digest, verify_node_runtime
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_commands import _verification
from modules.delivery.release_human import check_release_human
from modules.delivery.release_recipe import build_runtime, runtime_verification_digest, variant_digest
from modules.execution.errors import ResourceError
from modules.execution.node_checks import NodeChecks, node_runner
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.authorization import authorize_current
from modules.integration.candidates import _operation_access, _ref, archive_reference
from modules.integration.merge_validity import (
    BuildEvidenceProjection, build_completion_projection, require_merged_build,
    require_merged_report, task_acceptance_mode, verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.sync.events import append_event
from packages.contracts.p0.decision_common import Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EvidenceRecord
from packages.contracts.p1.compose_contracts import (
    ComposeEnvironmentConfig, ComposeParameterSlot, ComposeReleaseSpec, EnvironmentConfigFileRef,
)
from packages.contracts.p1.delivery_requests import CreateReleaseRequest
from packages.contracts.p1.runner_checks import NodeRuntime
from packages.contracts.p1.task_facts import (
    BUILD_VERIFIED_CHECK_ID, EvidenceMetadata, MethodMetadata, TaskFactSource,
)

SCHEMA = "artifact-runtime-r1"
GENERIC_ACCEPTANCE_SCOPE = "generic_acceptance"


class ArtifactRuntimeObservation(NodeRuntime):
    operation_id: Identifier
    report_id: Identifier | None = None
    resource_task_id: Identifier
    reservation_id: Identifier
    reservation_digest: Digest
    stop_sequence: Revision
    runtime_verification_digest: Digest
    release_request: CreateReleaseRequest


def validation_config_file_content(slot_name: str, target: str) -> str:
    """为发布前校验生成确定性的只读配置文件占位文本。"""
    if target.endswith(".json"):
        return "{}\n"
    return f"# validation config for {slot_name}\n"


def _fail_param(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _validation_parameter_value(name: str, slot: ComposeParameterSlot) -> str:
    if slot.default is not None:
        validate_parameter_value(slot, slot.default, f"$.parameters.{name}", _fail_param)
        return slot.default
    if slot.kind == "enum" and slot.allowed_values:
        return slot.allowed_values[0]
    if slot.kind == "boolean":
        return "false"
    if slot.kind == "integer":
        low = slot.min_value if slot.min_value is not None else 1
        if slot.max_value is not None and low > slot.max_value:
            low = slot.max_value
        return str(low)
    if slot.kind == "url":
        scheme = slot.allowed_schemes[0] if slot.allowed_schemes else "http"
        return f"{scheme}://validation.internal"
    if slot.kind == "string":
        min_len = slot.min_length or 0
        max_len = slot.max_length
        candidates = ("validation", "default", "test", "a", "1", "true", "0", "")
        for base in candidates:
            candidate = base
            if len(candidate) < min_len:
                candidate = (candidate or "a").ljust(min_len, "a")
            if max_len is not None:
                candidate = candidate[:max_len]
            try:
                validate_parameter_value(slot, candidate, f"$.parameters.{name}", _fail_param)
                return candidate
            except ComposeParseError:
                continue
    raise TaskBoundaryError("release_validation_parameter_unresolvable", status_code=422)


def build_validation_configuration(
    operation_id: str,
    release_runtime: ComposeReleaseSpec,
) -> tuple[ComposeEnvironmentConfig, dict[str, str]]:
    """按编译后的 Release 规格动态生成校验参数、密钥引用（含摘要）和必需配置文件引用。"""
    parameters: dict[str, str] = {}
    for name, slot in sorted(release_runtime.parameter_contract.items()):
        parameters[name] = _validation_parameter_value(name, slot)

    secret_refs: dict[str, str] = {}
    secret_digests: dict[str, str] = {}
    for name in sorted(release_runtime.secret_reference_contract):
        ref = f"secret://validation/{name}@v1"
        secret_refs[name] = ref
        secret_digests[name] = validation_secret_digest(ref)

    config_files: dict[str, EnvironmentConfigFileRef] = {}
    for name, slot in sorted(release_runtime.config_file_contract.items()):
        if not slot.required:
            continue
        content = validation_config_file_content(name, slot.target)
        digest = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
        config_files[name] = EnvironmentConfigFileRef(
            file_version_id=f"validation-{name}-v1",
            content_sha256=digest,
        )

    configuration = ComposeEnvironmentConfig(
        config_revision_id="validation-" + operation_id,
        parameters=parameters,
        secret_refs=secret_refs,
        config_files=config_files,
    )
    return configuration, secret_digests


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
    if (
        receipt.state != "stopped"
        or receipt.process_binding != group.binding
        or not receipt.disk_reclaimed
        or receipt.disk_remaining_bytes != 0
        or not all(
            receipt.evidence.get(key) is True
            for key in ("process_group_removed", "runtime_tmpfs_reclaimed", "backing_owner_retained")
        )
    ):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    return receipt


def _execute_local(runtime, resource_actor, operation_id, build, configuration, progress):
    executor = import_module("services.remote-agent.release_validation")
    resources = runtime.resources
    task_id = resource_actor.source_scope.resource_id
    with runtime.registry.admit(0) as storage:
        binding = dict(
            key="release-validation:" + operation_id,
            task_id=task_id,
            command_id=resource_actor.command_id,
            deadline=datetime.now(UTC) + timedelta(hours=1),
            storage=storage,
        )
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


def _runtime_scope(definition):
    if definition.has_migrations:
        return "reference_http"
    return "node_pair_http" if len(definition.output_roles) > 1 else "site_edge"


def _accepted_scopes(definition) -> set[str]:
    return {_runtime_scope(definition), GENERIC_ACCEPTANCE_SCOPE}


def _select_evidence_scope(definition, env_support_scope: tuple[str, ...]) -> str:
    preferred = _runtime_scope(definition)
    for candidate in (preferred, GENERIC_ACCEPTANCE_SCOPE, BUILD_VERIFIED_CHECK_ID):
        if candidate in env_support_scope:
            return candidate
    return preferred


def _archive(
    uow, project_actor, operation_id, row, build, view, manage, archive, configuration, facts, *, acceptance=None,
):
    project_id = build.record.project_id
    digest = runtime_verification_digest(build.record, build.content.artifacts, configuration)
    observed_at = datetime.now(UTC)
    event_id = "artifact-runtime-" + operation_id
    if isinstance(view, BuildEvidenceProjection):
        assert acceptance is not None
        ensure_build_evidence_registered(
            uow.connection, project_id, view, acceptance, authorization=archive.envelope,
        )
        basis = view.evidence_metadata.evidence
        acceptance_assets_ref = acceptance.reference
        primary_evidence_ref = view.evidence_ref
        report_id = None
    else:
        report = view.report
        basis = report.evidence
        acceptance_assets_ref = report.acceptance_assets_ref
        primary_evidence_ref = view.evidence_ref
        report_id = report.report_id

    env_record = read_registered_reference(uow.connection, project_id, basis.environment_ref)
    scope = _select_evidence_scope(build.record.fixed_inputs.definition, env_record.metadata.support_scope)
    method = MethodMetadata(description=(
        "在开发 Runner 中加载无库项目的归档，按源 Compose 启动并逐服务检查。"
        if not build.record.fixed_inputs.definition.has_migrations else
        "在开发 Runner 中加载项目的 OCI 归档，执行迁移和后置检查并启动全部服务。"
    ) + f"连续检查健康状态并核对资源回收结果。运行记录为 {event_id}。")
    method_ref = _ref("method", "runtime-method-" + operation_id, SCHEMA, "integration", method)
    source = TaskFactSource(
        project_id=project_id,
        source_id="runtime-source-" + operation_id,
        producer_domain="integration",
        authority="integration",
        principal=project_actor.principal,
        purpose="product",
        method_ref=method_ref,
    )
    register_fact_source(uow.connection, source, authorization=manage.envelope)
    proof = EvidenceMetadata(
        role="verification",
        check_ids=("artifact_runtime",),
        fact_digest=digest,
        acceptance_assets_ref=acceptance_assets_ref,
        evidence=EvidenceRecord(
            evidence_id=event_id,
            subject_ref=basis.subject_ref,
            input_set_ref=basis.input_set_ref,
            environment_ref=basis.environment_ref,
            method_ref=method_ref,
            observed_at=observed_at,
            support_scope=(scope,),
            result="passed",
        ),
    )
    evidence_ref = _ref("evidence", event_id, SCHEMA, "integration", proof)
    for ref, metadata in ((method_ref, method), (evidence_ref, proof)):
        archive_reference(uow, project_id, source.source_id, ref, metadata, ref.digest, archive)
    request = CreateReleaseRequest(
        build_operation_id=build.record.operation_id,
        variant_digest=variant_digest(build.record),
        verification_refs=(primary_evidence_ref, evidence_ref),
        verification_configuration=configuration,
    )
    # 在同一短事务按创建 Release 的规则复核两条证据，证据失效时一起撤销归档。
    _verification(uow.connection, row, build.record, request.verification_refs, digest)
    observation = ArtifactRuntimeObservation(
        operation_id=operation_id,
        report_id=report_id,
        runtime_verification_digest=digest,
        release_request=request,
        **facts,
    )
    append_event(
        uow.connection,
        project_id=project_id,
        command_id=project_actor.command_id,
        event_id=event_id,
        aggregate_kind="artifact_runtime",
        aggregate_id=operation_id,
        aggregate_version=1,
        event_type="release.runtime_verified",
        schema_version=SCHEMA,
        payload=observation,
    )
    return request


def validate_release(
    runtime,
    *,
    actor: RecordedCommandActor,
    project_actor: RecordedCommandActor,
    resource_actor: RecordedCommandActor,
    operation_id: str,
    build_operation_id: str,
    report_id: str | None,
    progress,
) -> CreateReleaseRequest:
    progress("checking_inputs")
    if (
        actor.principal != project_actor.principal
        or actor.principal != resource_actor.principal
        or resource_actor.source_scope.project_id != actor.source_scope.project_id
        or resource_actor.source_scope.resource_kind != "task"
    ):
        raise TaskBoundaryError("release_validation_resource_scope_invalid", status_code=403)
    with UnitOfWork(runtime.control_engine) as uow:
        task, _, build, _, _ = _authorized_build(uow, actor, project_actor, build_operation_id)
        declaration = read_declaration(uow.connection, task)
        acceptance = read_registered_reference(
            uow.connection, task["project_id"], declaration.acceptance_assets_ref,
        )
        if report_id is not None:
            view = require_verified_report(uow.connection, task, report_id, build_operation_id=build_operation_id)
            require_merged_report(uow.connection, task, view)
            if (
                view.report.acceptance_assets_ref != build.record.fixed_inputs.definition.acceptance_assets_ref
                or view.report.source_input_set_ref != build.record.fixed_inputs.source_input_set_ref
                or task["input_validity_revision"] != build.record.input_validity_revision
                or not (set(view.report.evidence.support_scope) & _accepted_scopes(build.record.fixed_inputs.definition))
            ):
                raise TaskBoundaryError("release_evidence_not_applicable")
            subject_ref = view.report.evidence.subject_ref
        else:
            if task_acceptance_mode(uow.connection, task) != "none":
                raise TaskBoundaryError("release_evidence_not_applicable")
            entry = require_merged_build(uow.connection, task, build_operation_id)
            bview = verified_final_build(uow.connection, task, entry, build_operation_id)
            if (
                acceptance.reference != build.record.fixed_inputs.definition.acceptance_assets_ref
                or task["input_validity_revision"] != build.record.input_validity_revision
            ):
                raise TaskBoundaryError("release_evidence_not_applicable")
            view = build_completion_projection(bview, entry, acceptance)
            subject_ref = view.candidate_ref
        check_release_human(uow.connection, task, declaration, subject_ref)
        process = node_runner(uow.connection, build)

    def start_step(stage):
        progress(stage)
        if stage in {"database_migrate", "service_update"}:
            with UnitOfWork(runtime.control_engine) as uow:
                current, _ = lock_task_access(uow, actor, build.record.task_id, "operation.query")
                project = AuthoritativeResource(current["project_id"], "project", current["project_id"])
                authorize_current(uow, project_actor, project, "project.manage")
                if report_id is not None:
                    require_verified_report(uow.connection, current, report_id, build_operation_id=build_operation_id)
                else:
                    require_merged_build(uow.connection, current, build_operation_id)

    release_runtime = build_runtime(build.record.fixed_inputs.definition, build.content.artifacts)
    configuration, _ = build_validation_configuration(operation_id, release_runtime)
    progress("reserving_resources")
    task_id = resource_actor.source_scope.resource_id
    if process is None:
        result, receipt = _execute_local(runtime, resource_actor, operation_id, build, configuration, start_step)
    else:
        checks = NodeChecks(
            runtime.resources,
            process,
            build,
            operation_id,
            task_id=task_id,
            command_id=resource_actor.command_id,
            configuration=configuration,
        )
        progress("node_runtime")
        result = checks.send("runtime")
        verify_node_runtime(runtime_recipe(operation_id, build, configuration, checks.request.resources), result)
        receipt = checks.receipt
    facts = dict(
        result,
        resource_task_id=task_id,
        reservation_id=receipt.identity.reservation_id,
        reservation_digest=receipt.request_digest,
        stop_sequence=receipt.sequence,
    )
    progress("recording_evidence")
    with UnitOfWork(runtime.engine) as uow:
        _, row, current, manage, archive = _authorized_build(uow, actor, project_actor, build_operation_id)
        if current != build:
            raise TaskBoundaryError("release_evidence_not_applicable")
        return _archive(
            uow, project_actor, operation_id, row, build, view, manage, archive, configuration, facts,
            acceptance=acceptance,
        )
