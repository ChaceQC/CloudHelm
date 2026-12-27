"""第 3 组（AUTO-06）：全链路 delivery_id 一致反查与 7 类等待唤醒路径验证。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.builds.commands import settle_build_delivery_in_uow
from modules.builds.queries import read_build_intent
from modules.builds.receipts import (
    _CONTENT_PROOF,
    _EXECUTION_PROOF,
    _VerifiedBuildContent,
    _VerifiedBuildObservation,
    register_verified_build_content,
    register_verified_build_observation,
)
from modules.builds.tables import build_runs
from modules.collaboration.project_inputs import project_checks, register_project_inputs
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.orchestration.delivery_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import delivery_config_todos
from modules.orchestration.remote_application import RemoteApplication
from modules.runner_gateway.application import ResourceApplication
from modules.execution.commands import _reserve_group
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.maintenance.tables import environment_restarts
from modules.maintenance.restarts import approve_restart, create_restart
from modules.orchestration.operations_handlers import register_operations_autopilot_handlers
from modules.operations.incident_store import persist_incident
from modules.operations.incidents import evaluate as evaluate_incidents
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.projects.commands import ProjectApplication
from modules.projects.tables import project_deliveries
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import releases
from modules.repositories.tables import source_revisions
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.preauthorization import EnvironmentScope, SetEnvironmentAuthorization
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.deployments.requests import ApproveDeploymentPlanRequest
from packages.contracts.execution.protocol import (
    ExecutorReceipt,
    ReserveResourcesRequest,
    resource_request_digest,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.maintenance.emergency import (
    ApproveEmergencyHandback,
    EmergencyDecisionQuery,
    EmergencyReceipt,
    EmergencyReport,
    MaintenanceGate,
    MaintenanceHandback,
    RecoveryPlan,
)
from packages.contracts.maintenance.restart import RestartApproval, RestartPermitRequest, RestartRequest
from packages.contracts.nodes.remote_channel import RemotePoll
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.probes import ProbeSettings
from packages.contracts.projects.descriptor import parse_project_descriptor_bytes
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    OCI_CONFIG,
    OCI_LAYER,
    OCI_MANIFEST,
    OciDescriptor,
)
from packages.contracts.releases.build_records import (
    BuildExecutionArtifact,
    BuildExecutionObservation,
    build_artifact_record,
)
from packages.contracts.releases.validations import StartProjectDeliveryRequest
from tests.e2e import universal_compose_release as compose_release
from tests.fixtures.hub import seed_release_in_uow
from tests.fixtures.runner import configuration as runner_configuration, request as runner_request
from tests.fixtures.samples.__main__ import export as export_sample, start as init_git_repo
from tests.fixtures.workspace import engineering
from tests.integration.operations import phase6_operations as p6
from tests.integration.queries._group1_qry01 import (
    COMPOSE_NEED_CERT,
    COMPOSE_SIMPLE,
    DESCRIPTOR_SIMPLE,
    _make_definition,
    _seed_release,
)
from tests.integration.queries._support import (
    API_SCHEMA,
    DEFAULT_QUOTA,
    HOST_CAPACITY,
    build_queries_app,
    create_draft_task,
    create_project,
    create_target_and_env,
    fake_inspect_delivery,
    insert_delivery_record,
    register_synthetic_source,
)

ENG_REGISTRY_MOD = importlib.import_module("modules.execution.engineering_registry")


def _autopilot_rows(engine, project_id: str, action: str) -> list[dict]:
    with engine.connect() as db:
        return [
            dict(r)
            for r in db.execute(
                select(
                    autopilot_jobs.c.workflow_id,
                    autopilot_jobs.c.action,
                    autopilot_jobs.c.subject_kind,
                    autopilot_jobs.c.subject_id,
                    autopilot_jobs.c.dedupe_key,
                    autopilot_jobs.c.state,
                    autopilot_jobs.c.reason_code,
                )
                .where(
                    autopilot_jobs.c.project_id == project_id,
                    autopilot_jobs.c.action == action,
                )
                .order_by(autopilot_jobs.c.created_at.asc(), autopilot_jobs.c.workflow_id.asc())
            ).mappings().all()
        ]


def run_group3_auto06_waking(fixture, hub) -> dict[str, object]:
    register_delivery_autopilot_handlers()
    register_operations_autopilot_handlers()
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    projects_app = ProjectApplication(hub.api.normal)
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    checks: list[str] = []
    sub_failures: dict[str, dict[str, object]] = {}

    def _run_sub(name: str, fn) -> None:
        import traceback as _tb

        try:
            fn()
            checks.append(name)
        except Exception as exc:
            frames = [
                f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                for f in _tb.extract_tb(exc.__traceback__)[-8:]
            ]
            sub_failures[name] = {
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:1500],
                "frames": frames,
            }

    try:
        with ExitStack() as stack:
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            eng_worker = stack.enter_context(engineering(hub))
            eng_worker.registry.registration = SimpleNamespace(storage=eng_worker.registry.storage)
            stack.enter_context(patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_worker.registry))
            stack.enter_context(patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_worker.registry.registration))

            releases_app = ReleaseApplication(
                hub.api.normal,
                hub.api.control,
                autopilot_client=hub.client,
                engineering_registration=eng_worker.registry.registration,
            )
            ap_runtime = AutopilotRuntime(
                hub.worker.normal,
                hub.worker.control,
                hub.client,
                tasks=hub.tasks,
                engineering=eng_worker,
                agent_runtime=hub.agents,
            )

            app = build_queries_app(
                hub, delivery_app=delivery_app, releases_app=releases_app, sync_epoch="g3-epoch",
            )
            auth = importlib.import_module("services.hub-api.auth")
            app.dependency_overrides[auth.normal_actor] = lambda: hub.actor
            app.dependency_overrides[auth.control_actor] = lambda: hub.actor
            api = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
            stack.callback(api.close)

            # ==================================================================
            # 3.1 全链路 delivery_id 10 处视图一致反查 + DeliveryProgress 结构核验
            # ==================================================================
            p_trace = "auto06-trace"
            created_p = create_project(
                hub,
                p_trace,
                "AUTO-06 全链路 delivery_id 反查",
                automation=ProjectAutomationSettings(
                    delivery_policy=DeliveryPolicy(
                        target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                    ),
                ),
            )
            env_live, t_live, tok_live = create_target_and_env(hub, delivery_app, remote, p_trace, "live")
            env_cfg, t_cfg, tok_cfg = create_target_and_env(hub, delivery_app, remote, p_trace, "staging-cfg")

            source_ref = register_synthetic_source(hub.api.normal, hub.actor, p_trace, repo_id="trace-repo")
            draft_task = create_draft_task(
                hub.api.normal, hub.tasks, hub.actor, p_trace, created_p.project.revision,
                source_ref, title="全链路交付任务", key="trace-task",
            )
            trace_task_id = draft_task.task_id
            trace_delivery_id = "dlv-auto06-trace-" + uuid4().hex[:8]

            defn_trace = _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="trace-v1")
            rel_trace = _seed_release(hub, p_trace, defn_trace, tag="trace-v1")
            with UnitOfWork(hub.api.normal) as uow:
                insert_delivery_record(
                    uow,
                    hub.actor,
                    delivery_id=trace_delivery_id,
                    project_id=p_trace,
                    origin="requirement",
                    task_id=trace_task_id,
                    source_id=rel_trace.repository_id,
                    source_revision_id=rel_trace.source_revision_id,
                    source_commit=rel_trace.source_commit,
                    target_branch="refs/heads/main",
                    project_revision=created_p.project.revision,
                    policy=DeliveryPolicy(
                        target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                    ).model_dump(mode="json"),
                    binding_ids=[env_live],
                    release_id=rel_trace.release_id,
                )
            with UnitOfWork(admin) as uow:
                updated_manifest = rel_trace.model_copy(update={"delivery_id": trace_delivery_id})
                uow.connection.execute(
                    update(releases)
                    .where(releases.c.release_id == rel_trace.release_id)
                    .values(
                        delivery_id=trace_delivery_id,
                        value_json=updated_manifest.model_dump(mode="json"),
                        digest=delivery_digest(updated_manifest),
                    )
                )

            def _sub_3_1_trace_10_views() -> None:
                prep_trace = api.post(
                    f"/api/projects/{p_trace}/environments/{env_live}/prepare-deployment",
                    json={
                        "release_id": rel_trace.release_id,
                        "delivery_id": trace_delivery_id,
                        "resources": DEFAULT_QUOTA.model_dump(mode="json"),
                    },
                    headers={"Idempotency-Key": "trace-prep-live"},
                )
                assert prep_trace.status_code == 201, prep_trace.text
                trace_plan_id = prep_trace.json()["plan_id"]
                trace_plan_digest = prep_trace.json()["plan_digest"]

                inbox_before_appr = api.get(f"/api/projects/{p_trace}/inbox").json()
                appr_items = [x for x in inbox_before_appr["pending_approvals"] if x["plan_id"] == trace_plan_id]
                assert len(appr_items) == 1 and appr_items[0]["delivery_id"] == trace_delivery_id

                appr_trace = api.post(
                    f"/api/projects/{p_trace}/deployment-plans/{trace_plan_id}/approvals",
                    json=ApproveDeploymentPlanRequest(plan_digest=trace_plan_digest).model_dump(mode="json"),
                    headers={"Idempotency-Key": "trace-appr-live"},
                )
                assert appr_trace.status_code == 200, appr_trace.text
                polled_trace = remote.poll(
                    SecretStr(tok_live), RemotePoll(executor_instance=t_live.executor_instance, generation=1),
                )
                assert polled_trace.kind == "deployment" and polled_trace.deployment is not None
                trace_dep_op_id = polled_trace.deployment.operation_id
                st_live = p6._complete_deployment(remote, tok_live, t_live, polled_trace.deployment)

                st_live_down = st_live.model_copy(
                    update={"services": {**st_live.services, "site": st_live.services["site"].model_copy(update={"state": "stopped"})}}
                )
                compose_release._observe_and_send(remote, tok_live, t_live, env_live, st_live_down)
                with UnitOfWork(hub.worker.normal) as uow:
                    evaluate_incidents(uow.connection, env_live, client=hub.client)
                with hub.api.control.connect() as db:
                    trace_inc_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_live))
                assert trace_inc_id is not None

                tv = api.get(f"/api/tasks/{trace_task_id}").json()
                assert tv["delivery_id"] == trace_delivery_id, tv
                rv = api.get(f"/api/projects/{p_trace}/releases/{rel_trace.release_id}").json()
                assert rv["value"]["delivery_id"] == trace_delivery_id, rv["value"]
                rel_list = api.get(f"/api/projects/{p_trace}/releases").json()["items"]
                r_sum = next(x for x in rel_list if x["release_id"] == rel_trace.release_id)
                assert r_sum["delivery_id"] == trace_delivery_id and r_sum["latest_delivery_id"] == trace_delivery_id
                ev = api.get(f"/api/projects/{p_trace}/environments/{env_live}").json()
                assert ev["confirmed_delivery_id"] == trace_delivery_id, ev
                dv = api.get(f"/api/projects/{p_trace}/deployment-plans/{trace_plan_id}").json()
                assert dv["delivery_id"] == trace_delivery_id, dv
                dp_list = api.get(f"/api/projects/{p_trace}/deployment-plans").json()["items"]
                dp_sum = next(x for x in dp_list if x["plan_id"] == trace_plan_id)
                assert dp_sum["delivery_id"] == trace_delivery_id, dp_sum
                inc_detail = api.get(f"/api/projects/{p_trace}/incidents/{trace_inc_id}").json()
                assert inc_detail["incident"]["delivery_id"] == trace_delivery_id, inc_detail["incident"]
                ops_list = api.get(f"/api/projects/{p_trace}/operations", params={"limit": 50}).json()["items"]
                dep_op_sum = next(x for x in ops_list if x["operation_id"] == trace_dep_op_id)
                assert dep_op_sum["delivery_id"] == trace_delivery_id, dep_op_sum
                inbox_now = api.get(f"/api/projects/{p_trace}/inbox").json()
                inc_inbox = next(x for x in inbox_now["incident_actions"] if x["incident_id"] == trace_inc_id)
                assert inc_inbox["delivery_id"] == trace_delivery_id, inc_inbox
                for q_params in (
                    {"task_id": trace_task_id},
                    {"release_id": rel_trace.release_id},
                    {"binding_id": env_live},
                ):
                    d_items = api.get(f"/api/projects/{p_trace}/deliveries", params=q_params).json()["items"]
                    assert any(x["delivery_id"] == trace_delivery_id for x in d_items), (q_params, d_items)

                repair_dlv_id = "dlv-repair-trace-" + uuid4().hex[:8]
                with UnitOfWork(hub.api.normal) as uow:
                    insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=repair_dlv_id,
                        project_id=p_trace,
                        origin="incident_repair",
                        task_id=None,
                        incident_id=trace_inc_id,
                        parent_delivery_id=trace_delivery_id,
                        source_id=rel_trace.repository_id,
                        source_revision_id=rel_trace.source_revision_id,
                        source_commit=rel_trace.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=created_p.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_live],
                        release_id=None,
                    )
                inc_filtered = api.get(
                    f"/api/projects/{p_trace}/deliveries", params={"incident_id": trace_inc_id},
                ).json()["items"]
                assert [x["delivery_id"] for x in inc_filtered] == [repair_dlv_id]

            _run_sub("delivery_id_consistent_across_all_10_views", _sub_3_1_trace_10_views)

            def _sub_3_1b_delivery_progress_config_todo() -> None:
                # 同时检验 TaskView / ReleaseView / ReleaseSummaryItem / GET /deliveries 基础反查 + 缺配置 DeliveryProgress
                tv = api.get(f"/api/tasks/{trace_task_id}").json()
                assert tv["delivery_id"] == trace_delivery_id, tv
                rv = api.get(f"/api/projects/{p_trace}/releases/{rel_trace.release_id}").json()
                assert rv["value"]["delivery_id"] == trace_delivery_id, rv["value"]
                rel_list = api.get(f"/api/projects/{p_trace}/releases").json()["items"]
                r_sum = next(x for x in rel_list if x["release_id"] == rel_trace.release_id)
                assert r_sum["delivery_id"] == trace_delivery_id and r_sum["latest_delivery_id"] == trace_delivery_id
                for q_params in ({"task_id": trace_task_id}, {"release_id": rel_trace.release_id}, {"binding_id": env_live}):
                    d_items = api.get(f"/api/projects/{p_trace}/deliveries", params=q_params).json()["items"]
                    assert any(x["delivery_id"] == trace_delivery_id for x in d_items), (q_params, d_items)

                dlv_cfg_id = "dlv-trace-cfg-" + uuid4().hex[:8]
                defn_cfg = _make_definition(COMPOSE_NEED_CERT, DESCRIPTOR_SIMPLE, tag="trace-cfg")
                with UnitOfWork(hub.api.normal) as uow:
                    dlv_cfg_cmd = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_cfg_id,
                        project_id=p_trace,
                        origin="release",
                        task_id=None,
                        source_id=rel_trace.repository_id,
                        source_revision_id=rel_trace.source_revision_id,
                        source_commit=rel_trace.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=created_p.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_cfg],
                        release_id=None,
                    )
                rel_cfg = _seed_release(
                    hub, p_trace, defn_cfg, tag="trace-cfg", delivery_id=dlv_cfg_id, repo_id=rel_trace.repository_id,
                )
                with UnitOfWork(admin) as uow:
                    uow.connection.execute(
                        update(project_deliveries)
                        .where(project_deliveries.c.delivery_id == dlv_cfg_id)
                        .values(release_id=rel_cfg.release_id, source_revision_id=rel_cfg.source_revision_id, source_commit=rel_cfg.source_commit)
                    )
                with UnitOfWork(hub.api.normal) as uow:
                    wf_cfg = enqueue_delivery_advance(
                        uow, hub.client,
                        action="release.prepare_deployments",
                        delivery_id=dlv_cfg_id,
                        release_id=rel_cfg.release_id,
                        project_id=p_trace,
                        source_command_id=dlv_cfg_cmd,
                        dedupe_key=f"g3-cfg-{dlv_cfg_id}",
                    )
                cfg_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_cfg, runtime=ap_runtime)
                assert (cfg_out["state"], cfg_out["reason_code"]) == ("waiting_user", "deployment_configuration_required"), cfg_out

                with hub.api.control.connect() as db:
                    todo_row = db.execute(select(delivery_config_todos.c.todo_id).where(
                        delivery_config_todos.c.delivery_id == dlv_cfg_id,
                        delivery_config_todos.c.state == "open",
                    )).one()
                prog_cfg = api.get(f"/api/projects/{p_trace}/deliveries/{dlv_cfg_id}").json()
                assert prog_cfg["build_step"] is not None and prog_cfg["build_step"]["kind"] == "build"
                assert prog_cfg["build_step"]["object_id"] == rel_cfg.build_operation_id
                assert prog_cfg["release_valid"] is True
                assert len(prog_cfg["deployments"]) == 1
                dep_entry = prog_cfg["deployments"][0]
                assert dep_entry["state"] == "config_needed" and dep_entry["todo_id"] == todo_row.todo_id
                assert dep_entry["reason_code"] == "deployment_configuration_required"
                assert any(act["action"] == "fill_config" and act["binding_id"] == env_cfg for act in prog_cfg["actions"]), (
                    prog_cfg["actions"]
                )

            _run_sub("delivery_progress_build_step_todo_and_actions", _sub_3_1b_delivery_progress_config_todo)

            # ==================================================================
            # 3.2 唤醒路径 1：宿主容量不足 -> waiting_host_capacity -> reconcile 释放 -> 同事务唤醒
            # ==================================================================
            def _sub_3_2_host_capacity_wake() -> None:
                p_cap = "auto06-w-cap"
                cap_proj = create_project(
                    hub,
                    p_cap,
                    "AUTO-06 宿主容量释放唤醒",
                    automation=ProjectAutomationSettings(
                        delivery_policy=DeliveryPolicy(
                            target_branch="main",
                            auto_deploy=True,
                            default_resources=ResourceVector(
                                memory_mib=512, cpu_millicores=500, disk_bytes=1024**3, pids=64,
                            ),
                            monitoring="disabled",
                        ),
                    ),
                )
                entry = runner_configuration().registrations[0]
                cap_host_vec = ResourceVector(memory_mib=1024, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256)
                pool_cfg = entry.pool.pool.model_copy(update={
                    "physical_host_id": "host-w-cap-shared",
                    "configured_budget": cap_host_vec,
                    "measured_allocatable_capacity": cap_host_vec,
                    "unknown_occupancy_upper_bound": ResourceVector(),
                })
                runner_reg = entry.runner.model_copy(update={
                    "physical_host_id": "host-w-cap-shared",
                    "host_resource_pool_id": pool_cfg.host_resource_pool_id,
                    "maximum": cap_host_vec,
                })
                with UnitOfWork(admin) as uow:
                    register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool_cfg}))
                    register_runner_in_uow(uow, runner_reg)
                    register_operation(
                        uow.connection,
                        project_id=p_cap,
                        operation_id="op-cap-blocker",
                        kind="build",
                        owner_kind="project",
                        owner_id=p_cap,
                        command_id=cap_proj.command_id,
                        record_id="rec-cap-blocker",
                        authorization_action="operation.request",
                        request_digest=delivery_digest("cap-blocker"),
                        input_version="1",
                    )

                env_cap, t_cap, tok_cap = create_target_and_env(
                    hub, delivery_app, remote, p_cap, "cap-env",
                    host_id="host-w-cap-shared", capacity=cap_host_vec, register_pool=False,
                )
                dlv_cap = "dlv-w-cap-" + uuid4().hex[:8]
                rel_cap = _seed_release(hub, p_cap, defn_trace, tag="cap-v1")
                with UnitOfWork(hub.api.normal) as uow:
                    dlv_cap_cmd = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_cap,
                        project_id=p_cap,
                        origin="release",
                        task_id=None,
                        source_id=rel_cap.repository_id,
                        source_revision_id=rel_cap.source_revision_id,
                        source_commit=rel_cap.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=cap_proj.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main",
                            auto_deploy=True,
                            default_resources=ResourceVector(
                                memory_mib=512, cpu_millicores=500, disk_bytes=1024**3, pids=64,
                            ),
                            monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_cap],
                        release_id=rel_cap.release_id,
                    )

                blocker_vec = ResourceVector(memory_mib=600, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=32)
                base_job = runner_request("cap-blocker", SimpleNamespace(registration=runner_reg)).model_copy(update={
                    "accounted_vector": blocker_vec,
                    "request_vector": blocker_vec,
                    "hard_limits": blocker_vec,
                })
                base_job = base_job.model_copy(update={
                    "identity": base_job.identity.model_copy(update={"operation_id": "op-cap-blocker"}),
                })
                base_job = base_job.model_copy(update={"request_digest": resource_request_digest(base_job)})
                res_req = ReserveResourcesRequest(
                    operation_request_digest=delivery_digest("cap-blocker"),
                    expires_at_utc=datetime.now(UTC) + timedelta(minutes=10),
                    resources=base_job,
                )
                with UnitOfWork(hub.worker.control) as uow:
                    alloc = _reserve_group(uow, {"operation_id": "op-cap-blocker"}, cap_proj.command_id, res_req)
                blocker_res_id = alloc.identity.reservation_id

                with UnitOfWork(hub.api.normal) as uow:
                    wf_cap_wait = enqueue_delivery_advance(
                        uow, hub.client,
                        action="release.prepare_deployments",
                        delivery_id=dlv_cap,
                        release_id=rel_cap.release_id,
                        project_id=p_cap,
                        source_command_id=dlv_cap_cmd,
                        dedupe_key=f"g3-cap-wait-{dlv_cap}",
                    )
                cap_wait_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_cap_wait, runtime=ap_runtime)
                assert (cap_wait_out["state"], cap_wait_out["reason_code"]) == ("waiting_external", "waiting_host_capacity"), cap_wait_out

                jobs_before_release = _autopilot_rows(hub.api.control, p_cap, "release.prepare_deployments")
                released_receipt = ExecutorReceipt(
                    identity=base_job.identity,
                    request_digest=base_job.request_digest,
                    sequence=1,
                    state="closed_unstarted",
                    disk_reclaimed=True,
                )
                res_app = ResourceApplication(hub.worker.normal, hub.worker.control)
                dispatcher = ResourceDispatcher(
                    res_app, SimpleNamespace(registration=runner_reg), autopilot_client=hub.client,
                )
                reconciled = dispatcher.reconcile(blocker_res_id, receipt=released_receipt)
                assert reconciled.state == "released"

                jobs_after_release = _autopilot_rows(hub.api.control, p_cap, "release.prepare_deployments")
                new_cap_jobs = [j for j in jobs_after_release if j["workflow_id"] not in {x["workflow_id"] for x in jobs_before_release}]
                assert len(new_cap_jobs) == 1 and new_cap_jobs[0]["dedupe_key"].startswith("wake-env-"), new_cap_jobs
                woken_cap_out = run_autopilot_job(
                    hub.worker.normal, hub.worker.control, hub.client, new_cap_jobs[0]["workflow_id"], runtime=ap_runtime,
                )
                assert woken_cap_out["reason_code"] == "deployment_manual_approval_required", woken_cap_out

            _run_sub("wake_host_capacity_released_requeues_prepare_deployments", _sub_3_2_host_capacity_wake)

            # ==================================================================
            # 3.3 唤醒路径 2：节点无观测 -> waiting_external -> 节点上报新鲜观测 -> 同事务唤醒
            # ==================================================================
            def _sub_3_3_node_obs_wake() -> None:
                p_obs = "auto06-w-obs"
                obs_proj = create_project(
                    hub,
                    p_obs,
                    "AUTO-06 节点重连观测唤醒",
                    automation=ProjectAutomationSettings(
                        delivery_policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ),
                    ),
                )
                env_obs, t_obs, tok_obs = create_target_and_env(
                    hub, delivery_app, remote, p_obs, "obs-env", send_observation=False,
                )
                dlv_obs = "dlv-w-obs-" + uuid4().hex[:8]
                rel_obs = _seed_release(hub, p_obs, defn_trace, tag="obs-v1")
                with UnitOfWork(hub.api.normal) as uow:
                    dlv_obs_cmd = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_obs,
                        project_id=p_obs,
                        origin="release",
                        task_id=None,
                        source_id=rel_obs.repository_id,
                        source_revision_id=rel_obs.source_revision_id,
                        source_commit=rel_obs.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=obs_proj.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_obs],
                        release_id=rel_obs.release_id,
                    )
                    wf_obs_wait = enqueue_delivery_advance(
                        uow, hub.client,
                        action="release.prepare_deployments",
                        delivery_id=dlv_obs,
                        release_id=rel_obs.release_id,
                        project_id=p_obs,
                        source_command_id=dlv_obs_cmd,
                        dedupe_key=f"g3-obs-wait-{dlv_obs}",
                    )
                obs_wait_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_obs_wait, runtime=ap_runtime)
                assert obs_wait_out["state"] == "waiting_external", obs_wait_out

                obs_jobs_before = _autopilot_rows(hub.api.control, p_obs, "release.prepare_deployments")
                compose_release._observe_and_send(remote, tok_obs, t_obs, env_obs, EnvironmentState(environment_revision=0))
                obs_jobs_after = _autopilot_rows(hub.api.control, p_obs, "release.prepare_deployments")
                new_obs_jobs = [j for j in obs_jobs_after if j["workflow_id"] not in {x["workflow_id"] for x in obs_jobs_before}]
                assert len(new_obs_jobs) == 1 and new_obs_jobs[0]["dedupe_key"].startswith("wake-env-"), new_obs_jobs

            _run_sub("wake_node_observation_requeues_prepare_deployments", _sub_3_3_node_obs_wake)

            # ==================================================================
            # 3.4 唤醒路径 3：源码构建完成同事务唤醒 delivery.after_build
            # ==================================================================
            def _sub_3_4_source_build_wake() -> None:
                p_bld = "auto06-w-bld"
                create_project(hub, p_bld, "AUTO-06 源码构建完成唤醒")
                repo_dir = hub.directory / "g3-source-repo"
                export_sample(repo_dir, "static-site", "site")
                export_sample(repo_dir, "static-site/delivery")
                desc_path = repo_dir / "cloudhelm.project.json"
                desc_obj = json.loads(desc_path.read_text(encoding="utf-8"))
                desc_obj["acceptance"] = {"mode": "none"}
                desc_obj["preview"] = {"mode": "none"}
                desc_path.write_text(json.dumps(desc_obj, ensure_ascii=False), encoding="utf-8")
                init_git_repo(repo_dir)
                imp_bld = p6._import_local_git_repo(hub, p_bld, repo_dir, key="g3-bld-imp")
                srev_bld = imp_bld.source_revision_id

                dlv_src_res = releases_app.start_delivery(
                    hub.actor,
                    p_bld,
                    StartProjectDeliveryRequest(source_revision_id=srev_bld),
                    idempotency_key="g3-start-source-delivery",
                )
                dlv_src_id = dlv_src_res.delivery_id
                bld_op_id = dlv_src_res.build_operation_id
                assert bld_op_id is not None, dlv_src_res

                # 同时构造一条通过 handle_delivery_advance_source 走源码构建的交付，检验两条路径都能被构建完成同事务唤醒！
                dlv_adv_id = "dlv-adv-src-" + uuid4().hex[:8]
                with hub.api.control.connect() as db:
                    p_bld_rev = int(db.scalar(select(func.coalesce(func.max(project_deliveries.c.project_revision), 1)).where(
                        project_deliveries.c.project_id == p_bld,
                    )))
                    srev_commit = db.scalar(select(source_revisions.c.commit_sha).where(
                        source_revisions.c.source_revision_id == srev_bld,
                    ))
                assert srev_commit is not None
                with UnitOfWork(hub.api.normal) as uow:
                    dlv_adv_cmd = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_adv_id,
                        project_id=p_bld,
                        origin="source_revision",
                        task_id=None,
                        source_id=imp_bld.source_record.source.source_id,
                        source_revision_id=srev_bld,
                        source_commit=srev_commit,
                        target_branch="refs/heads/main",
                        project_revision=p_bld_rev,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=False, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[],
                        release_id=None,
                    )
                with UnitOfWork(hub.api.normal) as uow:
                    wf_adv = enqueue_delivery_advance(
                        uow, hub.client,
                        action="delivery.advance_source",
                        delivery_id=dlv_adv_id,
                        project_id=p_bld,
                        source_command_id=dlv_adv_cmd,
                        dedupe_key=f"g3-adv-src-{dlv_adv_id}",
                    )
                adv_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_adv, runtime=ap_runtime)
                assert adv_out["state"] == "waiting_external", adv_out

                with UnitOfWork(hub.worker.normal) as uow:
                    _, rec = read_build_intent(uow.connection, bld_op_id)
                    now_b = datetime.now(UTC)
                    h_a = "sha256:" + hashlib.sha256(f"g3-arch-{bld_op_id}".encode("utf-8")).hexdigest()
                    h_m = "sha256:" + hashlib.sha256(f"g3-man-{bld_op_id}".encode("utf-8")).hexdigest()
                    h_c = "sha256:" + hashlib.sha256(f"g3-cfg-{bld_op_id}".encode("utf-8")).hexdigest()
                    h_l = "sha256:" + hashlib.sha256(f"g3-lay-{bld_op_id}".encode("utf-8")).hexdigest()
                    sid = "oci-" + h_a.removeprefix("sha256:")
                    content = ArtifactContent(
                        storage_id=sid,
                        archive_digest=h_a,
                        archive_bytes=2048,
                        platform=rec.fixed_inputs.definition.platform,
                        manifest=OciDescriptor(media_type=OCI_MANIFEST, digest=h_m, size_bytes=256),
                        config=OciDescriptor(media_type=OCI_CONFIG, digest=h_c, size_bytes=256),
                        image_id=h_c,
                        layers=(OciDescriptor(media_type=OCI_LAYER, digest=h_l, size_bytes=512),),
                    )
                    art_rec = build_artifact_record("site", content)
                    register_verified_build_content(
                        uow,
                        bld_op_id,
                        _VerifiedBuildContent(
                            operation_id=bld_op_id,
                            build_input_digest=rec.build_input_digest,
                            artifacts=(art_rec,),
                            observed_at=now_b,
                            _proof=_CONTENT_PROOF,
                            contents=(content,),
                        ),
                    )
                    obs = BuildExecutionObservation(
                        observation_id="obs-" + uuid4().hex,
                        operation_id=bld_op_id,
                        request_digest=rec.request_digest,
                        build_input_digest=rec.build_input_digest,
                        executor_instance_id="g3-builder",
                        executor_generation=1,
                        closure="ended_reconciled",
                        exit_code=0,
                        artifacts=(
                            BuildExecutionArtifact(
                                role="site",
                                storage_id=sid,
                                manifest_digest=h_m,
                                config_digest=h_c,
                                loaded_image_id=h_c,
                                docker_identity_kind="oci_config",
                                platform=rec.fixed_inputs.definition.platform,
                            ),
                        ),
                        method_ref=EngineeringRef(
                            kind="method",
                            object_id="g3-bld-method",
                            revision="1",
                            authority="execution",
                            digest="sha256:" + hashlib.sha256(b"g3-bld-method").hexdigest(),
                            digest_algorithm="sha256",
                        ),
                        observed_at=now_b,
                    )
                    register_verified_build_observation(
                        uow, bld_op_id, _VerifiedBuildObservation(observation=obs, _proof=_EXECUTION_PROOF),
                    )
                    enq_count = settle_build_delivery_in_uow(uow, rec, state="succeeded", autopilot_client=hub.client)
                    assert enq_count >= 1, "构建完成未在同事务唤醒源码交付"

                after_bld_jobs = _autopilot_rows(hub.api.control, p_bld, "delivery.after_build")
                woken_dlv_ids = {j["subject_id"] for j in after_bld_jobs}
                assert dlv_src_id in woken_dlv_ids, after_bld_jobs
                assert dlv_adv_id in woken_dlv_ids, after_bld_jobs

            _run_sub("wake_source_build_settled_enqueues_delivery_after_build", _sub_3_4_source_build_wake)

            # ==================================================================
            # 3.5 & 3.6 & 3.7 运维与应急唤醒
            # ==================================================================
            p_ops = "auto06-w-ops"
            ops_proj = create_project(
                hub,
                p_ops,
                "AUTO-06 运维与应急唤醒",
                automation=ProjectAutomationSettings(
                    delivery_policy=DeliveryPolicy(
                        target_branch="main",
                        auto_deploy=True,
                        default_resources=DEFAULT_QUOTA,
                        monitoring="environment",
                        incident_actions=("investigate", "restart"),
                    ),
                ),
            )
            env_ops, t_ops, tok_ops = create_target_and_env(
                hub, delivery_app, remote, p_ops, "ops-env", emergency_enabled=True,
            )
            rel_ops = _seed_release(hub, p_ops, defn_trace, tag="ops-v1")
            plan_ops_id, op_ops_id, st_ops = p6._deploy_release(
                api, remote, p_ops, env_ops, t_ops, tok_ops, rel_ops.release_id, key="g3-ops-dep",
            )
            plan_ops_digest = api.get(f"/api/projects/{p_ops}/deployment-plans/{plan_ops_id}").json()["plan"]["digest"]
            rp = api.post(
                f"/api/projects/{p_ops}/environments/{env_ops}/probes",
                json=ProbeSettings(
                    probe_key="site-http",
                    source="external_http",
                    service="site",
                    port=8080,
                    path="/",
                    external_url="http://127.0.0.1:19201",
                    interval_seconds=30,
                    timeout_seconds=5,
                    failure_threshold=1,
                    recovery_seconds=30,
                ).model_dump(mode="json"),
                headers={"Idempotency-Key": "g3-ops-probe"},
            )
            assert rp.status_code == 201, rp.text

            st_ops_down = st_ops.model_copy(
                update={"services": {**st_ops.services, "site": st_ops.services["site"].model_copy(update={"state": "stopped"})}}
            )
            t0_ops = datetime.now(UTC) - timedelta(milliseconds=50)
            p6._sync_obs_at(remote, tok_ops, t_ops, env_ops, st_ops_down, t0_ops)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_ops, client=hub.client, now=t0_ops)
            with hub.api.control.connect() as db:
                inc_ops_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_ops))
            assert inc_ops_id is not None

            def _sub_3_5_restart_regressed_recovered() -> None:
                p6._sync_obs_at(remote, tok_ops, t_ops, env_ops, st_ops_down, datetime.now(UTC) - timedelta(milliseconds=50))
                rst_created = create_restart(
                    hub.api.normal,
                    hub.actor,
                    p_ops,
                    env_ops,
                    RestartRequest(
                        expected_environment_revision=st_ops.environment_revision,
                        services=("site",),
                        incident_id=inc_ops_id,
                    ),
                    idempotency_key="g3-ops-rst-exp",
                )
                rst = approve_restart(
                    hub.api.normal,
                    hub.actor,
                    p_ops,
                    env_ops,
                    rst_created.operation_id,
                    RestartApproval(plan_digest=rst_created.plan_digest),
                    idempotency_key="g3-ops-rst-exp-appr",
                )
                with UnitOfWork(admin) as uow:
                    now_db = uow.connection.scalar(select(func.clock_timestamp()))
                    uow.connection.execute(
                        insert(incident_remediation_states).values(
                            incident_id=inc_ops_id,
                            project_id=p_ops,
                            binding_id=env_ops,
                            status="waiting_action",
                            restart_count=1,
                            rollback_count=0,
                            repair_count=0,
                            rework_attempts_used=0,
                            rework_attempts_limit=2,
                            last_action_kind="restart",
                            pending_target_id=rst.operation_id,
                            summary_json={"attempts": []},
                            updated_at=now_db,
                        )
                    )
                    expired_plan = rst.plan.model_copy(update={"expires_at": now_db - timedelta(seconds=5)})
                    expired_digest = delivery_digest(expired_plan)
                    expired_rst = rst.model_copy(update={"plan": expired_plan, "plan_digest": expired_digest})
                    uow.connection.execute(
                        update(environment_restarts)
                        .where(environment_restarts.c.operation_id == rst.operation_id)
                        .values(
                            plan_digest=expired_digest,
                            value_json=expired_rst.model_dump(mode="json"),
                        )
                    )
                rem_jobs_before_rst = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                expired_permit = remote.restart_permit(
                    SecretStr(tok_ops),
                    RestartPermitRequest(
                        operation_id=rst.operation_id,
                        plan_digest=expired_digest,
                        mapping=p6._make_time_mapping(remote, tok_ops, t_ops),
                        actual_state_digest=expired_plan.state_digest,
                        container_digest="sha256:" + hashlib.sha256(b"g3-rst-c").hexdigest(),
                        before_digest="sha256:" + hashlib.sha256(b"g3-rst-b").hexdigest(),
                    ),
                )
                assert expired_permit.grant is None
                rem_jobs_after_rst = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                assert len(rem_jobs_after_rst) > len(rem_jobs_before_rst), "重启许可过期未同事务唤醒 incident.auto_remediate"

                with UnitOfWork(admin) as uow:
                    uow.connection.execute(
                        update(incident_remediation_states)
                        .where(incident_remediation_states.c.incident_id == inc_ops_id)
                        .values(status="waiting_observation", pending_todo_kind=None)
                    )
                with UnitOfWork(hub.worker.normal) as uow:
                    inc_obj = p6.read_object_incident(uow.connection, inc_ops_id)
                    rem_jobs_before_reg = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                    persist_incident(
                        uow.connection,
                        inc_obj.model_copy(update={"status": "investigating", "revision": inc_obj.revision + 1}),
                        "regressed",
                        client=hub.client,
                    )
                rem_jobs_after_reg = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                new_reg_jobs = [j for j in rem_jobs_after_reg if j["workflow_id"] not in {x["workflow_id"] for x in rem_jobs_before_reg}]
                assert len(new_reg_jobs) == 1 and "regressed" in new_reg_jobs[0]["dedupe_key"], new_reg_jobs

                with UnitOfWork(hub.worker.normal) as uow:
                    inc_cur = p6.read_object_incident(uow.connection, inc_ops_id)
                    persist_incident(
                        uow.connection,
                        inc_cur.model_copy(update={
                            "status": "resolved",
                            "revision": inc_cur.revision + 1,
                            "resolved_at": datetime.now(UTC),
                        }),
                        "resolved",
                        client=hub.client,
                    )
                with hub.api.control.connect() as db:
                    rem_row = db.execute(select(incident_remediation_states).where(
                        incident_remediation_states.c.incident_id == inc_ops_id,
                    )).mappings().one()
                assert rem_row["status"] == "recovered" and rem_row["stop_reason"] is None and rem_row["pending_todo_kind"] is None

            _run_sub("wake_restart_expired_monitoring_regressed_and_recovered", _sub_3_5_restart_regressed_recovered)

            def _sub_3_6_emergency_handback_wake() -> None:
                inc_emg_id = "inc-emg-wake-" + uuid4().hex[:8]
                now_e = datetime.now(UTC)
                with UnitOfWork(hub.worker.normal) as uow:
                    persist_incident(
                        uow.connection,
                        Incident(
                            incident_id=inc_emg_id,
                            project_id=p_ops,
                            binding_id=env_ops,
                            environment_id="ops-env",
                            group_key="site-emg",
                            source="container",
                            reason="stopped",
                            severity="critical",
                            impact="应急维护期间故障",
                            status="investigating",
                            opened_at=now_e,
                            updated_at=now_e,
                            first_failed_at=now_e,
                            affected_services=("site",),
                            confirmed_release_id=rel_ops.release_id,
                        ),
                        "opened",
                    )
                with UnitOfWork(admin) as uow:
                    uow.connection.execute(insert(incident_remediation_states).values(
                        incident_id=inc_emg_id,
                        project_id=p_ops,
                        binding_id=env_ops,
                        status="waiting_human",
                        stop_reason="emergency_maintenance_active",
                        pending_todo_kind="manual_intervention_required",
                        restart_count=0,
                        rollback_count=0,
                        repair_count=0,
                        rework_attempts_used=0,
                        rework_attempts_limit=2,
                        summary_json={"attempts": []},
                        updated_at=now_e,
                    ))

                dlv_emg = "dlv-emg-wake-" + uuid4().hex[:8]
                rel_emg = _seed_release(hub, p_ops, defn_trace, tag="ops-v2-emg", repo_id=rel_ops.repository_id)
                with UnitOfWork(hub.api.normal) as uow:
                    dlv_emg_cmd = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_emg,
                        project_id=p_ops,
                        origin="release",
                        task_id=None,
                        source_id=rel_emg.repository_id,
                        source_revision_id=rel_emg.source_revision_id,
                        source_commit=rel_emg.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=ops_proj.project.revision,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_ops],
                        release_id=rel_emg.release_id,
                    )

                maint_id = "maint-wake-" + uuid4().hex[:8]
                recovery_op_id = "emg-op-" + uuid4().hex[:8]
                now_emg = datetime.now(UTC)
                emg_after_state = st_ops
                emg_gate = MaintenanceGate(
                    maintenance_id=maint_id,
                    installation_id=t_ops.installation_id,
                    executor_instance=t_ops.executor_instance,
                    profile_id="emg-prof-g3",
                    profile_revision=1,
                    local_admin_identity="local-admin",
                    resource_scope=(env_ops, t_ops.installation_id),
                    original_operation_id=op_ops_id,
                    recovery_operation_id=recovery_op_id,
                )
                emg_plan = RecoveryPlan(
                    action="controlled_restart",
                    service="site",
                    maintenance_id=maint_id,
                    binding_id=env_ops,
                    original_operation_id=op_ops_id,
                    original_plan_digest=plan_ops_digest,
                    recovery_operation_id=recovery_op_id,
                    before=st_ops,
                    expires_at=now_emg + timedelta(minutes=15),
                )
                emg_report = EmergencyReport(
                    gate=emg_gate,
                    target_id=t_ops.target_id,
                    generation=t_ops.generation,
                    original_plan_digest=plan_ops_digest,
                    original_status="succeeded",
                    plan=emg_plan,
                    plan_digest=delivery_digest(emg_plan),
                    outcome="succeeded",
                    state=emg_after_state,
                    observed_at=now_emg,
                )
                remote.emergency_report(SecretStr(tok_ops), emg_report)
                appr_emg = api.post(
                    f"/api/projects/{p_ops}/emergency-maintenance/{maint_id}/approvals",
                    json=ApproveEmergencyHandback(
                        recovery_result_digest=delivery_digest(emg_report),
                        resource_scope=emg_gate.resource_scope,
                    ).model_dump(mode="json"),
                    headers={"Idempotency-Key": f"g3-emg-approve-{maint_id}"},
                )
                assert appr_emg.status_code == 200, appr_emg.text

                with UnitOfWork(hub.api.normal) as uow:
                    wf_emg_blocked = enqueue_delivery_advance(
                        uow, hub.client,
                        action="release.prepare_deployments",
                        delivery_id=dlv_emg,
                        release_id=rel_emg.release_id,
                        project_id=p_ops,
                        source_command_id=dlv_emg_cmd,
                        dedupe_key=f"g3-emg-blocked-{dlv_emg}",
                    )
                emg_blocked_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_emg_blocked, runtime=ap_runtime)
                assert emg_blocked_out["state"] == "waiting_external", emg_blocked_out

                prep_before_emg = _autopilot_rows(hub.api.control, p_ops, "release.prepare_deployments")
                rem_before_emg = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                decision = remote.emergency_decision(SecretStr(tok_ops), maint_id)
                assert decision is not None
                handback = MaintenanceHandback(
                    **decision.model_dump(exclude={"environment_revision"}),
                    local_admin_confirmation_ref=EngineeringRef(
                        kind="approval",
                        object_id="local-" + maint_id,
                        revision="1",
                        authority=emg_gate.local_admin_identity,
                        digest=decision.recovery_result_digest,
                        digest_algorithm="sha256",
                    ),
                )
                remote.emergency_receipt(
                    SecretStr(tok_ops),
                    EmergencyReceipt(
                        handback=handback,
                        environment_revision=decision.environment_revision,
                        unlocked_at=datetime.now(UTC) + timedelta(seconds=1),
                    ),
                )
                prep_after_emg = _autopilot_rows(hub.api.control, p_ops, "release.prepare_deployments")
                rem_after_emg = _autopilot_rows(hub.api.control, p_ops, "incident.auto_remediate")
                new_prep_emg = [j for j in prep_after_emg if j["workflow_id"] not in {x["workflow_id"] for x in prep_before_emg}]
                new_rem_emg = [j for j in rem_after_emg if j["workflow_id"] not in {x["workflow_id"] for x in rem_before_emg}]
                assert len(new_prep_emg) == 1 and new_prep_emg[0]["dedupe_key"].startswith("wake-env-"), new_prep_emg
                assert len(new_rem_emg) == 1 and new_rem_emg[0]["subject_id"] == inc_emg_id, new_rem_emg

            _run_sub("wake_emergency_handback_unlocked_wakes_delivery_and_incident", _sub_3_6_emergency_handback_wake)

        return {
            "group": "group3_auto06_waking",
            "ok": not sub_failures,
            "checks_passed": checks,
            "checks_failed": sub_failures,
            "trace_delivery_id": trace_delivery_id,
        }
    finally:
        admin.dispose()
