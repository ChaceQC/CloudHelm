"""独立发布与共享宿主容量竞争端到端验证：无模型独立构建双环境发布、撤销阻断及同宿主双向容量竞争。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import json, os, time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import func, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.model_config_tables import model_config_defaults, model_config_revisions
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.registry_store import register_artifact_location_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks as tasks_tbl
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.orchestration.delivery_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.runner_gateway.application import ResourceApplication
from modules.execution.commands import _reserve_group
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.closeout import RemoteCloseoutReceipt
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.requests import ApproveDeploymentPlanRequest, CloseDeploymentRequest, CreateReleaseRequest
from packages.contracts.execution.protocol import ExecutorReceipt, ReserveResourcesRequest, resource_request_digest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.nodes.remote_channel import RemotePoll, RemoteStepResult
from packages.contracts.projects.settings import DeliveryPolicy, ProjectAutomationSettings
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.releases.validations import RecordSourceAcceptanceRequest, StartReleaseValidationRequest
from tests.fixtures.hub import _save_seed_command, isolated_hub, services
from tests.fixtures.runner import configuration as runner_configuration, request as runner_request
from tests.fixtures.workspace import engineering
from tests.integration.execution.resource_access import register_host
from tests.integration.queries._pagination_summary import COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, _make_definition, _seed_release
from tests.integration.queries._support import create_project, create_target_and_env, fake_inspect_delivery, insert_delivery_record
from tests.integration.releases import source_build_and_release as rel_suite
from ._harness import pick_free_port
from ._helpers import make_result, utc_now_iso

GIB = 1024**3
SHARED_HOST_CAP = ResourceVector(memory_mib=2048, cpu_millicores=2000, disk_bytes=4 * GIB, pids=256)
BUILD_VEC = ResourceVector(memory_mib=1280, cpu_millicores=1000, disk_bytes=int(2.5 * GIB), pids=128)
DEPLOY_D1_VEC = ResourceVector(memory_mib=1280, cpu_millicores=1000, disk_bytes=2 * GIB, pids=128)
DEPLOY_D2_VEC = ResourceVector(memory_mib=1280, cpu_millicores=1000, disk_bytes=int(1.5 * GIB), pids=128)


def _assert_zero_ai_and_tasks(engine) -> None:
    with engine.connect() as db:
        for name, tbl in (("model_config_revisions", model_config_revisions), ("model_config_defaults", model_config_defaults),
                          ("agent_model_requests", agent_model_requests), ("tasks", tasks_tbl),
                          ("agent_sessions", agent_sessions), ("agent_runs", agent_runs)):
            assert int(db.scalar(select(func.count()).select_from(tbl)) or 0) == 0, f"{name} 应为 0"


def _build_and_release_no_task(fixture, hub, api, store, scratch: Path, project_id: str, srev_id: str, defn, *, build_args: dict, tag: str, proc_r, back_r, op_ids: list[str]) -> tuple[str, str, str]:
    b_resp = api.post(f"/api/projects/{project_id}/builds", headers={"Idempotency-Key": f"scenc-b-{tag}"},
                      json=RequestBuildRequest(source_kind="source_revision", source_revision_id=srev_id, definition=defn, build_args=build_args).model_dump(mode="json"))
    assert b_resp.status_code == 202, b_resp.text
    build_op = b_resp.json()["operation_id"]
    op_ids.append(build_op)
    api_c, _ = rel_suite._publish_oci_to_store(store, scratch, f"scenc-api-{tag}")
    jobs_c, _ = rel_suite._publish_oci_to_store(store, scratch, f"scenc-jobs-{tag}")
    rel_suite._complete_build_in_hub(hub, store, build_op, {"api": api_c, "jobs": jobs_c})
    with UnitOfWork(hub.worker.normal) as uow:
        register_artifact_location_in_uow(uow, project_id, api_c, store_kind="hub")
        register_artifact_location_in_uow(uow, project_id, jobs_c, store_kind="hub")
    acc = api.post(f"/api/projects/{project_id}/source-acceptances", headers={"Idempotency-Key": f"scenc-acc-{tag}"},
                   json=RecordSourceAcceptanceRequest(source_revision_id=srev_id, build_operation_id=build_op, status="passed",
                                                      required_checks=("api-health",), passed_checks=("api-health",), summary=f"独立源码验收-{tag}").model_dump(mode="json"))
    assert acc.status_code == 201, acc.text
    acc_id = acc.json()["acceptance_id"]
    val = api.post(f"/api/projects/{project_id}/release-validations", headers={"Idempotency-Key": f"scenc-val-{tag}"},
                   json=StartReleaseValidationRequest(build_operation_id=build_op, source_kind="source_revision", source_acceptance_id=acc_id,
                                                      expected_project_revision=rel_suite._project_revision(hub, project_id)).model_dump(mode="json"))
    assert val.status_code == 202, val.text
    val_op = val.json()["operation_id"]
    op_ids.append(val_op)
    assert rel_suite._run_validation_executor(fixture, hub, val_op, process_runner=proc_r, backing_runner=back_r).state == "succeeded"
    rel = api.post(f"/api/projects/{project_id}/releases", headers={"Idempotency-Key": f"scenc-rel-{tag}"},
                   json=CreateReleaseRequest(validation_operation_id=val_op).model_dump(mode="json"))
    assert rel.status_code == 201, rel.text
    return rel.json()["object_id"], acc_id, val_op


def _plan_and_approve(api, project_id: str, binding_id: str, release_id: str, url_val: str, tag: str) -> None:
    mat = rel_suite._upload_full_env_materials(api, project_id, binding_id, api_token=f"a-{tag}", jobs_token=f"j-{tag}")
    prep = api.post(f"/api/projects/{project_id}/environments/{binding_id}/prepare-deployment", headers={"Idempotency-Key": f"scenc-prep-{tag}"},
                    json=PrepareDeploymentRequest(release_id=release_id, parameters={"SIGN_API_URL": url_val},
                                                  secret_refs=mat["secret_refs"], config_files=mat["config_files"], resources=rel_suite.DEFAULT_QUOTA).model_dump(mode="json"))
    assert prep.status_code == 201 and prep.json()["outcome"] == "planned", prep.text
    ap = api.post(f"/api/projects/{project_id}/deployment-plans/{prep.json()['plan_id']}/approvals", headers={"Idempotency-Key": f"scenc-appr-{tag}"},
                  json=ApproveDeploymentPlanRequest(plan_digest=prep.json()["plan_digest"]).model_dump(mode="json"))
    assert ap.status_code == 200 and ap.json()["outcome"] == "approved", ap.text


def _verify_revoke_blocks_step2(api, remote: RemoteApplication, project_id: str, b_id: str, tgt, tok: str, release_id: str, revoke_path: str, expected_code: str, tag: str, op_ids: list[str]) -> None:
    _plan_and_approve(api, project_id, b_id, release_id, f"https://{tag}.example.invalid", tag)
    dep = remote.poll(SecretStr(tok), RemotePoll(executor_instance=tgt.executor_instance, generation=1)).deployment
    op_ids.append(dep.operation_id)
    step1 = dep.plan.steps[0]
    rel_suite._observe_and_send(remote, tok, tgt, b_id, dep.plan.expected_state)
    permit1 = rel_suite._issue_permit(remote, tok, tgt, dep, step1.step_id, dep.plan.expected_state, [])
    res1 = RemoteStepResult(
        operation_id=dep.operation_id, plan_digest=dep.plan_digest, step_id=step1.step_id, input_digest=step1.input_digest,
        grant_id=permit1.grant.grant_id, executor_instance=tgt.executor_instance, generation=tgt.generation,
        status="succeeded", state=dep.plan.expected_state, observed_at=datetime.now(UTC),
        evidence_digest=delivery_digest({"op": dep.operation_id, "step": step1.step_id}),
    )
    assert remote.report(SecretStr(tok), res1)["status"] == "succeeded"
    assert api.post(revoke_path, json={"reason": f"revoke-{tag}"}, headers={"Idempotency-Key": f"scenc-rev-{tag}"}).status_code == 200
    rel_suite._observe_and_send(remote, tok, tgt, b_id, dep.plan.expected_state)
    try:
        rel_suite._issue_permit(remote, tok, tgt, dep, dep.plan.steps[1].step_id, dep.plan.expected_state, [res1])
    except TaskBoundaryError as err:
        assert err.code == expected_code, err.code
    else:
        raise AssertionError(f"撤销证据后必须拒绝后续许可（预期 {expected_code}）")


def _execute_independent_release_body(fixture, hub, api, store, delivery_app, remote, scratch: Path, proc_r, back_r, op_ids):
    project_id = rel_suite._create_project(hub, "e2e-indep-rel", "无模型独立发布").project_id
    upstream = scratch / "scenc-repo"
    files = {"cloudhelm.project.json": json.dumps(rel_suite.DESCRIPTOR_WITH_ACCEPTANCE, indent=2),
             "compose.yaml": rel_suite.COMPOSE_C1, "Dockerfile": rel_suite.SAMPLE_DOCKERFILE, "app.py": "print('v1')\n"}
    rel_suite._init_git_repo(upstream, files, message="scenc-c1")
    imp = api.post(f"/api/projects/{project_id}/repositories", headers={"Idempotency-Key": "scenc-import"},
                   json=ImportGitSourceRequest(expected_project_revision=rel_suite._project_revision(hub, project_id),
                                               repository_url="https://example.invalid/scenc.git", target_branch="main").model_dump(mode="json"))
    assert imp.status_code == 202, imp.text
    _, _, reg_info = rel_suite._execute_import_or_fetch(hub, imp.json()["operation_id"], upstream)
    srev_id = reg_info.source_revision_id
    defn = rel_suite.DEFINITION_MOD.definition_for_source_revision({k: v.encode("utf-8") for k, v in files.items()}, platform="linux/amd64")
    rel1_id, acc1_id, _ = _build_and_release_no_task(
        fixture, hub, api, store, scratch, project_id, srev_id, defn,
        build_args={"PUBLIC_API_BASE": "https://cdn.example.invalid", "APP_CHANNEL": "stable"}, tag="v1", proc_r=proc_r, back_r=back_r, op_ids=op_ids,
    )
    _assert_zero_ai_and_tasks(hub.api.control)
    states = []
    for idx in (1, 2):
        b_id, tgt, tok = rel_suite._create_target_and_env(hub, delivery_app, remote, project_id, f"env-{idx}")
        _plan_and_approve(api, project_id, b_id, rel1_id, f"https://env{idx}.example.invalid", f"e{idx}")
        dep_op, final_st = rel_suite._complete_deployment_via_remote(remote, tok, tgt, b_id)
        op_ids.append(dep_op)
        states.append(final_st)
    assert states[0].release_id == states[1].release_id == rel1_id and states[0].config_revision_id != states[1].config_revision_id
    assert {k: v.manifest_digest for k, v in states[0].services.items()} == {k: v.manifest_digest for k, v in states[1].services.items()}
    b3a, t3a, k3a = rel_suite._create_target_and_env(hub, delivery_app, remote, project_id, "env-3a")
    _verify_revoke_blocks_step2(api, remote, project_id, b3a, t3a, k3a, rel1_id, f"/api/projects/{project_id}/source-acceptances/{acc1_id}/revoke", "source_acceptance_revoked", "e3a", op_ids)
    rel2_id, _, val2_op = _build_and_release_no_task(
        fixture, hub, api, store, scratch, project_id, srev_id, defn,
        build_args={"PUBLIC_API_BASE": "https://cdn2.example.invalid", "APP_CHANNEL": "canary"}, tag="v2", proc_r=proc_r, back_r=back_r, op_ids=op_ids,
    )
    b3b, t3b, k3b = rel_suite._create_target_and_env(hub, delivery_app, remote, project_id, "env-3b")
    _verify_revoke_blocks_step2(api, remote, project_id, b3b, t3b, k3b, rel2_id, f"/api/projects/{project_id}/release-validations/{val2_op}/revoke", "release_validation_revoked", "e3b", op_ids)
    _assert_zero_ai_and_tasks(hub.api.control)
    return {"release_id": rel1_id, "zero_models_and_tasks": True, "env1_config_revision": states[0].config_revision_id,
            "env2_config_revision": states[1].config_revision_id, "revoke_acceptance_blocked": "source_acceptance_revoked",
            "revoke_validation_blocked": "release_validation_revoked"}


def run_independent_release() -> dict[str, object]:
    """无模型独立构建验证、双环境复用制品部署与撤销阻断后续许可。"""
    started_mono, started_at, op_ids = time.monotonic(), utc_now_iso(), []
    with TemporaryDirectory(prefix="ch-e2e-indep-rel-") as raw:
        scratch = Path(raw)
        key_file = rel_suite._create_delivery_secret_key_file(scratch)
        with (patch.dict(os.environ, CLOUDHELM_DELIVERY_SECRET_KEY_FILE=str(key_file), CLOUDHELM_REMOTE_PORT="1"),
              isolated_hub(port=pick_free_port()) as source, services(*source) as hub):
            admin = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
            artifact_root = hub.directory / "artifacts"
            artifact_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            store = ArtifactStore(artifact_root)
            delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None)
            remote = RemoteApplication(hub.worker.normal, artifact_store=store, client=hub.client)
            local_reg = rel_suite.LocalTestRegistry(hub.directory, archive_root=artifact_root)
            local_reg.registration = SimpleNamespace(storage=local_reg.storage)
            with ExitStack() as stack:
                stack.callback(rel_suite._make_tree_writable, hub.directory)
                stack.callback(admin.dispose)
                stack.callback(store.close)
                stack.enter_context(patch.dict(os.environ, CLOUDHELM_REMOTE_ARTIFACT_ROOT=str(artifact_root)))
                stack.enter_context(patch.object(rel_suite.deployment_readiness, "channel_available", return_value=True))
                stack.enter_context(patch.object(rel_suite.REGISTRY_MOD, "EngineeringRegistry", return_value=local_reg))
                stack.enter_context(patch.object(rel_suite.REGISTRY_MOD, "load_registration", return_value=local_reg.registration))
                stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
                stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
                with UnitOfWork(admin) as uow:
                    proc_r, back_r = register_host(uow, runner_configuration().registrations[0], preview=True)
                api, _, _ = rel_suite._build_api_client(hub, delivery_app=delivery_app, registry_reg=local_reg.registration)
                stack.callback(api.close)
                details = _execute_independent_release_body(source[0], hub, api, store, delivery_app, remote, scratch, proc_r, back_r, op_ids)
                return make_result(group="independent_release", title="无模型独立构建验证、双环境同制品部署与证据撤销阻断",
                                   started_monotonic=started_mono, started_at=started_at, operation_ids=op_ids, details=details)


def _reserve_build_on_host(engine, command_id: str, runner_reg, key: str, vec: ResourceVector):
    job = runner_request(key, SimpleNamespace(registration=runner_reg)).model_copy(update={"accounted_vector": vec, "request_vector": vec, "hard_limits": vec})
    job = job.model_copy(update={"identity": job.identity.model_copy(update={"operation_id": f"op-{key}"})})
    job = job.model_copy(update={"request_digest": resource_request_digest(job)})
    req = ReserveResourcesRequest(operation_request_digest=delivery_digest(key), expires_at_utc=datetime.now(UTC) + timedelta(minutes=10), resources=job)
    with UnitOfWork(engine) as uow:
        return _reserve_group(uow, {"operation_id": f"op-{key}"}, command_id, req), job


def _autopilot_ids(engine, project_id: str) -> list[dict]:
    with engine.connect() as db:
        return [dict(r) for r in db.execute(select(autopilot_jobs.c.workflow_id, autopilot_jobs.c.dedupe_key).where(
            autopilot_jobs.c.project_id == project_id, autopilot_jobs.c.action == "release.prepare_deployments",
        ).order_by(autopilot_jobs.c.created_at.asc())).mappings().all()]


def _run_direction_1(hub, delivery_app, remote, ap_rt, project_id: str, cmd_id: str, proj_rev: int, runner_reg, host_id: str, rel, op_ids):
    env_d1, tgt_d1, _ = create_target_and_env(hub, delivery_app, remote, project_id, "d1-env", host_id=host_id, capacity=SHARED_HOST_CAP, register_pool=False)
    dlv_id = "dlv-scend-d1-" + uuid4().hex[:8]
    with UnitOfWork(hub.api.normal) as uow:
        dlv_cmd = insert_delivery_record(
            uow, hub.actor, delivery_id=dlv_id, project_id=project_id, origin="release", source_id=rel.repository_id,
            source_revision_id=rel.source_revision_id, source_commit=rel.source_commit, target_branch="refs/heads/main",
            project_revision=proj_rev, binding_ids=[env_d1], release_id=rel.release_id,
            policy=DeliveryPolicy(target_branch="main", auto_deploy=True, default_resources=DEPLOY_D1_VEC, monitoring="disabled").model_dump(mode="json"),
        )
    alloc, job = _reserve_build_on_host(hub.worker.control, cmd_id, runner_reg, "scend-b1", BUILD_VEC)
    res_id = alloc.identity.reservation_id
    op_ids.append(alloc.identity.operation_id)

    def _expect_wait(tag: str) -> None:
        with UnitOfWork(hub.api.normal) as uow:
            wf = enqueue_delivery_advance(uow, hub.client, action="release.prepare_deployments", delivery_id=dlv_id,
                                          release_id=rel.release_id, project_id=project_id, source_command_id=dlv_cmd, dedupe_key=f"d1-{tag}")
        out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf, runtime=ap_rt)
        assert (out["state"], out["reason_code"]) == ("waiting_external", "waiting_host_capacity"), (tag, out)

    _expect_wait("reserved")
    mock_runner = Mock(registration=runner_reg)
    mock_runner.query.side_effect = OSError("lost")
    dispatcher = ResourceDispatcher(ResourceApplication(hub.worker.normal, hub.worker.control), mock_runner, autopilot_client=hub.client)
    assert dispatcher.reconcile(res_id).state == "orphaned"
    _expect_wait("orphaned")
    stopped = ExecutorReceipt(identity=job.identity, request_digest=job.request_digest, sequence=1,
                              state="stopped", process_binding="scend-build-proc", disk_reclaimed=False)
    releasing = dispatcher.reconcile(res_id, receipt=stopped)
    assert releasing.state == "releasing" and releasing.accounted_vector == ResourceVector(disk_bytes=BUILD_VEC.disk_bytes)
    _expect_wait("releasing")
    before_ids = {j["workflow_id"] for j in _autopilot_ids(hub.api.control, project_id)}
    assert dispatcher.reconcile(res_id, receipt=stopped.model_copy(update={"sequence": 2, "disk_reclaimed": True})).state == "released"
    with hub.api.control.connect() as db:
        assert remaining_target_capacity(db, target=tgt_d1) == SHARED_HOST_CAP
    new_jobs = [j for j in _autopilot_ids(hub.api.control, project_id) if j["workflow_id"] not in before_ids]
    assert len(new_jobs) == 1 and new_jobs[0]["dedupe_key"].startswith("wake-env-"), new_jobs
    assert run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, new_jobs[0]["workflow_id"], runtime=ap_rt)["reason_code"] == "deployment_manual_approval_required"


def _run_direction_2(hub, delivery_app, remote, project_id: str, cmd_id: str, runner_reg, host_id: str, rel, op_ids) -> str:
    env_d2, tgt_d2, tok_d2 = create_target_and_env(hub, delivery_app, remote, project_id, "d2-env", host_id=host_id, capacity=SHARED_HOST_CAP, register_pool=False)
    prep = delivery_app.prepare_deployment(hub.actor, project_id, env_d2, PrepareDeploymentRequest(release_id=rel.release_id, resources=DEPLOY_D2_VEC), idempotency_key="scend-d2-prep")
    assert prep.status_code == 201 and prep.body.outcome == "planned", prep.body
    plan_id, plan_digest = prep.body.plan_id, prep.body.plan_digest
    assert delivery_app.command(hub.actor, project_id, ApproveDeploymentPlanRequest(plan_digest=plan_digest), idempotency_key="scend-d2-appr", target_id=plan_id).status_code == 200
    dep = remote.poll(SecretStr(tok_d2), RemotePoll(executor_instance=tgt_d2.executor_instance, generation=1)).deployment
    op_ids.append(dep.operation_id)
    step1 = dep.plan.steps[0]
    rel_suite._observe_and_send(remote, tok_d2, tgt_d2, env_d2, dep.plan.expected_state)
    permit1 = rel_suite._issue_permit(remote, tok_d2, tgt_d2, dep, step1.step_id, dep.plan.expected_state, [])
    unk = RemoteStepResult(
        operation_id=dep.operation_id, plan_digest=dep.plan_digest, step_id=step1.step_id, input_digest=step1.input_digest,
        grant_id=permit1.grant.grant_id, executor_instance=tgt_d2.executor_instance, generation=tgt_d2.generation,
        status="unknown", reason_code="remote_step_result_unconfirmed", state=dep.plan.expected_state,
        observed_at=datetime.now(UTC), evidence_digest=delivery_digest({"op": dep.operation_id, "unk": True}),
    )
    assert remote.report(SecretStr(tok_d2), unk)["status"] == "unknown"
    try:
        _reserve_build_on_host(hub.worker.control, cmd_id, runner_reg, "scend-b2", BUILD_VEC)
    except ValueError as err:
        assert str(err) == "shared_host_capacity_exceeded", str(err)
    else:
        raise AssertionError("部署未清理前构建必须被拒")
    fence = {"operation_id": dep.operation_id, "plan_digest": dep.plan_digest, "binding_id": env_d2, "target_id": tgt_d2.target_id,
             "installation_id": tgt_d2.installation_id, "executor_instance": tgt_d2.executor_instance, "generation": tgt_d2.generation}
    receipt = RemoteCloseoutReceipt(
        scope="first_install_before_runtime", **fence, environment_revision=1, fence_digest=delivery_digest(fence),
        ledger_facts_digest=delivery_digest({"l": dep.operation_id}), physical_evidence_digest=delivery_digest({"p": True}),
        retained_state_digest=None, stopped_before_migration=False, closed_grant_ids=(permit1.grant.grant_id,),
        started_step_ids=("artifact_prepare",), retained_resources=ResourceVector(disk_bytes=DEPLOY_D2_VEC.disk_bytes),
        processes_stopped=True, runtime_objects_absent=True, observed_at=datetime.now(UTC),
    )
    assert remote.closeout(SecretStr(tok_d2), receipt)["status"] == "received"
    closed = delivery_app.command(hub.actor, project_id, CloseDeploymentRequest(plan_digest=dep.plan_digest, receipt_digest=delivery_digest(receipt)),
                                  idempotency_key="scend-d2-closeout", target_id=plan_id)
    assert closed.status_code == 200 and closed.body.outcome == "closed", closed.body
    alloc2, _ = _reserve_build_on_host(hub.worker.control, cmd_id, runner_reg, "scend-b2", BUILD_VEC)
    assert alloc2.state == "reserved"
    op_ids.append(alloc2.identity.operation_id)
    return alloc2.identity.reservation_id


def run_shared_host_capacity() -> dict[str, object]:
    """同宿主机双向容量竞争、orphaned/releasing 阻塞、回收唤醒与部署 closeout 释放。"""
    started_mono, started_at, op_ids = time.monotonic(), utc_now_iso(), []
    register_delivery_autopilot_handlers()
    with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
        admin = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
        delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client)
        remote = RemoteApplication(hub.worker.normal, client=hub.client)
        with ExitStack() as stack:
            stack.callback(admin.dispose)
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            ap_rt = AutopilotRuntime(hub.worker.normal, hub.worker.control, hub.client, tasks=hub.tasks,
                                     engineering=stack.enter_context(engineering(hub)), agent_runtime=hub.agents)
            project_id, host_id = "e2e-host-cap", "host-e2e-shared-cap"
            proj = create_project(hub, project_id, "双向容量竞争", automation=ProjectAutomationSettings(
                delivery_policy=DeliveryPolicy(target_branch="main", auto_deploy=True, default_resources=DEPLOY_D1_VEC, monitoring="disabled"),
            ))
            entry = runner_configuration().registrations[0]
            pool = entry.pool.pool.model_copy(update={"physical_host_id": host_id, "configured_budget": SHARED_HOST_CAP,
                                                      "measured_allocatable_capacity": SHARED_HOST_CAP, "unknown_occupancy_upper_bound": ResourceVector()})
            runner_reg = entry.runner.model_copy(update={"physical_host_id": host_id, "host_resource_pool_id": pool.host_resource_pool_id, "maximum": SHARED_HOST_CAP})
            with UnitOfWork(hub.api.normal) as uow:
                cmd2_id = _save_seed_command(uow, hub.actor, project_id, "seed-scend-b2", "scend-b2")[0].command_id
            with UnitOfWork(admin) as uow:
                register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool}))
                register_runner_in_uow(uow, runner_reg)
                for key, cid in (("scend-b1", proj.command_id), ("scend-b2", cmd2_id)):
                    register_operation(uow.connection, project_id=project_id, operation_id=f"op-{key}", kind="build", owner_kind="project",
                                       owner_id=project_id, command_id=cid, record_id=key,
                                       authorization_action="operation.request", request_digest=delivery_digest(key), input_version="1")
            rel = _seed_release(hub, project_id, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="scend"), tag="scend")
            _run_direction_1(hub, delivery_app, remote, ap_rt, project_id, proj.command_id, proj.project.revision, runner_reg, host_id, rel, op_ids)
            res2_id = _run_direction_2(hub, delivery_app, remote, project_id, cmd2_id, runner_reg, host_id, rel, op_ids)
            return make_result(
                group="shared_host_capacity", title="同宿主机双向容量竞争、中断占用计入与回收唤醒",
                started_monotonic=started_mono, started_at=started_at, operation_ids=op_ids,
                details={"physical_host_id": host_id, "direction1_waiting_in_reserved_orphaned_releasing": True,
                         "direction1_woken_after_disk_reclaimed": True, "direction2_blocked_before_closeout": True,
                         "direction2_build_reserved_after_closeout": res2_id},
            )


if __name__ == "__main__":
    print(json.dumps({"independent_release": run_independent_release(), "shared_host_capacity": run_shared_host_capacity()}, ensure_ascii=False, indent=2))
