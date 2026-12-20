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
from modules.agent_runtime.tables import agent_model_requests
from modules.collaboration.application import TaskApplication
from modules.delivery.commands import BuildApplication
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.release_validation import ArtifactRuntimeObservation
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.product_checks import query_checks, start_check
from modules.integration.verification import VerificationApplication
from modules.projects.queries import get_project
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, ReviewMergeRequest
from packages.contracts.p2.product_checks import FinalCheckRequest, ReleaseCheckRequest
from scripts.p4_build_resume import interrupted_worker
from scripts.p4_completed_task import accept_items, complete_task
from scripts.p4_release_candidates import develop_candidates, enqueue_candidate
from scripts.p4_release_project import COMMIT, guard, project
from scripts.p4_release_versions import edits


def wait(api, actor, tid, request):
    previous = None
    for _ in range(600):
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
    actor, app, tid, eng = task.actor, task.app, task.task_id, task.eng
    entry, report = current.entry, view.report
    queue = MergeQueueApplication(task.pools.normal, task.pools.control,
        enqueue_operation=engineering_enqueuer(task.client, "integration"))
    entry_id = entry.entry_id
    pending = queue.query(actor, entry_id)
    assert pending.eligible_report_ids == (report.report_id,) and pending.review is None
    commit = current.attempt.snapshot.candidate_commit
    assert current.attempt.base_commit == previous and commit == report.source_ref.revision
    assert {s.key: s.candidate_id for s in pending.composition.sources} == ids
    with eng.registry.admit(0) as s, eng._git(s, entry.project_id) as git:
        assert s.git_root.is_relative_to(Path(os.environ["CLOUDHELM_STATE_ROOT"]))
        assert MergeGitStore(git).current_tip(entry.source) == previous
        with git.open_commit(entry.source, previous) as (tree, read):
            base = {x.path: read(x) for x in tree.files}
        built = read_snapshot_bytes(eng, s, entry, current.attempt.snapshot)
        version = task.version
        expected = edits(version, base, version.profiles[-1])
        assert built == base | {p: expected[k][1].encode("utf-8") for k, p in version.paths.items()}
    assert view.usable and len(report.passed_check_ids) == {"initial": 50, "migration": 53, "frontend": 51}[version.key]
    assert not (report.failed_check_ids or report.missing_check_ids or report.integrity_errors)
    print("提交核对", tid, entry.project_id, entry_id, entry.attempt_id, commit, report.report_id,
          report.asset_bundle_digest, [(p.phase, p.exit_code, len(p.passed_check_ids)) for p in report.phases])
    print("来源", [(s.key, s.candidate_commit) for s in pending.composition.sources])
    approval = ReviewMergeRequest(**guard(app.query(actor, tid)), attempt_id=entry.attempt_id,
        verification_report_id=report.report_id, conclusion="approved",
        reason=f"P4 受托演练。已对照前一版逐文件检查“{version.title}”，队首正式验收 {len(report.passed_check_ids)} 项均通过。")
    reviewed = queue.review(actor, entry_id, approval, idempotency_key="p4-delegated-review")
    assert reviewed.integrated_commit == commit
    advance = AdvanceMergeRequest(**guard(app.query(actor, tid)), attempt_id=entry.attempt_id,
        action="merge", verification_report_id=report.report_id)
    accepted = queue.advance(actor, entry_id, advance, idempotency_key="p4-merge")
    assert accepted.state == "applying"
    for _ in range(100):
        merged = queue.query(actor, entry_id)
        if merged.entry.state != "applying":
            break
        sleep(1)
    assert merged.entry.state == "merged" and merged.entry.review_id == reviewed.review_id
    assert merged.entry.verification_report_id == report.report_id
    with eng.registry.admit(0) as s, eng._git(s, entry.project_id) as git:
        assert MergeGitStore(git).current_tip(entry.source) == commit
    print("受托审查并已合入", reviewed.review_id, commit)


def release(task, original, view):
    pools, actor, app, tid = task.pools, task.actor, task.app, task.task_id
    project_id = original.project_id
    with UnitOfWork(pools.control) as u:
        revision = get_project(u, actor, project_id).revision
    request = ReleaseCheckRequest(expected_version=app.query(actor, tid).version, report_id=original.report_id,
        resource_task_id=None, expected_project_revision=revision)
    run = start_check(task, actor, tid, request, "p4-runtime")
    print("发布验证", run.command_id, run.resource_task_id)
    status = wait(task, actor, tid, run)
    assert status.state == "succeeded", status.reason_code
    with UnitOfWork(pools.control) as u:
        assert u.connection.scalar(select(agent_model_requests.c.request_record_id)) is None
        facts = ArtifactRuntimeObservation.model_validate(u.connection.scalar(select(event_log.c.payload).where(
            event_log.c.event_id == "artifact-runtime-" + run.command_id, event_log.c.event_type == "release.runtime_verified")))
    print("归档运行验证", facts.health_started_at, facts.health_finished_at, facts.health_samples, facts.database_postchecks,
          facts.state.database_revision, facts.reservation_id, facts.stop_sequence, facts.runtime_verification_digest)
    assert facts.state.database_revision == task.version.database_revision and facts.report_id == original.report_id
    assert facts.release_request == status.release_request
    delivery = DeliveryApplication(pools.normal, pools.control, enqueue_deployment=None)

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
    print("来源核对", manifest.source_commit, manifest.build_run_id, [x.object_id for x in manifest.verification_refs])
    for artifact in manifest.artifacts:
        print("制品", artifact.role, artifact.archive_bytes, artifact.archive_digest, artifact.manifest_digest, artifact.config_digest)
        assert facts.state.services[artifact.role].loaded_image_id == artifact.manifest_digest
    print("同一幂等键仅一条 Release，模型请求为 0，任务状态", app.query(actor, tid).state)
    return manifest


def warm_images(task, registry, conn):
    tid, eng = task.task_id, task.eng
    with registry.admit(0) as disk:
        group = eng.resources.binding(key="p4-warm-" + tid, task_id=tid, command_id=task.start.command_id,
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
    runtime._start_dbos(tasks, system, installation_id, eng, agents, experimental_parallel_models=False)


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
        print("构建", build.state, build.content_verified, getattr(build.execution, "reason_code", None))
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
                    accept_items(task, ids, view)
                    if integrate and task is tasks[-1]:
                        # 备份后再完成第三个任务，前两个任务的完成报告必须原样找回。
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
