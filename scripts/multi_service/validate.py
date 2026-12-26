"""第五批同版控制库、独立开发 Runner 和远端 Docker 演练。"""

import os
from pathlib import Path
import re
import subprocess
from time import sleep
from unittest.mock import patch

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.delivery.commands import BuildApplication
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_prepare import prepare_deployment
from modules.delivery.release_validation import ArtifactRuntimeObservation
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_http import create_app
from modules.delivery.remote_store import step_results
from modules.integration.product_checks import start_check, start_release_check
from modules.integration.verification import VerificationApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.queries import get_project
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.deployment_prepare import PrepareDeploymentRequest
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.merge_queue import AdvanceMergeRequest
from packages.contracts.p2.product_checks import FinalCheckRequest, ReleaseCheckRequest
from scripts.p4_git_recovery import queue_for
from scripts.p4_integrated import approve_observed, serve_https
from scripts.p4_node_hub import installation, wait_deployment, wait_observation
from scripts.p4_node_ssh import tunnel
from scripts.p4_release import wait
from scripts.p4_release_versions import VERSIONS, edits
from scripts.p4_sessions_fixture import guard
from scripts.static_site.scenario import import_repository, submit_files


def prepare_cases(hub, scenario):
    assert scenario in ("pair", "shared", "renamed", "notes") and os.environ.get("P4_NODE_TOOLS")
    node = scenario in ("pair", "shared")
    project = "trial-" + scenario
    repo = hub.directory / project
    repo.mkdir()
    source = Path("examples", "node-pair" if node else "standalone-project")
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", source], encoding="utf-8")
    files = {str(Path(p).relative_to(source)): Path(p).read_bytes() for p in paths.strip("\0").split("\0")}
    if scenario in ("renamed", "notes"):
        for name in ("compose.yaml", "cloudhelm.project.json"):
            content = Path("examples/renamed-notes", name).read_text(encoding="utf-8")
            if scenario == "notes":
                # 用原服务名再次交付同一便签源码，避开已有实例的 58080。
                roles = {"web": "frontend", "api": "backend", "store": "postgres"}
                content = re.sub(r"\b(web|api|store)\b", lambda match: roles[match[0]], content)
                content = content.replace("58140", "58141")
            files[name] = content.encode("utf-8")
    if node:
        if scenario == "shared":
            files["compose.yaml"] = files["compose.yaml"].replace(b"build: ./api", b"build: ./web")
        changes = [{"cloudhelm.project.json": files.pop("cloudhelm.project.json")}, {"web/version.txt": b"v2\n"}]
        if scenario == "shared":
            changes.pop()
    else:
        changes = [{version.paths[key]: text.encode("utf-8") for key, (_, text) in
                    edits(version, files, version.profiles[-1]).items()} for version in VERSIONS[:2]]
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=CloudHelm", "-c", "user.email=trial@example.org",
            "-c", "commit.gpgSign=false", *args], cwd=repo, encoding="utf-8").strip()

    git("init", "--quiet", "--initial-branch=dev")
    git("add", ".")
    git("commit", "--quiet", "-m", "导入演练样例")
    source = import_repository(hub, project, repo, git("rev-parse", "HEAD"), project)
    print("导入", project, source.registration.source_ref.revision)
    cases = {}
    for i, change in enumerate(changes, 1):
        key = f"v{i}"
        with UnitOfWork(hub.api.normal) as uow:
            revision = get_project(uow, hub.actor, project).revision
        request = CreateProjectTask(title=project + " " + key, goal="交付并验证" + project + " " + key,
            budget={"amount": "1", "currency": "USD"}, expected_project_revision=revision,
            source_ref=hub.source_ref, writable_paths=tuple(change),
            acceptance="node-pair-" + key if node else "reference-notes",
            resource_policy="project-development", human_test="disabled")
        created = create_project_task(hub.agents, hub.actor, project, request, "develop-" + key)
        cases[key] = submit_files(hub, created, change, queued=i > 1)
    return cases


def publish(hub, delivery, version, case):
    task, queued, _ = case
    actor, queue = hub.actor, queue_for(hub)
    entry = queued.entry
    for _ in range(90):
        current = queue.query(actor, entry.entry_id).entry
        if current.state == "awaiting_evidence":
            break
        assert current.state in {"queued", "preparing"}, current.state
        sleep(1)
    else:
        raise AssertionError("merge_not_ready")
    request = FinalCheckRequest(expected_version=hub.tasks.query(actor, task).version, entry_id=current.entry_id,
                                attempt_id=current.attempt_id)
    final = wait(hub, actor, task, start_check(hub, actor, task, request, "verify-" + version))
    assert final.state == "succeeded", final.reason_code
    build = BuildApplication(hub.api.normal, hub.api.control).query(actor, task, final.build_operation_id)
    view = VerificationApplication(hub.api.normal, hub.api.control, Path.cwd()).query(actor, task, final.report_id)
    assert view.usable and build.execution.observation.matches_artifacts(build.content.artifacts)
    print("验收", task, view.report.source_ref.revision, view.report.asset_bundle_digest, view.report.passed_check_ids)
    for item in build.content.artifacts:
        print("制品", item.role, item.archive_digest, item.manifest_digest, item.config_digest, item.archive_bytes)
    if queue.query(actor, entry.entry_id).entry.state == "awaiting_evidence":
        merge = AdvanceMergeRequest(**guard(hub.tasks.query(actor, task)), attempt_id=current.attempt_id, action="merge",
                                    verification_report_id=final.report_id)
        queue.advance(actor, entry.entry_id, merge, idempotency_key="merge-" + version)
    for _ in range(60):
        if queue.query(actor, entry.entry_id).entry.state == "merged":
            break
        sleep(1)
    else:
        raise AssertionError("merge_unconfirmed")
    with UnitOfWork(hub.api.control) as uow:
        revision = get_project(uow, actor, current.project_id).revision
    request = ReleaseCheckRequest(build_operation_id=final.build_operation_id, report_id=final.report_id,
                                  expected_project_revision=revision)
    result = wait(hub, actor, task, start_release_check(hub, actor, current.project_id, request, "runtime-" + version))
    assert result.state == "succeeded", result.reason_code
    with hub.api.control.connect() as connection:
        facts = ArtifactRuntimeObservation.model_validate(connection.scalar(select(event_log.c.payload).where(
            event_log.c.event_id == "artifact-runtime-" + result.operation_id)))
    elapsed = (facts.health_finished_at - facts.health_started_at).total_seconds()
    assert elapsed >= 30 and facts.health_samples >= 2
    assert facts.archive_digests == {item.role: item.archive_digest for item in build.content.artifacts}
    print("试跑", result.command_id, elapsed, facts.health_samples, facts.database_postchecks)
    published = delivery.command(actor, current.project_id, result.release_request, idempotency_key="publish-" + version)
    assert published.status_code == 201, published.body.code
    return delivery.query(actor, current.project_id, "release", published.body.object_id).value


def deploy(hub, delivery, binding, manifest, scenario, version):
    actor, project = hub.actor, binding.project_id
    wait_observation(delivery, actor, binding)
    prepared = prepare_deployment(hub.api.normal, hub.api.control, actor, project, binding.binding_id,
        PrepareDeploymentRequest(release_id=manifest.release_id), idempotency_key="prepare-" + version).body
    print("准备", prepared.outcome, prepared.code, prepared.plan_id)
    assert prepared.readiness and prepared.readiness.ready, prepared.code
    plan = delivery.deployment(actor, project, prepared.plan_id).plan.value
    config = plan.configuration.configuration
    update = plan.step_inputs["service_update"]
    print("批准", plan.release_id, config.config_revision_id, update["order"], update["downtime_services"])
    if scenario in ("pair", "shared"):
        assert len(plan.steps) == 4 and update["order"] == ["api", "web"]
        assert update["downtime_services"] == (["web"] if version == "v2" else ["api", "web"])
    else:
        assert len(plan.steps) == 5 and update["order"] == list(reversed(manifest.definition.output_roles))
    operation = approve_observed(delivery, actor, binding, config, plan.release_id)
    if scenario == "shared" or (version == "v2" and scenario == "renamed"):
        from scripts.multi_service.faults import recover
        operation = recover(hub, delivery, binding, config, plan, operation)
    done = wait_deployment(delivery, actor, binding, operation)
    with hub.api.control.connect() as conn:
        health = step_results(conn, operation)["health_verify"]
    elapsed = (health.health_finished_at - health.health_started_at).total_seconds()
    assert elapsed >= 30 and health.health_samples >= 2 and health.state.release_id == manifest.release_id
    assert all(health.state.services[item.role].loaded_image_id == item.config_digest for item in manifest.artifacts)
    print("目标机", done.plan.object_id, operation, elapsed, health.health_samples, health.state.database_revision)
    wait_observation(delivery, actor, binding)
    return health.state


def exercise_delivery(hub, scenario, cases, tools, archives):
    delivery = DeliveryApplication(hub.api.normal, hub.api.control,
        enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
    app = create_app(RemoteApplication(hub.worker.control, artifact_store=None))
    first = publish(hub, delivery, "v1", cases["v1"])
    if scenario == "shared":
        assert len(first.artifacts) == 2 and len({item.storage_id for item in first.artifacts}) == 1
    with (serve_https(hub.directory / "remote-tls", app) as address,
          patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1], CLOUDHELM_REMOTE_CA_FILE=address[1]),
          installation(hub.directory / "node", address, hub.actor, delivery, hub.maintenance_engine,
                       first, tools=tools, artifacts=archives) as (node, binding, _, target),
          tunnel(address[0], node.port)):
        print("安装", target.installation_id, binding.binding_id, binding.namespace)
        initial = deploy(hub, delivery, binding, first, scenario, "v1")
        before = node.run("multi-check")
        if scenario == "shared":
            return
        second = publish(hub, delivery, "v2", cases["v2"])
        final = deploy(hub, delivery, binding, second, scenario, "v2")
        after = node.run("multi-check")
        if scenario == "pair":
            assert initial.services["api"] == final.services["api"]
            assert before["api"] == after["api"] and before["started"] == after["started"]
            assert before["web"] != after["web"]
            assert (before["version"], after["version"]) == ("v1", "v2")
        else:
            assert before["database"] == after["database"] and after["notes"] == before["notes"] == 1
            assert before["note_id"] == after["note_id"]
            assert after["operations"] == 2 and after["title_index"]
        print("升级核对通过", scenario)
