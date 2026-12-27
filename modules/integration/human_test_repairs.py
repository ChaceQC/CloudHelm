"""已完成任务收到人工测试反馈时，从受测提交创建关联修复草稿。"""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_completion_report, read_declaration
from modules.collaboration.lifecycle_commands import insert_task_in_uow
from modules.integration.merge_validity import task_acceptance_mode
from modules.operations.repair_source import bind_task_inputs, linked_declaration, register_task_commit
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.integration.human_tests import HUMAN_TEST_SCHEMA
from packages.contracts.tasks.requests import CreateTaskRequest


class HumanTestRepairLink(Contract):
    session_id: Identifier
    original_task_id: Identifier
    repair_task_id: Identifier
    candidate_id: Identifier


def create_human_test_repair(uow, context, session, feedback):
    """提交结论时已核对会话的当前证据，这里再对照原任务的只读完成报告。"""
    db, task = uow.connection, context.task
    completion = read_completion_report(db, task)
    if completion is None or completion.task_id != session.task_id:
        raise TaskBoundaryError("human_test_repair_source_unavailable")
    basis = completion.basis
    evidence = (session.build_evidence_ref if task_acceptance_mode(db, task) == "none"
                else session.verification_report_ref)
    tested = next((ref for ref in session.input_set.references if ref == basis.integrated_source_ref), None)
    if (tested is None or session.candidate_ref != basis.final_candidate_ref
            or session.final_input_set_ref != basis.input_set_ref or evidence not in basis.required_evidence_refs):
        raise TaskBoundaryError("human_test_repair_source_changed")
    original = read_declaration(db, task)
    source_ref = register_task_commit(db, session.project_id, original.source_ref.object_id,
        tested.revision, session.conclusion.concluded_at_utc, context.authorization.envelope)
    goal = "\n".join(line for line in (
        f"修复人工测试 {session.session_id} 发现的问题。", feedback.summary,
        "复现步骤：" + feedback.steps if feedback.steps else "",
        "预期结果：" + feedback.expected if feedback.expected else "",
        "实际结果：" + feedback.actual if feedback.actual else "",
    ) if line)
    declaration = linked_declaration(db, context.envelope, context.authorization.envelope, original,
        source_ref, target_branch=original.target_branch, title="人工测试修复：" + original.title, goal=goal[:4096])
    project = db.execute(select(projects).where(
        projects.c.project_id == session.project_id,
    ).with_for_update()).mappings().one()
    request = CreateTaskRequest(expected_project_revision=project["revision"], declaration=declaration)
    result = insert_task_in_uow(uow, context.envelope, project, request)
    bind_task_inputs(uow, context.actor, context.authorization, context.envelope, session.task_id, result, declaration)
    link = HumanTestRepairLink(session_id=session.session_id, original_task_id=session.task_id,
                              repair_task_id=result.task_id, candidate_id=session.candidate_id)
    append_event(uow.connection, command_id=context.envelope.command_id, project_id=session.project_id,
                 aggregate_kind="human_test", aggregate_id=session.session_id,
                 aggregate_version=session.revision + 1, event_type="human_test.repair_created",
                 schema_version=HUMAN_TEST_SCHEMA, payload=link)
    return result.task_id
