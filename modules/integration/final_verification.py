"""Worker 对队首集成提交的构建按项目验收配置执行通用正式验收。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import platform

from database.uow import DatabaseFailure, UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.builds.commands import BuildApplication
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from packages.contracts.common.primitives import delivery_digest
from modules.execution.node_checks import NodeChecks, node_runner, verification_stopped
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.candidates import FixedCandidateApplication, _ref, archive_reference as _archive
from modules.integration.merge_builds import read_snapshot_bytes, verify_integration_snapshot
from modules.integration.merge_records import queue_head
from modules.integration.verification import (
    VerificationApplication,
    VerificationSpec,
    check_verification_asset_records,
    verification_phases,
    verification_scope,
    verification_spec,
)
from packages.contracts.common.references import EvidenceRecord
from packages.contracts.integration.candidates import FixCandidateRequest
from packages.contracts.integration.verification import (
    FinalizeVerificationRequest,
    VerificationPhaseRequest,
    VerificationView,
)
from packages.contracts.tasks.facts import EnvironmentMetadata, EvidenceMetadata, MethodMetadata, TaskFactSource

_REPOSITORY = Path(__file__).resolve().parents[2]


def _head_revisions(connection, record, entry_id):
    task = read_task(connection, record.task_id)
    _, entry = verify_integration_snapshot(connection, task, record.fixed_inputs.candidate)
    if (entry.entry_id != entry_id or entry.state != "awaiting_evidence"
            or queue_head(connection, entry.project_id, entry.source.source_id, entry.source.target_branch) != entry):
        raise TaskBoundaryError("merge_entry_not_head")
    if (entry.source_input_set_ref != record.fixed_inputs.source_input_set_ref
            or record.control_revision != task["control_revision"]
            or record.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("integration_build_input_stale")
    return entry, {f"expected_{field}": task[field] for field in ("version", "control_revision", "input_validity_revision")}


def _origin_for_runtime(runtime_info: dict, definition) -> str:
    targets = runtime_info.get("targets") or {}
    entry = definition.entry_service or (next(iter(targets)) if targets else None)
    if entry and entry in targets and targets[entry].get("ipv4") and targets[entry].get("port"):
        return f"http://{targets[entry]['ipv4']}:{targets[entry]['port']}"
    for info in targets.values():
        if info.get("ipv4") and info.get("port"):
            return f"http://{info['ipv4']}:{info['port']}"
    return "http://127.0.0.1:80"


def _local_runner_digest() -> str:
    runner = _REPOSITORY / "services" / "dev-runner"
    candidates = (
        Path(__file__),
        runner / "candidate_verification.py",
        runner / "candidate_stack.py",
        runner / "candidate_preview_docker.py",
        Path(__file__).with_name("reference_acceptance.py"),
    )
    digests = {path.name: sha256(path.read_bytes()).hexdigest() for path in candidates if path.is_file()}
    return delivery_digest(digests)


def _fix_candidate(pools, actor, project_actor, build, entry_id, run_id, resources, node, spec: VerificationSpec):
    if (build.state != "succeeded" or not build.content_verified or build.content is None
            or not build.content.applicable or build.execution is None or not build.execution.applicable):
        raise TaskBoundaryError("candidate_build_evidence_unavailable")
    record = build.record
    project_id = record.project_id
    resource = AuthoritativeResource(project_id, "project", project_id)
    definition = record.fixed_inputs.definition
    phases_label = "、".join(spec.phases) if spec.phases else "无"
    services_label = "、".join(definition.output_roles)
    procedure = (
        f"加载服务（{services_label}）的 OCI 归档并启动隔离容器栈，"
        f"按项目验收配置执行阶段（{phases_label}）并归档检查结果。"
    )
    if node is None:
        process, _ = resources._configuration()
        runner_id = process.executor_instance_id
        method_detail = f"执行代码摘要 {_local_runner_digest()}。"
        platform_detail = f"Linux {platform.release()}，Python {platform.python_version()}"
    else:
        runner_id = node.executor_instance_id
        method_detail = f"由原构建节点执行，资源配置摘要 {node.recipe_digest}。"
        platform_detail = f"独立节点 {node.platform}，资源版本 {node.resource_generation}"

    setup = MethodMetadata(description=(procedure + method_detail)[:512])
    method_ref = _ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id, source_id=f"{run_id}-execution", producer_domain="execution",
        authority="execution", purpose="product", principal=actor.principal, method_ref=method_ref,
        executor_ids=(runner_id,),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(spec),
        description=(
            f"隔离候选容器栈（{services_label}），{platform_detail}。"
            f"运行器 {runner_id}，构建 {record.operation_id}，"
            f"集成提交 {record.fixed_inputs.candidate.candidate_commit}。"
        )[:512],
    )
    env_ref = _ref("environment", f"{run_id}-environment", "1", "execution", environment)
    with UnitOfWork(pools.normal) as uow:
        manage = authorize_current(uow, project_actor, resource, "project.manage")
        archive = authorize_current(uow, project_actor, resource, "fact.archive")
        entry, versions = _head_revisions(uow.connection, record, entry_id)
        acceptance = read_registered_reference(
            uow.connection, project_id, definition.acceptance_assets_ref,
        )
        method = read_registered_reference(uow.connection, project_id, acceptance.metadata.method_ref)
        check_verification_asset_records(spec, acceptance, method)
        source = read_fact_source(uow.connection, project_id, acceptance.source_id)
        if (source.principal != actor.principal or project_actor.principal != actor.principal
                or source.purpose != "product" or source.producer_domain != "integration"
                or source.authority != "integration"):
            raise TaskBoundaryError("verification_product_source_required", status_code=403)
        register_fact_source(uow.connection, execution, authorization=manage.envelope)
        for ref, metadata in ((method_ref, setup), (env_ref, environment)):
            _archive(uow, project_id, execution.source_id, ref, metadata, ref.digest, archive)

    candidates = FixedCandidateApplication(pools.normal, pools.control)
    request = FixCandidateRequest(**versions, build_operation_id=record.operation_id, environment_ref=env_ref)
    fixed = candidates.fix(actor, record.task_id, request, idempotency_key=f"{run_id}-fix").body
    if fixed.candidate_id is None:
        raise TaskBoundaryError(fixed.code)
    candidate = candidates.query(actor, record.task_id, fixed.candidate_id).record
    return candidate, entry, source.source_id, execution


def finish_verification_group(resources, binding, reservation_id, group=None):
    """启动失败或 Worker 重启后，只按本轮预留确认资源已停止并回收。"""
    recovering = group is None
    try:
        group = group or resources.binding(**binding, start=False)
        if group is None:
            if resources._existing(reservation_id) is not None:
                raise TaskBoundaryError("verification_resource_stop_unconfirmed")
            return
        resource = group.request.resources
        if resource.identity.reservation_id != reservation_id:
            raise TaskBoundaryError("verification_resource_stop_unconfirmed")
        dispatcher = group.dispatcher
        receipt = dispatcher.runner.query(reservation_id)
        if receipt is None:
            # Hub 已预留但尚未送达。只登记原预留以取得未启动的停止记录。
            _, allocation = resources._existing(reservation_id)
            if allocation.state != "reserved" or group.path.exists() or group.socket.parent.exists():
                raise TaskBoundaryError("verification_resource_stop_unconfirmed")
            dispatcher.deliver(reservation_id)
        elif receipt.identity != resource.identity or receipt.request_digest != resource.request_digest:
            raise TaskBoundaryError("verification_resource_stop_unconfirmed")
        if receipt is None or receipt.state not in {"stopped", "closed_unstarted"}:
            group.stop()
            receipt = dispatcher.runner.query(reservation_id)
        if receipt is None or (receipt.state != "closed_unstarted" and (
                not verification_stopped(receipt) or receipt.process_binding != group.binding)):
            raise TaskBoundaryError("verification_resource_stop_unconfirmed")
        if dispatcher.reconcile(reservation_id, receipt=receipt).state != "released":
            raise TaskBoundaryError("verification_resource_stop_unconfirmed")
    except (OSError, ValueError, DatabaseFailure):
        raise TaskBoundaryError("verification_resource_stop_unconfirmed") from None
    if recovering and receipt.state == "stopped":
        runner = import_module("services.dev-runner.candidate_verification")
        stack = import_module("services.dev-runner.candidate_stack")
        with resources.admitted() as storage:
            stack.reclaim_stopped_data(storage.admission, runner.CandidateVerification.operation_prefix,
                                       binding["operation_id"], group.binding)


@contextmanager
def _instance(engineering, resources, build, entry, candidate, entry_id, operation_id, progress, checks, spec: VerificationSpec):
    if checks is not None:
        progress("preparing", reservation_id=checks.first.step.reservation_id)
        ready = checks.send("open")
        try:
            yield None, ready.origin
            progress("cleaning")
        finally:
            checks.send("close")
        return

    runner = import_module("services.dev-runner.candidate_verification")
    reservation_id = import_module("services.hub-worker.engineering_resources")._reservation_id(
        operation_id, resources.registry.registration.storage,
    )
    progress("preparing", reservation_id=reservation_id)
    needs_source = any(cmd.service is None for cmd in spec.acceptance.commands)
    with resources.registry.admit(0) as storage:
        candidate_files = (
            read_snapshot_bytes(engineering, storage, entry, build.record.fixed_inputs.candidate)
            if needs_source else None
        )
        binding = dict(
            operation_id=operation_id,
            deadline=datetime.now(UTC) + timedelta(hours=2), storage=storage,
        )
        if resources.binding(**binding, start=False) is not None:
            raise TaskBoundaryError("verification_round_reconciliation_required")
        group = None

        def gate():
            resources.application.check_start(group.request.resources.identity.reservation_id)
            with UnitOfWork(resources.application.control_engine) as uow:
                _head_revisions(uow.connection, build.record, entry_id)

        try:
            group = resources.binding(**binding, start=True)
            with group.context(), ArtifactStore(storage.archive_root / "artifacts") as store:
                instance = runner.CandidateVerification(
                    operation_id=operation_id, candidate=candidate, build=build,
                    store=store, admission=storage.admission, start_gate=gate,
                    candidate_files=candidate_files,
                )
                with instance.serve() as runtime_info:
                    origin = _origin_for_runtime(runtime_info, build.record.fixed_inputs.definition)
                    yield instance, origin
                    progress("cleaning")
        finally:
            finish_verification_group(resources, binding, reservation_id, group)


def run_final_verification(
    pools, actor, task_id, build_operation_id, entry_id, run_id, *,
    operation_id, project_actor, engineering, progress,
) -> VerificationView | None:
    """按项目验收配置执行通用验收；mode 为 none 时跳过容器验收并返回 None。"""
    with UnitOfWork(pools.control) as uow:
        task_project_id = read_task(uow.connection, task_id)["project_id"]
    build = BuildApplication(pools.normal, pools.control).query(actor, task_project_id, build_operation_id)
    if build.record.task_id != task_id:
        raise TaskBoundaryError("candidate_build_evidence_unavailable")
    if (build.state != "succeeded" or not build.content_verified or build.content is None
            or not build.content.applicable or build.execution is None or not build.execution.applicable):
        raise TaskBoundaryError("candidate_build_evidence_unavailable")
    record = build.record
    definition = record.fixed_inputs.definition
    spec = verification_spec(definition)

    if spec.acceptance_mode == "none":
        with UnitOfWork(pools.control) as uow:
            _head_revisions(uow.connection, record, entry_id)
            acceptance = read_registered_reference(
                uow.connection, record.project_id, definition.acceptance_assets_ref,
            )
            method = read_registered_reference(uow.connection, record.project_id, acceptance.metadata.method_ref)
            check_verification_asset_records(spec, acceptance, method)
        progress("skipped")
        return None

    progress("fixing")
    resources = engineering.resources
    with UnitOfWork(pools.control) as uow:
        node = node_runner(uow.connection, build)
    candidate, entry, source_id, execution = _fix_candidate(
        pools, actor, project_actor, build, entry_id, run_id, resources, node, spec,
    )
    project = AuthoritativeResource(candidate.project_id, "project", candidate.project_id)
    subject = _ref("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
    inputs = _ref(
        "input_set", candidate.input_set.input_set_id, candidate.schema_revision,
        "integration", candidate.input_set,
    )
    verifier = VerificationApplication(pools.normal, pools.control, _REPOSITORY)
    binding = dict(candidate_id=candidate.candidate_id, round_id=run_id, source_id=source_id)
    phase_ids: list[str] = []
    previous = None
    checks = None
    if node is not None:
        checks = NodeChecks(
            resources, node, build, run_id, operation_id=operation_id,
            candidate=candidate, asset_digest=spec.bundle_digest,
        )
    with _instance(engineering, resources, build, entry, candidate, entry_id, operation_id, progress, checks, spec) as (
        instance, origin,
    ):
        for phase in verification_phases(spec):
            progress(phase)
            facts_digest = (
                checks.send("prepare", phase).facts_digest if checks is not None
                else delivery_digest(instance.prepare_phase(phase))
            )
            observed = datetime.now(UTC)
            if previous is not None and observed <= previous:
                raise TaskBoundaryError("verification_setup_predates_preceding_phase")
            identity = f"{run_id}-{phase}"
            evidence = EvidenceRecord(
                evidence_id=identity, subject_ref=subject, input_set_ref=inputs,
                method_ref=execution.method_ref, environment_ref=candidate.environment_ref,
                result="passed", observed_at=observed, support_scope=(phase,),
            )
            metadata = EvidenceMetadata(
                evidence=evidence, role="operation_closure",
                fact_digest=delivery_digest({
                    "base_url": origin,
                    "phase": phase,
                    "candidate_id": candidate.candidate_id,
                    "input_set_digest": candidate.input_set.set_digest,
                }),
            )
            setup = _ref("evidence", identity, "1", "execution", metadata)
            with UnitOfWork(pools.normal) as uow:
                archive = authorize_current(uow, project_actor, project, "fact.archive")
                _, versions = _head_revisions(uow.connection, record, entry_id)
                _archive(
                    uow, candidate.project_id, execution.source_id, setup, metadata,
                    f"{identity}-{facts_digest}", archive,
                )
            request = VerificationPhaseRequest(**versions, **binding, phase=phase, setup_evidence_ref=setup)
            result = verifier.run_phase(
                actor, task_id, request, base_url=origin, idempotency_key=identity,
                instance=instance, checks=checks,
            )
            phase_ids.append(result.phase_id)
            previous = result.observed_at

    with UnitOfWork(pools.control) as uow:
        _, versions = _head_revisions(uow.connection, record, entry_id)
    request = FinalizeVerificationRequest(**versions, **binding, phase_ids=tuple(phase_ids))
    progress("reporting", report_request=request)
    report = verifier.finalize(actor, task_id, request, idempotency_key=f"{run_id}-report")
    return verifier.query(actor, task_id, report.report_id)
