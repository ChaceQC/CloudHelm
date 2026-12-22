"""Stage 4.1 consolidated backend autopilot E2E check (single isolated PostgreSQL + DBOS).

Covers all 4 core autopilot scenarios in seconds without Docker builds or external LLM calls:
1. Single-agent full autopilot: 1 POST reference-tasks -> completed -> auto release_check
   -> immutable Release -> auto DeploymentPlan + L3 readiness -> visible in /inbox (never auto-deployed).
2. Multi-agent collaboration & auto-rework: 1 multi-mode POST -> auto coordinator split ->
   parallel frontend/backend dev -> auto compose -> auto merge queue -> injected 1st verification
   failure -> auto rework wakes backend -> 2nd verification passes -> auto merge & task completed.
3. Boundaries & brakes:
   - pause & cancel immediately stop queued autopilot steps via control_revision;
   - ambiguous requirement, budget exhaustion, and rework-limit exhaustion stop cleanly and
     surface in /inbox.task_attentions;
   - autopilot never approves remote deployments or restarts live services without human approval.
4. Incident auto-investigation & one-click actions:
   - external HTTP 503 opens incident -> auto preset diagnosis + auto read-only operator Agent
     investigation -> surfaces in /inbox.incident_actions (no auto-restart);
   - one-click quick-approve restart claims, acknowledges, approves, and issues a valid Remote permit;
   - one-click quick-start repair claims, acknowledges, creates maintenance branch from live release,
     and autopilot drives the repair task to completed without polluting the main branch.
"""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
import importlib
import json
import os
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
from modules.agent_runtime.autopilot_handlers import register_agent_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from modules.collaboration.reference_inputs import ReferenceTaskApplication, _archive, _ref
from modules.collaboration.tables import tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.delivery import (
    deployment_application as delivery_app_module,
    deployment_prepare as delivery_prepare_module,
    release_validation as release_validation_module,
)
from modules.delivery.autopilot_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import (
    deployment_approvals, environment_bindings, environment_revisions,
)
from modules.delivery.deployment_workflows import register_deployment_workflows
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import _TARGET_PROOF, _VerifiedTargetFact, register_observation
from modules.delivery.workflows import register_build_workflows
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.candidates import FixedCandidateApplication
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.reference_acceptance import _PHASE_CHECKS
from modules.integration.verification import (
    VerificationApplication, _append as append_verification_event, verification_assets, verification_scope,
)
from modules.integration.workflows import register_merge_workflows
from modules.operations.autopilot_handlers import register_operations_autopilot_handlers
from modules.operations.restart_tables import incident_restarts
from modules.operations.sampling import external_job, record_external
from modules.operations.workflows import register_operations_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p1.delivery_records import (
    EnvironmentState, ObservedService, ReleaseManifest, TargetObservation,
)
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.migration_chain import REFERENCE_HEAD
from packages.contracts.p1.probe_records import ProbeReport, ProbeResult
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS
from packages.contracts.p1.remote_delivery import RemoteObservationRequest, RemotePoll
from packages.contracts.p1.restart import RestartPermitRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_facts import EnvironmentMetadata, MethodMetadata, TaskFactSource
from packages.contracts.p1.task_requests import CancelTaskRequest, PauseTaskRequest
from packages.contracts.p2.candidates import FixCandidateRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.verification import FinalizeVerificationRequest, VerificationPhase
from scripts.p4_sessions_fixture import PROJECT, ROOT, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module
from scripts.p6_autopilot_resume_check import _before_dispatch, _jobs
from scripts.p6_autopilot_completion_check import (
    FastDevRouter, _extract_round_state, _fast_build, _sha, _sse_tool_call, _target_branch_tip, _wait_until,
)
from scripts.p6_autopilot_operations_check import _seed_delivered_notice
from scripts.p6_autopilot_release_check import (
    _fast_inspect_delivery, _fast_validate_release, _register_target_and_binding,
)

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")


class EndToEndRouter(FastDevRouter):
    """Deterministic offline LLM router for developer, coordinator, ambiguity, and operator roles."""

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, _ = _extract_round_state(body["messages"])
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}

        if "incident_diagnosis" in tool_names or ("workspace_submit_candidate" not in tool_names and "调查故障" in goal):
            return _sse_tool_call(model, self._next_id("operator"), "final_result", {
                "evidence": "机外探测返回 HTTP 503，节点观测显示后端容器已停止，数据库与前端保持运行。",
                "inferences": "后端进程退出导致入口 503，镜像与数据库版本未发生漂移。",
                "unknowns": "尚待重启后在恢复窗口内持续观察是否复发。",
                "suggestions": "核对退出日志后可直接一键批准按原镜像重启后端。",
                "requested_action": "request_restart",
            })

        if "workspace_submit_candidate" not in tool_names and "[AMBIGUOUS]" in goal:
            return _sse_tool_call(model, self._next_id("ambiguous"), "final_result", {
                "reason": "human_decision_required",
                "summary": "搜索需求存在歧义：方案 A 仅搜索标题；方案 B 同时搜索标题与正文。",
                "next_action": "请确认采用方案 A 还是方案 B 后再继续。",
            })

        return super().respond(request)


def _configurable_final_verification(
    fail_budget_by_task: dict[str, int],
    pools, actor, task_id, build_operation_id, entry_id, run_id, *, project_actor, engineering, progress=None,
):
    """Real candidate fixing + VerificationApplication.finalize with optional per-task injected failure."""
    _ = engineering, progress
    with UnitOfWork(pools.control) as uow:
        _, record = read_build_intent(uow.connection, build_operation_id)
        view = build_view(uow.connection, record)
    assert view.state == "succeeded" and view.content_verified
    project_id = record.project_id
    assets = verification_assets(ROOT, record.fixed_inputs.definition.acceptance_assets_ref)
    setup = MethodMetadata(description="Fast in-process formal verification harness for Stage 4.1.")
    method_ref = _ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id, source_id=f"{run_id}-execution",
        producer_domain="execution", authority="execution", purpose="product",
        principal=actor.principal, method_ref=method_ref, executor_ids=("fast-verifier-1",),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(assets),
        description=f"Fast isolated verifier for {record.operation_id}.",
    )
    env_ref = _ref("environment", f"{run_id}-environment", "1", "execution", environment)

    with UnitOfWork(pools.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, project_actor, resource, "project.manage")
        archive = authorize_current(uow, project_actor, resource, "fact.archive")
        versions = final_verification._head_revisions(uow.connection, record, entry_id)
        acceptance = read_registered_reference(
            uow.connection, project_id, record.fixed_inputs.definition.acceptance_assets_ref,
        )
        source = read_fact_source(uow.connection, project_id, acceptance.source_id)
        register_fact_source(uow.connection, execution, authorization=manage.envelope)
        for ref, metadata in ((method_ref, setup), (env_ref, environment)):
            _archive(uow, project_id, execution.source_id, ref, metadata, ref.digest, archive)

    candidates = FixedCandidateApplication(pools.normal, pools.control)
    fixed = candidates.fix(
        actor, task_id,
        FixCandidateRequest(**versions, build_operation_id=build_operation_id, environment_ref=env_ref),
        idempotency_key=f"{run_id}-fix",
    ).body
    assert fixed.candidate_id is not None, fixed.code
    candidate = candidates.query(actor, task_id, fixed.candidate_id).record

    inject_fail = fail_budget_by_task.get(task_id, 0) > 0
    if inject_fail:
        fail_budget_by_task[task_id] -= 1

    required = set(assets.required_check_ids)
    phase_map = {
        "baseline": tuple(sorted(required.difference(*_PHASE_CHECKS.values()))),
        "seed": tuple(sorted(_PHASE_CHECKS["seed"] & required)),
        "verify-persisted": tuple(sorted(_PHASE_CHECKS["verify-persisted"] & required)),
        "not-ready": tuple(sorted(_PHASE_CHECKS["not-ready"] & required)),
    }
    phase_ids = []
    now = datetime.now(UTC)
    with UnitOfWork(pools.normal) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == task_id,
        )).mappings().one()
        for phase_name, check_ids in phase_map.items():
            if not check_ids:
                continue
            passed = check_ids
            failed: tuple[str, ...] = ()
            exit_code = 0
            if inject_fail and phase_name == "baseline":
                target_fail = next(
                    (cid for cid in check_ids if any(k in cid.lower() for k in ("api", "http", "backend"))),
                    check_ids[0],
                )
                passed = tuple(cid for cid in check_ids if cid != target_fail)
                failed = (target_fail,)
                exit_code = 1
            phase_id = f"verification-phase-{run_id}-{phase_name}"
            phase_obj = VerificationPhase(
                phase_id=phase_id, project_id=project_id, task_id=task_id,
                candidate_id=candidate.candidate_id, round_id=run_id, phase=phase_name,
                setup_evidence_ref=env_ref, asset_bundle_digest=assets.bundle_digest,
                passed_check_ids=passed, failed_check_ids=failed, integrity_errors=(),
                exit_code=exit_code, output_digest=_sha(phase_id), observed_at=now,
            )
            append_verification_event(uow, run_id, task_row, phase_id, "verification.phase_finished", phase_obj)
            phase_ids.append(phase_id)

    verifier = VerificationApplication(pools.normal, pools.control, ROOT)
    with UnitOfWork(pools.control) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == task_id,
        )).mappings().one()
        fin_req = FinalizeVerificationRequest(
            expected_version=task_row["version"],
            expected_control_revision=task_row["control_revision"],
            expected_input_validity_revision=task_row["input_validity_revision"],
            candidate_id=candidate.candidate_id,
            round_id=run_id,
            source_id=source.source_id,
            phase_ids=tuple(phase_ids),
        )
    report = verifier.finalize(actor, task_id, fin_req, idempotency_key=f"{run_id}-report")
    return verifier.query(actor, task_id, report.report_id)


def _hdr(token: str, key: str | None = None) -> dict[str, str]:
    out = {"Authorization": f"Bearer {token}", "X-CloudHelm-Api-Schema": "p1-hub-api-r26"}
    if key:
        out["Idempotency-Key"] = key
    return out


def _debug_snapshot(engine, task_id: str | None = None, system_engine=None) -> str:
    with UnitOfWork(engine) as uow:
        stmt = select(
            autopilot_jobs.c.action, autopilot_jobs.c.subject_kind, autopilot_jobs.c.subject_id,
            autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
        ).order_by(autopilot_jobs.c.created_at.desc()).limit(12)
        jobs = [dict(r) for r in uow.connection.execute(stmt).mappings().all()]
        task_info = None
        if task_id:
            row = uow.connection.execute(select(
                tasks_table.c.state, tasks_table.c.version, tasks_table.c.control_revision,
                tasks_table.c.completion_report_id,
            ).where(tasks_table.c.task_id == task_id)).mappings().one_or_none()
            task_info = dict(row) if row else None
    dbos_err = []
    if system_engine is not None:
        with UnitOfWork(system_engine) as suow:
            dbos_err = [
                dict(r) for r in suow.connection.exec_driver_sql(
                    "SELECT name, status, queue_name, left(coalesce(error,''), 240) AS err "
                    "FROM dbos.workflow_status WHERE status IN ('ERROR', 'PENDING', 'ENQUEUED') "
                    "ORDER BY created_at DESC LIMIT 8"
                ).mappings().all()
            ]
    return json.dumps({"task": task_info, "jobs": jobs, "dbos": dbos_err}, ensure_ascii=False)


def _set_rework_limit(hub, projects_app: ProjectApplication, limit: int, key: str) -> None:
    with UnitOfWork(hub.api.control) as uow:
        proj = get_project(uow, hub.actor, PROJECT)
    res = projects_app.update_automation(hub.actor, PROJECT, UpdateProjectAutomationRequest(
        expected_project_revision=proj.revision,
        automation=ProjectAutomationSettings(
            default_budget_amount=proj.automation.default_budget_amount,
            default_budget_currency=proj.automation.default_budget_currency,
            default_collaboration_mode=proj.automation.default_collaboration_mode,
            max_auto_continue_rounds=proj.automation.max_auto_continue_rounds,
            max_auto_rework_attempts=limit,
            incident_investigation_budget_amount=proj.automation.incident_investigation_budget_amount,
            default_deployment_binding_ids=proj.automation.default_deployment_binding_ids,
        ),
    ), idempotency_key=key)
    assert res.status_code == 200, res.body.code


def _mark_plan_deployed_live(
    admin, remote: RemoteApplication, remote_token: str,
    *, binding_id: str, target, plan_id: str, operation_id: str,
    release_id: str, config_id: str, manifest: ReleaseManifest,
):
    """Transition an approved deployment plan into live running observation for Scenario 4."""
    with UnitOfWork(admin) as uow:
        uow.connection.execute(insert(environment_revisions).values(
            binding_id=binding_id, environment_revision=1, plan_id=plan_id, operation_id=operation_id,
        ))
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == binding_id,
        ).values(
            environment_revision=1, release_id=release_id, config_revision_id=config_id,
            active_operation_id=None,
        ))

    def report_live(backend_state: str = "running") -> TargetObservation:
        services_map = {
            art.role: ObservedService(
                manifest_digest=art.manifest_digest, config_digest=art.config_digest,
                loaded_image_id=art.config_digest, docker_identity_kind="oci_config",
                state=backend_state if art.role == "backend" else "running",
                release_id=release_id, config_revision_id=config_id, operation_id=operation_id,
            )
            for art in manifest.artifacts
        }
        obs = TargetObservation(
            observation_id="obs-" + uuid4().hex[:12],
            binding_id=binding_id, target_id=target.target_id, installation_id=target.installation_id,
            executor_instance=target.executor_instance, generation=target.generation,
            reconciled=True,
            state=EnvironmentState(
                environment_revision=1,
                release_id=release_id if backend_state == "running" else None,
                config_revision_id=config_id if backend_state == "running" else None,
                services=services_map,
                database_revision=REFERENCE_HEAD,
            ),
            available_secret_refs=tuple(REFERENCE_DATABASE_REFS.values()),
            observed_at=datetime.now(UTC),
        )
        remote.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs))
        return obs

    report_live("running")
    return report_live


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    with services(fixture, owner_session_id) as hub:
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

        projects_app = ProjectApplication(hub.api.normal)
        created_proj = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="阶段四全自动端到端验证"),
            idempotency_key="p6-e2e-project",
        )
        assert created_proj.status_code == 201, created_proj.body.code
        project_rev = created_proj.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-e2e-import",
        )
        assert accepted.status_code == 202, accepted.body.code
        worker_imports = SourceImportApplication(hub.worker.normal, hub.worker.control)
        with closing(ReferenceSourceImporter(
            hub.directory / "git", ROOT, worker_imports.resolve_import_operation,
        )) as importer:
            importer.import_reference(accepted.body.operation_id)
            worker_imports.finish_import(accepted.body.operation_id, importer)
        project_rev = accepted.body.project_revision

        m_status, m_res = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
            hub.actor,
            UpsertModelConfigRequest(
                config_id="p6-e2e-model",
                display_name="离线全自动模型",
                api_protocol="openai_chat_completions",
                auth_mode="none",
                base_url="https://offline.invalid/v1",
                default_model_name="offline-e2e",
                set_as_default=True,
                models=({
                    "model_id": "offline-e2e",
                    "pricing": {
                        "basis": "custom", "currency": "USD", "token_unit": 1000,
                        "short": {"input_rate": "0.001", "output_rate": "0.001"},
                    },
                },),
            ),
            project_id=PROJECT,
            idempotency_key="p6-e2e-model",
        )
        assert m_status == 201, m_res.code

        delivery_app = DeliveryApplication(
            hub.api.normal, hub.api.control,
            enqueue_deployment=engineering_enqueuer(hub.client, "deployment"),
            autopilot_client=hub.client,
        )
        prod_binding_id, _, prod_reg = _register_target_and_binding(
            admin, delivery_app, hub.actor,
            env_id="prod", target_id="target-e2e-prod", installation_id="inst-e2e-prod", online=True,
        )
        remote_token = "chra1_" + ("E" * 43)
        with UnitOfWork(admin) as uow:
            enroll_remote(
                uow, credential_id="cred-e2e-prod", project_id=PROJECT,
                target_id=prod_reg.target_id, installation_id=prod_reg.installation_id,
                token=SecretStr(remote_token), expires_at=datetime.now(UTC) + timedelta(hours=2),
            )
        remote_app = RemoteApplication(hub.worker.normal, client=hub.client)

        router = EndToEndRouter()
        transport = httpx.MockTransport(router.respond)
        fail_budget_by_task: dict[str, int] = {}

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
        human_tests = HumanTestApplication(
            hub.api.normal, hub.api.control,
            prepare=lambda uow, ctx, session: SimpleNamespace(environment_id="env-skip"),
            readiness=None, stop=lambda uow, session: None, can_renew=None, create_repair=None,
            preview_blocker=lambda uow: "preview_unavailable_for_fast_check",
            client=hub.client,
        )
        app = importlib.import_module("services.hub-api.app").create_app()
        app.state.runtime = SimpleNamespace(
            pools=hub.api, client=hub.client, projects=projects_app, tasks=hub.tasks,
            sources=imports, delivery=delivery_app, merges=api_merges, agents=api_agents,
            human_tests=human_tests,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-e2e-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)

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
                patch.object(
                    final_verification, "run_final_verification",
                    side_effect=partial(_configurable_final_verification, fail_budget_by_task),
                ),
                patch.object(release_validation_module, "validate_release", side_effect=_fast_validate_release),
                patch.object(delivery_prepare_module, "inspect_delivery", side_effect=_fast_inspect_delivery),
                patch.object(delivery_app_module, "inspect_delivery", side_effect=_fast_inspect_delivery),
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

                def compose_op(operation_id: str):
                    from modules.integration.composition_runtime import execute_composition
                    return execute_composition(engineering, operation_id)

                check_op = partial(check_execution.execute_check, engineering)
                build_op = partial(_fast_build, engineering)
                register_task_workflows(worker_tasks)
                register_workspace_workflows(engineering.workspace_operation)
                register_build_workflows(build_op, check_op)
                register_deployment_workflows(hub.worker.control)
                register_agent_workflows(worker_agents)
                register_merge_workflows(engineering.merge_operation, check_op, compose_op)
                register_operations_workflows(hub.worker.normal, client=hub.client)
                register_agent_autopilot_handlers()
                register_integration_autopilot_handlers()
                register_delivery_autopilot_handlers()
                register_operations_autopilot_handlers()
                register_autopilot_workflows(AutopilotRuntime(
                    engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client,
                    tasks=worker_tasks, engineering=engineering, agent_runtime=worker_agents,
                ))
                DBOS.listen_queues(QUEUES)
                DBOS.launch()
                for q in QUEUES:
                    DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.2)

                # =====================================================================
                # Scenario 1: Single-Agent Full Autopilot (Task -> Release -> Plan+L3)
                # =====================================================================
                tip_0 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                r1 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-e2e-s1"),
                    json={
                        "expected_project_revision": project_rev,
                        "title": "单 Agent 全自动交付",
                        "goal": "零人工操作自动开发、验收、合入、打包并预检部署计划",
                    },
                )
                assert r1.status_code == 201, r1.text
                t1 = r1.json()["task"]["task_id"]

                def _wait_s1_plan():
                    plans = http.get(f"/api/projects/{PROJECT}/deployment-plans", headers=_hdr(owner_token)).json()["items"]
                    return plans[0] if plans else None

                plan1 = _wait_until(_wait_s1_plan, label="s1_auto_plan", on_timeout=lambda: _debug_snapshot(hub.api.control, t1))
                assert plan1["status"] == "approval_pending" and plan1["approval"] is None
                assert plan1["latest_readiness"] is not None and plan1["latest_readiness"]["ready"] is True
                tip_1 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                assert tip_1 != tip_0

                v1 = hub.tasks.query(hub.actor, t1)
                assert v1.state == "completed" and v1.stage == "done" and v1.completion_report_id is not None
                q1 = api_merges.for_task(hub.actor, t1)
                assert q1.entries[0].state == "merged" and q1.entries[0].review_id is None

                rel1_item = http.get(f"/api/projects/{PROJECT}/releases", headers=_hdr(owner_token)).json()["items"][0]
                rel1_id = rel1_item["object_id"]
                rel1_manifest = ReleaseManifest.model_validate(rel1_item["value"])
                assert rel1_manifest.task_id == t1

                # Internal release validation draft must stay hidden from /snapshot.
                snap1 = http.get(f"/api/projects/{PROJECT}/snapshot", headers=_hdr(owner_token)).json()
                assert [t["task_id"] for t in snap1["tasks"]] == [t1]

                # /inbox surfaces the pending deployment plan and never auto-approves it.
                inbox1 = http.get(f"/api/projects/{PROJECT}/inbox", headers=_hdr(owner_token)).json()
                assert len(inbox1["pending_approvals"]) == 1
                pa1 = inbox1["pending_approvals"][0]
                assert pa1["plan_id"] == plan1["plan"]["object_id"] and pa1["readiness_ready"] is True

                # Explicitly approve once (without expires_at) and mark prod live for Scenario 4.
                appr1 = http.post(
                    f"/api/projects/{PROJECT}/deployment-plans/{pa1['plan_id']}/approvals",
                    headers=_hdr(owner_token, "p6-e2e-s1-approve"),
                    json={"plan_digest": pa1["plan_digest"]},
                )
                assert appr1.status_code == 200 and appr1.json()["outcome"] == "approved", appr1.text
                cfg1_id = plan1["plan"]["value"]["configuration"]["configuration"]["config_revision_id"]
                report_live = _mark_plan_deployed_live(
                    admin, remote_app, remote_token,
                    binding_id=prod_binding_id, target=prod_reg,
                    plan_id=pa1["plan_id"], operation_id=appr1.json()["operation_id"],
                    release_id=rel1_id, config_id=cfg1_id, manifest=rel1_manifest,
                )

                # =====================================================================
                # Scenario 2: Multi-Agent Collaboration + Auto-Rework -> Completed
                # =====================================================================
                r2 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-e2e-s2"),
                    json={
                        "expected_project_revision": project_rev,
                        "title": "多 Agent 自动协作与返工",
                        "goal": "前后端并行开发，首次验收失败后自动返工修复再合入完成",
                        "collaboration_mode": "multi",
                    },
                )
                assert r2.status_code == 201, r2.text
                t2 = r2.json()["task"]["task_id"]
                fail_budget_by_task[t2] = 1

                last_heartbeat = [0.0]

                def _wait_s2_done():
                    import time as _time
                    now_m = _time.monotonic()
                    if now_m - last_heartbeat[0] >= 15.0:
                        report_live("running")
                        last_heartbeat[0] = now_m
                    v = hub.tasks.query(hub.actor, t2)
                    return v if v.state == "completed" else None

                v2 = _wait_until(_wait_s2_done, timeout=120.0, label="s2_multi_rework_completed",
                                 on_timeout=lambda: _debug_snapshot(hub.api.control, t2, system_engine))
                report_live("running")
                assert fail_budget_by_task[t2] == 0
                tip_2 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                assert tip_2 != tip_1
                req_items_2 = [item for item in v2.work_items if item.required]
                assert len(req_items_2) == 3 and all(item.state == "accepted" for item in req_items_2)
                with UnitOfWork(hub.api.control) as uow:
                    rework_jobs = uow.connection.execute(select(autopilot_jobs.c.reason_code).where(
                        autopilot_jobs.c.subject_id == t2,
                        autopilot_jobs.c.reason_code == "auto_rework_queued",
                    )).scalars().all()
                assert len(rework_jobs) == 1, rework_jobs

                # Wait for Scenario 2's Release + pending upgrade plan to settle so later assertions stay deterministic.
                def _wait_s2_plan():
                    plans = http.get(f"/api/projects/{PROJECT}/deployment-plans", headers=_hdr(owner_token)).json()["items"]
                    pending = next((p for p in plans if p["status"] == "approval_pending"), None)
                    if pending is not None:
                        return pending
                    with UnitOfWork(hub.api.control) as uow:
                        failed_prep = uow.connection.execute(select(
                            autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
                        ).where(
                            autopilot_jobs.c.action == "release.prepare_deployments",
                            autopilot_jobs.c.state.in_(("skipped", "failed")),
                        ).order_by(autopilot_jobs.c.created_at.desc()).limit(1)).mappings().one_or_none()
                    if failed_prep is not None:
                        raise AssertionError(f"s2_prepare_deployments_{failed_prep['state']}: {failed_prep['reason_code']}")
                    return None

                plan2 = _wait_until(_wait_s2_plan, label="s2_auto_upgrade_plan",
                                    on_timeout=lambda: _debug_snapshot(hub.api.control, t2))
                assert plan2["approval"] is None and plan2["latest_readiness"]["ready"] is True

                # =====================================================================
                # Scenario 3: Boundaries, Brakes & Safety Redlines
                # =====================================================================
                # 3a. Pause brake
                with _before_dispatch("task.start_initial"):
                    r_pause = http.post(
                        f"/api/projects/{PROJECT}/reference-tasks",
                        headers=_hdr(owner_token, "p6-e2e-s3-pause"),
                        json={
                            "expected_project_revision": project_rev,
                            "title": "暂停刹停验证",
                            "goal": "中途暂停后排队自动步骤立即失效",
                        },
                    )
                    assert r_pause.status_code == 201, r_pause.text
                    t_pause = r_pause.json()["task"]["task_id"]
                    _wait_until(lambda: _jobs(hub, t_pause, "task.start_initial"), label="initial_job_queued")
                    vp = hub.tasks.query(hub.actor, t_pause)
                    paused_res = hub.tasks.pause(hub.actor, t_pause, PauseTaskRequest(
                        expected_version=vp.version, expected_control_revision=vp.control_revision,
                        expected_input_validity_revision=vp.input_validity_revision,
                    ), idempotency_key="p6-e2e-s3-pause-cmd")
                    assert paused_res.status_code == 202, paused_res.body.code
                _wait_until(lambda: hub.tasks.query(hub.actor, t_pause).state == "paused", label="s3_paused")

                # 3b. Cancel brake
                with _before_dispatch("task.start_initial"):
                    r_cancel = http.post(
                        f"/api/projects/{PROJECT}/reference-tasks",
                        headers=_hdr(owner_token, "p6-e2e-s3-cancel"),
                        json={
                            "expected_project_revision": project_rev,
                            "title": "取消刹停验证",
                            "goal": "中途取消后立刻阻止后续自动推进",
                        },
                    )
                    assert r_cancel.status_code == 201, r_cancel.text
                    t_cancel = r_cancel.json()["task"]["task_id"]
                    _wait_until(lambda: _jobs(hub, t_cancel, "task.start_initial"), label="initial_job_queued")
                    vc = hub.tasks.query(hub.actor, t_cancel)
                    cancel_res = hub.tasks.cancel(hub.actor, t_cancel, CancelTaskRequest(
                        expected_version=vc.version, expected_control_revision=vc.control_revision,
                        cancel_reason="user_cancelled_midflight",
                    ), idempotency_key="p6-e2e-s3-cancel-cmd")
                    assert cancel_res.status_code == 202, cancel_res.body.code
                vc_after = hub.tasks.query(hub.actor, t_cancel)
                assert vc_after.cancellation is not None and vc_after.control_revision > vc.control_revision
                assert api_merges.for_task(hub.actor, t_cancel).entries == ()

                # 3c. Ambiguous requirement stops in needs_attention (human_decision)
                r_amb = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-e2e-s3-amb"),
                    json={
                        "expected_project_revision": project_rev,
                        "title": "歧义需求停机验证",
                        "goal": "[AMBIGUOUS] 搜索功能范围待确认",
                        "collaboration_mode": "multi",
                    },
                )
                assert r_amb.status_code == 201, r_amb.text
                t_amb = r_amb.json()["task"]["task_id"]
                v_amb = _wait_until(
                    lambda: (v if (v := hub.tasks.query(hub.actor, t_amb)).stage == "needs_attention"
                             and v.attention and v.attention.kind == "human_decision" else None),
                    label="s3_ambiguous_attention",
                    on_timeout=lambda: _debug_snapshot(hub.api.control, t_amb),
                )
                assert "方案 A" in v_amb.attention.summary

                # 3d. Budget exhaustion stops in needs_attention (budget_exhausted)
                r_budget = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-e2e-s3-budget"),
                    json={
                        "expected_project_revision": project_rev,
                        "title": "预算耗尽停机验证",
                        "goal": "极低预算触发模型计费拦截",
                        "budget": {"amount": "0.0001", "currency": "USD"},
                    },
                )
                assert r_budget.status_code == 201, r_budget.text
                t_budget = r_budget.json()["task"]["task_id"]
                _wait_until(
                    lambda: (v if (v := hub.tasks.query(hub.actor, t_budget)).stage == "needs_attention"
                             and v.attention and v.attention.kind == "budget_exhausted" else None),
                    label="s3_budget_attention",
                    on_timeout=lambda: _debug_snapshot(hub.api.control, t_budget),
                )

                # 3e. Continuous verification failures hit max_auto_rework_attempts=1 -> rework_limit
                _set_rework_limit(hub, projects_app, 1, "p6-e2e-s3-limit-1")
                with UnitOfWork(hub.api.control) as uow:
                    project_rev = get_project(uow, hub.actor, PROJECT).revision
                r_rework = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers=_hdr(owner_token, "p6-e2e-s3-rework-limit"),
                    json={
                        "expected_project_revision": project_rev,
                        "title": "返工超限刹停验证",
                        "goal": "连续两次验收失败触发自动返工上限",
                    },
                )
                assert r_rework.status_code == 201, r_rework.text
                t_rework = r_rework.json()["task"]["task_id"]
                fail_budget_by_task[t_rework] = 5
                _wait_until(
                    lambda: (v if (v := hub.tasks.query(hub.actor, t_rework)).stage == "needs_attention"
                             and v.attention and v.attention.kind == "rework_limit" else None),
                    timeout=120.0,
                    label="s3_rework_limit_attention",
                    on_timeout=lambda: _debug_snapshot(hub.api.control, t_rework, system_engine),
                )

                # Verify /inbox exposes all stopped tasks and NO unauthorized deployment approval occurred.
                inbox3 = http.get(f"/api/projects/{PROJECT}/inbox", headers=_hdr(owner_token)).json()
                att_by_tid = {item["task_id"]: item["attention"]["kind"] for item in inbox3["task_attentions"]}
                assert att_by_tid.get(t_pause) == "paused", att_by_tid
                assert att_by_tid.get(t_amb) == "human_decision", att_by_tid
                assert att_by_tid.get(t_budget) == "budget_exhausted", att_by_tid
                assert att_by_tid.get(t_rework) == "rework_limit", att_by_tid
                with UnitOfWork(hub.api.control) as uow:
                    approval_ids = uow.connection.scalars(select(deployment_approvals.c.plan_id)).all()
                # Only Scenario 1's explicit human approval exists; Scenario 2's upgrade plan was never auto-approved.
                assert approval_ids == [pa1["plan_id"]], approval_ids

                # =====================================================================
                # Scenario 4: Incident Auto-Investigation + Quick Restart & Quick Repair
                # =====================================================================
                with patch.dict(os.environ, {"CLOUDHELM_NOTES_PROBE_BINDING_ID": prod_binding_id}):
                    np = http.post(
                        f"/api/projects/{PROJECT}/environments/{prod_binding_id}/notification-policy",
                        headers=_hdr(owner_token, "p6-e2e-s4-notif"),
                        json={
                            "recipient_id": "owner", "backup_id": "backup-oncall",
                            "delivery_seconds": 60, "ack_seconds": 300,
                            "retry_seconds": 60, "cooldown_seconds": 0,
                        },
                    )
                    assert np.status_code == 201, np.text
                    pp = http.post(
                        f"/api/projects/{PROJECT}/environments/{prod_binding_id}/probes",
                        headers=_hdr(owner_token, "p6-e2e-s4-probe1"),
                        json={
                            "source": "external_http", "check": "health",
                            "interval_seconds": 60, "timeout_seconds": 3,
                            "failure_threshold": 1, "recovery_seconds": 60,
                        },
                    )
                    assert pp.status_code == 201, pp.text

                    # Simulate external HTTP 503 with stopped backend -> auto preset diagnosis + auto operator run.
                    report_live("stopped")
                    with UnitOfWork(hub.worker.normal) as uow:
                        job1 = external_job(uow.connection, prod_binding_id, datetime.now(UTC))
                        assert job1 is not None
                        record_external(
                            uow.connection,
                            ProbeReport(
                                job=job1, observed_at=datetime.now(UTC),
                                result=ProbeResult(passed=False, reason="http_status", status_code=503, duration_ms=14),
                            ),
                            client=hub.client,
                        )
                    inc1_id = http.get(f"/api/projects/{PROJECT}/incidents", headers=_hdr(owner_token)).json()["items"][0]["incident_id"]
                    inv1 = _wait_until(
                        lambda: (r if (r := http.get(
                            f"/api/projects/{PROJECT}/incidents/{inc1_id}/investigation", headers=_hdr(owner_token),
                        ).json()).get("run_state") == "succeeded" else None),
                        label="s4_auto_operator_investigation",
                    )
                    assert inv1["reason_code"] == "agent_diagnosis_ready"
                    assert inv1["agent_requested_action"] == "request_restart"

                    # Verify /inbox surfaces the incident action and NO restart was auto-approved.
                    inbox4 = http.get(f"/api/projects/{PROJECT}/inbox", headers=_hdr(owner_token)).json()
                    inc_card = next(i for i in inbox4["incident_actions"] if i["incident_id"] == inc1_id)
                    assert inc_card["suggested_action"] == "request_restart"
                    assert inc_card["can_quick_restart"] is True and inc_card["can_quick_repair"] is True
                    restarts_before = http.get(
                        f"/api/projects/{PROJECT}/incidents/{inc1_id}/restarts", headers=_hdr(owner_token),
                    ).json()["items"]
                    assert restarts_before == []

                    # One-click quick-approve restart -> auto-claim + auto-ack + approved + valid Remote permit.
                    _seed_delivered_notice(hub.worker.normal, prod_binding_id, inc1_id)
                    qa = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc1_id}/restarts/quick-approve",
                        headers=_hdr(owner_token, "p6-e2e-s4-restart"), json={},
                    )
                    assert qa.status_code == 201 and qa.json()["status"] == "approved", qa.text
                    restart_op = qa.json()
                    poll = remote_app.poll(SecretStr(remote_token), RemotePoll(
                        executor_instance=prod_reg.executor_instance, generation=prod_reg.generation,
                    ))
                    assert poll.status == "ready" and poll.code == "restart_backend"
                    channel = SimpleNamespace(sample=lambda hello: remote_app.sample(SecretStr(remote_token), hello))
                    mapping = ExecutorClock().sample(channel, prod_reg.executor_instance, prod_reg.generation)
                    permit = remote_app.restart_permit(SecretStr(remote_token), RestartPermitRequest(
                        operation_id=restart_op["operation_id"], plan_digest=restart_op["plan_digest"],
                        mapping=mapping, actual_state_digest=restart_op["plan"]["state_digest"],
                        container_digest=delivery_digest("e2e-container"), before_digest=delivery_digest("e2e-before"),
                    ))
                    assert permit.grant is not None and permit.grant.grant_id.startswith("grant-")

                    # Complete restart & restore healthy live services, then trigger 2nd incident and one-click repair!
                    with UnitOfWork(hub.worker.normal) as uow:
                        uow.connection.execute(update(incident_restarts).where(
                            incident_restarts.c.operation_id == restart_op["operation_id"],
                        ).values(status="succeeded", finished_at=datetime.now(UTC)))
                    report_live("running")
                    pp2 = http.post(
                        f"/api/projects/{PROJECT}/environments/{prod_binding_id}/probes",
                        headers=_hdr(owner_token, "p6-e2e-s4-probe2"),
                        json={
                            "source": "external_http", "check": "ready",
                            "interval_seconds": 60, "timeout_seconds": 3,
                            "failure_threshold": 1, "recovery_seconds": 60,
                        },
                    )
                    assert pp2.status_code == 201, pp2.text
                    with UnitOfWork(hub.worker.normal) as uow:
                        job2 = external_job(uow.connection, prod_binding_id, datetime.now(UTC))
                        record_external(
                            uow.connection,
                            ProbeReport(
                                job=job2, observed_at=datetime.now(UTC),
                                result=ProbeResult(passed=False, reason="timeout", status_code=None, duration_ms=3000),
                            ),
                            client=hub.client,
                        )
                    inc_items = http.get(f"/api/projects/{PROJECT}/incidents", headers=_hdr(owner_token)).json()["items"]
                    inc2_id = next(i["incident_id"] for i in inc_items if i["incident_id"] != inc1_id)
                    _seed_delivered_notice(hub.worker.normal, prod_binding_id, inc2_id)
                    qr = http.post(
                        f"/api/projects/{PROJECT}/incidents/{inc2_id}/repair/quick-start",
                        headers=_hdr(owner_token, "p6-e2e-s4-repair"), json={},
                    )
                    assert qr.status_code == 201, qr.text
                    repair_tid = qr.json()["task_id"]
                    assert qr.json()["source"]["release_id"] == rel1_id
                    assert qr.json()["maintenance_branch"].startswith("refs/heads/cloudhelm/repair-")

                    repair_done = _wait_until(
                        lambda: (v if (v := hub.tasks.query(hub.actor, repair_tid)).state == "completed" else None),
                        timeout=120.0,
                        label="s4_repair_autopilot_completed",
                        on_timeout=lambda: _debug_snapshot(hub.api.control, repair_tid, system_engine),
                    )
                    # Main branch must remain untouched while repair completed on maintenance branch.
                    assert _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT) == tip_2

                return {
                    "status": "passed",
                    "scenarios": {
                        "single_agent_autopilot": {
                            "task_id": t1, "release_id": rel1_id,
                            "plan_id": pa1["plan_id"], "readiness_ready": True,
                            "internal_draft_hidden": True, "auto_approved": False,
                        },
                        "multi_agent_rework": {
                            "task_id": t2, "required_items_accepted": len(req_items_2),
                            "auto_rework_count": len(rework_jobs), "upgrade_plan_id": plan2["plan"]["object_id"],
                        },
                        "boundaries_and_brakes": {
                            "paused_task_id": t_pause, "cancelled_task_id": t_cancel,
                            "ambiguous_task_id": t_amb, "budget_task_id": t_budget,
                            "rework_limit_task_id": t_rework,
                            "human_only_approvals": approval_ids,
                        },
                        "incident_autopilot": {
                            "incident_1": inc1_id, "operator_action": inv1["agent_requested_action"],
                            "restart_grant_id": permit.grant.grant_id,
                            "incident_2": inc2_id, "repair_task_id": repair_tid,
                            "repair_state": repair_done.state, "main_branch_isolated": True,
                        },
                    },
                }
        finally:
            clear_autopilot_handlers()
            try:
                DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
            finally:
                http.close()
                engineering.close()
                system_engine.dispose()
                admin.dispose()


def main() -> int:
    started = datetime.now(UTC).isoformat()
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "check": "p6_autopilot_check",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
