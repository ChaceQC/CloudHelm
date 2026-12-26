"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.5 auto-investigation and one-click incident actions."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
import importlib
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.records import read_fact_source, read_registered_reference
from modules.collaboration.reference_inputs import ReferenceTaskApplication, _archive, _ref
from modules.collaboration.tables import tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.delivery import release_validation
from modules.delivery.autopilot_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication, execute_delivery
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_recipe import delivery_digest, runtime_verification_digest, variant_digest
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.delivery.workflows import register_build_workflows
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.workflows import register_merge_workflows
from modules.operations import targets as ops_targets
from modules.operations.autopilot_handlers import register_operations_autopilot_handlers
from modules.operations.incident_store import current_policy
from modules.operations.sampling import external_job, record_external
from modules.operations.tables import incidents, notification_outbox
from modules.operations.workflows import register_operations_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from modules.projects.source_commands import SourceImportApplication
from modules.projects.source_tables import project_git_sources
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p0.engineering_contracts import EvidenceRecord
from packages.contracts.p0.permit_contracts import TimeMapping
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import (
    EnvironmentState, ObservedService, TargetObservation, TargetRegistration,
)
from packages.contracts.p1.deployment_readiness import DeploymentCheck
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest, CreateReleaseRequest,
)
from packages.contracts.p1.environment_secrets import CreateEnvironmentSecretRequest
from scripts.p6_autopilot_release_check import _ensure_delivery_secret_key
from packages.contracts.p1.identity_requests import (
    CreateProjectApiRequest, CreateUserRequest, GrantProjectRoleRequest, IssueSessionRequest,
)
from packages.contracts.p1.migration_chain import REFERENCE_HEAD
from packages.contracts.p1.probe_records import ProbeReport, ProbeResult
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.remote_delivery import RemoteHello, RemoteObservationRequest, RemotePoll
from packages.contracts.p1.restart import RestartPermitRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_facts import EvidenceMetadata
from packages.contracts.p1.workspace_git import RegisteredGitSource
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module
from scripts.p6_autopilot_completion_check import (
    FastDevRouter, _extract_round_state, _fast_build, _fast_final_verification, _sse_tool_call, _wait_until,
)
from scripts.p6_autopilot_release_check import _fast_validate_release

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")
SECRET_REFS = {
    "POSTGRES_PASSWORD": "secret://notes/postgres_password@v1",
    "DATABASE_URL": "secret://notes/database_url@v1",
}


class OperationsRouter(FastDevRouter):
    """Handles both developer runs and read-only operator investigation runs."""

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        if "incident_diagnosis" in tool_names or "workspace_submit_candidate" not in tool_names:
            ctx, _ = _extract_round_state(body["messages"])
            goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
            if "调查故障" in goal:
                return _sse_tool_call(model, self._next_id("operator"), "final_result", {
                    "evidence": "机外探测返回 HTTP 503，节点观测显示后端容器异常停止，数据库与前端保持运行。",
                    "inferences": "后端进程意外退出导致入口 503，镜像与数据库版本未发生漂移。",
                    "unknowns": "尚未确认具体退出触发点，需重启后持续观察恢复窗口。",
                    "suggestions": "核实最近容器退出日志后，可直接一键批准按原镜像重启后端。",
                    "requested_action": "request_restart",
                })
        return super().respond(request)


def _create_member_session(fixture, *, user_id: str, name: str) -> str:
    engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        maintenance = IdentityMaintenance(engine)
        maintenance.create_user(CreateUserRequest(user_id=user_id, display_name=name))
        token_file = fixture.runtime_dir / f"{user_id}-session"
        maintenance.issue_session(IssueSessionRequest(user_id=user_id, credential_file=str(token_file)))
        return token_file.read_text(encoding="utf-8").strip()
    finally:
        engine.dispose()


def _seed_live_environment(hub, api_merges, release_task_id: str, project_id: str):
    """Create a real Release, Binding, Config, Plan, Approval, Remote credential, and reconciled Observation."""
    q = api_merges.for_task(hub.actor, release_task_id)
    entry = q.entries[0]
    report_id = q.selected_report_id
    with UnitOfWork(hub.api.control) as uow:
        t_row = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == release_task_id)).mappings().one()
        from modules.integration.validity import verification_view
        view = verification_view(uow.connection, t_row, report_id)
        _, build = read_build_intent(uow.connection, view.report.build_operation_id)
        bview = build_view(uow.connection, build)
        artifacts = tuple(sorted(bview.content.artifacts, key=lambda item: item.role))

    ver_cfg = ComposeEnvironmentConfig(
        config_revision_id="cfg-ver-" + uuid4().hex[:10],
        parameters={"NGINX_WORKER_PROCESSES": "1"},
        secret_refs=SECRET_REFS,
    )
    runtime_digest = runtime_verification_digest(build, artifacts, ver_cfg)
    with UnitOfWork(hub.api.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        archive = authorize_current(uow, hub.actor, resource, "fact.archive")
        proof = read_registered_reference(uow.connection, project_id, view.evidence_ref)
        rt_evidence = EvidenceRecord(
            evidence_id="rt-ev-" + uuid4().hex[:12],
            subject_ref=view.report.evidence.subject_ref,
            input_set_ref=view.report.evidence.input_set_ref,
            method_ref=view.report.evidence.method_ref,
            environment_ref=view.report.evidence.environment_ref,
            result="passed",
            observed_at=datetime.now(UTC),
            support_scope=view.report.evidence.support_scope,
        )
        rt_meta = EvidenceMetadata(
            evidence=rt_evidence, role="verification",
            check_ids=("artifact_runtime",),
            acceptance_assets_ref=view.report.acceptance_assets_ref,
            fact_digest=runtime_digest,
        )
        rt_ref = _ref("evidence", rt_evidence.evidence_id, "p1-runtime-r1", "integration", rt_meta)
        _archive(uow, project_id, proof.source_id, rt_ref, rt_meta, rt_evidence.evidence_id, archive)

    delivery = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=None)
    rel_res = delivery.command(hub.actor, project_id, CreateReleaseRequest(
        build_operation_id=build.operation_id,
        variant_digest=variant_digest(build),
        verification_refs=(view.evidence_ref, rt_ref),
        verification_configuration=ver_cfg,
    ), idempotency_key="p6-15-release")
    assert rel_res.status_code == 201, rel_res.body.code
    release_id = rel_res.body.object_id

    target = TargetRegistration(
        target_id="target-p6-15",
        installation_id="install-p6-15",
        physical_host_id="host-p6-15",
        executor_instance="remote-exec-1",
        generation=1,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=(
            "artifact_prepare", "runtime_input_check", "database_migrate",
            "service_update", "health_verify", "approved_compensation",
        ),
        capacity=ResourceVector(memory_mib=4096, cpu_millicores=4000, disk_bytes=20 * 1024**3, pids=2048),
    )
    hub.register_target_hosts(target)
    with UnitOfWork(hub.api.normal) as uow:
        register_target(
            uow, project_id,
            collect_target_registration(SimpleNamespace(read_registration=lambda: target)),
            allow_api_bootstrap=True,
        )
    env_res = delivery.command(hub.actor, project_id, CreateEnvironmentRequest(
        environment_id="prod", target_id=target.target_id, installation_id=target.installation_id,
    ), idempotency_key="p6-15-env")
    assert env_res.status_code == 201, env_res.body.code
    binding_id = env_res.body.object_id

    _ensure_delivery_secret_key()
    pw_sec = delivery.create_secret(
        hub.actor, project_id, binding_id,
        CreateEnvironmentSecretRequest(name="POSTGRES_PASSWORD", kind="env", value=SecretStr("owner-secret-prod")),
    )
    url_sec = delivery.create_secret(
        hub.actor, project_id, binding_id,
        CreateEnvironmentSecretRequest(
            name="DATABASE_URL", kind="env",
            value=SecretStr("postgresql+psycopg://reference_app:app-secret-prod@postgres:5432/reference_notes"),
        ),
    )
    hub_secret_refs = {"POSTGRES_PASSWORD": pw_sec.secret_ref, "DATABASE_URL": url_sec.secret_ref}

    cfg_id = "cfg-prod-" + uuid4().hex[:8]
    cfg_res = delivery.command(hub.actor, project_id, CreateEnvironmentConfigRequest(
        expected_config_revision=0,
        release_id=release_id,
        configuration=ComposeEnvironmentConfig(
            config_revision_id=cfg_id, parameters={"NGINX_WORKER_PROCESSES": "1"}, secret_refs=hub_secret_refs,
        ),
        resources=target.capacity,
    ), idempotency_key="p6-15-cfg", target_id=binding_id)
    assert cfg_res.status_code == 201, cfg_res.body.code

    remote_token = "chra1_" + ("A" * 43)
    with UnitOfWork(hub.api.normal) as uow:
        enroll_remote(
            uow, credential_id="cred-p6-15", project_id=project_id,
            target_id=target.target_id, installation_id=target.installation_id,
            token=SecretStr(remote_token), expires_at=datetime.now(UTC) + timedelta(hours=2),
            allow_api_bootstrap=True,
        )
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    now = datetime.now(UTC)
    empty_state = EnvironmentState(environment_revision=0)
    obs0 = TargetObservation(
        observation_id="obs-init-" + uuid4().hex[:10],
        binding_id=binding_id, target_id=target.target_id, installation_id=target.installation_id,
        executor_instance=target.executor_instance, generation=target.generation,
        reconciled=True, state=empty_state, observed_at=now,
    )
    remote.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs0))

    plan_res = delivery.command(hub.actor, project_id, CreateDeploymentPlanRequest(
        release_id=release_id, config_revision_id=cfg_id,
        expected_environment_revision=0, expected_state_digest=delivery_digest(empty_state),
        start_before=now + timedelta(hours=2),
    ), idempotency_key="p6-15-plan", target_id=binding_id)
    assert plan_res.status_code == 201, plan_res.body.code
    plan_id = plan_res.body.object_id
    plan_obj = delivery.query(hub.actor, project_id, "plan", plan_id)

    with UnitOfWork(hub.api.normal) as uow:
        appr_res = execute_delivery(
            uow, hub.actor, project_id,
            ApproveDeploymentPlanRequest(plan_digest=plan_obj.digest, expires_at=now + timedelta(hours=1)),
            idempotency_key="p6-15-approve", target_id=plan_id,
            enqueue_deployment=lambda *args, **kwargs: None,
            delivery_checks=(DeploymentCheck(kind="archive", code="archive_ready", passed=True, detail="fast check"),),
        )
    assert appr_res.status_code in (200, 201), appr_res.body.code
    op_id = appr_res.body.operation_id

    # Mark deployment complete at revision 1 and report live running services.
    with UnitOfWork(hub.worker.normal) as uow:
        uow.connection.execute(insert(environment_revisions).values(
            binding_id=binding_id, environment_revision=1, plan_id=plan_id, operation_id=op_id,
        ))
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == binding_id,
        ).values(environment_revision=1, release_id=release_id, config_revision_id=cfg_id, active_operation_id=None))

    def _make_services(backend_state: str) -> dict[str, ObservedService]:
        return {
            art.role: ObservedService(
                manifest_digest=art.manifest_digest, config_digest=art.config_digest,
                loaded_image_id=art.config_digest, docker_identity_kind="oci_config",
                state=backend_state if art.role == "backend" else "running",
                release_id=release_id, config_revision_id=cfg_id, operation_id=op_id,
            )
            for art in artifacts
        }

    def report_live(backend_state: str = "running") -> TargetObservation:
        obs_time = datetime.now(UTC)
        state = EnvironmentState(
            environment_revision=1,
            release_id=release_id if backend_state == "running" else None,
            config_revision_id=cfg_id if backend_state == "running" else None,
            services=_make_services(backend_state),
            database_revision=REFERENCE_HEAD,
        )
        obs = TargetObservation(
            observation_id="obs-" + uuid4().hex[:12],
            binding_id=binding_id, target_id=target.target_id, installation_id=target.installation_id,
            executor_instance=target.executor_instance, generation=target.generation,
            reconciled=True, state=state, observed_at=obs_time,
        )
        remote.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs))
        return obs

    first_obs = report_live("running")
    return SimpleNamespace(
        release_id=release_id, binding_id=binding_id, config_id=cfg_id,
        target=target, remote=remote, remote_token=remote_token,
        report_live=report_live, first_obs=first_obs, source_commit=build.fixed_inputs.candidate.candidate_commit,
    )


def _seed_delivered_notice(engine, binding_id: str, incident_id: str) -> None:
    _ = binding_id
    with UnitOfWork(engine) as uow:
        now = datetime.now(UTC)
        uow.connection.execute(update(notification_outbox).where(
            notification_outbox.c.incident_id == incident_id,
            notification_outbox.c.change == "opened",
        ).values(status="delivered", attempts=1, delivered_at=now, next_attempt_at=None))


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    with services(fixture, owner_session_id) as hub:
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
        projects_app = ProjectApplication(hub.api.normal)
        created_project = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="故障自动调查与一键处置验证"),
            idempotency_key="p6-15-project",
        )
        assert created_project.status_code == 201, created_project.body.code
        project_rev = created_project.body.project.revision

        # Create non-owner members: one developer (no deployment.approve) and one deployment_approver.
        dev_token = _create_member_session(fixture, user_id="dev_u", name="开发者")
        approver_token = _create_member_session(fixture, user_id="approver_u", name="部署审批人")
        with UnitOfWork(hub.api.control) as uow:
            pview = get_project(uow, hub.actor, PROJECT)
        g1 = projects_app.grant_role(hub.actor, PROJECT, GrantProjectRoleRequest(
            expected_project_revision=pview.revision,
            expected_permission_revision=pview.permission_revision,
            user_id="dev_u", role="developer", actions=("resource.read", "task.command"),
        ), idempotency_key="p6-15-grant-dev")
        assert g1.status_code == 200, g1.body.code
        g2 = projects_app.grant_role(hub.actor, PROJECT, GrantProjectRoleRequest(
            expected_project_revision=g1.body.project.revision,
            expected_permission_revision=g1.body.project.permission_revision,
            user_id="approver_u", role="deployment_approver",
            actions=("resource.read", "incident.respond", "deployment.approve"),
        ), idempotency_key="p6-15-grant-approver")
        assert g2.status_code == 200, g2.body.code
        project_rev = g2.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-15-import",
        )
        assert accepted.status_code == 202, accepted.body.code
        worker_imports = SourceImportApplication(hub.worker.normal, hub.worker.control)
        with closing(ReferenceSourceImporter(
            hub.directory / "git", ROOT, worker_imports.resolve_import_operation,
        )) as importer:
            importer.import_reference(accepted.body.operation_id)
            worker_imports.finish_import(accepted.body.operation_id, importer)
        project_rev = accepted.body.project_revision

        model_cfg = UpsertModelConfigRequest(
            config_id="p6-15-model", display_name="离线运维与开发模型",
            api_protocol="openai_chat_completions", auth_mode="none",
            base_url="https://offline.invalid/v1", default_model_name="offline-ops",
            set_as_default=True,
            models=({
                "model_id": "offline-ops",
                "pricing": {
                    "basis": "custom", "currency": "USD", "token_unit": 1000,
                    "short": {"input_rate": "0.001", "output_rate": "0.001"},
                },
            },),
        )
        m_status, m_result = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
            hub.actor, model_cfg, project_id=PROJECT, idempotency_key="p6-15-model",
        )
        assert m_status == 201, m_result.code

        router = OperationsRouter()
        transport = httpx.MockTransport(router.respond)

        temp_reg = TemporaryRegistry(hub.directory)
        temp_reg.storage.observe = lambda: None
        preview_installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
        api_merges = MergeQueueApplication(
            hub.api.normal, hub.api.control,
            enqueue_operation=engineering_enqueuer(hub.client, "integration"), client=hub.client,
        )
        api_agents = TaskAgentApplication(
            hub.api.normal, hub.api.control, hub.client,
            engineering_registration=temp_reg.registration, preview_installation=preview_installation,
        )
        app = importlib.import_module("services.hub-api.app").create_app()
        app.state.runtime = SimpleNamespace(
            pools=hub.api, client=hub.client, projects=projects_app, tasks=hub.tasks,
            sources=imports, merges=api_merges, agents=api_agents,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-15-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)

        def _hdr(token: str, key: str | None = None) -> dict[str, str]:
            out = {"Authorization": f"Bearer {token}", "X-CloudHelm-Api-Schema": "p1-hub-api-r31"}
            if key:
                out["Idempotency-Key"] = key
            return out

        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        engineering = eng_runtime_module.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, temp_reg, client=hub.client,
            preview_installation=preview_installation,
        )
        engineering._development.registered_readers = lambda binding: ()
        worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=engineering)
        worker_agents = AgentRuntimeApplication(
            hub.worker.normal, hub.client, control_engine=hub.worker.control,
            source_loader=engineering.load_source_context,
            handoff_loader=engineering.load_handoff_context,
            workspace_reader=engineering.read_workspace_code,
            workspace_editor=engineering.read_workspace_code,
            stage_workspace_content=engineering.stage_mutation_content,
            development_application=engineering.development,
            environment_log_reader=engineering._development.read_logs,
            build_definition_loader=engineering.build_definition,
            build_result_reader=engineering.read_build_result,
            workspace_check_runner=engineering._development.run_check,
            workspace_sandbox_runner=engineering._development.run_sandbox_tool,
            candidate_reader=engineering.read_candidate_code,
            engineering_registration=temp_reg.registration,
            preview_installation=preview_installation,
        )

        clear_autopilot_handlers()
        try:
            with (
                patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport)),
                patch.object(final_verification, "run_final_verification", side_effect=_fast_final_verification),
                patch.object(release_validation, "validate_release", side_effect=_fast_validate_release),
                patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
                patch.object(eng_runtime_module.registry_module, "EngineeringRegistry", lambda reg: temp_reg),
            ):
                DBOS(config=DBOSConfig(
                    name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
                    executor_id=f"cloudhelm-hub-{fixture.baseline.installation_id}",
                    system_database_engine=system_engine, dbos_system_schema=DBOS_SCHEMA,
                    run_migrations=False, serializer=DBOSPortableJSONSerializer(),
                    use_listen_notify=True, max_executor_threads=4, sys_db_polling_concurrency=1,
                    enable_otlp=False, enable_patching=False,
                    log_level="CRITICAL", console_log_level="CRITICAL",
                ))
                check_op = partial(check_execution.execute_check, engineering)
                build_op = partial(_fast_build, engineering)
                register_task_workflows(worker_tasks)
                register_workspace_workflows(engineering.workspace_operation)
                register_build_workflows(build_op, check_op)
                register_agent_workflows(worker_agents)
                register_merge_workflows(engineering.merge_operation, check_op, lambda op: {})
                register_operations_workflows(hub.worker.normal, client=hub.client)
                register_development_autopilot_handlers()
                register_integration_autopilot_handlers()
                register_operations_autopilot_handlers()
                register_autopilot_workflows(AutopilotRuntime(
                    engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client,
                    tasks=worker_tasks, engineering=engineering, agent_runtime=worker_agents,
                ))
                DBOS.listen_queues(QUEUES)
                DBOS.launch()
                for q in QUEUES:
                    DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

                # Bootstrap one real completed task so we have a genuine build + release + commit in Git.
                boot = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-15-boot"),
                    json={"expected_project_revision": project_rev, "title": "初始上线版本", "goal": "生成初始可上线版本"},
                )
                assert boot.status_code == 201, boot.text
                boot_tid = boot.json()["task"]["task_id"]
                _wait_until(lambda: hub.tasks.query(hub.actor, boot_tid).state == "completed", label="boot_completed")

                live = _seed_live_environment(hub, api_merges, boot_tid, PROJECT)
                # 初始版本由上面的环境准备步骤创建。后续修复任务由 Worker 自行验证并打包。
                register_delivery_autopilot_handlers()

                # Save notification policy + external_http probe policy.
                with patch.dict(os.environ, {"CLOUDHELM_NOTES_PROBE_BINDING_ID": live.binding_id}):
                    np = http.post(
                        f"/api/projects/{PROJECT}/environments/{live.binding_id}/notification-policy",
                        headers=_hdr(owner_token, "p6-15-notif-pol"),
                        json={
                            "recipient_id": "owner", "backup_id": "approver_u",
                            "delivery_seconds": 60, "ack_seconds": 300,
                            "retry_seconds": 60, "cooldown_seconds": 0,
                        },
                    )
                    assert np.status_code == 201, np.text
                    pp = http.post(
                        f"/api/projects/{PROJECT}/environments/{live.binding_id}/probes",
                        headers=_hdr(owner_token, "p6-15-ext-probe"),
                        json={
                            "source": "external_http", "check": "health",
                            "interval_seconds": 60, "timeout_seconds": 3,
                            "failure_threshold": 1, "recovery_seconds": 60,
                        },
                    )
                    assert pp.status_code == 201, pp.text

                    # 1. Simulate external HTTP 503 -> incident opened -> auto read-only operator investigation!
                    live.report_live("stopped")
                    with UnitOfWork(hub.worker.normal) as uow:
                        job = external_job(uow.connection, live.binding_id, datetime.now(UTC))
                        assert job is not None
                        rep = ProbeReport(
                            job=job, observed_at=datetime.now(UTC),
                            result=ProbeResult(passed=False, reason="http_status", status_code=503, duration_ms=12),
                        )
                        record_external(uow.connection, rep, client=hub.client)

                    inc_list = http.get(f"/api/projects/{PROJECT}/incidents", headers=_hdr(owner_token))
                    assert inc_list.status_code == 200 and len(inc_list.json()["items"]) == 1
                    inc1 = inc_list.json()["items"][0]
                    inc1_id = inc1["incident_id"]

                    def _wait_inv1():
                        r = http.get(f"/api/projects/{PROJECT}/incidents/{inc1_id}/investigation",
                                     headers=_hdr(owner_token)).json()
                        return r if r.get("run_state") == "succeeded" else None

                    def _inv1_debug():
                        inv = http.get(f"/api/projects/{PROJECT}/incidents/{inc1_id}/investigation",
                                       headers=_hdr(owner_token)).json()
                        with UnitOfWork(hub.api.control) as duow:
                            jobs = [dict(r) for r in duow.connection.execute(select(
                                autopilot_jobs.c.action, autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
                            ).where(autopilot_jobs.c.subject_id == inc1_id)).mappings().all()]
                        return json.dumps({"inv": inv, "jobs": jobs}, ensure_ascii=False)

                    inv1 = _wait_until(_wait_inv1, timeout=45.0, label="auto_operator_investigation", on_timeout=_inv1_debug)
                    assert inv1["run"]["incident_id"] == inc1_id and "task_id" not in inv1
                    assert inv1["reason_code"] == "agent_diagnosis_ready"
                    assert inv1["agent_requested_action"] == "request_restart"
                    assert "一键批准" in (inv1["agent_summary"] or "")

                    # 3. Test one-click quick-approve restart (permission check + auto-claim + auto-ack + Remote permit!).
                    _seed_delivered_notice(hub.worker.normal, live.binding_id, inc1_id)
                    # Developer lacks deployment.approve -> 403
                    denied = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc1_id}/restarts/quick-approve",
                        headers=_hdr(dev_token, "p6-15-restart-denied"), json={},
                    )
                    assert denied.status_code == 403, denied.text

                    # deployment_approver (with incident.respond + deployment.approve, NO incident.approve!) succeeds!
                    qa_resp = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc1_id}/restarts/quick-approve",
                        headers=_hdr(approver_token, "p6-15-restart-ok"), json={},
                    )
                    assert qa_resp.status_code == 201, qa_resp.text
                    qa_replay = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc1_id}/restarts/quick-approve",
                        headers=_hdr(approver_token, "p6-15-restart-ok"), json={},
                    )
                    assert qa_replay.status_code == 201 and qa_replay.json() == qa_resp.json()
                    restart_op = qa_resp.json()
                    assert restart_op["status"] == "approved" and restart_op["approved_by"] == "approver_u"

                    # Verify incident was auto-claimed and delivered notification was auto-acknowledged.
                    inc1_detail = http.get(f"/api/projects/{PROJECT}/incidents/{inc1_id}", headers=_hdr(owner_token)).json()
                    assert inc1_detail["incident"]["owner_id"] == "approver_u"
                    assert any(n["acknowledged_by"] == "approver_u" for n in inc1_detail["notifications"])
                    assert restart_op["plan"]["incident_revision"] == inc1_detail["incident"]["revision"]

                    # Verify Remote Agent poll + permit issuance validates deployment.approve + session cleanly!
                    poll = live.remote.poll(SecretStr(live.remote_token), RemotePoll(
                        executor_instance=live.target.executor_instance, generation=live.target.generation,
                    ))
                    assert poll.status == "ready" and poll.code == "restart_backend"
                    assert poll.restart.operation_id == restart_op["operation_id"]
                    channel = SimpleNamespace(
                        sample=lambda hello: live.remote.sample(SecretStr(live.remote_token), hello),
                    )
                    mapping = ExecutorClock().sample(channel, live.target.executor_instance, live.target.generation)
                    permit = live.remote.restart_permit(SecretStr(live.remote_token), RestartPermitRequest(
                        operation_id=restart_op["operation_id"], plan_digest=restart_op["plan_digest"],
                        mapping=mapping, actual_state_digest=restart_op["plan"]["state_digest"],
                        container_digest=delivery_digest("container-1"), before_digest=delivery_digest("before-1"),
                    ))
                    assert permit.grant is not None and permit.grant.grant_id.startswith("grant-")

                    # 2. Disable auto-investigation budget (0) -> next incident skips operator Agent cleanly!
                    with UnitOfWork(hub.api.control) as uow:
                        cur_proj = get_project(uow, hub.actor, PROJECT)
                    upd = projects_app.update_automation(hub.actor, PROJECT, UpdateProjectAutomationRequest(
                        expected_project_revision=cur_proj.revision,
                        automation=ProjectAutomationSettings(
                            default_budget_amount=cur_proj.automation.default_budget_amount,
                            default_budget_currency=cur_proj.automation.default_budget_currency,
                            default_collaboration_mode="single",
                            max_auto_continue_rounds=cur_proj.automation.max_auto_continue_rounds,
                            max_auto_rework_attempts=cur_proj.automation.max_auto_rework_attempts,
                            incident_investigation_budget_amount="0",
                            default_deployment_binding_ids=cur_proj.automation.default_deployment_binding_ids,
                        ),
                    ), idempotency_key="p6-15-disable-inv")
                    assert upd.status_code == 200, upd.body.code

                    # Mark restart finished and backend running again so repair live_source sees a healthy live deployment.
                    with UnitOfWork(hub.worker.normal) as uow:
                        from modules.operations.restart_tables import incident_restarts
                        uow.connection.execute(update(incident_restarts).where(
                            incident_restarts.c.operation_id == restart_op["operation_id"],
                        ).values(status="succeeded", finished_at=datetime.now(UTC)))
                    live.report_live("running")

                    # Trigger a second incident (timeout) -> must skip auto-investigation because budget == 0.
                    with UnitOfWork(hub.worker.normal) as uow:
                        # Update probe sequence by saving a new probe policy (check=ready) to get fresh sequence=1.
                        pass
                    pp2 = http.post(
                        f"/api/projects/{PROJECT}/environments/{live.binding_id}/probes",
                        headers=_hdr(owner_token, "p6-15-ext-probe-2"),
                        json={
                            "source": "external_http", "check": "ready",
                            "interval_seconds": 60, "timeout_seconds": 3,
                            "failure_threshold": 1, "recovery_seconds": 60,
                        },
                    )
                    assert pp2.status_code == 201, pp2.text
                    with UnitOfWork(hub.worker.normal) as uow:
                        job2 = external_job(uow.connection, live.binding_id, datetime.now(UTC))
                        rep2 = ProbeReport(
                            job=job2, observed_at=datetime.now(UTC),
                            result=ProbeResult(passed=False, reason="timeout", status_code=None, duration_ms=3000),
                        )
                        record_external(uow.connection, rep2, client=hub.client)

                    inc_items = http.get(f"/api/projects/{PROJECT}/incidents", headers=_hdr(owner_token)).json()["items"]
                    inc2 = next(i for i in inc_items if i["incident_id"] != inc1_id)
                    inc2_id = inc2["incident_id"]
                    waiting_job = _wait_until(
                        lambda: _latest_incident_job(hub.api.control, inc2_id),
                        label="disabled_auto_investigation_waiting_user",
                    )
                    assert (waiting_job["state"], waiting_job["reason_code"]) == (
                        "waiting_user", "incident_auto_investigation_disabled",
                    )
                    inv2 = http.get(f"/api/projects/{PROJECT}/incidents/{inc2_id}/investigation",
                                    headers=_hdr(owner_token)).json()
                    assert inv2["run"] is None

                    # 4. One-click quick-start repair -> auto-claim + auto-ack + maintenance branch + active task -> autopilot dev!
                    _seed_delivered_notice(hub.worker.normal, live.binding_id, inc2_id)
                    from modules.operations.incidents import _change
                    from packages.contracts.p1.incidents import Incident

                    with UnitOfWork(hub.worker.normal) as uow:
                        incident = Incident.model_validate(uow.connection.scalar(select(incidents.c.value_json).where(
                            incidents.c.incident_id == inc2_id,
                        )))
                        _change(uow.connection, incident, datetime.now(UTC), "observing")
                    for role, token in (("developer", dev_token), ("deployment_approver", approver_token),
                                        ("project_owner", owner_token)):
                        inbox = http.get(f"/api/projects/{PROJECT}/inbox", headers=_hdr(token))
                        assert inbox.status_code == 200, (role, inbox.status_code)
                        action = next(i for i in inbox.json()["incident_actions"] if i["incident_id"] == inc2_id)
                        assert action["status"] == "observing" and not action["can_quick_restart"]
                        assert action["can_quick_repair"] == (role == "project_owner")
                        if role != "project_owner":
                            denied = http.post(
                                f"/api/projects/{PROJECT}/incidents/{inc2_id}/repair/quick-start",
                                headers=_hdr(token, f"p6-15-repair-denied-{role}"), json={},
                            )
                            assert denied.status_code == 403, (role, denied.status_code)
                    qr_resp = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc2_id}/repair/quick-start",
                        headers=_hdr(owner_token, "p6-15-quick-repair"), json={},
                    )
                    assert qr_resp.status_code == 201, qr_resp.text
                    qr_replay = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc2_id}/repair/quick-start",
                        headers=_hdr(owner_token, "p6-15-quick-repair"), json={},
                    )
                    assert qr_replay.status_code == 201 and qr_replay.json() == qr_resp.json()
                    repair_data = qr_resp.json()
                    repair_tid = repair_data["task_id"]
                    assert repair_data["source"]["release_id"] == live.release_id
                    assert repair_data["maintenance_branch"].startswith("refs/heads/cloudhelm/repair-")

                    inc2_detail = http.get(f"/api/projects/{PROJECT}/incidents/{inc2_id}", headers=_hdr(owner_token)).json()
                    assert inc2_detail["incident"]["owner_id"] == "owner"
                    assert any(n["acknowledged_by"] == "owner" for n in inc2_detail["notifications"])

                    repair_view = hub.tasks.query(hub.actor, repair_tid)
                    assert repair_view.declaration.budget.amount == cur_proj.automation.default_budget_amount
                    # Wait for Stage 1 autopilot to drive the repair task all the way to completion on the maintenance branch!
                    def _wait_repair_done():
                        v = hub.tasks.query(hub.actor, repair_tid)
                        return v if v.state == "completed" and v.stage != "preparing_release" else None

                    repair_done = _wait_until(_wait_repair_done, label="quick_repair_autopilot_completed")
                    assert repair_done.completion_report_id is not None and repair_done.stage == "done", repair_done.attention

                return {
                    "status": "passed",
                    "scenarios": {
                        "auto_operator_investigation": {
                            "incident_id": inc1_id, "run_id": inv1["run_id"],
                            "requested_action": inv1["agent_requested_action"],
                        },
                        "disabled_budget_skip": {"incident_id": inc2_id, "reason_code": skip_job["reason_code"]},
                        "quick_approve_restart": {
                            "operation_id": restart_op["operation_id"], "approved_by": restart_op["approved_by"],
                            "permit_grant_id": permit.grant.grant_id,
                        },
                        "quick_start_repair_and_autopilot": {
                            "task_id": repair_tid, "maintenance_branch": repair_data["maintenance_branch"],
                            "final_state": repair_done.state, "report_id": repair_done.completion_report_id,
                        },
                    },
                }
        finally:
            try:
                DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
            except Exception:
                pass
            clear_autopilot_handlers()
            engineering.close()
            system_engine.dispose()


def _latest_incident_job(engine, incident_id: str) -> dict | None:
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(select(
            autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
        ).where(
            autopilot_jobs.c.subject_kind == "incident",
            autopilot_jobs.c.subject_id == incident_id,
            autopilot_jobs.c.finished_at.is_not(None),
        ).limit(1)).mappings().one_or_none()
        return dict(row) if row is not None else None


def main() -> int:
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
