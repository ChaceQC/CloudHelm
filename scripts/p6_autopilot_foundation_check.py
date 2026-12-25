"""Directed WSL real-PostgreSQL + DBOS verification for Stage 1.1 autopilot foundation."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
import importlib
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest import TestCase

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.autopilot import admit_task, enqueue_autopilot
from modules.collaboration.input_commands import bind_initial_input_in_uow
from modules.collaboration.lifecycle_commands import create_task
from modules.collaboration.reference_inputs import register_reference_inputs_in_uow
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.policy import ROLE_ACTIONS
from modules.projects.commands import ProjectApplication
from modules.projects.reference_assets import load_reference_assets
from modules.projects.source_commands import SourceImportApplication
from modules.sync.application import SyncApplication
from modules.workflow.autopilot import (
    AutopilotFailure, AutopilotOutcome, AutopilotRuntime, clear_autopilot_handlers,
    register_autopilot_handler, register_autopilot_workflows, run_autopilot_job,
)
from modules.workflow.preflight import workflow_inventory
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workflow.version import (
    APPLICATION_NAME, APPLICATION_VERSION, AUTOPILOT_QUEUE, AUTOPILOT_WORKFLOW, DBOS_SCHEMA,
)
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.source_import import ReferenceSourceImporter
from packages.contracts.p1.identity_requests import (
    CreateProjectApiRequest, CreateUserRequest, DisableUserRequest, GrantProjectRoleRequest,
    IssueSessionRequest, RevokeProjectRoleRequest,
)
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_internal import BindInitialTaskInputRequest, InvalidateTaskInputRequest
from packages.contracts.p1.task_requests import (
    CancelTaskRequest, CreateTaskRequest, PauseTaskRequest, ResumeTaskRequest, StartTaskRequest, TaskBudget,
)
from packages.contracts.p1.workspace_candidates import CandidateFreezeSpec, workspace_runtime_scope_id
from packages.contracts.p1.workspace_requests import CreateWorkspaceRequest
from packages.contracts.p2.handoffs import WorkspaceHandoffRecord
from scripts.p4_sessions_fixture import PROJECT, ROOT, guard, isolated_hub, services


def _issue_actor(maintenance: IdentityMaintenance, control_engine, runtime_dir: Path, user_id: str):
    maintenance.create_user(CreateUserRequest(user_id=user_id, display_name=user_id))
    cred_path = runtime_dir / f"{user_id}-session"
    maintenance.issue_session(IssueSessionRequest(user_id=user_id, credential_file=str(cred_path)))
    bearer = SecretStr(cred_path.read_text(encoding="utf-8").strip())
    with UnitOfWork(control_engine) as uow:
        actor = authenticate_current(uow, bearer)
    return actor, bearer.get_secret_value()


def _create_bound_task(
    hub, actor, *, project_revision: int, inputs, key: str,
    collaboration_mode: str = "single", is_internal: bool = False,
):
    with UnitOfWork(hub.api.normal) as uow:
        created = create_task(
            uow, actor, PROJECT,
            CreateTaskRequest(
                expected_project_revision=project_revision,
                declaration=inputs.declaration,
                collaboration_mode=collaboration_mode,
            ),
            f"{key}-create",
            is_internal=is_internal,
        )
        assert created.status_code == 201, created.body.code
        bound = bind_initial_input_in_uow(
            uow, actor, created.body.task_id,
            BindInitialTaskInputRequest(
                **guard(created.body),
                input_set_ref=inputs.input_set_ref,
            ),
            idempotency_key=f"{key}-bind",
        )
        assert bound.status_code == 200, bound.body.code
        return bound.body


def _start_and_ready(hub, actor, bound_result, key: str):
    started = hub.tasks.start(actor, bound_result.task_id, StartTaskRequest(**guard(bound_result)),
                              idempotency_key=f"{key}-start")
    assert started.status_code == 202, started.body.code
    worker_tasks = type(hub.tasks)(hub.worker.normal, hub.worker.control, hub.client)
    ready = worker_tasks.run_initial(started.body.command_id)
    assert ready.outcome == "ready", ready.code
    return started.body, ready


def _job_row(engine, workflow_id: str):
    with UnitOfWork(engine) as uow:
        return uow.connection.execute(select(autopilot_jobs).where(
            autopilot_jobs.c.workflow_id == workflow_id,
        )).mappings().one()


def _check_project_automation(hub, owner_token: str, outsider_token: str):
    app = importlib.import_module("services.hub-api.app").create_app()
    preview_installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
    app.state.runtime = SimpleNamespace(
        pools=hub.api,
        projects=ProjectApplication(hub.api.normal),
        sync_epoch="p6-epoch",
        preview_environments=SimpleNamespace(installation=preview_installation),
    )
    client = TestClient(app)
    owner_headers = {
        "Authorization": f"Bearer {owner_token}",
        "X-CloudHelm-Api-Schema": "p1-hub-api-r30",
    }
    outsider_headers = {
        "Authorization": f"Bearer {outsider_token}",
        "X-CloudHelm-Api-Schema": "p1-hub-api-r30",
    }
    try:
        resp = client.get(f"/api/projects/{PROJECT}/automation-settings", headers=owner_headers)
        assert resp.status_code == 200, resp.text
        defaults = resp.json()
        assert defaults["automation"] == {
            "default_budget_amount": "10",
            "default_budget_currency": "USD",
            "default_collaboration_mode": "single",
            "max_auto_continue_rounds": 8,
            "max_auto_rework_attempts": 3,
            "incident_investigation_budget_amount": "2",
            "default_deployment_binding_ids": [],
            "delivery_policy": {
                "target_branch": None, "acceptance": "project", "release": "after_acceptance",
                "auto_deploy": False, "monitoring": "disabled", "incident_actions": ["investigate"],
            },
            "web_access_enabled": False,
            "web_allowed_domains": [],
            "default_human_test": "disabled",
            "default_human_test_skip_allowed": False,
        }, defaults

        assert client.get(f"/api/projects/{PROJECT}/automation-settings", headers=outsider_headers).status_code == 403

        updated_settings = ProjectAutomationSettings(
            default_budget_amount="25.5",
            default_budget_currency="CNY",
            default_collaboration_mode="multi",
            max_auto_continue_rounds=12,
            max_auto_rework_attempts=4,
            incident_investigation_budget_amount="3.5",
            default_deployment_binding_ids=(),
        )
        body = UpdateProjectAutomationRequest(
            expected_project_revision=defaults["project_revision"],
            automation=updated_settings,
        ).model_dump(mode="json")
        post = client.post(
            f"/api/projects/{PROJECT}/automation-settings",
            headers={**owner_headers, "Idempotency-Key": "auto-cfg-1"},
            json=body,
        )
        assert post.status_code == 200, post.text
        post_data = post.json()
        assert post_data["outcome"] == "automation_updated", post_data
        assert post_data["project"]["automation"]["default_budget_amount"] == "25.5"
        assert post_data["project"]["automation"]["default_collaboration_mode"] == "multi"
        next_revision = post_data["project"]["revision"]
        assert next_revision == defaults["project_revision"] + 1

        replay = client.post(
            f"/api/projects/{PROJECT}/automation-settings",
            headers={**owner_headers, "Idempotency-Key": "auto-cfg-1"},
            json=body,
        )
        assert replay.status_code == 200 and replay.json() == post_data

        stale = client.post(
            f"/api/projects/{PROJECT}/automation-settings",
            headers={**owner_headers, "Idempotency-Key": "auto-cfg-stale"},
            json=body,
        )
        assert stale.status_code == 409 and stale.json()["code"] == "resource_revision_conflict", stale.text

        bad_binding = UpdateProjectAutomationRequest(
            expected_project_revision=next_revision,
            automation=updated_settings.model_copy(update={"default_deployment_binding_ids": ("missing-binding",)}),
        ).model_dump(mode="json")
        invalid = client.post(
            f"/api/projects/{PROJECT}/automation-settings",
            headers={**owner_headers, "Idempotency-Key": "auto-cfg-bad-binding"},
            json=bad_binding,
        )
        assert invalid.status_code == 409 and invalid.json()["code"] == "deployment_binding_not_found", invalid.text

        denied = client.post(
            f"/api/projects/{PROJECT}/automation-settings",
            headers={**outsider_headers, "Idempotency-Key": "auto-cfg-outsider"},
            json={**body, "expected_project_revision": next_revision},
        )
        assert denied.status_code == 403, denied.text
        return next_revision
    finally:
        client.close()


def _check_real_dbos_execution(fixture, hub, task_id: str, source_command_id: str):
    calls: list[str] = []
    clear_autopilot_handlers()
    register_autopilot_handler(
        "task.after_agent_run",
        lambda ctx: (calls.append(ctx.workflow_id), AutopilotOutcome("completed", "test_applied"))[1],
        admit_task,
    )
    with UnitOfWork(hub.api.normal) as uow:
        wf_id = enqueue_autopilot(
            uow, hub.client, "task.after_agent_run", task_id, source_command_id, "auto-dbos-real-1",
        )
        wf_id_dup = enqueue_autopilot(
            uow, hub.client, "task.after_agent_run", task_id, source_command_id, "auto-dbos-real-1",
        )
        assert wf_id == wf_id_dup
        try:
            enqueue_autopilot(
                uow, hub.client, "task.start_initial", task_id, source_command_id, "auto-dbos-real-1",
            )
        except ValueError as error:
            assert str(error) == "autopilot_dedupe_conflict", str(error)
        else:
            raise AssertionError("expected_dedupe_conflict")

    with UnitOfWork(hub.worker.control) as uow:
        inv = workflow_inventory(uow.connection, hub.client, fixture.baseline.installation_id)
        assert not inv["issues"], inv["issues"]
        matched = [row for row in inv["workflows"] if row["workflow_id"] == wf_id]
        assert len(matched) == 1 and matched[0]["compatible"] and matched[0]["queue"] == AUTOPILOT_QUEUE, matched
        assert matched[0]["name"] == AUTOPILOT_WORKFLOW and matched[0]["business_kind"] == "autopilot"

    system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
    try:
        DBOS(config=DBOSConfig(
            name=APPLICATION_NAME,
            application_version=APPLICATION_VERSION,
            executor_id=f"cloudhelm-hub-{fixture.baseline.installation_id}",
            system_database_engine=system_engine,
            dbos_system_schema=DBOS_SCHEMA,
            run_migrations=False,
            serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=True,
            max_executor_threads=2,
            sys_db_polling_concurrency=1,
            enable_otlp=False,
            enable_patching=False,
            log_level="CRITICAL",
            console_log_level="CRITICAL",
        ))
        register_autopilot_workflows(AutopilotRuntime(
            engine=hub.worker.normal,
            control_engine=hub.worker.control,
            client=hub.client,
        ))
        DBOS.listen_queues((AUTOPILOT_QUEUE,))
        DBOS.launch()
        DBOS.register_queue(AUTOPILOT_QUEUE, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.2)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            row = _job_row(hub.worker.control, wf_id)
            if row["state"] != "queued":
                break
            time.sleep(0.1)
        else:
            raise AssertionError("autopilot_dbos_execution_timeout")
    finally:
        DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
        system_engine.dispose()

    row = _job_row(hub.worker.control, wf_id)
    assert row["state"] == "completed" and row["reason_code"] == "test_applied" and row["attempts"] == 1, dict(row)
    assert calls == [wf_id], calls

    # Simulate duplicate delivery / replay after completion: handler must not run again.
    replay = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_id)
    assert replay["state"] == "completed" and calls == [wf_id], (replay, calls)
    with UnitOfWork(hub.worker.control) as uow:
        assert uow.connection.scalar(select(func.count()).select_from(autopilot_jobs).where(
            autopilot_jobs.c.dedupe_key == "auto-dbos-real-1",
        )) == 1
        assert uow.connection.scalar(select(func.count()).select_from(workflow_bindings).where(
            workflow_bindings.c.workflow_id == wf_id,
        )) == 1


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        maintenance = IdentityMaintenance(admin)
        with services(fixture, owner_session_id) as hub:
            owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
            outsider_actor, outsider_token = _issue_actor(maintenance, hub.api.control, fixture.runtime_dir, "outsider")
            dev_a_actor, _ = _issue_actor(maintenance, hub.api.control, fixture.runtime_dir, "dev-a")
            dev_b_actor, _ = _issue_actor(maintenance, hub.api.control, fixture.runtime_dir, "dev-b")
            _ = outsider_actor

            projects_app = ProjectApplication(hub.api.normal)
            created_project = projects_app.create_project(
                hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="自动流水线"),
                idempotency_key="p6-create-project",
            )
            assert created_project.status_code == 201, created_project.body.code
            project_rev = _check_project_automation(hub, owner_token, outsider_token)

            imports = SourceImportApplication(hub.api.normal, hub.api.control)
            accepted = imports.import_reference(
                hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
                idempotency_key="p6-import-ref",
            )
            assert accepted.status_code == 202, accepted.body.code
            worker_imports = SourceImportApplication(hub.worker.normal, hub.worker.control)
            with closing(ReferenceSourceImporter(
                hub.directory / "git", ROOT, worker_imports.resolve_import_operation,
            )) as importer:
                importer.import_reference(accepted.body.operation_id)
                registration = worker_imports.finish_import(accepted.body.operation_id, importer)
            project_rev = accepted.body.project_revision

            assets = load_reference_assets(ROOT)
            with UnitOfWork(hub.api.normal) as uow:
                inputs = register_reference_inputs_in_uow(
                    uow, hub.actor, PROJECT, registration, assets,
                    title="自动底座验证任务", goal="验证阶段推导和自动推进入口检查。",
                    budget=TaskBudget(amount="10", currency="USD"),
                )

            # 1. Task fields, internal filtering, and stage / attention derivation.
            multi_bound = _create_bound_task(
                hub, hub.actor, project_revision=project_rev, inputs=inputs,
                key="task-multi", collaboration_mode="multi",
            )
            internal_bound = _create_bound_task(
                hub, hub.actor, project_revision=project_rev, inputs=inputs,
                key="task-internal", collaboration_mode="single", is_internal=True,
            )
            sync = SyncApplication(hub.api.control, "p6-sync-epoch")
            snap = sync.snapshot(hub.actor, PROJECT)
            snap_ids = {item.task_id for item in snap.tasks}
            assert multi_bound.task_id in snap_ids and internal_bound.task_id not in snap_ids, snap_ids
            assert snap.project.automation.default_budget_amount == "25.5"

            internal_view = hub.tasks.query(hub.actor, internal_bound.task_id)
            assert internal_view.is_internal is True and internal_view.stage == "starting"

            multi_draft_view = hub.tasks.query(hub.actor, multi_bound.task_id)
            assert multi_draft_view.collaboration_mode == "multi" and multi_draft_view.stage == "starting"
            multi_started = hub.tasks.start(
                hub.actor, multi_bound.task_id, StartTaskRequest(**guard(multi_bound)),
                idempotency_key="task-multi-start",
            )
            assert multi_started.status_code == 202
            assert hub.tasks.query(hub.actor, multi_bound.task_id).stage == "starting"
            worker_tasks = type(hub.tasks)(hub.worker.normal, hub.worker.control, hub.client)
            assert worker_tasks.run_initial(multi_started.body.command_id).outcome == "ready"
            multi_ready_view = hub.tasks.query(hub.actor, multi_bound.task_id)
            assert multi_ready_view.stage == "planning" and multi_ready_view.attention is None, multi_ready_view

            # 2. Real DBOS execution + dedupe check on a single-mode task.
            single_bound = _create_bound_task(
                hub, hub.actor, project_revision=project_rev, inputs=inputs,
                key="task-single", collaboration_mode="single",
            )
            single_start, _ = _start_and_ready(hub, hub.actor, single_bound, "task-single")
            single_view = hub.tasks.query(hub.actor, single_bound.task_id)
            assert single_view.stage == "developing" and single_view.attention is None, single_view
            _check_real_dbos_execution(fixture, hub, single_bound.task_id, single_start.command_id)

            # 3. Entry-check brakes: pause, cancel, handoff, revoke role, disable user, invalidate input.
            blocked_calls: list[str] = []
            clear_autopilot_handlers()
            register_autopilot_handler(
                "task.after_agent_run",
                lambda ctx: (blocked_calls.append(ctx.workflow_id), AutopilotOutcome("completed", "should_not_run"))[1],
                admit_task,
            )

            # 3a. Pause brake + stage check
            with UnitOfWork(hub.api.normal) as uow:
                wf_pause = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", single_bound.task_id,
                    single_start.command_id, "auto-brake-pause",
                )
            paused = hub.tasks.pause(
                hub.actor, single_bound.task_id, PauseTaskRequest(**guard(hub.tasks.query(hub.actor, single_bound.task_id))),
                idempotency_key="pause-single",
            )
            assert paused.status_code == 202, paused.body.code
            paused_view = hub.tasks.query(hub.actor, single_bound.task_id)
            assert paused_view.stage == "needs_attention" and paused_view.attention is not None
            assert paused_view.attention.kind == "paused" and paused_view.attention.code == "task_paused"
            res_pause = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_pause)
            assert res_pause["state"] == "waiting_user" and res_pause["reason_code"] == "task_paused", res_pause

            # Resume for handoff & cancel checks
            resumed = hub.tasks.resume(
                hub.actor, single_bound.task_id, ResumeTaskRequest(**guard(paused_view)),
                idempotency_key="resume-single",
            )
            assert resumed.status_code == 200 and hub.tasks.query(hub.actor, single_bound.task_id).stage == "developing"

            # 3b. Active workspace handoff brake + stage check
            ws_app = WorkspaceApplication(hub.api.normal, hub.api.control, runtime_scope_for=workspace_runtime_scope_id)
            cur = hub.tasks.query(hub.actor, single_bound.task_id)
            ws = ws_app.create(
                hub.actor, single_bound.task_id,
                CreateWorkspaceRequest(**guard(cur), input_set_ref=inputs.input_set_ref),
                idempotency_key="ws-single",
            )
            assert ws.status_code == 201, ws.body.code
            with UnitOfWork(hub.api.normal) as uow:
                wf_handoff = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", single_bound.task_id,
                    single_start.command_id, "auto-brake-handoff",
                )
                handoff_record = WorkspaceHandoffRecord(
                    handoff_id="handoff-p6-1",
                    workspace_id=ws.body.workspace_id,
                    task_id=single_bound.task_id,
                    human_user_id="owner",
                    reason="manual_fix",
                    state="human_owned",
                    takeover_spec=CandidateFreezeSpec(
                        binding=ws.body.binding,
                        materialization_operation_id="mat-op-1",
                        candidate_id="cand-baseline-1",
                        expected_manifest_digest="sha256:" + ("0" * 64),
                        runtime_scope_id=workspace_runtime_scope_id(ws.body.binding),
                    ),
                    created_at=datetime.now(UTC),
                )
                uow.connection.execute(insert(workspace_handoffs).values(
                    handoff_id=handoff_record.handoff_id,
                    workspace_id=handoff_record.workspace_id,
                    task_id=handoff_record.task_id,
                    state=handoff_record.state,
                    record_json=handoff_record.model_dump(mode="json"),
                ))
            handoff_view = hub.tasks.query(hub.actor, single_bound.task_id)
            assert handoff_view.stage == "needs_attention" and handoff_view.attention is not None
            assert handoff_view.attention.kind == "human_handoff"
            res_handoff = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_handoff)
            assert (res_handoff["state"], res_handoff["reason_code"]) == (
                "waiting_user", "workspace_handoff_active",
            ), res_handoff

            # 3c. Cancel brake + stage check
            cancel_bound = _create_bound_task(
                hub, hub.actor, project_revision=project_rev, inputs=inputs, key="task-cancel",
            )
            cancel_start, _ = _start_and_ready(hub, hub.actor, cancel_bound, "task-cancel")
            with UnitOfWork(hub.api.normal) as uow:
                wf_cancel = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", cancel_bound.task_id,
                    cancel_start.command_id, "auto-brake-cancel",
                )
            cur = hub.tasks.query(hub.actor, cancel_bound.task_id)
            cancelled = hub.tasks.cancel(
                hub.actor, cancel_bound.task_id,
                CancelTaskRequest(
                    expected_version=cur.version,
                    expected_control_revision=cur.control_revision,
                    cancel_reason="user_stopped",
                ),
                idempotency_key="cancel-task",
            )
            assert cancelled.status_code == 202, cancelled.body.code
            cancelling_view = hub.tasks.query(hub.actor, cancel_bound.task_id)
            assert cancelling_view.stage == "needs_attention" and cancelling_view.attention is not None
            assert cancelling_view.attention.kind == "cancelling"
            res_cancel = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_cancel)
            assert res_cancel["state"] == "completed" and res_cancel["reason_code"] == "task_cancelled", res_cancel

            # 3d. Role revocation & permission_revision change brake
            proj_now = sync.snapshot(hub.actor, PROJECT).project
            grant_a = projects_app.grant_role(
                hub.actor, PROJECT,
                GrantProjectRoleRequest(
                    expected_project_revision=proj_now.revision,
                    expected_permission_revision=proj_now.permission_revision,
                    user_id="dev-a",
                    role="developer",
                    actions=tuple(sorted(ROLE_ACTIONS["developer"])),
                ),
                idempotency_key="grant-dev-a",
            )
            assert grant_a.status_code == 200, grant_a.body.code
            proj_now = grant_a.body.project
            binding_a = grant_a.body.role_binding.binding_id

            dev_a_bound = _create_bound_task(
                hub, dev_a_actor, project_revision=proj_now.revision, inputs=inputs, key="task-dev-a",
            )
            dev_a_start, _ = _start_and_ready(hub, dev_a_actor, dev_a_bound, "task-dev-a")
            with UnitOfWork(hub.api.normal) as uow:
                wf_revoke = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", dev_a_bound.task_id,
                    dev_a_start.command_id, "auto-brake-revoke",
                )
            revoke_a = projects_app.revoke_role(
                hub.actor, PROJECT,
                RevokeProjectRoleRequest(
                    expected_project_revision=proj_now.revision,
                    expected_permission_revision=proj_now.permission_revision,
                    binding_id=binding_a,
                ),
                idempotency_key="revoke-dev-a",
            )
            assert revoke_a.status_code == 200, revoke_a.body.code
            proj_now = revoke_a.body.project
            res_revoke = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_revoke)
            assert (res_revoke["state"], res_revoke["reason_code"]) == (
                "waiting_user", "permission_revision_changed",
            ), res_revoke

            # 3e. Disabled user brake (permission_revision unchanged)
            grant_b = projects_app.grant_role(
                hub.actor, PROJECT,
                GrantProjectRoleRequest(
                    expected_project_revision=proj_now.revision,
                    expected_permission_revision=proj_now.permission_revision,
                    user_id="dev-b",
                    role="developer",
                    actions=tuple(sorted(ROLE_ACTIONS["developer"])),
                ),
                idempotency_key="grant-dev-b",
            )
            assert grant_b.status_code == 200, grant_b.body.code
            proj_now = grant_b.body.project
            dev_b_bound = _create_bound_task(
                hub, dev_b_actor, project_revision=proj_now.revision, inputs=inputs, key="task-dev-b",
            )
            dev_b_start, _ = _start_and_ready(hub, dev_b_actor, dev_b_bound, "task-dev-b")
            with UnitOfWork(hub.api.normal) as uow:
                wf_disable = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", dev_b_bound.task_id,
                    dev_b_start.command_id, "auto-brake-disable",
                )
            maintenance.disable_user(DisableUserRequest(user_id="dev-b"))
            with TestCase().assertRaisesRegex(AutopilotFailure, "^identity_not_current$"):
                run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_disable)
            with hub.worker.control.connect() as db:
                assert db.execute(select(autopilot_jobs.c.state, autopilot_jobs.c.reason_code).where(
                    autopilot_jobs.c.workflow_id == wf_disable,
                )).one() == ("failed", "identity_not_current")

            # 3f. Input invalidation brake
            inv_bound = _create_bound_task(
                hub, hub.actor, project_revision=proj_now.revision, inputs=inputs, key="task-invalid-input",
            )
            inv_start, _ = _start_and_ready(hub, hub.actor, inv_bound, "task-invalid-input")
            with UnitOfWork(hub.api.normal) as uow:
                wf_input = enqueue_autopilot(
                    uow, hub.client, "task.after_agent_run", inv_bound.task_id,
                    inv_start.command_id, "auto-brake-input",
                )
            cur = hub.tasks.query(hub.actor, inv_bound.task_id)
            invalidated = hub.tasks.invalidate_input(
                hub.actor, inv_bound.task_id,
                InvalidateTaskInputRequest(
                    **guard(cur),
                    change_ref=inputs.declaration.requirement_ref,
                    reason="requirement_changed",
                ),
                idempotency_key="invalidate-input",
            )
            assert invalidated.status_code == 200, invalidated.body.code
            inv_view = hub.tasks.query(hub.actor, inv_bound.task_id)
            assert inv_view.stage == "needs_attention" and inv_view.attention is not None
            assert inv_view.attention.kind == "input_review"
            res_input = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_input)
            assert res_input["state"] == "waiting_user" and res_input["reason_code"] == "input_not_current", res_input

            assert not blocked_calls, blocked_calls
            return {
                "project_automation_crud": True,
                "internal_task_filtered_in_snapshot": True,
                "task_stage_and_attention": True,
                "dbos_workflow_inventory_compatible": True,
                "dbos_real_enqueue_and_single_execution": True,
                "dedupe_conflict_rejected": True,
                "brakes_verified": [
                    "task_paused",
                    "workspace_handoff_active",
                    "task_cancelled",
                    "permission_revision_changed",
                    "identity_not_current",
                    "input_not_current",
                ],
            }
    finally:
        clear_autopilot_handlers()
        admin.dispose()


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "method": "p6-autopilot-foundation-r1",
        "status": "passed",
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
