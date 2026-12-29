"""旧失败发布验证任务被同仓同分支新版本替代后的自动归档单测与真实数据库集成测试。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from database.commands import save_result
from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.project_inputs import create_bound_task, project_checks
from modules.delivery.deployment_application import DeliveryApplication
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.projects.tables import project_deliveries
from modules.queries._task_stage_batch import batch_derive_task_states
from modules.queries.task_progress_eval import TaskStageInputs, evaluate_task_progress
from modules.queries.task_stage import derive_task_stage
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import release_validations, releases
from modules.tasks.guards import read_task
from modules.tasks.records import contract_digest
from modules.tasks.tables import task_completion_reports, tasks, work_items
from modules.workflow.tables import autopilot_jobs
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.build_requests import BuildDefinition
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.control import (
    TASK_CONTROL_SCHEMA,
    CompletionBasis,
    HumanTestCompletionFact,
    TaskCompletionReport,
    TaskControlCommand,
    TaskControlRequest,
)
from tests.fixtures.hub import _save_seed_command, isolated_hub, seed_release_in_uow, services
from tests.integration.queries._support import (
    API_SCHEMA,
    build_queries_app,
    create_project,
    create_secret_key_file,
    insert_delivery_record,
    register_synthetic_source,
)

DEFINITION_MOD = importlib.import_module("modules.builds.definition")
AUTH_MOD = importlib.import_module("services.hub-api.auth")

COMPOSE_SIMPLE = """\
name: superseded-test-app
services:
  site:
    build:
      context: ./site
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19521:8080"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_SIMPLE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "site",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _completed_task_mapping(task_id: str = "task-completed-1") -> dict[str, object]:
    return {
        "task_id": task_id,
        "project_id": "proj-1",
        "state": "completed",
        "version": 4,
        "control_revision": 1,
        "input_validity_revision": 1,
        "input_status": "valid",
        "cancel_requested_at": None,
        "ordinary_progress_closed": True,
    }


def _rv_stub(
    *,
    state: str,
    stage: str = "finished",
    reason_code: str | None = "release_validation_failed",
    revoked_reason: str | None = None,
    created_at: datetime | None = None,
) -> ReleaseValidationRecord:
    ts = created_at or datetime.now(UTC)
    return ReleaseValidationRecord(
        operation_id=f"rv-{uuid4().hex[:8]}",
        command_id=f"cmd-{uuid4().hex[:8]}",
        project_id="proj-1",
        source_kind="task_merge",
        source_revision_id="srev-1",
        build_operation_id="build-1",
        task_id="task-completed-1",
        delivery_id="del-1",
        state=state,
        stage=stage,
        reason_code=reason_code,
        revoked_at=ts if state == "revoked" else None,
        revoked_reason=revoked_reason if state == "revoked" else None,
        created_at=ts,
        updated_at=ts,
        finished_at=ts if stage == "finished" else None,
    )


def _make_definition(tag: str) -> BuildDefinition:
    files: dict[str, bytes] = {
        "compose.yaml": COMPOSE_SIMPLE.encode("utf-8"),
        "cloudhelm.project.json": json.dumps(DESCRIPTOR_SIMPLE, ensure_ascii=False).encode("utf-8"),
        "site/Dockerfile": f"FROM scratch\nCOPY index.html /index.html\n# {tag}\n".encode("utf-8"),
        "site/index.html": f"<h1>{tag}</h1>\n".encode("utf-8"),
    }
    return DEFINITION_MOD.definition_for_source_revision(files, platform="linux/amd64")


def run_unit_checks() -> list[str]:
    """纯内存单测：覆盖已被新版本替代与活跃运行态不被遮蔽的全部组合。"""
    passed: list[str] = []
    task = _completed_task_mapping()

    # 1. failed 验证：默认 False -> needs_attention；superseded=True -> done
    failed_rv = _rv_stub(state="failed", stage="finished", reason_code="acceptance_command_failed")
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), latest_release_validation=failed_rv,
    ))
    assert stage == "needs_attention" and att is not None and att.kind == "blocked", (stage, att)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), latest_release_validation=failed_rv, superseded_by_newer_release=True,
    ))
    assert (stage, att) == ("done", None), (stage, att)
    passed.append("failed_validation_superseded_transitions_to_done")

    # 2. revoked 验证：默认 False -> needs_attention；superseded=True -> done
    revoked_rv = _rv_stub(state="revoked", stage="finished", revoked_reason="evidence_revoked")
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), latest_release_validation=revoked_rv,
    ))
    assert stage == "needs_attention" and att is not None and att.code == "evidence_revoked", (stage, att)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), latest_release_validation=revoked_rv, superseded_by_newer_release=True,
    ))
    assert (stage, att) == ("done", None), (stage, att)
    passed.append("revoked_validation_superseded_transitions_to_done")

    # 3. latest_release_job 处于 failed / waiting_user：superseded=True -> done
    for job_state in ("failed", "waiting_user"):
        job = {"state": job_state, "reason_code": f"job_{job_state}"}
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task, work_items=(), latest_release_job=job,
        ))
        assert stage == "needs_attention" and att is not None and att.kind == "blocked", (job_state, stage, att)
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task, work_items=(), latest_release_job=job, superseded_by_newer_release=True,
        ))
        assert (stage, att) == ("done", None), (job_state, stage, att)
    passed.append("failed_and_waiting_user_release_jobs_superseded_to_done")

    # 4. queued / running(非 cleanup) 验证绝不被 superseded=True 遮蔽
    for state, stg in (("queued", "queued"), ("running", "running")):
        active_rv = _rv_stub(state=state, stage=stg, reason_code=None)
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task, work_items=(), latest_release_validation=active_rv, superseded_by_newer_release=True,
        ))
        assert (stage, att) == ("preparing_release", None), (state, stg, stage, att)
    passed.append("queued_and_running_validations_not_masked")

    # 5. running + cleanup 仍返回 operation_unknown，绝不被 superseded=True 遮蔽
    cleanup_rv = _rv_stub(state="running", stage="cleanup", reason_code="cleanup_unconfirmed")
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), latest_release_validation=cleanup_rv, superseded_by_newer_release=True,
    ))
    assert stage == "needs_attention" and att is not None and att.kind == "operation_unknown", (stage, att)
    passed.append("cleanup_validation_not_masked")

    # 6. 存在活跃发布后台任务（task / delivery）时，即使存在旧失败验证且 superseded=True，仍保持 preparing_release
    for pending_actions, has_pending_del in (
        (frozenset({"task.after_completed"}), False),
        (frozenset({"task.after_release_check"}), False),
        (frozenset(), True),
    ):
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task,
            work_items=(),
            latest_release_validation=failed_rv,
            pending_autopilot_actions=pending_actions,
            has_pending_delivery_release_job=has_pending_del,
            superseded_by_newer_release=True,
        ))
        assert (stage, att) == ("preparing_release", None), (pending_actions, has_pending_del, stage, att)
    passed.append("pending_release_jobs_not_masked")

    # 7. 已有自身 Release 保持 done
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task, work_items=(), has_release=True, latest_release_validation=failed_rv,
    ))
    assert (stage, att) == ("done", None), (stage, att)
    passed.append("own_release_stays_done")

    return passed


def _complete_task_in_db(
    uow: UnitOfWork,
    actor,
    project_id: str,
    task_id: str,
    *,
    tag: str,
) -> None:
    db = uow.connection
    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    task_row = read_task(db, task_id, for_update=True)
    version = int(task_row["version"])
    ctrl_rev = int(task_row["control_revision"])
    input_rev = int(task_row["input_validity_revision"])

    resource = AuthoritativeResource(
        project_id, "task", task_id, revision=version, task_id=task_id,
    )
    auth = authorize_current(uow, actor, resource, "task.command")
    req = TaskControlRequest(
        action="complete_task",
        expected_control_revision=ctrl_rev,
        expected_input_validity_revision=input_rev,
    )
    intent = CommandIntent(
        request_schema_revision=TASK_CONTROL_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="task.command",
        expected_resource_revision=version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=f"complete-{tag}-{uuid4().hex[:12]}",
        request_digest=request_digest(intent, req),
    )
    save_result(db, envelope, req, status_code=200, authorization=auth.envelope)

    def _ref(kind: str, obj_id: str, rev: str = "1") -> EngineeringRef:
        return EngineeringRef(
            kind=kind,
            object_id=obj_id,
            revision=rev,
            authority="projects",
            digest=_sha256_text(f"{kind}:{obj_id}:{rev}:{tag}"),
            digest_algorithm="sha256",
        )

    commit_sha = hashlib.sha1(f"merged:{tag}".encode("utf-8")).hexdigest()
    basis = CompletionBasis(
        requirement_ref=_ref("requirement", f"req-{tag}"),
        acceptance_assets_ref=_ref("acceptance_assets", f"acc-{tag}"),
        final_candidate_ref=_ref("candidate", f"cand-{tag}"),
        integrated_source_ref=_ref("source", f"src-{tag}", commit_sha),
        input_set_ref=_ref("input_set", f"inset-{tag}"),
        input_validity_revision=input_rev,
        required_check_ids=("build.verified",),
        required_evidence_refs=(_ref("evidence", f"ev-{tag}"),),
        human_test=HumanTestCompletionFact(
            policy_ref=_ref("policy", f"ht-pol-{tag}"),
            is_completion_gate=False,
            policy_current=True,
            skip_allowed=False,
        ),
    )
    report_id = f"rep-{tag}-{uuid4().hex[:8]}"
    report = TaskCompletionReport(
        report_id=report_id,
        task_id=task_id,
        completion_command=TaskControlCommand(envelope=envelope, request=req),
        committed_version=version + 1,
        committed_control_revision=ctrl_rev + 1,
        committed_at_utc=now,
        basis=basis,
    )
    db.execute(insert(task_completion_reports).values(
        report_id=report_id,
        task_id=task_id,
        command_id=envelope.command_id,
        report_json=report.model_dump(mode="json"),
        report_digest=contract_digest(report),
    ))
    db.execute(
        update(tasks)
        .where(tasks.c.task_id == task_id)
        .values(
            state="completed",
            version=report.committed_version,
            control_revision=report.committed_control_revision,
            ordinary_progress_closed=True,
            completion_report_id=report_id,
        )
    )
    db.execute(
        update(work_items)
        .where(work_items.c.task_id == task_id)
        .values(state="submitted")
    )


def _insert_failed_validation(
    uow: UnitOfWork,
    actor,
    project_id: str,
    *,
    task_id: str,
    delivery_id: str,
    source_revision_id: str,
    build_operation_id: str,
    created_at: datetime,
    tag: str,
    reason_code: str = "release_validation_failed",
) -> str:
    op_id = f"rv-{tag}-{uuid4().hex[:8]}"
    env, auth = _save_seed_command(uow, actor, project_id, "seed-rv-r1", tag)
    rec = ReleaseValidationRecord(
        operation_id=op_id,
        command_id=env.command_id,
        project_id=project_id,
        source_kind="task_merge",
        source_revision_id=source_revision_id,
        build_operation_id=build_operation_id,
        task_id=task_id,
        delivery_id=delivery_id,
        state="failed",
        stage="finished",
        reason_code=reason_code,
        created_at=created_at,
        updated_at=created_at,
        finished_at=created_at,
    )
    uow.connection.execute(insert(release_validations).values(
        operation_id=op_id,
        command_id=env.command_id,
        project_id=project_id,
        source_kind="task_merge",
        source_revision_id=source_revision_id,
        build_operation_id=build_operation_id,
        task_id=task_id,
        delivery_id=delivery_id,
        state="failed",
        stage="finished",
        value_json=rec.model_dump(mode="json"),
        digest=delivery_digest(rec),
        authorization_decision_id=auth.decision_id,
        created_at=created_at,
        updated_at=created_at,
        finished_at=created_at,
    ))
    return op_id


def _seed_release_for_delivery(
    hub,
    admin,
    project_id: str,
    *,
    delivery_id: str | None,
    repository_id: str,
    target_branch: str,
    created_at: datetime,
    tag: str,
    task_id: str | None = None,
    revoked_at: datetime | None = None,
    link_only_via_delivery_column: bool = False,
):
    definition = _make_definition(tag)
    artifacts_spec = tuple(
        (
            role,
            _sha256_text(f"arch:{project_id}:{tag}:{role}"),
            _sha256_text(f"man:{project_id}:{tag}:{role}"),
            _sha256_text(f"cfg:{project_id}:{tag}:{role}"),
        )
        for role in sorted(definition.output_roles)
    )
    commit = hashlib.sha1(f"commit:{project_id}:{tag}".encode("utf-8")).hexdigest()
    with UnitOfWork(hub.api.normal) as uow:
        manifest = seed_release_in_uow(
            uow,
            project_id=project_id,
            actor=hub.actor,
            definition=definition,
            artifacts_spec=artifacts_spec,
            release_tag=tag,
            repository_id=repository_id,
            source_commit=commit,
            target_branch=target_branch,
            delivery_id=None if link_only_via_delivery_column else delivery_id,
        )
    with UnitOfWork(admin) as uow:
        rel_values: dict[str, object] = {"created_at": created_at}
        if task_id is not None:
            rel_values["source_kind"] = "task_merge"
            rel_values["task_id"] = task_id
        if revoked_at is not None:
            rel_values["revoked_at"] = revoked_at
            rel_values["revoked_reason"] = "release_revoked_in_test"
        uow.connection.execute(
            update(releases)
            .where(releases.c.release_id == manifest.release_id)
            .values(**rel_values)
        )
        if link_only_via_delivery_column and delivery_id is not None:
            uow.connection.execute(
                update(project_deliveries)
                .where(project_deliveries.c.delivery_id == delivery_id)
                .values(release_id=manifest.release_id)
            )
    return manifest


def _assert_single_batch_and_api(
    hub,
    api: TestClient,
    project_id: str,
    task_id: str,
    *,
    expected_stage: str,
    expected_attention_kind: str | None,
) -> None:
    with UnitOfWork(hub.api.normal) as uow:
        task_row = read_task(uow.connection, task_id)
        single_stage, single_att = derive_task_stage(uow.connection, task_row, (), (), None)
        batch_state = batch_derive_task_states(uow.connection, project_id, (task_row,))[task_id]

    assert single_stage == batch_state.stage == expected_stage, (
        task_id, single_stage, batch_state.stage, expected_stage,
    )
    assert single_att == batch_state.attention, (task_id, single_att, batch_state.attention)
    if expected_attention_kind is None:
        assert single_att is None, (task_id, single_att)
    else:
        assert single_att is not None and single_att.kind == expected_attention_kind, (
            task_id, single_att, expected_attention_kind,
        )

    detail_resp = api.get(f"/api/tasks/{task_id}")
    assert detail_resp.status_code == 200, (task_id, detail_resp.status_code, detail_resp.text)
    detail = detail_resp.json()

    list_resp = api.get(f"/api/projects/{project_id}/tasks", params={"limit": 50})
    assert list_resp.status_code == 200, (list_resp.status_code, list_resp.text)
    listed = next(item for item in list_resp.json()["items"] if item["task_id"] == task_id)

    assert detail["stage"] == listed["stage"] == expected_stage, (
        task_id, detail["stage"], listed["stage"], expected_stage,
    )
    assert detail["attention"] == listed["attention"], (task_id, detail["attention"], listed["attention"])
    if expected_attention_kind is None:
        assert detail["attention"] is None, (task_id, detail["attention"])
    else:
        assert detail["attention"] is not None and detail["attention"]["kind"] == expected_attention_kind, (
            task_id, detail["attention"], expected_attention_kind,
        )


def run_db_integration_checks() -> list[str]:
    """真实隔离 PostgreSQL 集成测试：验证单查、批查与 API 在各类版本替代边界条件下的精确判定。"""
    passed: list[str] = []
    with TemporaryDirectory(prefix="ch-superseded-rel-") as root:
        root_path = Path(root)
        delivery_key = create_secret_key_file(root_path, "delivery-secret.key")
        with patch.dict(os.environ, {
            "CLOUDHELM_STATE_ROOT": root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
        }):
            with isolated_hub() as source, services(*source) as hub:
                fixture = source[0]
                admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
                with ExitStack() as stack:
                    stack.callback(admin.dispose)
                    delivery_app = DeliveryApplication(
                        hub.api.normal, hub.api.control,
                        enqueue_deployment=lambda *_a, **_k: None,
                        autopilot_client=hub.client,
                    )
                    releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
                    project_id = "superseded-rel-proj"
                    proj = create_project(hub, project_id, "旧发布任务替代归档测试项目")
                    proj_rev = proj.project.revision

                    src_main = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="repo-main")
                    src_other = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="repo-other")
                    src_link = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="repo-link")

                    app = build_queries_app(
                        hub,
                        delivery_app=delivery_app,
                        releases_app=releases_app,
                        sync_epoch="superseded-rel-epoch",
                    )
                    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
                    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
                    api = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
                    stack.callback(api.close)

                    with UnitOfWork(hub.api.normal) as uow:
                        t_base = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)

                    t_old_rel = t_base - timedelta(minutes=30)
                    t_task_a_delivery = t_base - timedelta(minutes=20)
                    t_task_a_rv1 = t_base - timedelta(minutes=18)
                    t_newer_rel = t_base - timedelta(minutes=10)
                    t_task_a_rv2 = t_base - timedelta(minutes=2)

                    # 先产出一条早于任务 A 的历史 Release（用于复现真实 build/source_revision 外键，并验证早于 baseline_ts 不替代）
                    del_old = f"del-old-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_old, project_id=project_id, origin="source_revision",
                            source_id="repo-main", source_revision_id=None,
                            source_commit=src_main.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], tag="old-main",
                        )
                    old_manifest = _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_old, repository_id="repo-main",
                        target_branch="refs/heads/main", created_at=t_old_rel, tag="old-main",
                    )

                    # 创建任务 A：completed、绑定 repo-main / refs/heads/main、发布验证失败
                    del_a = f"del-a-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        task_a = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "task-a", src_main, project_checks(None),
                            title="旧失败发布任务 A", goal="合入后发布验证失败",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        _complete_task_in_db(uow, hub.actor, project_id, task_a, tag="task-a")
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_a, project_id=project_id, origin="task",
                            source_id="repo-main", source_revision_id=old_manifest.source_revision_id,
                            source_commit=src_main.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], task_id=task_a, tag="del-a",
                        )
                        _insert_failed_validation(
                            uow, hub.actor, project_id,
                            task_id=task_a, delivery_id=del_a,
                            source_revision_id=old_manifest.source_revision_id,
                            build_operation_id=old_manifest.build_operation_id,
                            created_at=t_task_a_rv1, tag="rv-a1",
                        )
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(project_deliveries)
                            .where(project_deliveries.c.delivery_id == del_a)
                            .values(created_at=t_task_a_delivery)
                        )

                    # 1. 仅有更早 Release 时，任务 A 仍保持 needs_attention
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="needs_attention", expected_attention_kind="blocked",
                    )
                    passed.append("older_release_does_not_supersede_task_a")

                    # 2. 不同分支（refs/heads/dev）产出更晚有效 Release，任务 A 仍保持 needs_attention
                    del_diff_branch = f"del-b-branch-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_diff_branch, project_id=project_id, origin="source_revision",
                            source_id="repo-main", source_revision_id=None,
                            source_commit=src_main.revision, target_branch="refs/heads/dev",
                            project_revision=proj_rev, policy={}, binding_ids=[], tag="b-branch",
                        )
                    _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_diff_branch, repository_id="repo-main",
                        target_branch="refs/heads/dev", created_at=t_newer_rel, tag="b-branch",
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="needs_attention", expected_attention_kind="blocked",
                    )
                    passed.append("different_branch_release_does_not_supersede_task_a")

                    # 3. 不同仓库（repo-other）同分支产出更晚有效 Release，任务 A 仍保持 needs_attention
                    del_diff_repo = f"del-b-repo-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_diff_repo, project_id=project_id, origin="source_revision",
                            source_id="repo-other", source_revision_id=None,
                            source_commit=src_other.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], tag="b-repo",
                        )
                    _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_diff_repo, repository_id="repo-other",
                        target_branch="refs/heads/main", created_at=t_newer_rel, tag="b-repo",
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="needs_attention", expected_attention_kind="blocked",
                    )
                    passed.append("different_repo_release_does_not_supersede_task_a")

                    # 4. 同仓同分支但已撤销（revoked_at IS NOT NULL）的更晚 Release 不替代任务 A
                    del_revoked = f"del-b-revoked-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_revoked, project_id=project_id, origin="source_revision",
                            source_id="repo-main", source_revision_id=None,
                            source_commit=src_main.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], tag="b-revoked",
                        )
                    _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_revoked, repository_id="repo-main",
                        target_branch="refs/heads/main", created_at=t_newer_rel,
                        revoked_at=t_newer_rel + timedelta(seconds=5), tag="b-revoked",
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="needs_attention", expected_attention_kind="blocked",
                    )
                    passed.append("revoked_newer_release_does_not_supersede_task_a")

                    # 5. 同仓同分支任务 B 产出更晚有效 Release -> 任务 A 单查、批查和 API 均自动归档为 ("done", None)
                    del_b = f"del-b-ok-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        task_b = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "task-b", src_main, project_checks(None),
                            title="AI 修复任务 B", goal="修复发布验证问题并产出新 Release",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        _complete_task_in_db(uow, hub.actor, project_id, task_b, tag="task-b")
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_b, project_id=project_id, origin="task",
                            source_id="repo-main", source_revision_id=None,
                            source_commit=src_main.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], task_id=task_b, tag="del-b",
                        )
                    _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_b, repository_id="repo-main",
                        target_branch="refs/heads/main", created_at=t_newer_rel,
                        tag="b-ok", task_id=task_b,
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="done", expected_attention_kind=None,
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_b,
                        expected_stage="done", expected_attention_kind=None,
                    )
                    passed.append("newer_valid_release_on_same_repo_branch_supersedes_task_a")

                    # 6. 验证仅通过 project_deliveries.release_id == releases.release_id 关联同样生效（releases.delivery_id IS NULL）
                    del_c = f"del-c-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        task_c = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "task-c", src_link, project_checks(None),
                            title="旧失败任务 C（校验 release_id 关联）", goal="仅通过 delivery.release_id 关联新版本",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        _complete_task_in_db(uow, hub.actor, project_id, task_c, tag="task-c")
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_c, project_id=project_id, origin="task",
                            source_id="repo-link", source_revision_id=old_manifest.source_revision_id,
                            source_commit=src_link.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], task_id=task_c, tag="del-c",
                        )
                        _insert_failed_validation(
                            uow, hub.actor, project_id,
                            task_id=task_c, delivery_id=del_c,
                            source_revision_id=old_manifest.source_revision_id,
                            build_operation_id=old_manifest.build_operation_id,
                            created_at=t_task_a_rv1, tag="rv-c1",
                        )
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(project_deliveries)
                            .where(project_deliveries.c.delivery_id == del_c)
                            .values(created_at=t_task_a_delivery)
                        )
                    del_c_newer = f"del-c-new-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_c_newer, project_id=project_id, origin="source_revision",
                            source_id="repo-link", source_revision_id=None,
                            source_commit=src_link.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], tag="del-c-new",
                        )
                    _seed_release_for_delivery(
                        hub, admin, project_id,
                        delivery_id=del_c_newer, repository_id="repo-link",
                        target_branch="refs/heads/main", created_at=t_newer_rel,
                        tag="c-link-only", link_only_via_delivery_column=True,
                    )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_c,
                        expected_stage="done", expected_attention_kind=None,
                    )
                    passed.append("release_linked_only_via_delivery_release_id_supersedes")

                    # 7. 无 release_validations、仅 latest_release_job 失败的旧任务同样被同仓同分支新 Release 替代
                    del_d = f"del-d-{uuid4().hex[:8]}"
                    with UnitOfWork(hub.api.normal) as uow:
                        task_d = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "task-d", src_main, project_checks(None),
                            title="旧打包作业失败任务 D", goal="无验证记录但自动打包作业失败",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        _complete_task_in_db(uow, hub.actor, project_id, task_d, tag="task-d")
                        insert_delivery_record(
                            uow, hub.actor,
                            delivery_id=del_d, project_id=project_id, origin="task",
                            source_id="repo-main", source_revision_id=None,
                            source_commit=src_main.revision, target_branch="refs/heads/main",
                            project_revision=proj_rev, policy={}, binding_ids=[], task_id=task_d, tag="del-d",
                        )
                        task_d_row = read_task(uow.connection, task_d)
                        env_d, _ = _save_seed_command(uow, hub.actor, project_id, "seed-job-d-r1", "task-d")
                        wf_d = f"wf-rel-d-{uuid4().hex[:8]}"
                        uow.connection.execute(insert(autopilot_jobs).values(
                            workflow_id=wf_d,
                            dedupe_key=f"dedupe-{wf_d}",
                            action="task.after_completed",
                            subject_kind="task",
                            subject_id=task_d,
                            project_id=project_id,
                            source_command_id=env_d.command_id,
                            expected_permission_revision=1,
                            expected_control_revision=int(task_d_row["control_revision"]),
                            expected_input_validity_revision=int(task_d_row["input_validity_revision"]),
                            request_digest=_sha256_text(wf_d),
                            state="failed",
                            reason_code="release_autopilot_failed",
                            attempts=1,
                            created_at=t_task_a_delivery,
                            finished_at=t_task_a_rv1,
                        ))
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(project_deliveries)
                            .where(project_deliveries.c.delivery_id == del_d)
                            .values(created_at=t_task_a_delivery)
                        )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_d,
                        expected_stage="done", expected_attention_kind=None,
                    )
                    passed.append("failed_release_job_without_validation_superseded")

                    # 8. 任务 A 在任务 B 产出新 Release 之后又手动重跑发布验证且再次失败 -> 恢复 needs_attention
                    with UnitOfWork(hub.api.normal) as uow:
                        _insert_failed_validation(
                            uow, hub.actor, project_id,
                            task_id=task_a, delivery_id=del_a,
                            source_revision_id=old_manifest.source_revision_id,
                            build_operation_id=old_manifest.build_operation_id,
                            created_at=t_task_a_rv2, tag="rv-a2-retry",
                            reason_code="release_validation_retry_failed",
                        )
                    _assert_single_batch_and_api(
                        hub, api, project_id, task_a,
                        expected_stage="needs_attention", expected_attention_kind="blocked",
                    )
                    passed.append("manual_retry_failed_after_newer_release_restores_needs_attention")

                    # 9. 多任务混排整页批查与逐条单查 100% 一致
                    with UnitOfWork(hub.api.normal) as uow:
                        all_rows = [read_task(uow.connection, tid) for tid in (task_a, task_b, task_c, task_d)]
                        batched = batch_derive_task_states(uow.connection, project_id, all_rows)
                        for row in all_rows:
                            tid = row["task_id"]
                            single_stage, single_att = derive_task_stage(uow.connection, row, (), (), None)
                            assert batched[tid].stage == single_stage, (tid, batched[tid].stage, single_stage)
                            assert batched[tid].attention == single_att, (tid, batched[tid].attention, single_att)
                        assert batched[task_a].stage == "needs_attention"
                        assert batched[task_b].stage == "done"
                        assert batched[task_c].stage == "done"
                        assert batched[task_d].stage == "done"
                    passed.append("mixed_page_batch_matches_single_100_percent")

    return passed


def main() -> int:
    unit_passed = run_unit_checks()
    db_passed = run_db_integration_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": unit_passed,
        "db_integration_checks": db_passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
