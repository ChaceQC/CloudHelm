"""在 WSL 专用工作盘上运行观星手册的真实构建、独立验收和发布检查。"""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from importlib import import_module
import logging
import os
from pathlib import Path
import pwd
import shutil
import sys
import tempfile
from time import sleep
from types import SimpleNamespace

from scripts.p4_release_host import failure, run


def verify(hub, task_id, entry, version, previous):
    from database.uow import UnitOfWork
    from modules.delivery.commands import BuildApplication
    from modules.integration.product_checks import start_check
    from modules.integration.verification import VerificationApplication
    from packages.contracts.p2.merge_queue import AdvanceMergeRequest
    from packages.contracts.p2.product_checks import FinalCheckRequest
    from packages.contracts.p2.verification import HANDBOOK_CHECK_IDS
    from scripts.p4_git_recovery import queue_for
    from scripts.p4_release import wait
    from scripts.p4_sessions_fixture import guard

    actor, pools = hub.actor, hub.api
    project = entry.project_id
    for _ in range(60):
        current = queue_for(hub).query(actor, entry.entry_id)
        if current.entry.state == "awaiting_evidence":
            break
        assert current.entry.state in {"queued", "preparing"}, current.entry.state
        sleep(1)
    assert current.entry.state == "awaiting_evidence"
    request = FinalCheckRequest(expected_version=hub.tasks.query(actor, task_id).version,
                                entry_id=entry.entry_id, attempt_id=entry.attempt_id)
    check = wait(hub, actor, task_id, start_check(hub, actor, task_id, request, "final-" + version))
    assert check.build_operation_id and check.report_id, check.reason_code
    build = BuildApplication(pools.normal, pools.control).query(actor, task_id, check.build_operation_id)
    assert build.state == "succeeded" and build.content_verified
    artifact, = build.content.artifacts
    definition = build.record.fixed_inputs.definition
    assert definition.output_roles == ("site",) and not definition.deployment_migrations()
    assert artifact.role == "site" and build.execution.observation.matches_artifacts((artifact,))
    if os.environ.get("P4_NODE_TOOLS"):
        from modules.delivery.runner_dispatch import node_executor
        with UnitOfWork(pools.control) as uow:
            assert node_executor(uow.connection, build).executor_instance_id == "p4-node-builder"
    view = VerificationApplication(pools.normal, pools.control, Path.cwd()).query(actor, task_id, check.report_id)
    report = view.report
    phase, = report.phases
    assert phase.phase == "site" and report.source_ref.revision == build.record.fixed_inputs.candidate.candidate_commit
    print(version, project, task_id, report.source_ref.revision, artifact.archive_bytes, artifact.archive_digest,
          artifact.manifest_digest, artifact.config_digest, report.asset_bundle_digest,
          report.passed_check_ids, phase.failure_detail)
    if version == "broken":
        assert not view.usable and check.state == "failed" and report.failed_check_ids == ("site.entry_asset",)
        hub.failed_report = report
        assert phase.failure_detail == "site.entry_asset /missing.js HTTP 200 text/html"
        assert report.missing_check_ids == ("site.help_route",)
        return publish_checked(hub, version, view, artifact, previous)
    assert view.usable and check.state == "succeeded" and set(report.passed_check_ids) == set(HANDBOOK_CHECK_IDS)
    queue = queue_for(hub)
    if queue.query(actor, entry.entry_id).entry.state == "awaiting_evidence":
        advance = AdvanceMergeRequest(**guard(hub.tasks.query(actor, task_id)), attempt_id=entry.attempt_id, action="merge",
                                      verification_report_id=report.report_id)
        queue.advance(actor, entry.entry_id, advance, idempotency_key="merge-" + version)
    for _ in range(60):
        if queue.query(actor, entry.entry_id).entry.state == "merged":
            break
        sleep(1)
    else:
        raise AssertionError("merge_unconfirmed")
    return publish_checked(hub, version, view, artifact, previous)


def publish_checked(hub, version, view, artifact, previous):
    from sqlalchemy import select
    from unittest import TestCase
    from database.uow import UnitOfWork
    from modules.collaboration.errors import TaskBoundaryError
    from modules.collaboration.guards import read_task
    from modules.delivery.deployment_application import DeliveryApplication
    from modules.delivery.release_validation import ArtifactRuntimeObservation
    from modules.integration.product_checks import start_release_check
    from modules.integration.validity import require_verified_report
    from modules.projects.queries import get_project
    from modules.sync.tables import event_log
    from packages.contracts.p2.product_checks import ReleaseCheckRequest
    from scripts.p4_release import wait

    report = view.report
    project, task_id = report.project_id, report.task_id
    actor, pools = hub.actor, hub.api
    delivery = DeliveryApplication(pools.normal, pools.control, enqueue_deployment=None)
    with UnitOfWork(pools.control) as uow:
        revision = get_project(uow, actor, project).revision
        if previous and version == "v2":
            task = read_task(uow.connection, task_id)
            with TestCase().assertRaises(TaskBoundaryError) as mismatch:
                require_verified_report(uow.connection, task, report.report_id,
                                        build_operation_id=previous.report.build_operation_id)
            assert mismatch.exception.code == "verification_not_applicable"
            print("拒绝把当前有效报告用于另一提交的构建", mismatch.exception.code)
    request = ReleaseCheckRequest(build_operation_id=report.build_operation_id, report_id=report.report_id,
                                  expected_project_revision=revision)
    if version == "broken":
        with TestCase().assertRaises(TaskBoundaryError) as failed:
            start_release_check(hub, actor, project, request, "runtime-broken")
        assert failed.exception.code == "verification_not_applicable"
        assert all(item.value.build_operation_id != report.build_operation_id
                   for item in delivery.list_releases(actor, project).items)
        print("错误候选无法进入发布验证", failed.exception.code)
        return previous
    result = wait(hub, actor, task_id, start_release_check(hub, actor, project, request, "runtime-" + version))
    assert result.state == "succeeded", result.reason_code
    with UnitOfWork(pools.control) as uow:
        facts = ArtifactRuntimeObservation.model_validate(uow.connection.scalar(select(event_log.c.payload).where(
            event_log.c.event_id == "artifact-runtime-" + result.operation_id)))
    assert not facts.database_postchecks and facts.state.database_revision is None
    assert set(facts.step_input_digests) == {"artifact_prepare", "runtime_input_check", "service_update", "health_verify"}
    assert facts.archive_digests == {"site": artifact.archive_digest}
    assert facts.state.services["site"].loaded_image_id == artifact.manifest_digest
    duration = (facts.health_finished_at - facts.health_started_at).total_seconds()
    assert duration >= 30 and facts.health_samples >= 2
    print("运行验证", result.command_id, duration, facts.health_samples, facts.reservation_id, facts.stop_sequence)
    publish = result.release_request
    assert view.evidence_ref in publish.verification_refs and not publish.verification_configuration.secret_refs
    runtime_ref, = (ref for ref in publish.verification_refs if ref != view.evidence_ref)
    for name, refs in [("missing", (runtime_ref,)), ("no-runtime", (view.evidence_ref,))]:
        invalid = publish.model_copy(update={"verification_refs": refs})
        rejected = delivery.command(actor, project, invalid, idempotency_key=name + "-" + version)
        assert rejected.body.code == "release_verification_incomplete", rejected.body.code
    if previous:
        invalid = publish.model_copy(update={"verification_refs": (previous.evidence_ref, runtime_ref)})
        rejected = delivery.command(actor, project, invalid, idempotency_key="stale-" + version)
        assert rejected.status_code >= 400
        print("拒绝其他提交的验收报告", rejected.body.code)
    created = delivery.command(actor, project, publish, idempotency_key="publish-" + version)
    assert created.status_code == 201, created.body.code
    assert delivery.command(actor, project, publish, idempotency_key="publish-" + version) == created
    manifest = delivery.query(actor, project, "release", created.body.object_id).value
    assert manifest.artifacts == (artifact,) and manifest.source_commit == report.source_ref.revision
    assert manifest.runtime.services["site"].image == "cloudhelm-site@" + artifact.manifest_digest
    assert manifest.runtime.release_id == facts.state.release_id and not manifest.runtime.volumes
    if os.environ.get("P4_NODE_TOOLS"):
        assert manifest.node_runner_id == "p4-node-builder"
    assert len(delivery.list_releases(actor, project).items) == (2 if project == "handbook" and version == "v2" else 1)
    hub.current_release = manifest
    print("发布成功", manifest.release_id, manifest.runtime.release_digest, "重复提交返回原结果")
    return view


def exercise(db, registration, connection, *, credential=None):
    from dbos import DBOS
    from database.connection import create_engine_from_settings
    from database.uow import UnitOfWork
    from modules.agent_runtime.task_entry import TaskAgentApplication
    from modules.identity.bootstrap import IdentityMaintenance
    from modules.workflow.engineering_enqueuers import engineering_enqueuer
    from modules.workspaces.application import WorkspaceApplication
    from packages.contracts.p1.identity_requests import CreateUserRequest
    from packages.contracts.p1.workspace_candidates import workspace_runtime_scope_id
    from scripts.p4_permits_fixture import new_session
    from scripts.p4_release import start_worker
    from scripts.p4_sessions_fixture import client_for, services
    from scripts.static_site.scenario import prepare_candidate

    registry = import_module("services.dev-runner.engineering_registry").EngineeringRegistry(registration)
    engine = import_module("services.hub-worker.engineering_runtime")
    with ExitStack() as stack:
        admin = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
        stack.callback(admin.dispose)
        maintenance = IdentityMaintenance(admin)
        maintenance.create_user(CreateUserRequest(user_id="owner", display_name="观星手册验收"))
        actor = new_session(maintenance, db.runtime_dir / "session")
        hub = stack.enter_context(services(db, actor.session_id))
        hub.pools = hub.api
        system = create_engine_from_settings(db.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        client = client_for(system)
        stack.callback(client.destroy)
        hub.eng = engine.EngineeringRuntime(hub.worker.normal, hub.worker.control, registry, client=client)
        stack.callback(hub.eng.close)
        hub.agents = TaskAgentApplication(hub.api.normal, hub.api.control, hub.client, engineering_registration=registration)
        hub.spaces = WorkspaceApplication(hub.api.normal, hub.api.control, runtime_scope_for=workspace_runtime_scope_id,
                                         enqueue_operation=engineering_enqueuer(hub.client, "workspace"))
        live = os.environ.get("SITE_DESKTOP") == "1"
        scenario = os.environ.get("DELIVERY_SCENARIO")
        if scenario:
            from scripts.multi_service.validate import prepare_cases, exercise_delivery
            cases = prepare_cases(hub, scenario)
        else:
            cases = {version: prepare_candidate(hub, version, shared=live)
                     for version in (("v1", "v2", "broken") if live else ("v1", "broken", "v2"))}
        task_id, _, command = cases["v1"]
        if os.environ.get("P4_NODE_TOOLS"):
            from modules.execution.runner_application import RunnerChannelApplication
            from modules.execution.runner_http import create_app
            from scripts.p4_integrated import serve_https
            from scripts.p4_node_release import independent
            from scripts.p4_node_ssh import tunnel
            from scripts.p4_node_tools import check_tools, tools_directory

            tools = tools_directory()
            check_tools(tools)
            hub.task_id, hub.start, hub.maintenance_engine = task_id, SimpleNamespace(command_id=command), admin
            spool = import_module("services.hub-worker.runner_spool").RunnerSpool(registry)
            app = create_app(RunnerChannelApplication(hub.worker.control, spool=spool))
            address, ca = stack.enter_context(serve_https(hub.directory / "runner-tls", app))
            stack.enter_context(tunnel(address, 58088))
            projects = tuple(dict.fromkeys(queued.entry.project_id for _, queued, _ in cases.values()))
            archives = stack.enter_context(independent(hub, db, tools, ca, projects=projects,
                                                       site=scenario not in ("renamed", "notes")))
        else:
            from scripts.stack_node import register_warmup

            builder, _ = hub.eng.resources._configuration()
            with UnitOfWork(hub.api.normal) as uow:
                project_id = cases["v1"][1].entry.project_id
                operation = register_warmup(uow, hub.actor, project_id, builder, "site-warm")
            with registry.admit(0) as storage:
                group = hub.eng.resources.binding(operation_id=operation["operation_id"],
                    deadline=datetime.now(UTC) + timedelta(hours=1), storage=storage, start=True)
                try:
                    connection.send(("warm-buildkit", str(group.socket)))
                    assert connection.recv() == "loaded"
                finally:
                    group.stop()
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=45)
        if scenario:
            start_worker(hub, system, client, db.baseline.installation_id)
            return exercise_delivery(hub, scenario, cases, tools, archives)
        if live:
            from scripts.static_site.desktop import exercise_site

            return exercise_site(hub, db, system, client, cases, tools, archives, verify, credential)
        start_worker(hub, system, client, db.baseline.installation_id)
        previous = None
        for version, (task_id, queued, _) in cases.items():
            previous = verify(hub, task_id, queued.entry, version, previous)
        if os.environ.get("P4_NODE_TOOLS"):
            with registry.pin() as storage:
                assert not list(storage.archive_root.rglob("archive.oci.tar"))


def worker(connection, directory, account, integrate, *, credential=None):
    os.setpgrp()
    os.initgroups(account.pw_name, account.pw_gid)
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.umask(0o077)
    os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
    from scripts.p4_backup_drill import _postgres
    from scripts.p4_release_backup import ReleaseDatabase

    try:
        if not os.environ.get("P4_NODE_TOOLS"):
            seeds = Path.home() / ".local/state/cloudhelm/engineering-seeds/frontend-images"
            shutil.copytree(seeds, directory / "engineering-seeds/frontend-images")
        with _postgres(directory / "hub"):
            db = ReleaseDatabase(directory, "hub")
            db.initialize()
            connection.send(db)
            registration = connection.recv()
            if registration == "host_stopped":
                return
            try:
                exercise(db, registration, connection, credential=credential)
            finally:
                connection.send("finished")
                assert connection.recv() == "host_stopped"
    except Exception as error:
        if hasattr(error, "errors"):
            for issue in error.errors(include_input=False, include_context=False):
                print("校验失败", issue["loc"], issue["type"])
        failure(error)
        sys.exit(1)


def main():
    assert os.geteuid() == 0 and os.readlink("/proc/self/ns/mnt") == os.readlink("/proc/1/ns/mnt")
    for name in list(os.environ):
        if name.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[name]
    account = pwd.getpwnam("cloudhelm")
    directory = Path(tempfile.mkdtemp(prefix="site-", dir=account.pw_dir))
    os.chown(directory, account.pw_uid, account.pw_gid)
    os.environ.update(CLOUDHELM_STATE_ROOT=str(directory), CLOUDHELM_RESOURCE_CONTROL_SOCKET=str(directory / "host.sock"),
                      CLOUDHELM_RUNTIME_UID=str(account.pw_uid), CLOUDHELM_RUNTIME_GID=str(account.pw_gid))
    print("临时目录", directory)
    from functools import partial
    credential = os.environ.pop("DS_API_KEY", None) if os.environ.get("SITE_DESKTOP") == "1" else None
    return run(directory, account, False, worker=partial(worker, credential=credential))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    if not __debug__:
        sys.exit("请启用断言。")
    sys.exit(main())
