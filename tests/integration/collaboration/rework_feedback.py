"""DEV-04。临时 PostgreSQL 和 Git 验证返工、重复反馈和关联草稿，模拟验收与人工结论读取。"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.tasks.command_support import TaskCommandContext, lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task
from modules.collaboration.project_inputs import ProjectChecks, create_bound_task, project_checks
from modules.tasks.records import read_registered_reference
from modules.collaboration.rework import ReworkApplication, record_feedback_in_uow
from modules.repositories.task_source import matches_task_source
from modules.collaboration import human_test_repairs, rework_resolution
from modules.orchestration.integration_resolution import resolve_after_merge
from modules.integration.candidates import candidate_reference
from modules.projects.tables import projects
from packages.contracts.integration.human_tests import HumanTestFeedback
from packages.contracts.tasks.facts import MethodMetadata, SourceMetadata
from packages.contracts.tasks.rework import ResolveReworkRequest
from tests.fixtures.samples.__main__ import export, git, start
from tests.integration.delivery.deployment_requirements import _import
from tests.fixtures.hub import guard, isolated_hub, services


def check_retest(hub, created, commit, *, build_only):
    task_id = created.task.task_id
    task = hub.tasks.query(hub.actor, task_id)
    item, = task.work_items
    developer = SimpleNamespace(binding=SimpleNamespace(work_item_id=item.work_item_id),
        candidate_id="candidate-fix", candidate_commit=commit, freeze_operation_id="freeze")
    entry = SimpleNamespace(state="merged", candidate=developer, verification_report_id=None if build_only else "report-new",
        build_operation_id="build-new", control_revision=task.control_revision, acceptance_mode="none" if build_only else "http_checks",
        input_validity_revision=task.input_validity_revision, source_input_set_ref=created.input_set_ref)
    ref = candidate_reference("evidence", "report-new", "1", "integration", SourceMetadata(commit=commit))
    environment = ref.model_copy(update={"kind": "environment", "object_id": "test-environment"})
    report = SimpleNamespace(candidate_id="fixed-candidate-new", build_operation_id="build-new",
        acceptance_assets_ref=task.declaration.acceptance_assets_ref,
        evidence=SimpleNamespace(environment_ref=environment), input_set=SimpleNamespace(references=(environment,)),
        passed_check_ids=("site",), expected_check_ids=("site",), failed_check_ids=(), missing_check_ids=(),
        integrity_errors=())
    view = SimpleNamespace(report=report, evidence_ref=ref)
    build = SimpleNamespace(record=SimpleNamespace(fixed_inputs=SimpleNamespace(
        definition=SimpleNamespace(acceptance=SimpleNamespace(mode="none")))))
    projection = SimpleNamespace(candidate_ref=SimpleNamespace(object_id="integration-candidate-new"),
        commit=commit, evidence_ref=ref, environment_ref=environment)
    fact = SimpleNamespace(session_id="round-3", authorized_human_conclusion=False, applicable_to_final_input=True,
        conclusion="passed", is_completion_gate=True, skip_allowed=False, conclusion_evidence_ref=ref)
    ctx = SimpleNamespace(subject_id=task_id, actor=hub.actor, expected_control_revision=entry.control_revision,
        expected_input_validity_revision=1, runtime=SimpleNamespace(engine=hub.api.normal, control_engine=hub.api.control))
    app = ReworkApplication(hub.api.normal)
    first, second = sorted(app.query(hub.actor, task_id), key=lambda row: row["source_id"])
    assert second["previous_issue_ids"] == [first["issue_id"]]
    with (
        patch.object(rework_resolution, "_current_entry", return_value=entry),
        patch.object(rework_resolution, "verified_final", return_value=(SimpleNamespace(snapshot=developer), view)),
        patch.object(rework_resolution, "verified_final_build", return_value=build),
        patch.object(rework_resolution, "build_completion_projection", return_value=projection),
        patch.object(rework_resolution, "feedback_work_item", return_value=(item.work_item_id, None)),
        patch.object(rework_resolution, "read_completion_inputs", return_value=SimpleNamespace(merge=entry)),
        patch.object(rework_resolution, "read_human_fact", return_value=fact),
    ):
        bad = ResolveReworkRequest(**guard(task), issue_id=second["issue_id"], human_test_session_id="round-3",
            verification_report_id=None if build_only else "report-old", build_operation_id="build-old")
        try:
            app.resolve(hub.actor, task_id, bad, idempotency_key="old-report")
        except TaskBoundaryError as error:
            assert error.code == ("rework_candidate_binding_mismatch" if build_only else "rework_verification_not_current")
        else:
            raise AssertionError("不应接受之前合入时的验收报告")
        assert resolve_after_merge(ctx, entry).reason_code == "human_test_required"
        fact.authorized_human_conclusion = True
        fact.conclusion = "skipped"
        assert resolve_after_merge(ctx, entry).reason_code == "human_test_required"
        fact.skip_allowed = build_only
        fact.conclusion = "skipped" if build_only else "passed"
        assert resolve_after_merge(ctx, entry) is None
        resolved = app.query(hub.actor, task_id)
        assert len(resolved) == 2 and all(row["state"] == "resolved" for row in resolved)
        assert all(row["resolution"]["human_test_session_id"] == "round-3" for row in resolved)
        assert resolve_after_merge(ctx, entry) is None
        entry.verification_report_id = None if build_only else "report-next"
        entry.build_operation_id = "build-next"
        assert all(row["state"] == "needs_review" for row in app.query(hub.actor, task_id))


def check(hub):
    repo = hub.directory / "site"
    export(repo, "static-site", "site")
    start(repo)
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-qm", "导入时分支已前进")
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    project_id = source.source_record.source.project_id
    checks = ProjectChecks("site", MethodMetadata(description="站点检查"), ("site",), "http_checks")
    with UnitOfWork(hub.api.normal) as uow:
        revision = uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == project_id))
        tasks = [create_bound_task(uow, hub.actor, project_id, revision, mode.name, source.source_ref, mode,
            title="检查页面", goal="核对页面内容", budget={"amount": "1", "currency": "USD"}, paths=("site/**",),
            human_test="required", skip_allowed=mode.acceptance_mode == "none", client=hub.client)
            for mode in (checks, project_checks())]
    tested = candidate_reference("source", "build-source-old", commit, "integration", SourceMetadata(commit=commit))
    evidence = tested.model_copy(update={"kind": "evidence", "object_id": "build-verified-old"})
    for created, build_only in zip(tasks, (False, True)):
        task_id = created.task.task_id
        item, = hub.tasks.query(hub.actor, task_id).work_items
        with UnitOfWork(hub.api.normal) as uow:
            task, auth = lock_task_access(uow, hub.actor, task_id, "task.command")
            command = get_by_id(uow.connection, created.task.command_id).envelope
            context = TaskCommandContext(uow, hub.actor, task, auth, command)
            for round_id in ("round-1", "round-1", "round-2"):
                record_feedback_in_uow(context, dict(
                    source_kind="human_test", source_id=round_id + "-" + task_id, candidate_id="old-" + round_id,
                    candidate_commit=source.source_ref.revision, source_input_set_ref=created.input_set_ref,
                    evidence_refs=(evidence,), work_item_id=item.work_item_id, owner_session_id=None,
                    control_revision=task["control_revision"], input_validity_revision=1,
                    issues=[dict(fingerprint=evidence.digest, title="页面缺失", reason="首页为空", severity="blocking")],
                ))
        check_retest(hub, created, commit, build_only=build_only)
        with UnitOfWork(hub.api.normal) as uow:
            task, auth = lock_task_access(uow, hub.actor, task_id, "task.command")
            context = TaskCommandContext(uow, hub.actor, task, auth, command)
            session = SimpleNamespace(task_id=task_id, project_id=project_id, session_id="post-" + task_id,
                candidate_id="tested", candidate_ref="tested", final_input_set_ref=created.input_set_ref,
                input_set=SimpleNamespace(references=(source.source_ref, tested)),
                build_evidence_ref=evidence if build_only else None, verification_report_ref=None if build_only else evidence,
                conclusion=SimpleNamespace(concluded_at_utc=datetime.now(UTC)), revision=2)
            basis = SimpleNamespace(integrated_source_ref=tested, final_candidate_ref=session.candidate_ref,
                input_set_ref=session.final_input_set_ref, required_evidence_refs=(evidence,))
            with patch.object(human_test_repairs, "read_completion_report",
                              return_value=SimpleNamespace(task_id=task_id, basis=basis)):
                repair = human_test_repairs.create_human_test_repair(
                    uow, context, session, HumanTestFeedback(summary="首页为空"))
            assert read_task(uow.connection, repair)["state"] == "draft"
        declaration = hub.tasks.query(hub.actor, repair).declaration
        assert declaration.source_ref.revision == commit != source.source_ref.revision
        with hub.api.normal.begin() as db:
            assert matches_task_source(db, repair, source, declaration.source_ref)
            assert "首页为空" in read_registered_reference(db, project_id, declaration.requirement_ref).metadata.statement
    print("重复反馈去重，旧证据和无权结论被拒，复测通过或按策略跳过后解决两轮返工，两种验收模式的草稿均使用受测提交。")


if __name__ == "__main__":
    with isolated_hub() as source, services(*source) as hub:
        check(hub)
