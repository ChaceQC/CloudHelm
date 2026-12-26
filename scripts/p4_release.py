"""仅在 p4_release_host.py 新建的临时安装中执行。"""

from contextlib import nullcontext
import os
import shutil
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from time import sleep

from dbos import DBOS, DBOSClient, DBOSPortableJSONSerializer
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.application import TaskApplication
from modules.collaboration.revision_inputs import load_revision_assets
from modules.collaboration.tables import tasks as tasks_table
from modules.delivery.commands import BuildApplication
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.release_validation import ArtifactRuntimeObservation
from modules.delivery.runner_dispatch import latest_inspection, read_dispatch
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.product_checks import query_checks, query_release_checks, start_check, start_release_check
from modules.integration.verification import VerificationApplication
from modules.projects.queries import get_project
from modules.projects.reference_assets import load_reference_assets
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from packages.contracts.p2.merge_queue import AdvanceMergeRequest
from packages.contracts.p2.product_checks import FinalCheckRequest, ReleaseCheckRequest
from scripts.p4_build_resume import interrupted_worker
from scripts.p4_completed_task import accept_items, complete_task
from scripts.p4_release_candidates import check_model_requests, develop_candidates, enqueue_candidate
from scripts.p4_release_project import COMMIT, guard, project
from scripts.p4_release_versions import edits


def wait(api, actor, tid, request):
    previous = None
    for _ in range(600):
        if isinstance(request.request, ReleaseCheckRequest):
            status = query_release_checks(api, actor, request.project_id, request.subject_id).run
        else:
            status = query_checks(api, actor, tid, request.subject_id).run
        assert status.command_id == request.command_id
        mark = (status.state, status.stage, status.reason_code, status.build_operation_id, status.report_id)
        if mark != previous:
            print(datetime.now(UTC), *mark, flush=True)
            previous = mark
        if status.state not in ("running", "queued"):
            return status
        sleep(2)
    raise RuntimeError("check_timeout")


def review(task, current, ids, view, previous):
    """核对队首验收结果并按新流程免人工审查表直接合入目标分支（兼容后台自动合入）。"""
    actor, app, tid, eng = task.actor, task.app, task.task_id, task.eng
    entry, report = current.entry, view.report
    queue = MergeQueueApplication(task.pools.normal, task.pools.control,
        enqueue_operation=engineering_enqueuer(task.client, "integration"), client=task.client)
    entry_id = entry.entry_id
    pending = queue.query(actor, entry_id)
    assert pending.review is None
    commit = current.attempt.snapshot.candidate_commit
    assert current.attempt.base_commit == previous and commit == report.source_ref.revision
    assert entry.source == task.source
    assert {s.key: s.candidate_id for s in pending.composition.sources} == ids
    with eng.registry.admit(0) as s, eng._git(s, entry.project_id, tid) as git:
        assert s.git_root.is_relative_to(Path(os.environ["CLOUDHELM_STATE_ROOT"]))
        if pending.entry.state != "merged":
            assert MergeGitStore(git).current_tip(entry.source) == previous
        with git.open_commit(entry.source, previous) as (tree, read):
            base = {x.path: read(x) for x in tree.files}
        built = read_snapshot_bytes(eng, s, entry, current.attempt.snapshot)
        version = task.version
        profile = version.profiles[-1]
        expected = edits(version, base, profile)
        assert built == base | {p: expected[k][1].encode("utf-8") for k, p in version.paths.items()}
    assets = load_revision_assets(profile) if profile else load_reference_assets(Path.cwd())
    assert view.usable and report.asset_bundle_digest == assets.bundle_digest
    assert report.expected_check_ids == assets.required_check_ids
    assert report.passed_check_ids == tuple(sorted(assets.required_check_ids))
    assert not (report.failed_check_ids or report.missing_check_ids or report.integrity_errors)
    print("提交核对", tid, entry.project_id, entry_id, entry.attempt_id, commit, report.report_id,
          report.asset_bundle_digest, [(p.phase, p.exit_code, len(p.passed_check_ids)) for p in report.phases])
    print("来源", [(s.key, s.candidate_commit) for s in pending.composition.sources])
    if pending.entry.state == "awaiting_evidence":
        assert pending.eligible_report_ids == (report.report_id,)
        advance = AdvanceMergeRequest(**guard(app.query(actor, tid)), attempt_id=entry.attempt_id,
            action="merge", verification_report_id=report.report_id)
        accepted = queue.advance(actor, entry_id, advance, idempotency_key="p4-merge")
        assert accepted.state in ("applying", "merged")
    for _ in range(100):
        merged = queue.query(actor, entry_id)
        if merged.entry.state != "applying":
            break
        sleep(1)
    assert merged.entry.state == "merged" and merged.entry.review_id is None
    assert merged.entry.verification_report_id == report.report_id
    with eng.registry.admit(0) as s, eng._git(s, entry.project_id, tid) as git:
        assert MergeGitStore(git).current_tip(entry.source) == commit
    print("正式验收通过后已直接合入", report.report_id, commit)


def release(task, original, view):
    """执行发布验证，核对运行记录和 Release 中的每份制品。"""
    pools, actor, app, tid = task.pools, task.actor, task.app, task.task_id
    project_id = original.project_id
    delivery = DeliveryApplication(pools.normal, pools.control, enqueue_deployment=None)
    with UnitOfWork(pools.control) as u:
        revision = get_project(u, actor, project_id).revision
        source_tasks = set(u.connection.scalars(select(tasks_table.c.task_id)))
    request = ReleaseCheckRequest(build_operation_id=original.build_operation_id, report_id=original.report_id,
                                  expected_project_revision=revision)
    run = start_release_check(task, actor, project_id, request, "p4-runtime")
    print("发布验证", run.command_id, run.operation_id)
    with UnitOfWork(pools.control) as u:
        assert set(u.connection.scalars(select(tasks_table.c.task_id))) == source_tasks
    status = wait(task, actor, tid, run)
    assert status.state == "succeeded", status.reason_code
    with UnitOfWork(pools.control) as u:
        check_model_requests(u.connection)
        facts = ArtifactRuntimeObservation.model_validate(u.connection.scalar(select(event_log.c.payload).where(
            event_log.c.event_id == "artifact-runtime-" + run.operation_id, event_log.c.event_type == "release.runtime_verified")))
    print("归档运行验证", facts.health_started_at, facts.health_finished_at, facts.health_samples, facts.database_postchecks,
          facts.state.database_revision, facts.reservation_id, facts.stop_sequence, facts.runtime_verification_digest)
    assert facts.state.database_revision == task.version.database_revision and facts.report_id == original.report_id
    assert facts.release_request == status.release_request

    def create():
        return delivery.command(actor, project_id, status.release_request, idempotency_key="p4-release-" + task.version.key)

    result = create()
    print("创建", result.status_code, result.body.code, result.body.object_id, result.body.digest)
    assert result.status_code == 201 and create() == result, result.body.code
    record = delivery.query(actor, project_id, "release", result.body.object_id)
    assert record.digest == result.body.digest and delivery.list_releases(actor, project_id).items.count(record) == 1
    manifest = record.value
    assert manifest.source_commit == view.report.source_ref.revision
    assert manifest.build_operation_id == original.build_operation_id
    assert len(manifest.verification_refs) == 2 and view.evidence_ref in manifest.verification_refs
    assert all(ref in manifest.verification_refs for ref in facts.release_request.verification_refs)
    print("来源核对", manifest.source_commit, manifest.build_run_id, [x.object_id for x in manifest.verification_refs])
    for artifact in manifest.artifacts:
        print("制品", artifact.role, artifact.archive_bytes, artifact.archive_digest, artifact.manifest_digest, artifact.config_digest)
        assert facts.state.services[artifact.role].loaded_image_id == artifact.manifest_digest
    print("同一幂等键仅一条 Release，登记工作区的模型配置请求数为 0，任务状态", app.query(actor, tid).state)
    return manifest


def warm_images(task, registry, conn):
    from scripts.stack_node import register_warmup

    eng = task.eng
    builder, _ = eng.resources._configuration()
    with UnitOfWork(task.pools.normal) as uow:
        operation = register_warmup(uow, task.actor, task.project_id, builder, "p4-warm-" + task.task_id)
    with registry.admit(0) as disk:
        group = eng.resources.binding(operation_id=operation["operation_id"],
            deadline=datetime.now(UTC) + timedelta(hours=1), storage=disk, start=True)
        try:
            group.observe()
            conn.send(("warm", str(group.socket)))
            assert conn.recv() == "loaded"
        finally:
            group.stop()


def start_worker(task, system, client, installation_id):
    eng = task.eng
    tasks = TaskApplication(task.worker.normal, task.worker.control, client, build_control=eng)
    agents = AgentRuntimeApplication(task.worker.normal, client, control_engine=task.worker.control)
    runtime = import_module("services.hub-worker.runtime")
    runtime._start_dbos(tasks, system, installation_id, eng, agents,
                        experimental_parallel_models=False, enable_autopilot=False)


def verify(task, prepared, resume):
    actor, tid = task.actor, task.task_id
    current, ids = enqueue_candidate(task, task.version, *prepared)
    request = FinalCheckRequest(expected_version=task.app.query(actor, tid).version,
        entry_id=current.entry.entry_id, attempt_id=current.entry.attempt_id)
    first = start_check(task, actor, tid, request, "p4-verification-" + task.version.key)
    print("独立验收", first.command_id)
    if resume:
        resume(first)
    status = wait(task, actor, tid, first)
    if status.build_operation_id:
        build = BuildApplication(task.pools.normal, task.pools.control).query(actor, tid, status.build_operation_id)
        print("构建", build.record.operation_id, build.state, "已核对制品", build.content_verified, flush=True)
        if build.execution:
            observed = build.execution.observation
            print("执行节点", observed.executor_instance_id, observed.observed_at, observed.method_ref.object_id,
                  "结束状态", observed.closure, "退出码", observed.exit_code, flush=True)
        if build.state != "succeeded" and os.environ.get("P4_NODE_TOOLS"):
            with UnitOfWork(task.worker.control) as uow:
                dispatch = read_dispatch(uow.connection, build.record.operation_id)
                inspection = latest_inspection(uow.connection, build.record.operation_id)
            if dispatch is None:
                print("Hub 尚未派发构建", flush=True)
            else:
                print("节点调度", dispatch["executor_instance_id"], dispatch["state"],
                      "已受理", dispatch["acceptance_json"] is not None, "已请求停止", dispatch["stop_json"] is not None,
                      flush=True)
            if inspection and inspection.resource_receipt:
                receipt = inspection.resource_receipt
                print("节点预留", receipt.identity.reservation_id, receipt.state, "序号", receipt.sequence,
                      "已回收磁盘", receipt.disk_reclaimed, flush=True)
        assert build.state == "succeeded" and build.content_verified
    assert status.state == "succeeded", status.reason_code
    view = VerificationApplication(task.pools.normal, task.pools.control, Path.cwd()).query(actor, tid, status.report_id)
    return current, ids, status, view


def execute(db, registration, conn, *, integrate):
    registry = import_module("services.dev-runner.engineering_registry").EngineeringRegistry(registration)
    system = create_engine_from_settings(db.settings("worker"), purpose="dbos")
    client = DBOSClient(system_database_engine=system, dbos_system_schema=DBOS_SCHEMA, application_name=APPLICATION_NAME,
        serializer=DBOSPortableJSONSerializer(), use_listen_notify=False, retry_connection_errors=False)
    try:
        with project(db, registry, client) as tasks:
            try:
                prepared = [develop_candidates(task, task.version) for task in tasks]
                if os.environ.get("P4_NODE_TOOLS"):
                    from scripts.p4_node_release import run
                    start_worker(tasks[0], system, client, db.baseline.installation_id)
                    return run(db, tasks, prepared)
                warm_images(tasks[0], registry, conn)

                def start():
                    start_worker(tasks[0], system, client, db.baseline.installation_id)

                interrupt = os.environ.get("P4_INTERRUPT_BUILD") == "1"
                if not interrupt:
                    start()
                manifests = []
                for task, inputs in zip(tasks, prepared, strict=True):
                    with (interrupted_worker(db, registration, task, start)
                          if interrupt and task is tasks[0] else nullcontext()) as resume:
                        current, ids, status, view = verify(task, inputs, resume)
                    review(task, current, ids, view, manifests[-1].source_commit if manifests else COMMIT)
                    manifests.append(release(task, status, view))
                    ready = accept_items(task, ids, view)
                    if integrate and task is tasks[-1]:
                        # 备份后再完成第三个任务，前两个任务的完成报告必须原样找回。
                        assert ready.state == "active" and ready.completion_report_id is None
                        continue
                    report = complete_task(task)
                    assert report.basis.integrated_source_ref == view.report.source_ref
                    print("任务已完成", task.task_id, report.report_id, flush=True)
                assert len({item.release_id for item in manifests}) == len({item.source_commit for item in manifests}) == 3
            finally:
                DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=45)
            if integrate:
                with registry.admit(0) as disk:
                    shutil.copytree(disk.git_root, db.runtime_dir / "git")
                    shutil.copytree(disk.archive_root / "artifacts", db.runtime_dir / "artifacts")
                return manifests, tasks[-1].actor.session_id
    finally:
        client.destroy()
        system.dispose()
