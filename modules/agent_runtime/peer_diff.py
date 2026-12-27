"""开发会话按候选编号读取同一分工中另一项工作的差异。"""

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.messages import developer_contacts
from modules.tasks.tables import work_items
from modules.tasks.work_dependencies import current_submissions, waiting_for
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.integration.candidate_read import CandidateReadSpec
from modules.integration.candidates import candidate_operation_access
from modules.integration.developer_candidate import read_developer_candidate
from modules.common.errors import WorkspaceFileError
from packages.contracts.agent.tool_protocol import PeerDiff
from packages.contracts.tasks.work_items import WorkItemRequirements
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from .tables import agent_sessions
from .tool_errors import rejected_response


def _coordinator_candidates(uow, task, run, request, candidate_id=None):
    context = request.context
    item = work_items.c
    rows = uow.connection.execute(
        select(item.work_item_id, item.run_requirements_json).where(
            item.task_id == task["task_id"],
            item.declaration_id == task["declaration_id"],
            item.state.in_(("ready", "running", "submitted", "accepted")),
        )
    )
    actor = actor_for_command(uow, run["source_command_id"])
    for row in rows:
        requirements = WorkItemRequirements.model_validate(row.run_requirements_json)
        peer = requirements.assignment
        selected = requirements.submitted_candidate_id
        if (
            not peer
            or peer.key == "integration"
            or peer.transferred_to is not None
            or not peer.writable_globs
            or selected is None
        ):
            continue
        if candidate_id is not None and selected != candidate_id:
            continue
        try:
            snapshot, source, inputs = read_developer_candidate(uow.connection, task, selected)
            candidate_operation_access(uow, actor, task, snapshot.freeze_operation_id)
        except (TaskBoundaryError, IdentityError):
            if candidate_id is not None:
                raise
            continue
        if (
            snapshot.binding.work_item_id != row.work_item_id
            or snapshot.parent_commit != peer.base_commit
            or inputs != context.input_set_ref
            or source.source_id != context.source_ref.object_id
        ):
            continue
        yield peer.key, CandidateReadSpec(snapshot, source, inputs, inputs.object_id, inputs.digest)


def _peer_candidates(uow, task, run, request, candidate_id=None):
    """current_run 已核对原调用人的任务读取权限。这里只交出有权查询的保存结果。"""
    if request.policy.role == "coordinator":
        yield from _coordinator_candidates(uow, task, run, request, candidate_id=candidate_id)
        return
    context, incoming = request.context, request.runtime_input
    spec = context.work_item_spec
    assignment = spec.assignment if spec else None
    if request.policy.role != "developer" or not assignment or not assignment.writable_globs:
        raise TaskBoundaryError("agent_role_tool_not_allowed")
    item, session = work_items.c, agent_sessions.c
    rows = uow.connection.execute(select(item.work_item_id, item.owner_session_id, item.run_requirements_json)
        .join(agent_sessions, session.session_id == item.owner_session_id)
        .where(item.task_id == task["task_id"], item.declaration_id == task["declaration_id"],
               session.task_id == task["task_id"], session.deleted_at.is_(None),
               item.state.in_(("ready", "running", "submitted"))))
    items = {row.work_item_id: (row.owner_session_id, WorkItemRequirements.model_validate(row.run_requirements_json))
             for row in rows}
    owner, own = items.get(context.work_item_id, (None, None))
    if (
        owner != incoming.session_id
        or own is None
        or own.assignment is None
        or own.assignment.key != assignment.key
        or own.assignment.transferred_to is not None
        or own.assignment.base_commit != assignment.base_commit
    ):
        raise TaskBoundaryError("agent_work_item_not_current")
    submitted = current_submissions(requirements for _, requirements in items.values())
    if waiting_for(own, submitted) or own.dependency_candidates != spec.dependency_candidates:
        return
    actor = actor_for_command(uow, run["source_command_id"])
    for item_id, (session_id, requirements) in items.items():
        peer = requirements.assignment
        if (
            session_id == owner
            or not peer
            or not peer.writable_globs
            or peer.transferred_to is not None
            or peer.key == assignment.key
            or peer.base_commit != assignment.base_commit
        ):
            continue
        selected = submitted.get(peer.key)
        if selected is None or (candidate_id is not None and selected != candidate_id):
            continue
        try:
            snapshot, source, inputs = read_developer_candidate(uow.connection, task, selected)
            candidate_operation_access(uow, actor, task, snapshot.freeze_operation_id)
        except (TaskBoundaryError, IdentityError):
            if candidate_id is not None:
                raise
            continue
        if (snapshot.binding.work_item_id != item_id or snapshot.parent_commit != peer.base_commit
                or inputs != context.input_set_ref or source.source_id != context.source_ref.object_id):
            continue
        # 开发候选还不需要构建。用本次任务输入和候选摘要共同绑定翻页游标。
        yield peer.key, CandidateReadSpec(snapshot, source, inputs, inputs.object_id, inputs.digest)


def developer_collaboration(uow, task, run, request):
    contacts = developer_contacts(uow.connection, request)
    contacts["peer_candidates"] = {key: spec.snapshot.candidate_id
                                   for key, spec in _peer_candidates(uow, task, run, request)}
    return contacts


def read_peer_diff(engine, run_id, reader, query: PeerDiff):
    def resolve():
        with UnitOfWork(engine) as uow:
            task, _, run, request, _ = current_run(uow, run_id)
            bound = next(_peer_candidates(uow, task, run, request, query.candidate_id), None)
            if bound is None:
                raise TaskBoundaryError("agent_peer_candidate_not_current")
            return bound

    try:
        binding = resolve()
        if reader is None:
            raise TaskBoundaryError("agent_peer_candidate_reader_unavailable")
        page = reader(binding[1], "candidate.diff", query)
        if resolve() != binding:
            raise TaskBoundaryError("candidate_read_binding_mismatch")
        return page
    except RunDisqualified:
        raise
    except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
        return rejected_response(error)
