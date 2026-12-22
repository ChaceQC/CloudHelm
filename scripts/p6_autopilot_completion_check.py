"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.4 auto-merge and auto-completion."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from functools import partial
import hashlib
import importlib
import json
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
import rfc8785
from sqlalchemy import insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.autopilot_handlers import register_agent_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.records import contract_digest, read_fact_source, read_registered_reference, reference_key, register_fact_source
from modules.collaboration.reference_inputs import ReferenceTaskApplication, _archive, _ref
from modules.collaboration.tables import task_operation_links, tasks as tasks_table, work_items
from modules.collaboration.workflows import register_task_workflows
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.receipts import (
    _CONTENT_PROOF, _EXECUTION_PROOF, _VerifiedBuildContent, _VerifiedBuildObservation,
    register_verified_build_content, register_verified_build_observation,
)
from modules.delivery.workflows import register_build_workflows
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.candidates import FixedCandidateApplication
from modules.integration.git_merge import MergeGitStore
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_tables import merge_queue
from modules.integration.reference_acceptance import _PHASE_CHECKS
from modules.integration.verification import (
    VerificationApplication, _append as append_verification_event, verification_assets, verification_scope,
)
from modules.integration.workflows import register_merge_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.projects.source_tables import project_git_sources
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p1.build_records import (
    BuildArtifactRecord, BuildExecutionArtifact, BuildExecutionObservation,
)
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_facts import (
    EnvironmentMetadata, HumanPolicyMetadata, InputSetMetadata, MethodMetadata, TaskFactSource,
)
from packages.contracts.p1.task_internal import BindInitialTaskInputRequest
from packages.contracts.p1.task_requests import CreateTaskRequest, StartTaskRequest
from packages.contracts.p1.workspace_git import RegisteredGitSource
from packages.contracts.p2.candidates import FixCandidateRequest
from packages.contracts.p2.human_tests import HumanTestConclusionRequest, StartHumanTestRequest
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, MergeQueueEntry, ReviewMergeRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.verification import FinalizeVerificationRequest, VerificationPhase
from scripts.p4_sessions_fixture import PROJECT, ROOT, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")
ZERO_DIGEST = "sha256:" + ("0" * 64)


def _sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    call = {
        "index": 0, "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    chunk = {"id": f"mock-{call_id}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125}},
    ]
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _extract_round_state(messages: list[dict]) -> tuple[dict, list[tuple[str, dict]]]:
    round_start = -1
    round_ctx: dict = {}
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            text = msg["content"]
            start = text.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(text[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and "task_id" in parsed:
                    round_start = idx
                    round_ctx = parsed
    tail = messages[round_start + 1:] if round_start >= 0 else messages
    by_id: dict[str, str] = {}
    out: list[tuple[str, dict]] = []
    for msg in tail:
        for tc in msg.get("tool_calls") or ():
            by_id[tc["id"]] = tc["function"]["name"]
        if msg.get("role") == "tool":
            name = by_id.get(msg.get("tool_call_id", ""), "")
            try:
                content = json.loads(msg["content"])
            except Exception:
                content = {}
            out.append((name, content))
    return round_ctx, out


class FastDevRouter:
    """Deterministic mock model that makes a small real code edit and submits a valid candidate."""

    _SOLO_FILES = (
        "backend/app/schemas.py",
        "backend/app/readiness.py",
        "backend/app/models.py",
        "backend/app/main.py",
        "backend/app/database.py",
    )

    def __init__(self) -> None:
        self.seq = 0
        self._file_by_task: dict[str, str] = {}

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def _solo_file_for(self, task_id: str) -> str:
        if task_id not in self._file_by_task:
            idx = len(self._file_by_task) % len(self._SOLO_FILES)
            self._file_by_task[task_id] = self._SOLO_FILES[idx]
        return self._file_by_task[task_id]

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, returns = _extract_round_state(body["messages"])
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            return _sse_tool_call(model, self._next_id("plan"), "final_result", {
                "reason": "plan_ready",
                "summary": "拆分为后端、前端两个并行开发工作项。",
                "next_action": "自动保存分工并同时启动前后端开发。",
                "plan": {
                    "contract": "前后端分离并行开发并自动合入完成。",
                    "developers": [
                        {
                            "key": "backend", "goal": f"后端改动：{goal}", "deliverable": "后端接口",
                            "writable_paths": ["backend/app/routes.py"], "depends_on": [],
                        },
                        {
                            "key": "frontend", "goal": f"前端改动：{goal}", "deliverable": "前端页面",
                            "writable_paths": ["frontend/src/App.tsx"], "depends_on": [],
                        },
                    ],
                },
            })

        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if not workspace_id:
            return _sse_tool_call(model, self._next_id("done-no-ws"), "final_result", {
                "reason": "continue_required", "summary": "等待工作区就绪", "next_action": "继续",
            })

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("cand-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已修改代码并提交候选版本。",
                "next_action": "自动入合并队列并验收合入。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        writable = ctx.get("writable_paths") or []
        task_id = str(ctx.get("task_id") or "")
        target_path = writable[0] if writable and writable[0] not in {".", ""} else self._solo_file_for(task_id)
        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            op_id = last_patch.get("operation_id")
            if op_id and not any(n == "await_operation" and c.get("operation_id") == op_id for n, c in returns):
                return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {"operation_id": op_id})
            patch_idx = max(i for i, (n, _) in enumerate(returns) if n == "workspace_apply_patch")
            post_statuses = [c for i, (n, c) in enumerate(returns) if n == "workspace_status" and i > patch_idx]
            if post_statuses:
                st = post_statuses[-1]
                b = st["binding"]
                return _sse_tool_call(model, self._next_id("submit"), "workspace_submit_candidate", {
                    "workspace_id": b["workspace_id"],
                    "expected_workspace_revision": b["workspace_revision"],
                    "expected_write_generation": b["write_generation"],
                    "expected_manifest_digest": st["manifest_digest"],
                })
            return _sse_tool_call(model, self._next_id("status-post"), "workspace_status", {"workspace_id": workspace_id})

        last_status = next((c for n, c in reversed(returns) if n == "workspace_status"), None)
        if last_status is None:
            return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {"workspace_id": workspace_id})
        last_read = next((c for n, c in reversed(returns) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("read-file"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": target_path,
            })
        first_line = last_read["content"].splitlines()[0]
        prefix = "// " if target_path.endswith((".ts", ".tsx")) else "# "
        b = last_status["binding"]
        return _sse_tool_call(model, self._next_id("patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": target_path,
            "expected_workspace_revision": b["workspace_revision"],
            "expected_write_generation": b["write_generation"],
            "expected_manifest_digest": last_status["manifest_digest"],
            "expected_file_digest": last_read["digest"],
            "old_text": first_line,
            "new_text": f"{first_line}\n{prefix}p6-14-edit-{self.seq}",
        })


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fast_build(engineering, operation_id: str) -> dict:
    """Register genuine, contract-valid build artifacts and execution receipt in milliseconds (no Docker)."""
    with UnitOfWork(engineering.engine) as uow:
        _, record = read_build_intent(uow.connection, operation_id)
        now = datetime.now(UTC)
        artifacts = []
        exec_artifacts = []
        for role in ("backend", "frontend", "postgres"):
            archive_digest = _sha(f"archive:{operation_id}:{role}")
            manifest_digest = _sha(f"manifest:{operation_id}:{role}")
            config_digest = _sha(f"config:{operation_id}:{role}")
            storage_id = "oci-" + archive_digest[7:]
            content_ref = EngineeringRef(
                kind="artifact", object_id=storage_id, revision="p1-oci-artifact-r1",
                authority="artifacts", digest=archive_digest, digest_algorithm="sha256",
            )
            artifacts.append(BuildArtifactRecord(
                role=role, storage_id=storage_id, content_ref=content_ref,
                archive_digest=archive_digest, archive_bytes=2048,
                platform="linux/amd64", manifest_digest=manifest_digest,
                config_digest=config_digest, image_id=config_digest,
            ))
            exec_artifacts.append(BuildExecutionArtifact(
                role=role, storage_id=storage_id, manifest_digest=manifest_digest,
                config_digest=config_digest, loaded_image_id=config_digest,
                docker_identity_kind="oci_config", platform="linux/amd64",
            ))
        verified_content = _VerifiedBuildContent(
            operation_id=operation_id, build_input_digest=record.build_input_digest,
            artifacts=tuple(artifacts), observed_at=now, _proof=_CONTENT_PROOF,
        )
        register_verified_build_content(uow, operation_id, verified_content)
        method_ref = EngineeringRef(
            kind="method", object_id="fast-build-method", revision="1",
            authority="execution", digest=_sha("fast-build-method"), digest_algorithm="sha256",
        )
        observation = BuildExecutionObservation(
            observation_id="obs-" + uuid4().hex,
            operation_id=operation_id,
            request_digest=record.request_digest,
            build_input_digest=record.build_input_digest,
            executor_instance_id="fast-builder-1",
            executor_generation=1,
            closure="ended_reconciled",
            exit_code=0,
            artifacts=tuple(exec_artifacts),
            method_ref=method_ref,
            observed_at=now,
        )
        register_verified_build_observation(
            uow, operation_id, _VerifiedBuildObservation(observation=observation, _proof=_EXECUTION_PROOF),
        )
    return {"operation_id": operation_id, "state": "succeeded"}


def _fast_final_verification(
    pools, actor, task_id, build_operation_id, entry_id, run_id, *, project_actor, engineering, progress=None,
):
    """Run real FixedCandidateApplication.fix and VerificationApplication.finalize with fast in-process phases."""
    _ = engineering, progress
    with UnitOfWork(pools.control) as uow:
        _, record = read_build_intent(uow.connection, build_operation_id)
        view = build_view(uow.connection, record)
    assert view.state == "succeeded" and view.content_verified
    project_id = record.project_id
    assets = verification_assets(ROOT, record.fixed_inputs.definition.acceptance_assets_ref)
    setup = MethodMetadata(description="Fast in-process formal verification harness for Stage 1.4.")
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

    from modules.identity.actors import AuthoritativeResource
    from modules.identity.authorization import authorize_current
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
            phase_id = f"verification-phase-{run_id}-{phase_name}"
            phase_obj = VerificationPhase(
                phase_id=phase_id, project_id=project_id, task_id=task_id,
                candidate_id=candidate.candidate_id, round_id=run_id, phase=phase_name,
                setup_evidence_ref=env_ref, asset_bundle_digest=assets.bundle_digest,
                passed_check_ids=check_ids, failed_check_ids=(), integrity_errors=(),
                exit_code=0, output_digest=_sha(phase_id), observed_at=now,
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


def _wait_until(predicate, *, timeout: float = 60.0, label: str = "condition", on_timeout=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.04)
    detail = on_timeout() if on_timeout is not None else ""
    raise AssertionError(f"timeout_waiting_for_{label}: {detail}")


def _target_branch_tip(git_root, engine, project_id: str) -> str:
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(select(project_git_sources).where(
            project_git_sources.c.project_id == project_id,
        )).mappings().one()
        source = RegisteredGitSource.model_validate(row["source_json"])
    git = GitObjectStore(git_root)
    try:
        git.register_source(source)
        return MergeGitStore(git).current_tip(source)
    finally:
        git.close()


def _task_debug(engine, task_id: str, system_engine=None) -> str:
    with UnitOfWork(engine) as uow:
        task = uow.connection.execute(select(
            tasks_table.c.state, tasks_table.c.version, tasks_table.c.completion_report_id,
        ).where(tasks_table.c.task_id == task_id)).mappings().one_or_none()
        jobs = uow.connection.execute(select(
            autopilot_jobs.c.action, autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
        ).where(autopilot_jobs.c.subject_id == task_id).order_by(autopilot_jobs.c.created_at)).mappings().all()
        merges = uow.connection.execute(select(
            merge_queue.c.entry_id, merge_queue.c.state,
        ).where(merge_queue.c.task_id == task_id)).mappings().all()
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
    return json.dumps({"task": dict(task) if task else None,
                       "jobs": [dict(j) for j in jobs], "merges": [dict(m) for m in merges],
                       "dbos": dbos_err}, ensure_ascii=False)


def _create_human_gate_task(hub, projects_app, source_reg, task_app, *, title: str, goal: str, key: str) -> str:
    """Create and directly start a task whose HumanPolicyMetadata requires explicit human conclusion."""
    from modules.collaboration.reference_inputs import register_reference_inputs_in_uow
    from modules.collaboration.lifecycle_commands import create_task, start_task_in_uow
    from modules.collaboration.input_commands import bind_initial_input_in_uow
    from modules.identity.actors import AuthoritativeResource
    from modules.identity.authorization import authorize_current
    from modules.projects.queries import get_project
    from modules.projects.reference_assets import load_reference_assets
    from packages.contracts.p1.task_requests import TaskBudget

    assets = load_reference_assets(ROOT)
    with UnitOfWork(hub.api.normal) as uow:
        project_rev = get_project(uow, hub.actor, PROJECT).revision
        base = register_reference_inputs_in_uow(
            uow, hub.actor, PROJECT, source_reg, assets,
            title=title, goal=goal, budget=TaskBudget(amount="10", currency="USD"),
        )
        resource = AuthoritativeResource(PROJECT, "project", PROJECT)
        archive = authorize_current(uow, hub.actor, resource, "fact.archive")
        old_policy = read_registered_reference(uow.connection, PROJECT, base.declaration.human_test_policy_ref)
        gated_policy = HumanPolicyMetadata(is_completion_gate=True, skip_allowed=True)
        policy_ref = _ref("policy", "p6-14-human-gate-policy", "r1", "identity", gated_policy)
        _archive(uow, PROJECT, old_policy.source_id, policy_ref, gated_policy,
                 "human-policy-" + contract_digest(gated_policy), archive)
        declaration = base.declaration.model_copy(update={"human_test_policy_ref": policy_ref})
        old_input = read_registered_reference(uow.connection, PROJECT, base.input_set_ref)
        method_ref = next(ref for ref in old_input.metadata.input_set.references if ref.kind == "method")
        refs = (declaration.requirement_ref, declaration.acceptance_assets_ref, declaration.source_ref,
                declaration.resource_scope_ref, declaration.human_test_policy_ref, method_ref)
        set_digest = input_set_digest(refs)
        input_set = InputSet(input_set_id="p6-14-gated-inputs-" + set_digest[7:], references=refs, set_digest=set_digest)
        input_meta = InputSetMetadata(input_set=input_set)
        input_ref = _ref("input_set", input_set.input_set_id, "p1-reference-task-input-r1", "collaboration", input_meta)
        _archive(uow, PROJECT, old_input.source_id, input_ref, input_meta, set_digest, archive)

        created = create_task(uow, hub.actor, PROJECT, CreateTaskRequest(
            expected_project_revision=project_rev, declaration=declaration, collaboration_mode="single",
        ), key + "-create")
        assert created.status_code == 201, created.body.code
        bound = bind_initial_input_in_uow(uow, hub.actor, created.body.task_id, BindInitialTaskInputRequest(
            expected_version=created.body.version, expected_control_revision=created.body.control_revision,
            expected_input_validity_revision=created.body.input_validity_revision, input_set_ref=input_ref,
        ), idempotency_key=key + "-bind")
        assert bound.status_code == 200, bound.body.code
        started = start_task_in_uow(uow, hub.actor, bound.body.task_id, StartTaskRequest(
            expected_version=bound.body.version, expected_control_revision=bound.body.control_revision,
            expected_input_validity_revision=bound.body.input_validity_revision,
        ), hub.client, idempotency_key=key + "-start")
        assert started.status_code == 202, started.body.code
        return bound.body.task_id


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    with services(fixture, owner_session_id) as hub:
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
        projects_app = ProjectApplication(hub.api.normal)
        created_project = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="自动合入与完成验证"),
            idempotency_key="p6-14-project",
        )
        assert created_project.status_code == 201, created_project.body.code
        project_rev = created_project.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-14-import",
        )
        assert accepted.status_code == 202, accepted.body.code
        worker_imports = SourceImportApplication(hub.worker.normal, hub.worker.control)
        with closing(ReferenceSourceImporter(
            hub.directory / "git", ROOT, worker_imports.resolve_import_operation,
        )) as importer:
            importer.import_reference(accepted.body.operation_id)
            source_reg = worker_imports.finish_import(accepted.body.operation_id, importer)
        project_rev = accepted.body.project_revision

        model_cfg = UpsertModelConfigRequest(
            config_id="p6-14-model",
            display_name="离线合入完成模型",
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
            hub.actor, model_cfg, project_id=PROJECT, idempotency_key="p6-14-model",
        )
        assert m_status == 201, m_result.code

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
            readiness=None,
            stop=lambda uow, session: None,
            can_renew=None,
            create_repair=None,
            preview_blocker=lambda uow: "preview_unavailable_for_fast_check",
            client=hub.client,
        )
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=projects_app,
            tasks=hub.tasks,
            sources=imports,
            merges=api_merges,
            human_tests=human_tests,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-14-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)
        headers = {
            "Authorization": f"Bearer {owner_token}",
            "X-CloudHelm-Api-Schema": "p1-hub-api-r25",
        }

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

        block_merge_for_review_test: set[str] = set()
        original_trigger_merge = importlib.import_module("modules.integration.autopilot_completion").trigger_auto_merge_after_final_check

        def _guarded_trigger_merge(ctx, entry, report_id):
            if ctx.subject_id in block_merge_for_review_test:
                return SimpleNamespace(state="skipped", reason_code="paused_for_review_rejection_test")
            return original_trigger_merge(ctx, entry, report_id)

        clear_autopilot_handlers()
        try:
            with (
                patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport)),
                patch.object(final_verification, "run_final_verification", side_effect=_fast_final_verification),
                patch.object(importlib.import_module("modules.integration.autopilot_handlers"),
                             "trigger_auto_merge_after_final_check", side_effect=_guarded_trigger_merge),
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
                build_op = partial(_fast_build, engineering)
                register_task_workflows(worker_tasks)
                register_workspace_workflows(engineering.workspace_operation)
                register_build_workflows(build_op, check_op)
                register_agent_workflows(worker_agents)
                register_merge_workflows(engineering.merge_operation, check_op, compose_op)
                register_agent_autopilot_handlers()
                register_integration_autopilot_handlers()
                register_autopilot_workflows(AutopilotRuntime(
                    engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client,
                    tasks=worker_tasks, engineering=engineering, agent_runtime=worker_agents,
                ))
                DBOS.listen_queues(QUEUES)
                DBOS.launch()
                for q in QUEUES:
                    DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

                def _wait_completed(tid: str, label: str):
                    def _check():
                        v = hub.tasks.query(hub.actor, tid)
                        return v if v.state == "completed" else None

                    return _wait_until(_check, label=label, on_timeout=lambda: _task_debug(hub.api.control, tid, system_engine))

                # 1. Single developer: POST reference-tasks -> zero manual steps -> completed!
                tip_before_1 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                resp1 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers={**headers, "Idempotency-Key": "p6-14-single"},
                    json={"expected_project_revision": project_rev, "title": "单开发全自动合入完成", "goal": "单开发零干预自动完成"},
                )
                assert resp1.status_code == 201, resp1.text
                t1 = resp1.json()["task"]["task_id"]
                view1 = _wait_completed(t1, "single_task_completed")
                tip_after_1 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                assert tip_after_1 != tip_before_1
                assert view1.stage == "done" and view1.attention is None
                assert all(item.state == "accepted" for item in view1.work_items if item.required)
                report1 = http.get(f"/api/tasks/{t1}/completion-report", headers=headers)
                assert report1.status_code == 200 and report1.json()["report_id"] == view1.completion_report_id
                q1 = api_merges.for_task(hub.actor, t1)
                assert q1.entries[0].state == "merged" and q1.entries[0].review_id is None

                # 2. Multi-agent: POST reference-tasks(multi) -> auto plan -> auto compose -> auto merge -> all required work items accepted -> completed!
                tip_before_2 = tip_after_1
                resp2 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers={**headers, "Idempotency-Key": "p6-14-multi"},
                    json={
                        "expected_project_revision": project_rev,
                        "title": "多 Agent 全自动合入完成",
                        "goal": "前后端并行开发组合后自动合入完成",
                        "collaboration_mode": "multi",
                    },
                )
                assert resp2.status_code == 201, resp2.text
                t2 = resp2.json()["task"]["task_id"]
                view2 = _wait_completed(t2, "multi_task_completed")
                tip_after_2 = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
                assert tip_after_2 != tip_before_2
                required_items_2 = [item for item in view2.work_items if item.required]
                assert len(required_items_2) == 3 and all(item.state == "accepted" for item in required_items_2)
                assert view2.completion_report_id is not None and view2.stage == "done"

                # 3. Explicit human test gate: stops after merge/acceptance, then completes automatically after human skipped conclusion.
                t3 = _create_human_gate_task(
                    hub, projects_app, source_reg, hub.tasks,
                    title="显式人工测试门禁任务", goal="合入后等待人工测试结论再自动完成", key="p6-14-human",
                )
                def _wait_human_gate():
                    v = hub.tasks.query(hub.actor, t3)
                    if (v.state == "active" and v.stage == "needs_attention"
                            and v.attention is not None and v.attention.kind == "human_test"
                            and all(i.state == "accepted" for i in v.work_items if i.required)):
                        return v
                    return None

                view3_wait = _wait_until(
                    _wait_human_gate, label="human_test_gate_pause",
                    on_timeout=lambda: _task_debug(hub.api.control, t3, system_engine),
                )
                q3 = api_merges.for_task(hub.actor, t3)
                assert q3.entries[0].state == "merged" and q3.selected_report_id is not None
                with UnitOfWork(hub.api.control) as uow:
                    from modules.integration.validity import selected_verification
                    t3_row = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == t3)).mappings().one()
                    sel_view = selected_verification(uow.connection, t3_row)
                    cand_id = sel_view.report.candidate_id
                    from modules.integration.candidates import _read as read_fixed_cand
                    from modules.workspaces.preview_profiles import fixed_preview_inputs
                    cfg_ref, ds_ref = fixed_preview_inputs(uow.connection, read_fixed_cand(uow.connection, t3_row, cand_id))
                started_ht = human_tests.start(hub.actor, t3, StartHumanTestRequest(
                    expected_version=view3_wait.version,
                    expected_control_revision=view3_wait.control_revision,
                    expected_input_validity_revision=view3_wait.input_validity_revision,
                    candidate_id=cand_id, test_config_ref=cfg_ref, dataset_ref=ds_ref,
                    tester_id=hub.actor.principal.subject_id,
                ), idempotency_key="p6-14-ht-start")
                view3_after_start = hub.tasks.query(hub.actor, t3)
                human_tests.conclude(hub.actor, started_ht.session.session_id, HumanTestConclusionRequest(
                    expected_version=view3_after_start.version,
                    expected_control_revision=view3_after_start.control_revision,
                    expected_input_validity_revision=view3_after_start.input_validity_revision,
                    expected_session_revision=started_ht.session.revision,
                    conclusion="skipped", skip_reason="fast_check_skip",
                ), idempotency_key="p6-14-ht-skip")
                view3_done = _wait_completed(t3, "human_test_auto_completed")
                report3 = hub.tasks.report(hub.actor, t3)
                assert report3.basis.human_test.conclusion == "skipped" and view3_done.stage == "done"

                # 4. Explicit changes_requested review still blocks merge!
                resp4 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers={**headers, "Idempotency-Key": "p6-14-review-reject"},
                    json={"expected_project_revision": project_rev, "title": "显式打回审查保护", "goal": "显式审查打回不能合入"},
                )
                assert resp4.status_code == 201, resp4.text
                t4 = resp4.json()["task"]["task_id"]
                block_merge_for_review_test.add(t4)
                def _wait_t4_evidence():
                    q = api_merges.for_task(hub.actor, t4)
                    if q.entries and q.entries[0].state == "awaiting_evidence":
                        if api_merges.query(hub.actor, q.entries[0].entry_id).eligible_report_ids:
                            return q.entries[0]
                    return None

                entry4 = _wait_until(
                    _wait_t4_evidence, label="review_test_awaiting_evidence",
                    on_timeout=lambda: _task_debug(hub.api.control, t4, system_engine),
                )
                mq4 = api_merges.query(hub.actor, entry4.entry_id)
                rep4_id = mq4.eligible_report_ids[0]
                v4 = hub.tasks.query(hub.actor, t4)
                api_merges.review(hub.actor, entry4.entry_id, ReviewMergeRequest(
                    expected_version=v4.version, expected_control_revision=v4.control_revision,
                    expected_input_validity_revision=v4.input_validity_revision,
                    attempt_id=entry4.attempt_id, verification_report_id=rep4_id,
                    conclusion="changes_requested", reason="需要补充边界处理",
                ), idempotency_key="p6-14-review-reject-cmd")
                v4_after = hub.tasks.query(hub.actor, t4)
                rejected_code = None
                try:
                    api_merges.advance(hub.actor, entry4.entry_id, AdvanceMergeRequest(
                        expected_version=v4_after.version, expected_control_revision=v4_after.control_revision,
                        expected_input_validity_revision=v4_after.input_validity_revision,
                        attempt_id=entry4.attempt_id, action="merge", verification_report_id=rep4_id,
                    ), idempotency_key="p6-14-merge-after-reject")
                except Exception as err:
                    rejected_code = getattr(err, "code", str(err))
                assert rejected_code == "integration_review_required", rejected_code
                # Withdraw t4 from queue head so t5 can proceed cleanly.
                api_merges.advance(hub.actor, entry4.entry_id, AdvanceMergeRequest(
                    expected_version=v4_after.version, expected_control_revision=v4_after.control_revision,
                    expected_input_validity_revision=v4_after.input_validity_revision,
                    attempt_id=entry4.attempt_id, action="withdraw",
                ), idempotency_key="p6-14-withdraw-t4")

                # 5. Unsettled write operation blocks auto-completion!
                resp5 = http.post(
                    f"/api/projects/{PROJECT}/reference-tasks",
                    headers={**headers, "Idempotency-Key": "p6-14-unsettled"},
                    json={"expected_project_revision": project_rev, "title": "未结束写操作保护", "goal": "存在未结束写操作时拒绝自动完成"},
                )
                assert resp5.status_code == 201, resp5.text
                t5 = resp5.json()["task"]["task_id"]
                t5_input_ref = EngineeringRef.model_validate(resp5.json()["input_set_ref"])
                # Wait until initial developer run is queued before injecting an unsettled write intent.
                def _t5_started():
                    with UnitOfWork(hub.api.control) as uow:
                        return uow.connection.scalar(select(autopilot_jobs.c.state).where(
                            autopilot_jobs.c.subject_id == t5,
                            autopilot_jobs.c.action == "task.start_initial",
                            autopilot_jobs.c.state == "succeeded",
                        ).limit(1)) is not None

                _wait_until(_t5_started, label="t5_initial_started",
                            on_timeout=lambda: _task_debug(hub.api.control, t5, system_engine))
                with UnitOfWork(hub.api.normal) as uow:
                    from modules.identity.actors import AuthoritativeResource
                    from modules.identity.authorization import authorize_current
                    from packages.contracts.p1.task_facts import OperationIntentMetadata
                    from packages.contracts.p1.task_internal import RegisterTaskWriteIntentRequest
                    res5 = AuthoritativeResource(PROJECT, "project", PROJECT)
                    manage5 = authorize_current(uow, hub.actor, res5, "project.manage")
                    archive5 = authorize_current(uow, hub.actor, res5, "fact.archive")
                    exec_method = MethodMetadata(description="Fast test execution write operation.")
                    exec_method_ref = _ref("method", "p6-14-unsettled-method", "1", "execution", exec_method)
                    exec_src = TaskFactSource(
                        project_id=PROJECT, source_id="p6-14-unsettled-exec",
                        producer_domain="execution", authority="execution", purpose="product",
                        principal=hub.actor.principal, method_ref=exec_method_ref, executor_ids=("fast-exec-1",),
                    )
                    register_fact_source(uow.connection, exec_src, authorization=manage5.envelope)
                    _archive(uow, PROJECT, exec_src.source_id, exec_method_ref, exec_method, exec_method_ref.digest, archive5)
                    op_meta = OperationIntentMetadata(
                        owner_kind="task", owner_id=t5, request_digest=_sha("op-unsettled-" + t5),
                        attempt_id="attempt-unsettled-1", step_ids=("step-1",),
                        executor_id="fast-exec-1", executor_generation=1, input_set_ref=t5_input_ref,
                    )
                    op_ref = _ref("operation", "op-unsettled-" + t5[:12], "1", "execution", op_meta)
                    _archive(uow, PROJECT, exec_src.source_id, op_ref, op_meta, op_ref.digest, archive5)
                # Retry version if autopilot advanced task version concurrently right after start.
                for attempt_idx in range(6):
                    v5_now = hub.tasks.query(hub.actor, t5)
                    reg_res = hub.tasks.register_write_intent(
                        hub.actor, t5,
                        RegisterTaskWriteIntentRequest(
                            expected_version=v5_now.version,
                            expected_control_revision=v5_now.control_revision,
                            expected_input_validity_revision=v5_now.input_validity_revision,
                            operation_ref=op_ref,
                        ),
                        idempotency_key=f"p6-14-unsettled-op-{attempt_idx}",
                    )
                    if reg_res.status_code == 200:
                        break
                    assert reg_res.body.code == "resource_revision_conflict", reg_res.body.code
                assert reg_res.status_code == 200, reg_res.body.code
                def _wait_t5_unsettled():
                    v = hub.tasks.query(hub.actor, t5)
                    if (v.state == "active" and v.stage == "needs_attention"
                            and v.attention is not None and v.attention.code == "writes_unsettled"):
                        return v
                    return None

                view5 = _wait_until(
                    _wait_t5_unsettled, label="unsettled_write_blocks_completion",
                    on_timeout=lambda: _task_debug(hub.api.control, t5, system_engine),
                )
                assert view5.completion_report_id is None
                assert all(i.state == "accepted" for i in view5.work_items if i.required)

                return {
                    "status": "passed",
                    "scenarios": {
                        "single_zero_touch_completed": {"task_id": t1, "report_id": view1.completion_report_id, "review_id": q1.entries[0].review_id},
                        "multi_zero_touch_completed": {"task_id": t2, "accepted_required_items": len(required_items_2)},
                        "human_test_gate_and_auto_complete": {"task_id": t3, "conclusion": report3.basis.human_test.conclusion},
                        "explicit_review_rejection_guard": {"task_id": t4, "rejected_code": rejected_code},
                        "unsettled_writes_completion_guard": {"task_id": t5, "attention_code": view5.attention.code},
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


def main() -> int:
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
