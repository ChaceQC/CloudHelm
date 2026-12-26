"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.4 auto-merge and auto-completion."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import time
from uuid import uuid4

import httpx
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.project_inputs import _archive, _ref
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from modules.collaboration.tables import tasks as tasks_table
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.receipts import (
    _CONTENT_PROOF, _EXECUTION_PROOF, _VerifiedBuildContent, _VerifiedBuildObservation,
    register_verified_build_content, register_verified_build_observation,
)
from modules.integration import final_verification
from modules.integration.candidates import FixedCandidateApplication
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_tables import merge_queue
from modules.integration.verification import (
    VerificationApplication, _append as append_verification_event,
    verification_phases, verification_scope, verification_spec,
)
from modules.projects.source_tables import project_git_sources
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.git_objects import GitObjectStore
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_records import (
    BuildArtifactRecord, BuildExecutionArtifact, BuildExecutionObservation,
)
from packages.contracts.p1.task_facts import (
    EnvironmentMetadata, MethodMetadata, TaskFactSource,
)
from packages.contracts.p1.workspace_git import RegisteredGitSource
from packages.contracts.p2.candidates import FixCandidateRequest
from packages.contracts.p2.verification import FinalizeVerificationRequest, VerificationPhase
from scripts.p4_sessions_fixture import ROOT, isolated_hub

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
                            "writable_globs": ["backend/app/routes.py"], "depends_on": [],
                        },
                        {
                            "key": "frontend", "goal": f"前端改动：{goal}", "deliverable": "前端页面",
                            "writable_globs": ["frontend/src/App.tsx"], "depends_on": [],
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

        writable = ctx.get("writable_globs") or []
        task_id = str(ctx.get("task_id") or "")
        target_path = writable[0] if len(writable) == 1 and writable[0] not in {".", ""} else self._solo_file_for(task_id)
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
    pools, actor, task_id, build_operation_id, entry_id, run_id, *, operation_id, project_actor, engineering, progress=None,
):
    """Run real FixedCandidateApplication.fix and VerificationApplication.finalize with fast in-process phases."""
    _ = engineering, progress
    with UnitOfWork(pools.control) as uow:
        _, record = read_build_intent(uow.connection, build_operation_id)
        view = build_view(uow.connection, record)
    assert view.state == "succeeded" and view.content_verified
    project_id = record.project_id
    spec = verification_spec(record.fixed_inputs.definition)
    if spec.acceptance_mode == "none":
        return None
    setup = MethodMetadata(description="Fast in-process formal verification harness for Stage 1.4.")
    method_ref = _ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id, source_id=f"{run_id}-execution",
        producer_domain="execution", authority="execution", purpose="product",
        principal=actor.principal, method_ref=method_ref, executor_ids=("fast-verifier-1",),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(spec),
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

    phase_name = verification_phases(spec)[0]
    phase_id = f"verification-phase-{run_id}-{phase_name}"
    now = datetime.now(UTC)
    with UnitOfWork(pools.normal) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == task_id,
        )).mappings().one()
        phase_obj = VerificationPhase(
            phase_id=phase_id, project_id=project_id, task_id=task_id,
            candidate_id=candidate.candidate_id, round_id=run_id, phase=phase_name,
            setup_evidence_ref=env_ref, asset_bundle_digest=spec.bundle_digest,
            passed_check_ids=tuple(spec.expected_check_ids), failed_check_ids=(), integrity_errors=(),
            exit_code=0, output_digest=_sha(phase_id), observed_at=now,
        )
        append_verification_event(uow, run_id, task_row, phase_id, "verification.phase_finished", phase_obj)
    phase_ids = [phase_id]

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
    raise RuntimeError(
        "内置参考仓库输入构造与 reference_assets 已移除，请改用 create_project_task 创建人工测试门禁任务。"
    )


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    raise RuntimeError(
        "内置参考仓库导入与 /reference-tasks 入口已移除，该旧版阶段验证脚本不再适用。"
    )


def main() -> int:
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
