"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 2 (2.1-2.3).

Covers:
1. Internal release validation draft is marked is_internal=True and hidden from SyncSnapshot.
2. Completing a merged task automatically runs release_check -> creates immutable Release.
3. 自动准备部署计划，使用本机 HTTPS 通道和三份合成 OCI 归档完成 L3 预检。
4. Simplified deployment approval works without caller-supplied expires_at and bounds expiry safely.
5. Incompatible upgrade detects missing_parameters & missing_secret_slots, surfaces in /inbox.config_needed,
   and succeeds once only missing fields are supplied.
6. Single-transaction GET /api/projects/{project_id}/inbox aggregates pipelines, pending approvals,
   config_needed, incident actions, task attentions, human tests, and enforces project authorization.
"""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
import importlib
import json
import os
from pathlib import Path
import secrets as py_secrets
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.workflows import register_agent_workflows
from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.application import TaskApplication
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from modules.collaboration.reference_inputs import ReferenceTaskApplication, _archive as archive_ref, _ref
from modules.collaboration.tables import tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.delivery import release_validation as release_validation_module
from modules.delivery.autopilot_handlers import register_delivery_autopilot_handlers
from modules.delivery.compose import parse_release_source
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    environment_bindings, environment_revisions, releases as releases_table,
)
from modules.delivery.deployment_workflows import register_deployment_workflows
from modules.delivery.queries import read_build_intent
from modules.delivery.receipts import (
    _EXECUTION_PROOF, _VerifiedBuildObservation, register_verified_build_content,
    register_verified_build_observation, verify_build_content,
)
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.target_facts import (
    _TARGET_PROOF, _VerifiedTargetFact, register_observation, register_target,
)
from modules.delivery.workflows import register_build_workflows
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import device_sessions
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_validity import require_merged_report
from modules.integration.validity import require_verified_report
from modules.integration.workflows import register_merge_workflows
from modules.operations.incident_store import persist_incident
from modules.operations.tables import probe_policies
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.build_records import BuildArtifactLocator, BuildExecutionArtifact, BuildExecutionObservation
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import (
    EnvironmentBinding, EnvironmentState, ObservedService, ReleaseManifest, TargetObservation, TargetRegistration,
)
from packages.contracts.p1.delivery_requests import CreateEnvironmentRequest
from packages.contracts.p1.deployment_readiness import DeploymentCheck
from packages.contracts.p1.environment_secrets import CreateEnvironmentSecretRequest
from packages.contracts.p1.identity_requests import CreateProjectApiRequest, CreateUserRequest, IssueSessionRequest
from packages.contracts.p1.incidents import Incident
from packages.contracts.p1.probe_records import ProbePolicyRevision
from packages.contracts.p1.probes import ProbeSettings
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_facts import MethodMetadata
from packages.contracts.p1.task_requests import PauseTaskRequest
from packages.contracts.p2.human_tests import StartHumanTestRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from pydantic import SecretStr
from scripts.p4_sessions_fixture import PROJECT, ROOT, guard, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module
from scripts.p6_autopilot_resume_check import _before_dispatch, _jobs
from scripts.p6_autopilot_completion_check import FastDevRouter, _fast_final_verification, _wait_until

from modules.delivery.release_validation import VALIDATION_DATABASE_REFS

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")
CAPACITY = ResourceVector(
    memory_mib=2048, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256, heavy_slots=1, preview_slots=1,
)


def _ensure_delivery_secret_key() -> Path:
    existing = os.environ.get("CLOUDHELM_DELIVERY_SECRET_KEY_FILE")
    if existing and Path(existing).is_file():
        return Path(existing)
    key_path = Path("/tmp") / f"cloudhelm-delivery-test-key-{os.getpid()}"
    if not key_path.exists():
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(py_secrets.token_urlsafe(48))
    os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(key_path)
    return key_path


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fast_inspect_delivery(manifest: ReleaseManifest, ghcr_approval=None) -> tuple[DeploymentCheck, ...]:
    """仅供其他离线演练使用。本脚本由 Worker 调用实际的 inspect_delivery()。"""
    _ = ghcr_approval
    checks = [DeploymentCheck(
        kind="https", passed=True, code="deployment_https_ready",
        detail="离线定向检查：HTTPS 通道状态正常。",
    )]
    for artifact in manifest.artifacts:
        checks.append(DeploymentCheck(
            kind="archive", role=artifact.role, passed=True,
            code="deployment_archive_verified",
            detail="离线定向检查：归档摘要与发布记录一致。",
        ))
    return tuple(checks)


def _build_with_archives(engineering, directory, store: ArtifactStore, operation_id: str) -> dict:
    """构建进程仍由演练模拟，归档由真实存储校验后登记到本次构建。"""
    from scripts.p5_ghcr_docker_check import synthetic_images

    with UnitOfWork(engineering.control_engine) as uow:
        _, record = read_build_intent(uow.connection, operation_id)
    locators = []
    for role, data in synthetic_images(directory, operation_id).items():
        source = directory / f"{role}.tar"
        source.write_bytes(data)
        locators.append(BuildArtifactLocator(role=role, storage_id=store.publish(source).storage_id))
    content = verify_build_content(record, store, tuple(locators))
    postgres_artifact = next((item for item in content.artifacts if item.role == "postgres"), None)
    if postgres_artifact is not None:
        from modules.delivery import release_recipe as _release_recipe
        _release_recipe.POSTGRES_MANIFEST = postgres_artifact.manifest_digest
    observation = BuildExecutionObservation(
        observation_id="obs-" + uuid4().hex, operation_id=operation_id, request_digest=record.request_digest,
        build_input_digest=record.build_input_digest, executor_instance_id="p6-archive-builder",
        executor_generation=1, closure="ended_reconciled", exit_code=0, observed_at=datetime.now(UTC),
        artifacts=tuple(BuildExecutionArtifact(
            role=item.role, storage_id=item.storage_id, manifest_digest=item.manifest_digest,
            config_digest=item.config_digest, loaded_image_id=item.image_id,
        ) for item in content.artifacts),
        method_ref=_ref("method", "p6-archive-build", "1", "execution",
                        MethodMetadata(description="使用三份合成 OCI 归档模拟镜像构建。")),
    )
    with UnitOfWork(engineering.engine) as uow:
        register_verified_build_content(uow, operation_id, content)
        register_verified_build_observation(
            uow, operation_id, _VerifiedBuildObservation(observation, _EXECUTION_PROOF),
        )
    return {"operation_id": operation_id, "state": "succeeded"}


def _fast_validate_release(
    runtime, *, actor, project_actor, resource_actor, operation_id: str,
    build_operation_id: str, report_id: str, progress, nginx_workers: str = "1",
):
    """Run real authorization, report validation, and release._archive without Docker containers."""
    progress("checking_inputs")
    with UnitOfWork(runtime.control_engine) as uow:
        task, _, build, _, _ = release_validation_module._authorized_build(
            uow, actor, project_actor, build_operation_id,
        )
        view = require_verified_report(uow.connection, task, report_id, build_operation_id=build_operation_id)
        require_merged_report(uow.connection, task, view)
        from modules.delivery.release_human import check_release_human
        check_release_human(uow.connection, task, read_declaration(uow.connection, task), view.report.evidence.subject_ref)
    configuration = ComposeEnvironmentConfig(
        config_revision_id="validation-" + operation_id,
        parameters={"NGINX_WORKER_PROCESSES": nginx_workers},
        secret_refs=VALIDATION_DATABASE_REFS,
    )
    chain = build.record.fixed_inputs.definition.deployment_migrations()
    now = datetime.now(UTC)
    facts = dict(
        step_input_digests={"artifact_prepare": _sha("step:" + operation_id)},
        archive_digests={item.role: item.archive_digest for item in build.content.artifacts},
        configuration_digest=delivery_digest(configuration),
        database_postchecks=("alembic_head_matched",),
        state=EnvironmentState(
            environment_revision=0,
            services={
                item.role: ObservedService(
                    manifest_digest=item.manifest_digest,
                    config_digest=item.config_digest,
                    loaded_image_id=item.config_digest,
                    docker_identity_kind="oci_config",
                    state="running",
                )
                for item in build.content.artifacts
            },
            database_revision=chain[-1].revision,
        ),
        health_started_at=now,
        health_finished_at=now + timedelta(seconds=1),
        health_samples=3,
        resource_task_id=resource_actor.source_scope.resource_id,
        reservation_id="res-" + operation_id[:16],
        reservation_digest=_sha("res:" + operation_id),
        stop_sequence=2,
    )
    progress("recording_evidence")
    with UnitOfWork(runtime.engine) as uow:
        _, row, current, manage, archive = release_validation_module._authorized_build(
            uow, actor, project_actor, build_operation_id,
        )
        return release_validation_module._archive(
            uow, project_actor, operation_id, row, current, view, manage, archive, configuration, facts,
        )


def _register_target_and_binding(
    admin_engine, delivery_app: DeliveryApplication, actor, *,
    env_id: str, target_id: str, installation_id: str, online: bool,
) -> tuple[str, EnvironmentBinding, TargetRegistration]:
    reg = TargetRegistration(
        target_id=target_id,
        installation_id=installation_id,
        executor_instance=f"exec-{target_id}",
        generation=1,
        docker_identity_kind="oci_config",
        supported_steps=("artifact_prepare", "runtime_input_check", "database_migrate", "service_update", "health_verify"),
        capacity=CAPACITY,
    )
    with UnitOfWork(admin_engine) as uow:
        register_target(uow, PROJECT, _VerifiedTargetFact(reg, _TARGET_PROOF))
    res = delivery_app.command(
        actor, PROJECT,
        CreateEnvironmentRequest(environment_id=env_id, target_id=target_id, installation_id=installation_id),
        idempotency_key=f"p6-2-env-{env_id}",
    )
    assert res.status_code == 201, res.body.code
    binding_id = res.body.object_id
    _ensure_delivery_secret_key()
    delivery_app.create_secret(
        actor, PROJECT, binding_id,
        CreateEnvironmentSecretRequest(name="POSTGRES_PASSWORD", kind="env", value=SecretStr("owner-secret-" + env_id)),
    )
    delivery_app.create_secret(
        actor, PROJECT, binding_id,
        CreateEnvironmentSecretRequest(
            name="DATABASE_URL", kind="env",
            value=SecretStr(f"postgresql+psycopg://reference_app:app-secret-{env_id}@postgres:5432/reference_notes"),
        ),
    )
    with UnitOfWork(delivery_app.control_engine) as uow:
        binding = EnvironmentBinding.model_validate(uow.connection.scalar(select(environment_bindings.c.value_json).where(
            environment_bindings.c.binding_id == binding_id,
        )))
    if online:
        obs = TargetObservation(
            observation_id="obs-" + uuid4().hex,
            binding_id=binding_id,
            target_id=target_id,
            installation_id=installation_id,
            executor_instance=reg.executor_instance,
            generation=reg.generation,
            reconciled=True,
            state=EnvironmentState(environment_revision=0),
            observed_at=datetime.now(UTC),
        )
        with UnitOfWork(admin_engine) as uow:
            register_observation(uow, PROJECT, _VerifiedTargetFact(obs, _TARGET_PROOF))
    return binding_id, binding, reg


def _build_incompatible_release(admin_engine, base_manifest: ReleaseManifest) -> str:
    """Create a second Release with a new required parameter and new secret slot to verify config_needed."""
    images = {item.role: f"cloudhelm-{item.role}@{item.manifest_digest}" for item in base_manifest.artifacts}
    services = {role: {"image": image, "networks": ["application"], "restart": "unless-stopped"}
                for role, image in images.items()}
    services["postgres"].update(
        environment={
            "POSTGRES_DB": "reference_notes", "POSTGRES_USER": "reference_owner",
            "POSTGRES_PASSWORD": "${POSTGRES_PASSWORD}",
        },
        volumes=[{"type": "volume", "source": "database", "target": "/var/lib/postgresql/data"}],
        healthcheck={"test": ["CMD", "pg_isready", "-U", "reference_owner", "-d", "reference_notes"]},
    )
    services["backend"].update(
        environment={
            "DATABASE_URL": "${DATABASE_URL}",
            "EXTRA_API_TOKEN": "${EXTRA_API_TOKEN}",
            "APP_PUBLIC_MODE": "${APP_PUBLIC_MODE}",
        },
        healthcheck={"test": ["CMD", "python", "-c", "print('ok')"]},
    )
    services["frontend"].update(
        environment={"NGINX_WORKER_PROCESSES": "${NGINX_WORKER_PROCESSES}"},
        ports=[{"host_ip": "127.0.0.1", "published": 58080, "target": 80}],
        healthcheck={"test": ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1/"]},
    )
    source = {
        "name": "cloudhelm-notes-archive",
        "services": services,
        "networks": {"application": {"internal": True}},
        "volumes": {"database": {}},
        "x-cloudhelm": {
            "contract": "cloudhelm.p1.compose-r2",
            "parameters": {
                "NGINX_WORKER_PROCESSES": {
                    "service": "frontend", "target": "environment.NGINX_WORKER_PROCESSES",
                    "kind": "enum", "allowed_values": ["1", "2"],
                },
                "APP_PUBLIC_MODE": {
                    "service": "backend", "target": "environment.APP_PUBLIC_MODE",
                    "kind": "enum", "allowed_values": ["strict", "relaxed"],
                },
            },
            "secret_refs": {
                "POSTGRES_PASSWORD": {"service": "postgres", "kind": "env", "target": "environment.POSTGRES_PASSWORD"},
                "DATABASE_URL": {"service": "backend", "kind": "env", "target": "environment.DATABASE_URL"},
                "EXTRA_API_TOKEN": {"service": "backend", "kind": "env", "target": "environment.EXTRA_API_TOKEN"},
            },
        },
    }
    runtime = parse_release_source(json.dumps(source, ensure_ascii=False, sort_keys=True))
    v2_id = "release-" + _sha("p6-2-incompat:" + base_manifest.release_id)[7:]
    v2_manifest = base_manifest.model_copy(update={
        "release_id": v2_id,
        "runtime": runtime,
        "verification_configuration": ComposeEnvironmentConfig(
            config_revision_id="validation-v2-" + uuid4().hex[:8],
            parameters={"NGINX_WORKER_PROCESSES": "1", "APP_PUBLIC_MODE": "strict"},
            secret_refs={
                **VALIDATION_DATABASE_REFS,
                "EXTRA_API_TOKEN": "secret://validation/extra-api-token@v1",
            },
        ),
    })
    with UnitOfWork(admin_engine) as uow:
        base_row = uow.connection.execute(select(
            releases_table.c.command_id, releases_table.c.authorization_decision_id,
        ).where(releases_table.c.release_id == base_manifest.release_id)).mappings().one()
        uow.connection.execute(insert(releases_table).values(
            release_id=v2_id,
            project_id=PROJECT,
            digest=delivery_digest(v2_manifest),
            value_json=v2_manifest.model_dump(mode="json"),
            command_id=base_row["command_id"],
            authorization_decision_id=base_row["authorization_decision_id"],
            created_at=datetime.now(UTC) + timedelta(seconds=2),
        ))
    return v2_id


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    from scripts.p4_integrated import https

    # https() 启动 serve_https 并在 Worker 运行期间设置远端端口、CA 路径和归档根目录。
    with (
        services(fixture, owner_session_id) as hub,
        TemporaryDirectory(prefix="p6-l3-", dir="/tmp") as archives,
        ArtifactStore(archives) as store,
        https(hub.directory / "tls", hub.worker, store),
    ):
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

        # Create outsider user to verify /inbox authorization boundary
        maintenance = IdentityMaintenance(admin)
        maintenance.create_user(CreateUserRequest(user_id="outsider-user", display_name="外部用户"))
        outsider_path = fixture.runtime_dir / "outsider-session"
        maintenance.issue_session(IssueSessionRequest(user_id="outsider-user", credential_file=str(outsider_path)))
        outsider_token = outsider_path.read_text(encoding="utf-8").strip()

        projects_app = ProjectApplication(hub.api.normal)
        created_project = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="阶段二发布自动化验证"),
            idempotency_key="p6-2-project",
        )
        assert created_project.status_code == 201, created_project.body.code
        project_rev = created_project.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-2-import",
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
            config_id="p6-2-model",
            display_name="离线阶段二模型",
            api_protocol="openai_chat_completions",
            auth_mode="none",
            base_url="https://offline.invalid/v1",
            default_model_name="offline-auto",
            set_as_default=True,
            models=({
                "model_id": "offline-auto",
                "pricing": {
                    "basis": "custom", "currency": "USD", "token_unit": 1000,
                    "short": {"input_rate": "0.001", "output_rate": "0.001"},
                },
            },),
        )
        m_status, m_result = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
            hub.actor, model_cfg, project_id=PROJECT, idempotency_key="p6-2-model",
        )
        assert m_status == 201, m_result.code

        delivery_app = DeliveryApplication(
            hub.api.normal, hub.api.control,
            enqueue_deployment=engineering_enqueuer(hub.client, "deployment"),
            autopilot_client=hub.client,
        )
        prod_binding_id, prod_binding, prod_reg = _register_target_and_binding(
            admin, delivery_app, hub.actor,
            env_id="prod", target_id="target-prod", installation_id="inst-prod", online=True,
        )
        offline_binding_id, _, _ = _register_target_and_binding(
            admin, delivery_app, hub.actor,
            env_id="staging-offline", target_id="target-offline", installation_id="inst-offline", online=False,
        )

        router = FastDevRouter()
        transport = httpx.MockTransport(router.respond)

        app = importlib.import_module("services.hub-api.app").create_app()
        preview_installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
        api_merges = MergeQueueApplication(
            hub.api.normal, hub.api.control,
            enqueue_operation=engineering_enqueuer(hub.client, "integration"), client=hub.client,
        )
        human_tests = HumanTestApplication(
            hub.api.normal, hub.api.control,
            prepare=lambda uow, ctx, session: SimpleNamespace(environment_id="env-skip"),
            readiness=None, stop=lambda uow, session: None, can_renew=None, create_repair=None,
            preview_blocker=lambda uow: "preview_unavailable_for_fast_check",
            client=hub.client,
        )
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=projects_app,
            tasks=hub.tasks,
            sources=imports,
            delivery=delivery_app,
            merges=api_merges,
            human_tests=human_tests,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-2-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)
        headers = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": "p1-hub-api-r30"}
        outsider_headers = {"Authorization": f"Bearer {outsider_token}", "X-CloudHelm-Api-Schema": "p1-hub-api-r30"}

        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        temp_reg = TemporaryRegistry(hub.directory)
        temp_reg.storage.observe = lambda: None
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

        def _debug(tid: str) -> str:
            with UnitOfWork(hub.api.control) as uow:
                jobs = [dict(r) for r in uow.connection.execute(select(
                    autopilot_jobs.c.action, autopilot_jobs.c.subject_kind, autopilot_jobs.c.state,
                    autopilot_jobs.c.reason_code,
                ).order_by(autopilot_jobs.c.created_at)).mappings().all()]
                task = uow.connection.execute(select(
                    tasks_table.c.state, tasks_table.c.version, tasks_table.c.completion_report_id,
                ).where(tasks_table.c.task_id == tid)).mappings().one_or_none()
                from modules.sync.tables import event_log as ev_log
                checks = [dict(r) for r in uow.connection.execute(select(
                    ev_log.c.event_type, ev_log.c.payload["stage"].astext.label("stage"),
                    ev_log.c.payload["state"].astext.label("state"),
                    ev_log.c.payload["reason_code"].astext.label("reason"),
                ).where(ev_log.c.aggregate_kind == "product_check").order_by(ev_log.c.created_at)).mappings().all()]
            return json.dumps({"task": dict(task) if task else None, "jobs": jobs, "checks": checks}, ensure_ascii=False)

        clear_autopilot_handlers()
        try:
            with (
                patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport)),
                patch.object(final_verification, "run_final_verification", side_effect=_fast_final_verification),
                patch.object(release_validation_module, "validate_release", side_effect=_fast_validate_release),
                patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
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
                build_op = partial(_build_with_archives, engineering, hub.directory, store)
                register_task_workflows(worker_tasks)
                register_workspace_workflows(engineering.workspace_operation)
                register_build_workflows(build_op, check_op)
                register_deployment_workflows(hub.worker.control)
                register_agent_workflows(worker_agents)
                register_merge_workflows(engineering.merge_operation, check_op, compose_op)
                register_development_autopilot_handlers()
                register_integration_autopilot_handlers()
                register_delivery_autopilot_handlers()
                register_autopilot_workflows(AutopilotRuntime(
                    engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client,
                    tasks=worker_tasks, engineering=engineering, agent_runtime=worker_agents,
                ))
                DBOS.listen_queues(QUEUES)
                DBOS.launch()
                for q in QUEUES:
                    DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

                # --- Scenario 1: Single request -> completed -> auto release_check -> auto Release -> auto Plan + L3 readiness ---
                resp = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers={**headers, "Idempotency-Key": "p6-2-t1"},
                    json={
                        "expected_project_revision": project_rev,
                        "title": "全自动发布与预检验证",
                        "goal": "零人工操作自动走到待批准部署计划并完成 L3 预检",
                    },
                )
                assert resp.status_code == 201, resp.text
                t1 = resp.json()["task"]["task_id"]

                def _wait_pending_plan():
                    plans_resp = http.get(f"/api/projects/{PROJECT}/deployment-plans", headers=headers)
                    if plans_resp.status_code == 200 and plans_resp.json()["items"]:
                        plan = plans_resp.json()["items"][0]
                        with UnitOfWork(hub.api.control) as uow:
                            job = uow.connection.execute(select(
                                autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
                            ).where(
                                autopilot_jobs.c.action == "release.prepare_deployments",
                                autopilot_jobs.c.subject_id == plan["plan"]["value"]["release_id"],
                            )).one()
                        if job.state == "running":
                            return None
                        assert job == ("succeeded", "deployment_plans_prepared"), job
                        return plan
                    with UnitOfWork(hub.api.control) as uow:
                        failed = uow.connection.execute(select(
                            autopilot_jobs.c.action, autopilot_jobs.c.reason_code,
                        ).where(autopilot_jobs.c.state == "failed").limit(1)).mappings().one_or_none()
                    if failed is not None:
                        raise AssertionError(f"autopilot_job_failed: {dict(failed)} debug={_debug(t1)}")
                    return None

                plan_view_1 = _wait_until(_wait_pending_plan, label="auto_deployment_plan", on_timeout=lambda: _debug(t1))
                assert plan_view_1["status"] == "approval_pending"
                assert plan_view_1["plan"]["value"]["binding"]["binding_id"] == prod_binding_id
                assert plan_view_1["latest_readiness"] is not None
                readiness = plan_view_1["latest_readiness"]
                assert readiness["ready"] is True, readiness["checks"]
                https_checks = [item for item in readiness["checks"] if item["kind"] == "https"]
                archive_checks = [item for item in readiness["checks"] if item["kind"] == "archive"]
                assert [(item["code"], item["passed"]) for item in https_checks] == [("deployment_https_ready", True)]
                assert sorted(item["role"] for item in archive_checks) == ["backend", "frontend", "postgres"]
                assert all(item["passed"] and item["code"] == "deployment_archive_verified" for item in archive_checks)

                # Verify offline target did not get a plan
                all_plans = http.get(f"/api/projects/{PROJECT}/deployment-plans", headers=headers).json()["items"]
                assert len(all_plans) == 1
                assert all(item["plan"]["value"]["binding"]["binding_id"] != offline_binding_id for item in all_plans)

                # Verify 2.1: internal release draft exists in DB with is_internal=True, and is hidden from /snapshot
                with UnitOfWork(hub.api.control) as uow:
                    internal_ids = uow.connection.scalars(select(tasks_table.c.task_id).where(
                        tasks_table.c.project_id == PROJECT, tasks_table.c.is_internal.is_(True),
                    )).all()
                assert len(internal_ids) == 1, internal_ids
                snap = http.get(f"/api/projects/{PROJECT}/snapshot", headers=headers)
                assert snap.status_code == 200, snap.text
                snap_task_ids = {t["task_id"] for t in snap.json()["tasks"]}
                assert t1 in snap_task_ids and internal_ids[0] not in snap_task_ids

                # Verify 2.1: Release was automatically created for Task 1
                rel_resp = http.get(f"/api/projects/{PROJECT}/releases", headers=headers)
                assert rel_resp.status_code == 200
                rel_items = rel_resp.json()["items"]
                assert len(rel_items) == 1
                rel1_id = rel_items[0]["object_id"]
                rel1_manifest = ReleaseManifest.model_validate(rel_items[0]["value"])
                assert rel1_manifest.task_id == t1

                # Verify task stage transitioned to done once release finished
                v1 = hub.tasks.query(hub.actor, t1)
                assert v1.state == "completed" and v1.stage == "done" and v1.attention is None

                # Verify 2.3: /inbox exposes the pending approval with summary, services, migration, readiness
                inbox1 = http.get(f"/api/projects/{PROJECT}/inbox", headers=headers)
                assert inbox1.status_code == 200, inbox1.text
                body1 = inbox1.json()
                assert body1["schema_revision"] == "p1-inbox-r1"
                assert len(body1["pending_approvals"]) == 1
                pa1 = body1["pending_approvals"][0]
                assert pa1["plan_id"] == plan_view_1["plan"]["object_id"]
                assert pa1["plan_digest"] == plan_view_1["plan"]["digest"]
                assert pa1["task_id"] == t1 and pa1["task_title"] == "全自动发布与预检验证"
                assert pa1["task_goal_summary"] == "零人工操作自动走到待批准部署计划并完成 L3 预检"
                assert pa1["change_highlights"] == ["已修改代码并提交候选版本。"]
                assert pa1["changed_paths"] == ["backend/app/__init__.py"], pa1["changed_paths"]
                assert pa1["services"] == ["postgres", "backend", "frontend"]
                assert pa1["has_database_migration"] is True
                assert pa1["readiness_ready"] is True and pa1["can_approve"] is True
                assert body1["config_needed"] == []
                assert body1["action_required_count"] == 1

                # Verify 2.2: simplified approval WITHOUT expires_at computes safe bounded expiry
                approve_resp = http.post(
                    f"/api/projects/{PROJECT}/deployment-plans/{pa1['plan_id']}/approvals",
                    headers={**headers, "Idempotency-Key": "p6-2-approve-1"},
                    json={"plan_digest": pa1["plan_digest"]},
                )
                assert approve_resp.status_code == 200, approve_resp.text
                assert approve_resp.json()["outcome"] == "approved"
                approved_view = http.get(
                    f"/api/projects/{PROJECT}/deployment-plans/{pa1['plan_id']}", headers=headers,
                ).json()
                approval_obj = approved_view["approval"]
                assert approval_obj is not None
                approved_at = datetime.fromisoformat(approval_obj["approved_at"].replace("Z", "+00:00"))
                expires_at = datetime.fromisoformat(approval_obj["expires_at"].replace("Z", "+00:00"))
                start_before = datetime.fromisoformat(approved_view["plan"]["value"]["start_before"].replace("Z", "+00:00"))
                with UnitOfWork(hub.api.control) as uow:
                    sess_exp = uow.connection.scalar(select(device_sessions.c.expires_at).where(
                        device_sessions.c.session_id == owner_session_id,
                    ))
                assert approved_at < expires_at <= start_before
                assert expires_at <= approved_at + timedelta(minutes=30, seconds=1)
                assert expires_at <= sess_exp - timedelta(seconds=59)

                # --- Scenario 2: Incompatible upgrade -> config_needed -> fill missing fields -> planned ---
                cfg1_id = plan_view_1["plan"]["value"]["configuration"]["configuration"]["config_revision_id"]
                chain1 = rel1_manifest.definition.deployment_migrations()
                running_services = {
                    item.role: ObservedService(
                        manifest_digest=item.manifest_digest,
                        config_digest=item.config_digest,
                        loaded_image_id=item.config_digest,
                        docker_identity_kind="oci_config",
                        state="running",
                        release_id=rel1_id,
                        config_revision_id=cfg1_id,
                    )
                    for item in rel1_manifest.artifacts
                }
                with UnitOfWork(admin) as uow:
                    uow.connection.execute(insert(environment_revisions).values(
                        binding_id=prod_binding_id,
                        environment_revision=1,
                        plan_id=pa1["plan_id"],
                        operation_id=approval_obj["operation_id"],
                    ))
                    uow.connection.execute(update(environment_bindings).where(
                        environment_bindings.c.binding_id == prod_binding_id,
                    ).values(
                        environment_revision=1, release_id=rel1_id, config_revision_id=cfg1_id,
                        active_operation_id=None,
                    ))
                    register_observation(uow, PROJECT, _VerifiedTargetFact(TargetObservation(
                        observation_id="obs-" + uuid4().hex,
                        binding_id=prod_binding_id,
                        target_id=prod_reg.target_id,
                        installation_id=prod_reg.installation_id,
                        executor_instance=prod_reg.executor_instance,
                        generation=prod_reg.generation,
                        reconciled=True,
                        state=EnvironmentState(
                            environment_revision=1,
                            release_id=rel1_id,
                            config_revision_id=cfg1_id,
                            services=running_services,
                            database_revision=chain1[-1].revision,
                        ),
                        observed_at=datetime.now(UTC),
                    ), _TARGET_PROOF))

                rel2_id = _build_incompatible_release(admin, rel1_manifest)

                # Prepare without missing fields -> outcome=config_needed
                prep_missing = http.post(
                    f"/api/projects/{PROJECT}/environments/{prod_binding_id}/prepare-deployment",
                    headers={**headers, "Idempotency-Key": "p6-2-prep-missing"},
                    json={"release_id": rel2_id},
                )
                assert prep_missing.status_code == 200, prep_missing.text
                pm = prep_missing.json()
                assert pm["outcome"] == "config_needed" and pm["code"] == "deployment_configuration_required"
                assert [p["name"] for p in pm["missing_parameters"]] == ["APP_PUBLIC_MODE"]
                assert pm["missing_parameters"][0]["allowed_values"] == ["strict", "relaxed"]
                assert [s["name"] for s in pm["missing_secret_slots"]] == ["EXTRA_API_TOKEN"]

                # Check /inbox shows config_needed for prod
                inbox2 = http.get(f"/api/projects/{PROJECT}/inbox", headers=headers).json()
                assert len(inbox2["config_needed"]) == 1
                cn = inbox2["config_needed"][0]
                assert cn["binding_id"] == prod_binding_id and cn["release_id"] == rel2_id
                assert [p["name"] for p in cn["missing_parameters"]] == ["APP_PUBLIC_MODE"]
                assert [s["name"] for s in cn["missing_secret_slots"]] == ["EXTRA_API_TOKEN"]

                # Supply ONLY the missing parameter and register missing secret in Hub -> planned + readiness!
                env_path = f"/api/projects/{PROJECT}/environments/{prod_binding_id}"
                sec_created = http.post(
                    f"{env_path}/secrets",
                    headers=headers,
                    json={"name": "EXTRA_API_TOKEN", "kind": "env", "value": "tok-stage-c-123456"},
                )
                assert sec_created.status_code == 201, sec_created.text
                extra_secret_ref = sec_created.json()["secret_ref"]
                previous = plan_view_1["plan"]["value"]["configuration"]
                reduced_slots = dict(previous["resources"], heavy_slots=0, preview_slots=0)
                saved = http.post(f"{env_path}/configurations", headers={**headers, "Idempotency-Key": "p6-slots"},
                    json={"release_id": rel1_id, "expected_config_revision": previous["revision"],
                          "configuration": dict(previous["configuration"], config_revision_id="slots-reduced"),
                          "resources": reduced_slots})
                assert saved.status_code == 201, saved.status_code
                prep_ok = http.post(
                    f"/api/projects/{PROJECT}/environments/{prod_binding_id}/prepare-deployment",
                    headers={**headers, "Idempotency-Key": "p6-2-prep-ok"},
                    json={
                        "release_id": rel2_id,
                        "parameters": {"APP_PUBLIC_MODE": "strict"},
                        "secret_refs": {"EXTRA_API_TOKEN": extra_secret_ref},
                    },
                )
                assert prep_ok.status_code == 201, prep_ok.text
                po = prep_ok.json()
                assert po["outcome"] == "planned" and po["plan_id"] is not None
                assert po["readiness"] is not None and po["readiness"]["ready"] is True
                plan_path = f"/api/projects/{PROJECT}/deployment-plans"
                upgrade = http.get(f"{plan_path}/{po['plan_id']}", headers=headers).json()["plan"]["value"]
                assert upgrade["configuration"]["resources"] == reduced_slots

                # Check /inbox moved prod from config_needed -> pending_approvals (upgrade, no DB migration)
                inbox3 = http.get(f"/api/projects/{PROJECT}/inbox", headers=headers).json()
                assert inbox3["config_needed"] == []
                assert len(inbox3["pending_approvals"]) == 1
                pa2 = inbox3["pending_approvals"][0]
                assert pa2["plan_id"] == po["plan_id"]
                assert pa2["current_release_id"] == rel1_id
                assert pa2["has_database_migration"] is False

                # 旧配置允许登记较低的内存值，但生成可部署计划时应恢复节点上限。
                current = upgrade["configuration"]
                saved = http.post(f"{env_path}/configurations", headers={**headers, "Idempotency-Key": "p6-memory"},
                    json={"release_id": rel2_id, "expected_config_revision": current["revision"],
                          "configuration": dict(current["configuration"], config_revision_id="memory-reduced"),
                          "resources": dict(reduced_slots, memory_mib=CAPACITY.memory_mib - 1)})
                assert saved.status_code == 201, saved.status_code
                fallback = http.post(f"{env_path}/prepare-deployment", json={"release_id": rel2_id},
                                     headers={**headers, "Idempotency-Key": "p6-restore-limits"})
                assert fallback.status_code == 201 and fallback.json()["readiness"]["ready"]
                restored = http.get(f"{plan_path}/{fallback.json()['plan_id']}", headers=headers).json()
                assert restored["plan"]["value"]["configuration"]["resources"] == CAPACITY.model_dump()

                # --- Scenario 3: /inbox aggregates task_attentions, incident_actions, and enforces 403 ---
                # Pause a second task so it appears in task_attentions
                with _before_dispatch("task.start_initial"):
                    resp2 = http.post(
                        f"/api/projects/{PROJECT}/reference-tasks",
                        headers={**headers, "Idempotency-Key": "p6-2-t2"},
                        json={
                            "expected_project_revision": project_rev,
                            "title": "暂停待处理任务",
                            "goal": "验证停机任务进入待办列表",
                        },
                    )
                    assert resp2.status_code == 201, resp2.text
                    t2 = resp2.json()["task"]["task_id"]
                    _wait_until(lambda: _jobs(hub, t2, "task.start_initial"), label="initial_job_queued")
                    v2_now = hub.tasks.query(hub.actor, t2)
                    paused = hub.tasks.pause(hub.actor, t2, PauseTaskRequest(**guard(v2_now)),
                                             idempotency_key="p6-2-t2-pause")
                    assert paused.status_code == 202, paused.body.code

                # Seed one active incident with preset diagnosis
                now = datetime.now(UTC)
                with UnitOfWork(admin) as uow:
                    cmd_id = uow.connection.scalar(select(releases_table.c.command_id).where(
                        releases_table.c.release_id == rel1_id,
                    ))
                    policy_id = "probe-policy-" + uuid4().hex[:12]
                    policy_settings = ProbeSettings(
                        source="external_http", check="note_id", note_id=1,
                        interval_seconds=60, timeout_seconds=3, failure_threshold=2, recovery_seconds=120,
                    )
                    uow.connection.execute(insert(probe_policies).values(
                        policy_id=policy_id, binding_id=prod_binding_id, source="external_http",
                        revision=1, command_id=cmd_id, settings_json=policy_settings.model_dump(mode="json"),
                        created_at=now,
                    ))
                    inc = Incident(
                        incident_id="incident-" + uuid4().hex[:16],
                        binding_id=prod_binding_id,
                        project_id=PROJECT,
                        environment_id="prod",
                        group_key="external_http:/api/notes:http_status",
                        source="external_http",
                        reason="http_status",
                        severity="critical",
                        impact="机外访问 /api/notes 返回 HTTP 503",
                        policy_id=policy_id,
                        command_id=cmd_id,
                        status="investigating",
                        opened_at=now,
                        updated_at=now,
                        first_failed_at=now,
                    )
                    persist_incident(uow.connection, inc, "opened")

                inbox4 = http.get(f"/api/projects/{PROJECT}/inbox", headers=headers).json()
                assert any(item["task_id"] == t2 and item["attention"]["kind"] == "paused"
                           for item in inbox4["task_attentions"]), inbox4["task_attentions"]
                assert len(inbox4["incident_actions"]) == 1
                ia = inbox4["incident_actions"][0]
                assert ia["incident_id"] == inc.incident_id
                assert ia["can_quick_restart"] is True and ia["can_quick_repair"] is True
                expected_count = (
                    len(inbox4["pending_approvals"])
                    + len(inbox4["config_needed"])
                    + len(inbox4["incident_actions"])
                    + len(inbox4["task_attentions"])
                    + len(inbox4["human_tests"])
                )
                assert inbox4["action_required_count"] == expected_count and expected_count >= 3

                # Outsider cannot read /inbox
                denied = http.get(f"/api/projects/{PROJECT}/inbox", headers=outsider_headers)
                assert denied.status_code == 403, denied.text

                return {
                    "internal_release_draft_hidden": True,
                    "auto_release_id": rel1_id,
                    "auto_plan_id": pa1["plan_id"],
                    "auto_readiness_ready": True,
                    "l3_https": https_checks[0]["code"],
                    "l3_archives": {item["role"]: item["code"] for item in archive_checks},
                    "simplified_approval_ok": True,
                    "incompatible_config_needed_detected": True,
                    "partial_fill_planned_id": po["plan_id"],
                    "inbox_action_required_count": expected_count,
                    "inbox_outsider_denied": True,
                }
            # end with patches
        finally:
            clear_autopilot_handlers()
            try:
                DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
            finally:
                http.close()
                engineering.close()
                system_engine.dispose()
                admin.dispose()


def _free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    started = datetime.now(UTC).isoformat()
    with isolated_hub(port=_free_port()) as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "method": "p6-autopilot-stage2-r1",
        "status": "passed",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
