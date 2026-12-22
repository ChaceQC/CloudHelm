"""Worker 对队首集成提交的构建执行已登记的验收方法。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import platform

from database.uow import DatabaseFailure, UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from modules.collaboration.reference_inputs import _archive, _ref
from modules.delivery.commands import BuildApplication
from modules.delivery.release_recipe import delivery_digest
from modules.execution.node_checks import NodeChecks, node_runner
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.candidates import FixedCandidateApplication
from modules.integration.merge_builds import verify_integration_snapshot
from modules.integration.merge_records import queue_head
from modules.integration.node_acceptance import NodeAssets
from modules.integration.site_acceptance import SiteAssets
from modules.integration.verification import (
    VerificationApplication, check_verification_asset_records, verification_assets, verification_phases, verification_scope,
)
from packages.contracts.p0.engineering_contracts import EvidenceRecord
from packages.contracts.p1.task_facts import EnvironmentMetadata, EvidenceMetadata, MethodMetadata, TaskFactSource
from packages.contracts.p2.candidates import FixCandidateRequest
from packages.contracts.p2.verification import FinalizeVerificationRequest, VerificationPhaseRequest, VerificationView

_REPOSITORY = Path(__file__).resolve().parents[2]


def _head_revisions(connection, record, entry_id):
    task = read_task(connection, record.task_id)
    _, entry = verify_integration_snapshot(connection, task, record.fixed_inputs.candidate)
    if (entry.entry_id != entry_id or entry.state != "awaiting_evidence"
            or queue_head(connection, record.project_id) != entry):
        raise TaskBoundaryError("merge_entry_not_head")
    if (entry.source_input_set_ref != record.fixed_inputs.source_input_set_ref
            or record.control_revision != task["control_revision"]
            or record.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("integration_build_input_stale")
    return {f"expected_{field}": task[field] for field in ("version", "control_revision", "input_validity_revision")}


def _fix_candidate(pools, actor, project_actor, build, entry_id, run_id, resources, node):
    if (build.state != "succeeded" or not build.content_verified or build.content is None
            or not build.content.applicable or build.execution is None or not build.execution.applicable):
        raise TaskBoundaryError("candidate_build_evidence_unavailable")
    record = build.record
    project_id = record.project_id
    resource = AuthoritativeResource(project_id, "project", project_id)
    definition = record.fixed_inputs.definition
    assets = verification_assets(_REPOSITORY, definition.acceptance_assets_ref)
    if isinstance(assets, NodeAssets):
        count, checks, services = 2, "node_acceptance.py", "隔离的 Node 双服务和本机 HTTP"
        procedure = "加载两个服务的 OCI 归档，等待 API 就绪后启动入口服务，检查首页和两条 API 路径。"
    elif isinstance(assets, SiteAssets):
        count, checks, services = 1, "site_acceptance.py", "独立站点和本机 HTTP"
        procedure = "加载站点 OCI 归档，启动隔离实例，等待站点就绪后用 Edge 打开页面。"
    else:
        count, checks, services = 3, "notes_acceptance.py", "独立 PostgreSQL 和本机 HTTP"
        procedure = "加载三份 OCI 归档，启动隔离实例，重启后端并停止独立数据库。"
    if len(definition.output_roles) != count:
        raise TaskBoundaryError("verification_asset_revision_unsupported")
    if node is None:
        process, _ = resources._configuration()
        runner_id = process.executor_instance_id
        runner = _REPOSITORY / "services" / "dev-runner"
        recipe = (_REPOSITORY / "modules/delivery/release_recipe.py" if definition.database_mode == "none"
                  else runner / "workspace_development_recipe.py")
        scripts = (Path(__file__), runner / "candidate_verification.py", runner / "candidate_preview.py",
                   runner / "candidate_preview_docker.py", recipe,
                   Path(__file__).with_name(checks),
                   Path(__file__).with_name("reference_acceptance.py"))
        digest = delivery_digest({path.name: sha256(path.read_bytes()).hexdigest() for path in scripts})
        method_detail = f"执行代码摘要 {digest}。"
        platform_detail = f"Linux {platform.release()}，Python {platform.python_version()}"
    else:
        runner_id = node.executor_instance_id
        method_detail = f"由原构建节点执行，资源配置摘要 {node.recipe_digest}。"
        platform_detail = f"独立节点 {node.platform}，资源版本 {node.resource_generation}"
    setup = MethodMetadata(description=procedure + method_detail)
    method_ref = _ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(project_id=project_id, source_id=f"{run_id}-execution", producer_domain="execution",
        authority="execution", purpose="product", principal=actor.principal, method_ref=method_ref,
        executor_ids=(runner_id,))
    environment = EnvironmentMetadata(support_scope=verification_scope(assets), description=(
        f"{services}，{platform_detail}。"
        f"运行器 {runner_id}，构建 {record.operation_id}，集成提交 {record.fixed_inputs.candidate.candidate_commit}。"))
    env_ref = _ref("environment", f"{run_id}-environment", "1", "execution", environment)
    with UnitOfWork(pools.normal) as uow:
        manage = authorize_current(uow, project_actor, resource, "project.manage")
        archive = authorize_current(uow, project_actor, resource, "fact.archive")
        versions = _head_revisions(uow.connection, record, entry_id)
        acceptance = read_registered_reference(
            uow.connection, project_id, record.fixed_inputs.definition.acceptance_assets_ref)
        method = read_registered_reference(uow.connection, project_id, acceptance.metadata.method_ref)
        check_verification_asset_records(assets, acceptance, method)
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
    return candidate, source.source_id, execution, assets


def finish_verification_group(resources, binding, group=None):
    """启动失败或 Worker 重启后，也只查找这轮预留的资源。"""
    try:
        group = group or resources.binding(**binding, start=False)
        if group is None:
            return
        reservation_id = group.request.resources.identity.reservation_id
        if not group.stopped:
            group.stop()
        receipt = group.dispatcher.runner.query(reservation_id)
        if receipt and receipt.state in {"stopped", "closed_unstarted"} and receipt.disk_reclaimed:
            return
    except (OSError, ValueError, DatabaseFailure):
        raise TaskBoundaryError("verification_resource_stop_unconfirmed") from None
    raise TaskBoundaryError("verification_resource_stop_unconfirmed")


@contextmanager
def _instance(resources, build, candidate, entry_id, run_id, progress, checks):
    if checks is not None:
        ready = checks.send("open")
        try:
            yield None, ready.origin
            progress("cleaning")
        finally:
            checks.send("close")
        return

    runner = import_module("services.dev-runner.candidate_verification")
    operation_id = runner.CandidateVerification.operation_prefix + run_id
    with resources.registry.admit(0) as storage:
        binding = dict(key=operation_id, task_id=candidate.task_id, command_id=run_id,
                       deadline=datetime.now(UTC) + timedelta(hours=2), storage=storage)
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
                instance = runner.CandidateVerification(operation_id=operation_id, candidate=candidate, build=build,
                    store=store, admission=storage.admission, start_gate=gate)
                with instance.serve() as origin:
                    yield instance, origin
                    progress("cleaning")
        finally:
            finish_verification_group(resources, binding, group)


def run_final_verification(pools, actor, task_id, build_operation_id, entry_id, run_id, *,
                           project_actor, engineering, progress) -> VerificationView:
    """执行一轮验收。调用方记录进度，人工审查单独进行。"""
    progress("fixing")
    build = BuildApplication(pools.normal, pools.control).query(actor, task_id, build_operation_id)
    resources = engineering.resources
    with UnitOfWork(pools.control) as uow:
        node = node_runner(uow.connection, build)
    candidate, source_id, execution, assets = _fix_candidate(
        pools, actor, project_actor, build, entry_id, run_id, resources, node)
    project = AuthoritativeResource(candidate.project_id, "project", candidate.project_id)
    subject = _ref("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
    inputs = _ref("input_set", candidate.input_set.input_set_id, candidate.schema_revision, "integration", candidate.input_set)
    verifier = VerificationApplication(pools.normal, pools.control, _REPOSITORY)
    binding = dict(candidate_id=candidate.candidate_id, round_id=run_id, source_id=source_id)
    phase_ids = []
    previous = None
    progress("preparing")
    checks = None
    if node is not None:
        checks = NodeChecks(resources, node, build, run_id, task_id=task_id, command_id=run_id,
                            candidate=candidate, asset_digest=assets.bundle_digest)
    with _instance(resources, build, candidate, entry_id, run_id, progress, checks) as (instance, origin):
        for phase in verification_phases(assets):
            progress(phase)
            facts_digest = (checks.send("prepare", phase).facts_digest if checks is not None
                            else delivery_digest(instance.prepare_phase(phase)))
            observed = datetime.now(UTC)
            if previous is not None and observed <= previous:
                raise TaskBoundaryError("verification_setup_predates_preceding_phase")
            identity = f"{run_id}-{phase}"
            evidence = EvidenceRecord(evidence_id=identity, subject_ref=subject, input_set_ref=inputs,
                method_ref=execution.method_ref, environment_ref=candidate.environment_ref,
                result="passed", observed_at=observed, support_scope=(phase,))
            metadata = EvidenceMetadata(evidence=evidence, role="operation_closure", fact_digest=delivery_digest({
                "base_url": origin, "phase": phase, "candidate_id": candidate.candidate_id,
                "input_set_digest": candidate.input_set.set_digest,
            }))
            setup = _ref("evidence", identity, "1", "execution", metadata)
            with UnitOfWork(pools.normal) as uow:
                archive = authorize_current(uow, project_actor, project, "fact.archive")
                versions = _head_revisions(uow.connection, build.record, entry_id)
                _archive(uow, candidate.project_id, execution.source_id, setup, metadata,
                         f"{identity}-{facts_digest}", archive)
            request = VerificationPhaseRequest(**versions, **binding, phase=phase, setup_evidence_ref=setup)
            result = verifier.run_phase(actor, task_id, request, base_url=origin, idempotency_key=identity,
                                        instance=instance, checks=checks)
            phase_ids.append(result.phase_id)
            previous = result.observed_at

    with UnitOfWork(pools.control) as uow:
        versions = _head_revisions(uow.connection, build.record, entry_id)
    request = FinalizeVerificationRequest(**versions, **binding, phase_ids=tuple(phase_ids))
    progress("reporting", report_request=request)
    report = verifier.finalize(actor, task_id, request, idempotency_key=f"{run_id}-report")
    return verifier.query(actor, task_id, report.report_id)
