"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.3 autopilot integration loop."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from functools import partial
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.collaboration.tables import tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.integration import check_execution, composition_runtime
from modules.integration.autopilot_handlers import (
    enqueue_after_dev_env_disposed_in_uow, register_integration_autopilot_handlers,
)
from modules.integration.combine_files import CombineFilesError, combine_files as real_combine_files
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_tables import merge_queue
from modules.integration.product_checks import last_check
from modules.integration.workflows import register_merge_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.projects.source_tables import project_git_sources
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.sandboxes.development_receipts import (
    _VERIFIED, _VerifiedDevelopmentObservation, observation_digest, register_verified_observation_in_uow,
)
from modules.sandboxes.development_tables import (
    workspace_development_environments as dev_environments,
)
from modules.sandboxes.development_workflows import register_development_environment_workflows
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.tables import workspaces
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p0.engineering_contracts import EngineeringRef, EvidenceRecord, InputSet, input_set_digest
from packages.contracts.p1.development_environment import (
    WorkspaceDevelopmentEnvironmentObservation, WorkspaceDevelopmentProbeFact,
    WorkspaceDevelopmentRunnerIdentity, WorkspaceDevelopmentRuntimeFact, WorkspaceDevelopmentStopFact,
)
from packages.contracts.p1.development_storage import DevelopmentStorageRef
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.workspace_candidates import CandidateFreezeSpec, workspace_runtime_scope_id
from packages.contracts.p1.workspace_git import RegisteredGitSource, WorkspaceBinding
from packages.contracts.p1.workspace_records import workspace_metadata_digest
from packages.contracts.p2.handoffs import WorkspaceHandoffRecord
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, MergeQueueEntry
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.verification import VERIFICATION_SCHEMA, VerificationReport, VerificationView
from scripts.p4_sessions_fixture import PROJECT, ROOT, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")
ZERO_DIGEST = "sha256:" + ("0" * 64)


def _sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    call = {
        "index": 0,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    chunk = {"id": f"mock-{call_id}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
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


class IntegrationScenarioRouter:
    """Fast deterministic mock model stream covering single, multi, conflict and rework rounds."""

    def __init__(self, *, on_before_first_submit=None) -> None:
        self.seq = 0
        self.rework_guidance_seen: list[tuple[str, str]] = []
        self.on_before_first_submit = on_before_first_submit
        self.before_submit_called: set[str] = set()

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        ctx, returns = _extract_round_state(messages)
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            return _sse_tool_call(model, self._next_id("plan"), "final_result", {
                "reason": "plan_ready",
                "summary": "拆分为前后端两个并行工作项。",
                "next_action": "并行启动前后端开发并提交候选。",
                "plan": {
                    "contract": "GET /api/notes?q=keyword 返回搜索结果。",
                    "developers": [
                        {
                            "key": "backend",
                            "goal": f"{goal} 后端实现",
                            "deliverable": "后端接口",
                            "writable_globs": ["backend/app/routes.py"],
                            "depends_on": [],
                        },
                        {
                            "key": "frontend",
                            "goal": f"{goal} 前端实现",
                            "deliverable": "前端页面",
                            "writable_globs": ["frontend/src/App.tsx"],
                            "depends_on": [],
                        },
                    ],
                },
            })

        task_id = str(ctx.get("task_id") or "")
        work_item_id = str((ctx.get("work_item") or {}).get("id") or "wi")
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        assignment = ctx.get("assignment") or {}
        assignment_key = (assignment.get("key") if isinstance(assignment, dict) else None) or "solo"
        guidance = (ctx.get("human_guidance") or {}).get("message")
        if guidance and not returns:
            self.rework_guidance_seen.append((f"{task_id}:{assignment_key}", guidance))

        last_status = next((c for name, c in reversed(returns) if name == "workspace_status"), None)
        last_read = next((c for name, c in reversed(returns) if name == "workspace_read_file"), None)
        last_patch = next((c for name, c in reversed(returns) if name == "workspace_apply_patch"), None)
        last_submit = next((c for name, c in reversed(returns) if name == "workspace_submit_candidate"), None)
        last_await = next((c for name, c in reversed(returns) if name == "await_operation"), None)

        # After candidate submit + await -> finish round with candidate_ready.
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id(f"done-{work_item_id[:6]}"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已冻结并提交候选版本。",
                "next_action": "进入自动集成与验收流程。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        # Edit a real writable file on [MERGE_CONFLICT] (both rounds) and on any rework round (guidance is not None),
        # so every rework produces a genuinely new workspace_revision, candidate_id, and Git commit.
        needs_patch = "[MERGE_CONFLICT]" in goal or guidance is not None
        if needs_patch:
            writable = ctx.get("writable_globs") or ()
            if "[MERGE_CONFLICT]" in goal:
                target_path = "backend/app/main.py"
            elif writable and writable[0] not in {".", ""}:
                target_path = writable[0]
            else:
                target_path = "backend/app/routes.py"

            if last_patch is not None:
                patch_op = last_patch.get("operation_id")
                assert patch_op, f"patch_rejected: {last_patch}"
                patch_awaited = any(
                    name == "await_operation" and c.get("operation_id") == patch_op
                    for name, c in returns
                )
                if not patch_awaited:
                    return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {
                        "operation_id": patch_op,
                    })
                patch_idx = max(i for i, (n, _) in enumerate(returns) if n == "workspace_apply_patch")
                post_statuses = [
                    c for idx, (name, c) in enumerate(returns)
                    if name == "workspace_status" and idx > patch_idx
                ]
                if post_statuses:
                    st = post_statuses[-1]
                    b = st["binding"]
                    return _sse_tool_call(model, self._next_id("submit-after-patch"), "workspace_submit_candidate", {
                        "workspace_id": b["workspace_id"],
                        "expected_workspace_revision": b["workspace_revision"],
                        "expected_write_generation": b["write_generation"],
                        "expected_manifest_digest": st["manifest_digest"],
                    })
                return _sse_tool_call(model, self._next_id("status-post"), "workspace_status", {
                    "workspace_id": workspace_id,
                })
            if last_status is None:
                return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {
                    "workspace_id": workspace_id,
                })
            if last_read is None:
                return _sse_tool_call(model, self._next_id("read-target"), "workspace_read_file", {
                    "workspace_id": workspace_id,
                    "path": target_path,
                })
            lines = last_read["content"].splitlines()
            first_line = lines[0]
            if "[MERGE_CONFLICT]" in goal:
                new_line = (
                    first_line + "  # dev-conflict-v1"
                    if guidance is None
                    else first_line.replace("  # dev-conflict-v1", "")
                )
            else:
                comment_prefix = "// " if target_path.endswith((".ts", ".tsx", ".js", ".jsx")) else "# "
                new_line = f"{first_line}\n{comment_prefix}auto-rework-{self.seq}"
            b = last_status["binding"]
            return _sse_tool_call(model, self._next_id("patch-target"), "workspace_apply_patch", {
                "workspace_id": workspace_id,
                "path": target_path,
                "expected_workspace_revision": b["workspace_revision"],
                "expected_write_generation": b["write_generation"],
                "expected_manifest_digest": last_status["manifest_digest"],
                "expected_file_digest": last_read["digest"],
                "old_text": first_line,
                "new_text": new_line,
            })

        # Standard path: status -> (optional hook) -> submit_candidate -> await -> candidate_ready.
        if last_status is not None:
            if self.on_before_first_submit and task_id not in self.before_submit_called:
                self.before_submit_called.add(task_id)
                self.on_before_first_submit(task_id, goal, last_status["binding"], last_status["manifest_digest"])
            b = last_status["binding"]
            return _sse_tool_call(model, self._next_id("submit-cand"), "workspace_submit_candidate", {
                "workspace_id": b["workspace_id"],
                "expected_workspace_revision": b["workspace_revision"],
                "expected_write_generation": b["write_generation"],
                "expected_manifest_digest": last_status["manifest_digest"],
            })
        return _sse_tool_call(model, self._next_id("ws-status"), "workspace_status", {
            "workspace_id": workspace_id,
        })


def _wait_until(predicate, *, timeout: float = 30.0, label: str = "condition", on_timeout=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.04)
    detail = on_timeout() if on_timeout is not None else ""
    raise AssertionError(f"timeout_waiting_for_{label}: {detail}")


def _post_reference_task(client: TestClient, headers: dict, payload: dict, key: str):
    return client.post(
        f"/api/projects/{PROJECT}/reference-tasks",
        headers={**headers, "Idempotency-Key": key},
        json=payload,
    )


def _seed_dev_env(engine, binding_dict: dict, manifest_digest: str, command_id: str, auth_decision_id: str) -> str:
    env_id = "dev-env-" + uuid4().hex
    binding = WorkspaceBinding.model_validate(binding_dict)
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + uuid4().hex,
        instance_revision=uuid4().hex,
        purpose="workspace",
    )
    toolchain = {
        "artifact_ref": {
            "kind": "artifact", "object_id": "notes-toolchain", "revision": "1",
            "authority": "delivery", "digest": ZERO_DIGEST, "digest_algorithm": "sha256",
        },
        "artifact_digest": ZERO_DIGEST,
    }
    runner = WorkspaceDevelopmentRunnerIdentity(
        runner_id="fast-runner-1",
        runner_generation=1,
        observation_id=uuid4().hex,
        observation_digest=ZERO_DIGEST,
        observed_at=datetime.now(UTC),
    )
    runtime_fact = WorkspaceDevelopmentRuntimeFact(
        status="running", process_id="proc-dev-1", runner=runner,
        binding=binding, source_manifest_digest=manifest_digest,
    )
    health_probe = WorkspaceDevelopmentProbeFact(
        path="/health", outcome="passed", response_digest=ZERO_DIGEST,
        process_id="proc-dev-1", runner=runner, binding=binding, source_manifest_digest=manifest_digest,
    )
    ready_probe = WorkspaceDevelopmentProbeFact(
        path="/ready", outcome="passed", response_digest=ZERO_DIGEST,
        process_id="proc-dev-1", runner=runner, binding=binding, source_manifest_digest=manifest_digest,
        observed_migration_revision="0002_add_updated_at_index",
    )
    with UnitOfWork(engine) as uow:
        uow.connection.execute(insert(dev_environments).values(
            environment_id=env_id,
            project_id=binding.project_id,
            task_id=binding.task_id,
            workspace_id=binding.workspace_id,
            work_item_id=binding.work_item_id,
            owner_user_id=binding.owner_user_id,
            source_id=binding.source_id,
            source_revision=binding.source_revision,
            workspace_revision=binding.workspace_revision,
            write_generation=binding.write_generation,
            binding_json=binding.model_dump(mode="json"),
            binding_digest=workspace_metadata_digest(binding),
            profile_revision="notes-backend-dev-r1",
            storage_ref_json=storage_ref.model_dump(mode="json"),
            toolchain_json=toolchain,
            toolchain_digest=ZERO_DIGEST,
            source_manifest_digest=manifest_digest,
            original_lock_digest=ZERO_DIGEST,
            dependency_cache_key=ZERO_DIGEST,
            migration_revision="0002_add_updated_at_index",
            data_revision="reference-synthetic-r1",
            data_generation=1,
            environment_revision=1,
            state="ready",
            runtime_fact_json=runtime_fact.model_dump(mode="json"),
            health_probe_json=health_probe.model_dump(mode="json"),
            ready_probe_json=ready_probe.model_dump(mode="json"),
            created_by_command_id=command_id,
            authorization_decision_id=auth_decision_id,
        ))
    return env_id


def _advance_target_branch_conflict(git_root, engine, project_id: str) -> str:
    """Advance the managed bare repo's target branch on backend/app/main.py line 1 to trigger a real Git conflict."""
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(select(project_git_sources).where(
            project_git_sources.c.project_id == project_id,
        )).mappings().one()
        source = RegisteredGitSource.model_validate(row["source_json"])
    git = GitObjectStore(git_root)
    try:
        git.register_source(source)
        with git.integration_repository(source) as repo_fd:
            bare_path = os.readlink(f"/proc/self/fd/{repo_fd}")
            with TemporaryDirectory() as tmp:
                work = Path(tmp) / "work"
                env = {
                    **os.environ,
                    "GIT_AUTHOR_NAME": "CloudHelm Test",
                    "GIT_AUTHOR_EMAIL": "test@cloudhelm.invalid",
                    "GIT_COMMITTER_NAME": "CloudHelm Test",
                    "GIT_COMMITTER_EMAIL": "test@cloudhelm.invalid",
                }
                ref = source.target_branch if source.target_branch.startswith("refs/") else f"refs/heads/{source.target_branch}"
                branch_name = ref.removeprefix("refs/heads/")
                subprocess.run(
                    ["git", "clone", "--branch", branch_name, bare_path, str(work)],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                target = work / "backend" / "app" / "main.py"
                lines = target.read_text(encoding="utf-8").splitlines()
                lines[0] = lines[0] + "  # main-branch-advance"
                target.write_text("\n".join(lines) + "\n", encoding="utf-8")
                subprocess.run(["git", "add", "backend/app/main.py"], cwd=work, check=True)
                subprocess.run(
                    ["git", "commit", "-m", "advance target branch for conflict test"],
                    cwd=work, check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                new_tip = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()
                subprocess.run(
                    ["git", "push", "origin", f"HEAD:{ref}"],
                    cwd=work, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return new_tip
    finally:
        git.close()


def _make_report_view(
    engine, *, project_id: str, task_id: str, command_id: str, build_operation_id: str,
    result_kind: str, failed_ids: tuple[str, ...] = (), passed_ids: tuple[str, ...] = ("REF-01",),
) -> VerificationView:
    report_id = "verification-" + command_id
    input_ref = EngineeringRef(
        kind="input_set", object_id="input-stub-" + command_id[:12], revision="1",
        authority="collaboration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    source_ref = EngineeringRef(
        kind="source", object_id="source-stub-" + command_id[:12], revision="a" * 40,
        authority="integration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    subject_ref = EngineeringRef(
        kind="candidate", object_id="fixed-cand-" + command_id[:12], revision="1",
        authority="integration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    method_ref = EngineeringRef(
        kind="method", object_id="method-stub", revision="1",
        authority="integration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    env_ref = EngineeringRef(
        kind="environment", object_id="env-stub", revision="1",
        authority="execution", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    acceptance_ref = EngineeringRef(
        kind="acceptance_assets", object_id="reference-acceptance-r1", revision="1",
        authority="integration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    refs = (input_ref, source_ref)
    input_set = InputSet(
        input_set_id="verification-inputs-" + command_id[:16],
        references=refs,
        set_digest=input_set_digest(refs),
    )
    evidence = EvidenceRecord(
        evidence_id=report_id,
        subject_ref=subject_ref,
        input_set_ref=input_ref,
        method_ref=method_ref,
        environment_ref=env_ref,
        result=result_kind,
        observed_at=datetime.now(UTC),
        support_scope=("reference_http",),
    )
    expected = tuple(sorted(set(passed_ids) | set(failed_ids))) or ("REF-01",)
    report = VerificationReport(
        report_id=report_id,
        project_id=project_id,
        task_id=task_id,
        candidate_id="fixed-cand-" + command_id[:12],
        build_operation_id=build_operation_id,
        round_id=command_id,
        source_input_set_ref=input_ref,
        source_ref=source_ref,
        input_set=input_set,
        control_revision=0,
        input_validity_revision=0,
        acceptance_assets_ref=acceptance_ref,
        asset_bundle_digest=ZERO_DIGEST,
        expected_check_ids=expected,
        passed_check_ids=passed_ids,
        failed_check_ids=failed_ids,
        missing_check_ids=(),
        integrity_errors=(),
        phases=(),
        evidence=evidence,
    )
    with UnitOfWork(engine) as uow:
        append_event(
            uow.connection,
            command_id=command_id,
            project_id=project_id,
            aggregate_kind="verification",
            aggregate_id=report_id,
            aggregate_version=1,
            event_id=report_id,
            event_type="verification.reported",
            schema_version=VERIFICATION_SCHEMA,
            payload=report,
        )
    evidence_ref = EngineeringRef(
        kind="evidence", object_id=report_id, revision=VERIFICATION_SCHEMA,
        authority="integration", digest=ZERO_DIGEST, digest_algorithm="sha256",
    )
    usable = result_kind == "passed"
    return VerificationView(
        report=report,
        evidence_ref=evidence_ref,
        applicability="valid",
        usable=usable,
        reason_code="exact_verified_inputs" if usable else "verification_not_passed",
    )


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    seeded_dev_envs: dict[str, str] = {}
    check_calls_by_task: dict[str, int] = {}
    check_plans: dict[str, list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = {}
    compose_conflict_once: set[str] = set()
    conflict_injected: set[str] = set()

    with services(fixture, owner_session_id) as hub:
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
        projects_app = ProjectApplication(hub.api.normal)
        created_project = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="自动集成验证"),
            idempotency_key="p6-13-project",
        )
        assert created_project.status_code == 201, created_project.body.code
        project_rev = created_project.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-13-import",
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
            config_id="p6-13-model",
            display_name="离线集成流水线模型",
            api_protocol="openai_chat_completions",
            auth_mode="none",
            base_url="https://offline.invalid/v1",
            default_model_name="offline-auto",
            set_as_default=True,
            models=({
                "model_id": "offline-auto",
                "pricing": {
                    "basis": "custom",
                    "currency": "USD",
                    "token_unit": 1000,
                    "short": {"input_rate": "0.001", "output_rate": "0.001"},
                },
            },),
        )
        m_status, m_result = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
            hub.actor, model_cfg, project_id=PROJECT, idempotency_key="p6-13-model",
        )
        assert m_status == 201, m_result.code

        api_merges = MergeQueueApplication(
            hub.api.normal, hub.api.control, client=hub.client,
        )

        # Hook invoked right before first submit_candidate for tasks that need a pre-existing dev env.
        def _before_submit(task_id: str, goal: str, binding_dict: dict, manifest_digest: str):
            if "[WITH_DEV_ENV]" in goal or "[HANDOFF_HOLD]" in goal:
                with UnitOfWork(hub.api.control) as uow:
                    cmd_row = uow.connection.execute(select(
                        event_log.c.command_id,
                    ).where(event_log.c.aggregate_id == task_id).limit(1)).scalar_one()
                    from database.commands import get_by_id
                    auth_id = get_by_id(uow.connection, cmd_row).authorization_decision_id
                env_id = _seed_dev_env(hub.api.normal, binding_dict, manifest_digest, cmd_row, auth_id)
                seeded_dev_envs[task_id] = env_id

        router = IntegrationScenarioRouter(on_before_first_submit=_before_submit)
        transport = httpx.MockTransport(router.respond)

        app = importlib.import_module("services.hub-api.app").create_app()
        preview_installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=projects_app,
            tasks=hub.tasks,
            sources=imports,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-13-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)
        headers = {
            "Authorization": f"Bearer {owner_token}",
            "X-CloudHelm-Api-Schema": "p1-hub-api-r31",
        }

        registry = TemporaryRegistry(hub.directory)
        worker_eng = eng_runtime_module.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, registry, client=hub.client,
            preview_installation=preview_installation,
        )
        worker_eng._development.registered_readers = lambda binding: ()
        worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=worker_eng)
        worker_agent_runtime = AgentRuntimeApplication(
            hub.worker.normal, hub.client, control_engine=hub.worker.control,
            source_loader=worker_eng.load_source_context,
            handoff_loader=worker_eng.load_handoff_context,
            code_reader=worker_eng.read_source_code,
            workspace_reader=worker_eng.read_workspace_code,
            workspace_editor=worker_eng.read_workspace_code,
            stage_workspace_content=worker_eng.stage_mutation_content,
            development_application=worker_eng.development,
            candidate_reader=worker_eng.read_candidate_code,
            engineering_registration=registry.registration,
            preview_installation=preview_installation,
        )
        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")

        # Fast real-transaction dev-env dispose executor (no Docker needed).
        def _fast_dev_env_execute(operation_id: str) -> dict:
            try:
                access = worker_eng.development.read_operation(operation_id, reconciliation=False)
                req = access.intent.request
                storage_ref = DevelopmentStorageRef.model_validate(access.environment["storage_ref_json"])
                runner_id = WorkspaceDevelopmentRunnerIdentity(
                    runner_id="fast-runner-1",
                    runner_generation=1,
                    observation_id=uuid4().hex,
                    observation_digest=ZERO_DIGEST,
                    observed_at=datetime.now(UTC),
                )
                obs = WorkspaceDevelopmentEnvironmentObservation(
                    environment_id=req.environment_id,
                    operation_id=operation_id,
                    request_digest=access.intent.request_digest,
                    binding=req.binding,
                    storage_ref=storage_ref,
                    source_manifest_digest=req.source_manifest_digest,
                    migration_revision=access.environment["migration_revision"],
                    data_revision=access.environment["data_revision"],
                    data_generation=access.environment["data_generation"],
                    state="disposed",
                    runtime_fact=WorkspaceDevelopmentRuntimeFact(
                        status="stopped",
                        process_id=None,
                        runner=runner_id,
                        binding=req.binding,
                        source_manifest_digest=req.source_manifest_digest,
                    ),
                    stop_fact=WorkspaceDevelopmentStopFact(
                        outcome="confirmed_stopped",
                        process_id=None,
                        runner=runner_id,
                        binding=req.binding,
                    ),
                )
                verified = _VerifiedDevelopmentObservation(operation_id, obs, observation_digest(obs), _VERIFIED)
                with UnitOfWork(hub.worker.normal) as uow:
                    register_verified_observation_in_uow(uow, operation_id, verified)
                    enqueue_after_dev_env_disposed_in_uow(uow, hub.client, operation_id, obs)
                return {"operation_id": operation_id, "state": "succeeded", "code": "workspace_development_operation_registered"}
            except Exception:
                import traceback
                traceback.print_exc()
                raise

        def _fast_submit_build(runtime, run, actor):
            next_run = run.model_copy(update=dict(
                stage="building", state="running", sequence=run.sequence + 1,
                build_operation_id="build-operation-" + run.command_id,
            ))
            with UnitOfWork(runtime.engine) as uow:
                from modules.integration.product_checks import record_check
                record_check(uow, next_run)
            return next_run

        def _fast_await_build(runtime, run):
            return None

        def _fast_run_final_verification(
            pools, actor, task_id, build_operation_id, entry_id, run_id, *,
            operation_id, project_actor, engineering, progress,
        ) -> VerificationView:
            try:
                idx = check_calls_by_task.get(task_id, 0)
                check_calls_by_task[task_id] = idx + 1
                plan = check_plans.get(task_id, [("passed", (), ("REF-01",))])
                spec = plan[idx] if idx < len(plan) else plan[-1]
                result_kind, failed_ids, passed_ids = spec
                progress("baseline")
                return _make_report_view(
                    pools.normal,
                    project_id=PROJECT,
                    task_id=task_id,
                    command_id=run_id,
                    build_operation_id=build_operation_id,
                    result_kind=result_kind,
                    failed_ids=failed_ids,
                    passed_ids=passed_ids,
                )
            except Exception:
                import traceback
                traceback.print_exc()
                raise

        def _guarded_combine_files(git, source, selections):
            # Inject a realistic path_not_allowed conflict on the first composition of the tagged task.
            first_snap = next(iter(selections.values()))[0]
            task_id = first_snap.binding.task_id
            if task_id in compose_conflict_once and task_id not in conflict_injected:
                conflict_injected.add(task_id)
                raise CombineFilesError(
                    "candidate_path_not_allowed",
                    path="backend/app/routes.py",
                    variants={"frontend": None},
                )
            return real_combine_files(git, source, selections)

        def _withdraw_active_queue_entries(task_id: str) -> None:
            with UnitOfWork(hub.api.control) as uow:
                rows = uow.connection.scalars(select(merge_queue.c.record_json).where(
                    merge_queue.c.task_id == task_id,
                    merge_queue.c.state.not_in(("merged", "withdrawn")),
                )).all()
            for raw in rows:
                entry = MergeQueueEntry.model_validate(raw)
                view = hub.tasks.query(hub.actor, task_id)
                api_merges.advance(
                    hub.actor, entry.entry_id,
                    AdvanceMergeRequest(
                        expected_version=view.version,
                        expected_control_revision=view.control_revision,
                        expected_input_validity_revision=view.input_validity_revision,
                        attempt_id=entry.attempt_id,
                        action="withdraw",
                    ),
                    idempotency_key=f"cleanup-withdraw-{entry.entry_id}-{uuid4().hex[:8]}",
                )

        def _latest_final_check(task_id: str):
            with UnitOfWork(hub.api.control) as uow:
                return last_check(
                    uow.connection,
                    event_log.c.project_id == PROJECT,
                    event_log.c.payload["task_id"].astext == task_id,
                )

        def _no_pending_autopilot(task_id: str) -> bool:
            with UnitOfWork(hub.api.control) as uow:
                return uow.connection.scalar(select(autopilot_jobs.c.workflow_id).where(
                    autopilot_jobs.c.subject_id == task_id,
                    autopilot_jobs.c.state.in_(("queued", "running")),
                ).limit(1)) is None

        def _debug_task(tid: str) -> str:
            with UnitOfWork(hub.api.control) as uow:
                jobs = [
                    dict(r) for r in uow.connection.execute(select(
                        autopilot_jobs.c.action, autopilot_jobs.c.state,
                        autopilot_jobs.c.reason_code, autopilot_jobs.c.dedupe_key,
                    ).where(autopilot_jobs.c.subject_id == tid).order_by(autopilot_jobs.c.created_at)).mappings().all()
                ]
                runs = [
                    dict(r) for r in uow.connection.execute(select(
                        agent_runs.c.run_id, agent_runs.c.state, agent_runs.c.result_json,
                    ).join(agent_sessions).where(agent_sessions.c.task_id == tid)).mappings().all()
                ]
                envs = [
                    dict(r) for r in uow.connection.execute(select(
                        dev_environments.c.environment_id, dev_environments.c.state,
                    ).where(dev_environments.c.task_id == tid)).mappings().all()
                ]
                mq = [
                    dict(r) for r in uow.connection.execute(select(
                        merge_queue.c.entry_id, merge_queue.c.state,
                    ).where(merge_queue.c.task_id == tid)).mappings().all()
                ]
                from modules.agent_runtime.operation_tables import agent_operation_waits
                from modules.collaboration.tables import task_wait_conditions
                waits = [
                    dict(r) for r in uow.connection.execute(select(
                        agent_operation_waits.c.wait_condition_id,
                        agent_operation_waits.c.from_run_id,
                        agent_operation_waits.c.operation_id,
                        agent_operation_waits.c.continuation_run_id,
                        task_wait_conditions.c.state,
                    ).join(task_wait_conditions).where(task_wait_conditions.c.task_id == tid)).mappings().all()
                ]
                ws_events = [
                    (r["event_type"], r["payload"].get("operation_id") or (r["payload"].get("result") or {}).get("operation_id"),
                     r["payload"].get("applicable"))
                    for r in uow.connection.execute(select(
                        event_log.c.event_type, event_log.c.payload,
                    ).where(
                        event_log.c.project_id == PROJECT,
                        event_log.c.aggregate_kind == "workspace",
                    ).order_by(event_log.c.created_at.desc()).limit(10)).mappings().all()
                ]
            with UnitOfWork(system_engine) as suow:
                dbos_rows = [
                    dict(r) for r in suow.connection.exec_driver_sql(
                        "SELECT workflow_uuid, name, status, queue_name, left(coalesce(error,''), 180) AS err "
                        "FROM dbos.workflow_status WHERE status IN ('PENDING', 'ENQUEUED', 'ERROR') "
                        "ORDER BY created_at DESC LIMIT 12"
                    ).mappings().all()
                ]
            v = hub.tasks.query(hub.actor, tid)
            return json.dumps({
                "stage": v.stage,
                "attention": v.attention.model_dump(mode="json") if v.attention else None,
                "jobs": jobs,
                "mq": mq,
                "envs": envs,
                "waits": waits,
                "ws_events": ws_events,
                "dbos_active_or_err": dbos_rows,
                "work_items": [(w.work_item_id[:8], w.assignment.key if w.assignment else None, w.state, w.submitted_candidate_id) for w in v.work_items],
                "check": _latest_final_check(tid).model_dump(mode="json") if _latest_final_check(tid) else None,
                "runs": [(r["run_id"], r["state"], (r["result_json"] or {}).get("turn", {}).get("reason_code")) for r in runs],
            }, ensure_ascii=False)

        try:
            with (
                patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport)),
                patch.object(check_execution, "_submit_build", _fast_submit_build),
                patch.object(check_execution, "_await_build", _fast_await_build),
                patch("modules.integration.final_verification.run_final_verification", _fast_run_final_verification),
                patch.object(composition_runtime, "combine_files", _guarded_combine_files),
                patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
            ):
                DBOS(config=DBOSConfig(
                    name=APPLICATION_NAME,
                    application_version=APPLICATION_VERSION,
                    executor_id=f"cloudhelm-hub-{fixture.baseline.installation_id}",
                    system_database_engine=system_engine,
                    dbos_system_schema=DBOS_SCHEMA,
                    run_migrations=False,
                    serializer=DBOSPortableJSONSerializer(),
                    use_listen_notify=True,
                    max_executor_threads=4,
                    sys_db_polling_concurrency=1,
                    enable_otlp=False,
                    enable_patching=False,
                    log_level="CRITICAL",
                    console_log_level="CRITICAL",
                ))
                try:
                    clear_autopilot_handlers()
                    register_task_workflows(worker_tasks)
                    register_workspace_workflows(worker_eng.workspace_operation)
                    register_development_environment_workflows(_fast_dev_env_execute)
                    register_agent_workflows(worker_agent_runtime)
                    register_merge_workflows(
                        worker_eng.merge_operation,
                        partial(check_execution.execute_check, worker_eng),
                        partial(composition_runtime.execute_composition, worker_eng),
                    )
                    register_development_autopilot_handlers()
                    register_integration_autopilot_handlers()
                    register_autopilot_workflows(AutopilotRuntime(
                        engine=hub.worker.normal,
                        control_engine=hub.worker.control,
                        client=hub.client,
                        tasks=worker_tasks,
                        engineering=worker_eng,
                        agent_runtime=worker_agent_runtime,
                    ))
                    DBOS.listen_queues(QUEUES)
                    DBOS.launch()
                    for q in QUEUES:
                        DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.02)

                    # ------------------------------------------------------------------
                    # Phase 1 (Real DBOS queues): Scenario 1 exercises all 5 queues end-to-end
                    # (orchestration -> autopilot -> models -> engineering -> validation).
                    # ------------------------------------------------------------------
                    r1 = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "单开发清环境并验收",
                        "goal": "[WITH_DEV_ENV] 单开发交候选后自动清理开发环境并跑完正式验收。",
                    }, "p6-13-single-devenv")
                    assert r1.status_code == 201, r1.text
                    t1 = r1.json()["task"]["task_id"]
                    check_plans[t1] = [("passed", (), ("REF-01", "REF-02"))]

                    def _s1_done():
                        chk = _latest_final_check(t1)
                        if chk is not None and chk.state == "succeeded" and _no_pending_autopilot(t1):
                            return chk
                        return None

                    chk1 = _wait_until(_s1_done, timeout=30.0, label="s1_single_dispose_and_check_passed", on_timeout=lambda: _debug_task(t1))
                    assert chk1.passed_count == 2 and chk1.failed_count == 0
                    env1_id = seeded_dev_envs[t1]
                    with UnitOfWork(hub.api.control) as uow:
                        env1_state = uow.connection.scalar(select(dev_environments.c.state).where(
                            dev_environments.c.environment_id == env1_id,
                        ))
                    assert env1_state == "disposed", env1_state
                    _withdraw_active_queue_entries(t1)
                finally:
                    DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)

                # ------------------------------------------------------------------
                # Phase 2 (Fast direct step drain on the same real PostgreSQL + Git):
                # Scenarios 2..7 exercise all production handlers with zero queue polling delay.
                # ------------------------------------------------------------------
                from modules.workflow.autopilot import run_autopilot_job
                from modules.workflow.tables import workflow_bindings

                autopilot_rt = AutopilotRuntime(
                    engine=hub.worker.normal,
                    control_engine=hub.worker.control,
                    client=hub.client,
                    tasks=worker_tasks,
                    engineering=worker_eng,
                    agent_runtime=worker_agent_runtime,
                )
                processed_workflows: set[str] = set()
                # Pre-mark already-completed DBOS workflows from Phase 1.
                with UnitOfWork(hub.worker.control) as uow:
                    processed_workflows.update(uow.connection.scalars(select(workflow_bindings.c.workflow_id)).all())

                def _drain_sync(stop_when=None, *, max_steps: int = 120) -> None:
                    for _ in range(max_steps):
                        if stop_when is not None and stop_when():
                            return
                        with UnitOfWork(hub.worker.control) as uow:
                            rows = uow.connection.execute(select(
                                workflow_bindings.c.workflow_id,
                                workflow_bindings.c.command_id,
                                workflow_bindings.c.workflow_name,
                                workflow_bindings.c.business_id,
                            ).order_by(workflow_bindings.c.created_at, workflow_bindings.c.workflow_id)).mappings().all()
                        pending = [r for r in rows if r["workflow_id"] not in processed_workflows]
                        if not pending:
                            return
                        for row in pending:
                            wf_id = row["workflow_id"]
                            wf_name = row["workflow_name"]
                            processed_workflows.add(wf_id)
                            if wf_name == "collaboration.task_initial.v1":
                                worker_tasks.run_initial(row["command_id"])
                            elif wf_name == "workflow.autopilot.v1":
                                run_autopilot_job(
                                    hub.worker.normal, hub.worker.control, hub.client, wf_id, runtime=autopilot_rt,
                                )
                            elif wf_name == "agent_runtime.advance.v1":
                                worker_agent_runtime.advance_session(row["business_id"])
                            elif wf_name == "workspaces.operation.v1":
                                op_id = wf_id.removeprefix("engineering-")
                                worker_eng.workspace_operation(op_id)
                            elif wf_name == "workspaces.development_environment.v1":
                                op_id = wf_id.removeprefix("engineering-")
                                _fast_dev_env_execute(op_id)
                            elif wf_name == "integration.compose.v1":
                                op_id = wf_id.removeprefix("engineering-")
                                composition_runtime.execute_composition(worker_eng, op_id)
                            elif wf_name == "integration.merge_queue.v1":
                                op_id = wf_id.removeprefix("engineering-")
                                worker_eng.merge_operation(op_id)
                            elif wf_name == "integration.final_check.v1":
                                check_execution.execute_check(worker_eng, row["command_id"])
                            if stop_when is not None and stop_when():
                                return

                # Scenario 2: Human handoff active -> do NOT dispose dev env, stay paused for human return.
                r2 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "人工接管保护开发环境",
                    "goal": "[HANDOFF_HOLD] 验证人工接管期间不销毁开发环境。",
                }, "p6-13-handoff-hold")
                assert r2.status_code == 201, r2.text
                t2 = r2.json()["task"]["task_id"]

                # Stop draining right after merge-prepare reaches awaiting_evidence (before autopilot disposes dev env).
                def _t2_prepared() -> bool:
                    with UnitOfWork(hub.api.control) as uow:
                        return uow.connection.scalar(select(merge_queue.c.entry_id).where(
                            merge_queue.c.task_id == t2, merge_queue.c.state == "awaiting_evidence",
                        ).limit(1)) is not None

                _drain_sync(stop_when=_t2_prepared)
                assert _t2_prepared()
                env2_id = seeded_dev_envs[t2]
                # Attach active human handoff right before task.after_merge_prepared runs.
                with UnitOfWork(hub.api.normal) as uow:
                    ws_row = uow.connection.execute(select(workspaces).where(
                        workspaces.c.task_id == t2,
                    )).mappings().one()
                    binding = WorkspaceBinding.model_validate(ws_row["binding_json"])
                    handoff_record = WorkspaceHandoffRecord(
                        handoff_id="handoff-p6-13-" + uuid4().hex[:8],
                        workspace_id=ws_row["workspace_id"],
                        task_id=t2,
                        human_user_id="owner",
                        reason="manual_edit",
                        state="human_owned",
                        takeover_spec=CandidateFreezeSpec(
                            binding=binding,
                            materialization_operation_id=ws_row["materialization_operation_id"] or "mat-stub",
                            candidate_id="cand-stub",
                            expected_manifest_digest=ZERO_DIGEST,
                            runtime_scope_id=workspace_runtime_scope_id(binding),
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
                _drain_sync()
                v2 = hub.tasks.query(hub.actor, t2)
                assert v2.stage == "needs_attention" and v2.attention is not None and v2.attention.kind == "human_handoff", v2
                with UnitOfWork(hub.api.control) as uow:
                    env2_state = uow.connection.scalar(select(dev_environments.c.state).where(
                        dev_environments.c.environment_id == env2_id,
                    ))
                assert env2_state == "ready", env2_state
                assert _latest_final_check(t2) is None
                _withdraw_active_queue_entries(t2)

                # Scenario 3: Multi-agent auto-compose -> 1st final check fails -> auto rework -> 2nd check passes.
                r3 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "多 Agent 自动组合与验收失败返工",
                    "goal": "[MULTI_REWORK] 自动组合入队并在首次验收失败后返工通过。",
                    "collaboration_mode": "multi",
                }, "p6-13-multi-rework")
                assert r3.status_code == 201, r3.text
                t3 = r3.json()["task"]["task_id"]
                check_plans[t3] = [
                    ("failed", ("P3-search.notes-search-http",), ("REF-01",)),
                    ("passed", (), ("REF-01", "P3-search.notes-search-http")),
                ]
                _drain_sync()
                chk3 = _latest_final_check(t3)
                assert chk3 is not None and chk3.state == "succeeded" and check_calls_by_task.get(t3) == 2, _debug_task(t3)
                assert chk3.passed_count == 2 and chk3.failed_count == 0
                rework_msgs_t3 = [msg for key, msg in router.rework_guidance_seen if key == f"{t3}:backend"]
                assert rework_msgs_t3 and "P3-search.notes-search-http" in rework_msgs_t3[0], router.rework_guidance_seen
                assert "第 1/3 次" in rework_msgs_t3[0]
                q3 = api_merges.for_task(hub.actor, t3)
                assert len(q3.entries) == 2 and {e.state for e in q3.entries} == {"withdrawn", "awaiting_evidence"}
                _withdraw_active_queue_entries(t3)

                # Scenario 4: Multi-agent composition conflict -> auto rework targeted developer -> 2nd compose & check pass.
                r4 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "组合冲突自动返工",
                    "goal": "[COMPOSE_CONFLICT] 验证组合冲突自动唤醒越界开发并修复。",
                    "collaboration_mode": "multi",
                }, "p6-13-compose-conflict")
                assert r4.status_code == 201, r4.text
                t4 = r4.json()["task"]["task_id"]
                compose_conflict_once.add(t4)
                check_plans[t4] = [("passed", (), ("REF-01",))]
                _drain_sync()
                chk4 = _latest_final_check(t4)
                assert chk4 is not None and chk4.state == "succeeded", _debug_task(t4)
                rework_msgs_t4 = [msg for key, msg in router.rework_guidance_seen if key == f"{t4}:frontend"]
                assert rework_msgs_t4 and "backend/app/routes.py" in rework_msgs_t4[0], router.rework_guidance_seen
                _withdraw_active_queue_entries(t4)

                # Scenario 5: Real Git merge-queue conflict -> auto withdraw + rework with conflict paths -> 2nd merge passes.
                r5 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "合并队列真实冲突自动返工",
                    "goal": "[MERGE_CONFLICT] 验证真实 Git 三方合并冲突触发自动返工。",
                }, "p6-13-merge-conflict")
                assert r5.status_code == 201, r5.text
                t5 = r5.json()["task"]["task_id"]
                check_plans[t5] = [("passed", (), ("REF-01",))]
                _advance_target_branch_conflict(hub.directory / "git", hub.api.control, PROJECT)
                _drain_sync()
                chk5 = _latest_final_check(t5)
                assert chk5 is not None and chk5.state == "succeeded", _debug_task(t5)
                rework_msgs_t5 = [msg for key, msg in router.rework_guidance_seen if key == f"{t5}:solo"]
                assert rework_msgs_t5 and "backend/app/main.py" in rework_msgs_t5[0], router.rework_guidance_seen
                q5 = api_merges.for_task(hub.actor, t5)
                assert len(q5.entries) == 2 and {e.state for e in q5.entries} == {"withdrawn", "awaiting_evidence"}
                _withdraw_active_queue_entries(t5)

                # Scenario 6: Rework limit exceeded (max_auto_rework_attempts = 2) -> stops with rework_limit attention.
                upd = projects_app.update_automation(
                    hub.actor, PROJECT,
                    UpdateProjectAutomationRequest(
                        expected_project_revision=project_rev,
                        automation=ProjectAutomationSettings(max_auto_rework_attempts=2),
                    ),
                    idempotency_key="p6-13-rework-limit-2",
                )
                assert upd.status_code == 200, upd.body.code
                project_rev = upd.body.project.revision

                r6 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "自动返工上限刹停",
                    "goal": "[REWORK_LIMIT] 连续失败超过上限后准确刹停。",
                }, "p6-13-rework-limit")
                assert r6.status_code == 201, r6.text
                t6 = r6.json()["task"]["task_id"]
                check_plans[t6] = [("failed", ("REF-01",), ())]
                _drain_sync()
                v6 = hub.tasks.query(hub.actor, t6)
                assert (v6.stage == "needs_attention" and v6.attention is not None
                        and v6.attention.kind == "rework_limit"
                        and v6.attention.code == "auto_rework_limit_reached"), _debug_task(t6)
                assert check_calls_by_task.get(t6) == 3, check_calls_by_task.get(t6)
                rework_msgs_t6 = [msg for key, msg in router.rework_guidance_seen if key == f"{t6}:solo"]
                assert len(rework_msgs_t6) == 2, rework_msgs_t6
                assert "第 1/2 次" in rework_msgs_t6[0] and "第 2/2 次" in rework_msgs_t6[1]
                q6 = api_merges.for_task(hub.actor, t6)
                assert len(q6.entries) == 3 and all(e.state == "withdrawn" for e in q6.entries)

                # Scenario 7: Final check outcome unknown -> stops immediately, never withdraws or reworks.
                r7 = _post_reference_task(http, headers, {
                    "expected_project_revision": project_rev,
                    "title": "验收结果不明刹停",
                    "goal": "[UNKNOWN_STOP] 验证 unknown 结果绝不自动返工或撤回。",
                }, "p6-13-unknown-stop")
                assert r7.status_code == 201, r7.text
                t7 = r7.json()["task"]["task_id"]
                check_plans[t7] = [("unknown", (), ())]
                _drain_sync()
                v7 = hub.tasks.query(hub.actor, t7)
                assert (v7.stage == "needs_attention" and v7.attention is not None
                        and v7.attention.kind == "operation_unknown"), _debug_task(t7)
                assert check_calls_by_task.get(t7) == 1
                assert not [m for k, m in router.rework_guidance_seen if k.startswith(f"{t7}:")]
                q7 = api_merges.for_task(hub.actor, t7)
                assert len(q7.entries) == 1 and q7.entries[0].state == "awaiting_evidence"

                return {
                    "single_auto_enqueue_dispose_and_final_check": True,
                    "handoff_blocks_dev_env_dispose": True,
                    "multi_auto_compose_rework_then_pass": True,
                    "composition_conflict_auto_rework": True,
                    "real_git_merge_conflict_auto_rework": True,
                    "rework_limit_stop_and_withdraw": True,
                    "unknown_result_stop_without_rework_or_withdraw": True,
                }
        finally:
            clear_autopilot_handlers()
            http.close()
            worker_eng.close()
            system_engine.dispose()


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "method": "p6-autopilot-integration-r1",
        "status": "passed",
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
