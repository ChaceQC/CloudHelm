"""Immutable rework facts on the existing event stream, projected when consumed."""

from collections import defaultdict
from itertools import groupby

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.sync.tables import event_log
from modules.workflow.hooks import require_hook
from packages.contracts.integration.human_tests import HUMAN_TEST_SCHEMA
from packages.contracts.integration.verification import VERIFICATION_SCHEMA
from packages.contracts.tasks.rework import ReworkIssue


def read_rework_issues(connection, task, *, work_item_id=None):
    query = select(event_log.c.payload).where(
        event_log.c.project_id == task["project_id"],
        event_log.c.event_type == "rework.issue_received",
        event_log.c.payload["task_id"].astext == task["task_id"],
    )
    if work_item_id is not None:
        query = query.where(event_log.c.payload["work_item_id"].astext == work_item_id)
    rows = connection.scalars(query.order_by(event_log.c.created_at, event_log.c.event_id).limit(129)).all()
    if len(rows) > 128:
        raise TaskBoundaryError("rework_projection_scope_too_large")
    return [ReworkIssue.model_validate(row) for row in rows]


def rework_needs_decision(connection, task, previous: list[ReworkIssue], blocking: list[ReworkIssue], limit: int) -> bool:
    """Count distinct feedback sources since the last code change or new test result."""
    current = blocking[0]
    history = []
    for issue in reversed(previous):
        if issue.work_item_id != current.work_item_id:
            continue
        if (issue.candidate_commit != current.candidate_commit
                or issue.source_input_set_ref != current.source_input_set_ref
                or issue.input_validity_revision != current.input_validity_revision
                or issue.control_revision != current.control_revision):
            break
        if issue.severity == "blocking":
            history.append(issue)
    if len(history) + 1 < limit:
        return False

    events = event_log.c
    resolved = set(connection.scalars(select(events.aggregate_id).where(
        events.project_id == task["project_id"], events.event_type == "rework.issue_resolved",
        events.aggregate_id.in_([issue.issue_id for issue in history]))))
    issues = [*reversed(history), *blocking]
    # Finalizing the same phases again produces another report ID, even for an empty run.
    reports = {ref.object_id for issue in issues for ref in issue.evidence_refs
               if ref.authority == "integration" and ref.revision == VERIFICATION_SCHEMA}
    phases = {}
    if reports:
        rows = connection.execute(select(events.event_id, events.payload["phases"]).where(
            events.project_id == task["project_id"], events.event_type == "verification.reported",
            events.event_id.in_(reports)))
        phases = {report_id: {phase["phase_id"] for phase in results} for report_id, results in rows}

    tested, sources = set(), defaultdict(set)
    for source_id, group in groupby(issues, key=lambda issue: issue.source_id):
        findings = list(group)
        results = set()
        for issue in findings:
            for ref in issue.evidence_refs:
                if ref.authority == "integration" and ref.revision == HUMAN_TEST_SCHEMA:
                    results.add(ref.object_id)
                results.update(phases.get(ref.object_id, ()))
        if results - tested:
            sources.clear()
            tested.update(results)
        for issue in findings:
            if issue.issue_id not in resolved:
                sources[issue.fingerprint].add(source_id)
    return any(len(ids) >= limit for ids in sources.values())


def latest_resolution(connection, task, issue_id):
    return connection.scalar(select(event_log.c.payload).where(
        event_log.c.project_id == task["project_id"],
        event_log.c.aggregate_kind == "rework_issue",
        event_log.c.aggregate_id == issue_id,
        event_log.c.event_type == "rework.issue_resolved",
    ).order_by(event_log.c.aggregate_version.desc()).limit(1))


def rework_view(connection, task, *, work_item_id=None):
    result = []
    for issue in read_rework_issues(connection, task, work_item_id=work_item_id):
        closed = latest_resolution(connection, task, issue.issue_id)
        current = closed is not None and require_hook("collaboration.rework_resolution_is_current")(
            connection, task, closed["resolution"],
        )
        result.append({**issue.model_dump(mode="json"),
            "state": "resolved" if current else "needs_review" if closed else "open",
            "resolution": closed["resolution"] if closed else None})
    return result


def unresolved_rework(connection, task, *, work_item_id=None):
    return [issue for issue in rework_view(connection, task, work_item_id=work_item_id)
            if issue["state"] != "resolved"]
