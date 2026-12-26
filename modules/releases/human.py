"""发布前人工测试策略核对，同时支持开发任务合入来源与无任务直接提交来源。"""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_fact_source, read_registered_reference, reference_key
from modules.integration.human_test_tables import human_test_sessions
from modules.projects.tables import projects
from modules.sync.tables import event_log
from packages.contracts.common.references import EngineeringRef
from packages.contracts.integration.human_tests import HumanTestSession
from packages.contracts.tasks.facts import HumanPolicyMetadata

_REVOKED_HUMAN_EVENTS = ("human_test.revoked", "human_test.conclusion_revoked")


def _session_revoked(connection, project_id: str, session_id: str) -> bool:
    return connection.scalar(select(event_log.c.event_id).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "human_test_session",
        event_log.c.aggregate_id == session_id,
        event_log.c.event_type.in_(_REVOKED_HUMAN_EVENTS),
    ).limit(1)) is not None


def check_release_human(
    connection,
    task,
    declaration,
    candidate_ref: EngineeringRef,
    *,
    expected_evidence_ref: EngineeringRef | None = None,
    expected_build_operation_id: str | None = None,
) -> EngineeringRef | None:
    """按任务人工测试策略核对最新人工结论是否有效且未撤销。"""
    project_id = task["project_id"]
    policy = read_registered_reference(connection, project_id, declaration.human_test_policy_ref)
    if (
        not isinstance(policy.metadata, HumanPolicyMetadata)
        or read_fact_source(connection, project_id, policy.source_id).purpose != "product"
    ):
        raise TaskBoundaryError("release_human_policy_invalid")

    latest = connection.scalar(select(human_test_sessions.c.record_json).where(
        human_test_sessions.c.task_id == task["task_id"],
        human_test_sessions.c.record_json["candidate_ref"]["object_id"].astext == candidate_ref.object_id,
    ).order_by(human_test_sessions.c.created_at.desc(), human_test_sessions.c.session_id.desc()).limit(1))

    session = HumanTestSession.model_validate(latest) if latest is not None else None
    if session is not None:
        if _session_revoked(connection, project_id, session.session_id):
            raise TaskBoundaryError("release_human_test_revoked")
        if (
            session.state != "completed"
            or session.candidate_ref != candidate_ref
            or session.conclusion is None
            or session.conclusion.conclusion not in {"passed", "skipped"}
            or (
                session.conclusion.conclusion == "skipped"
                and not (session.policy.skip_allowed and policy.metadata.skip_allowed)
            )
        ):
            raise TaskBoundaryError("release_human_test_pending")
        if expected_evidence_ref is not None and expected_evidence_ref not in (
            session.verification_report_ref,
            session.build_evidence_ref,
        ):
            raise TaskBoundaryError("release_human_test_pending")
        if (
            expected_build_operation_id is not None
            and session.build_operation_id is not None
            and session.build_operation_id != expected_build_operation_id
        ):
            raise TaskBoundaryError("release_human_test_pending")

    if not policy.metadata.is_completion_gate and session is None:
        return None

    from modules.collaboration.completion_facts import read_completion_inputs
    from modules.collaboration.fact_reads import FactReader
    from modules.collaboration.human_facts import read_human_fact

    reader = FactReader(connection, project_id, task["task_id"])
    inputs = read_completion_inputs(reader, task, declaration)
    if session is not None and inputs.row is not None:
        inputs = replace(inputs, row={
            **inputs.row,
            "human_conclusion_key": reference_key(project_id, session.conclusion_ref),
        })
    human = read_human_fact(reader, inputs, declaration)
    if human.session_id is not None and _session_revoked(connection, project_id, human.session_id):
        raise TaskBoundaryError("release_human_test_revoked")
    satisfied = (
        inputs.current
        and inputs.candidate is not None
        and inputs.candidate.reference == candidate_ref
        and human.policy_current
        and human.authorized_human_conclusion
        and human.applicable_to_final_input
        and (
            human.conclusion == "passed"
            or (human.conclusion == "skipped" and human.skip_allowed)
        )
    )
    if not satisfied:
        raise TaskBoundaryError("release_human_test_pending")
    return session.conclusion_ref if session is not None else human.conclusion_evidence_ref


def check_source_revision_human(
    connection,
    project_id: str,
    *,
    source_revision_id: str,
    build_operation_id: str,
) -> EngineeringRef | None:
    """针对无开发任务的直接提交，按项目默认人工测试策略核对。"""
    del source_revision_id, build_operation_id
    row = connection.execute(select(
        projects.c.default_human_test,
        projects.c.default_human_test_skip_allowed,
    ).where(projects.c.project_id == project_id)).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    if row["default_human_test"] == "required":
        # 直接源码提交尚未提交有权限用户的人工测试结论，不能绕过项目人工测试策略。
        raise TaskBoundaryError("release_human_test_pending")
    return None
