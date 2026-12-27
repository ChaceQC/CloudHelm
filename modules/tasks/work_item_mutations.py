"""在调用方已锁定任务并核对控制版本的事务中修改工作项。"""

from sqlalchemy import insert, select, update

from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import MAX_REVISION
from modules.tasks.tables import work_items


def update_work_item(connection, task, item, **values) -> int:
    """只修改当前声明中读到的那个版本，避免覆盖新负责人或新分工。"""
    if item["revision"] == MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")
    revision = connection.scalar(update(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.work_item_id == item["work_item_id"], work_items.c.revision == item["revision"],
        work_items.c.owner_session_id == item["owner_session_id"],
    ).values(revision=item["revision"] + 1, **values).returning(work_items.c.revision))
    if revision is None:
        raise TaskBoundaryError("work_item_revision_conflict")
    return revision


def start_developer_work(connection, task, item, session_id, *, new_session) -> int:
    # 单人任务允许切换到新会话。已分工的开发项只能由原负责人继续。
    owner = item["owner_session_id"]
    if owner is not None and owner != session_id:
        if not new_session:
            raise TaskBoundaryError("agent_session_version_conflict")
        if item["run_requirements_json"].get("assignment"):
            raise TaskBoundaryError("agent_session_work_item_mismatch")
    return update_work_item(connection, task, item, state="running", blocked_reason=None,
                            owner_session_id=session_id)


def release_session_work(connection, task, session_id) -> None:
    items = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.owner_session_id == session_id,
    ).with_for_update()).mappings()
    for item in items:
        update_work_item(connection, task, item, owner_session_id=None)


def create_workspace_work_item(connection, task, work_item_id, goal) -> None:
    from modules.tasks.guards import read_declaration

    assigned = connection.scalar(select(work_items.c.work_item_id).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.run_requirements_json["assignment"].astext.is_not(None),
    ).limit(1))
    if assigned is not None:
        raise TaskBoundaryError("workspace_path_not_assigned")
    connection.execute(insert(work_items).values(
        work_item_id=work_item_id, task_id=task["task_id"], declaration_id=task["declaration_id"],
        revision=1, state="ready", required=True, goal=goal or read_declaration(connection, task).goal,
    ))


def start_workspace_operation(connection, task, item, kind) -> int:
    from modules.tasks.work_dependencies import refresh_work_dependencies

    if item["state"] not in {"ready", "running", "submitted"}:
        raise TaskBoundaryError("workspace_work_item_closed")
    requirements = item["run_requirements_json"]
    if kind != "mutate" or not requirements.get("submitted_candidate_id"):
        return update_work_item(connection, task, item, state="running")
    revision = update_work_item(connection, task, item, state="running",
        run_requirements_json=work_items.c.run_requirements_json.delete_path(["submitted_candidate_id"]))
    refresh_work_dependencies(connection, task["task_id"])
    return revision


def workspace_operation_item(connection, task, work_item_id, revision, owner_session_id):
    """工作区写入排队后，依赖或负责人变化会使这次操作失效。"""
    return connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.work_item_id == work_item_id, work_items.c.revision == revision,
        work_items.c.owner_session_id == owner_session_id,
    ).with_for_update()).mappings().one_or_none()


def finish_workspace_operation(connection, task, work_item_id, revision, owner_session_id, snapshot) -> bool:
    from modules.tasks.work_dependencies import submit_work_item_candidate

    item = workspace_operation_item(connection, task, work_item_id, revision, owner_session_id)
    if item is None:
        return False
    if snapshot is not None:
        return submit_work_item_candidate(connection, snapshot)
    update_work_item(connection, task, item, state="running")
    return True


def reset_returned_work(connection, task, work_item_id) -> None:
    """交还改变了工作区版本。清掉原候选，依赖它的工作项也要重新提交。"""
    from modules.tasks.work_dependencies import refresh_work_dependencies

    item = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.work_item_id == work_item_id, work_items.c.state != "cancelled",
    ).with_for_update()).mappings().one_or_none()
    if item is None:
        return
    update_work_item(connection, task, item, state="blocked" if item["state"] == "blocked" else "ready",
        accepted_input_set_key=None, acceptance_evidence_key=None,
        run_requirements_json=work_items.c.run_requirements_json.delete_path(["submitted_candidate_id"]))
    refresh_work_dependencies(connection, task["task_id"])


def continue_handoff_submissions(connection, task) -> None:
    """仅沿用未受交还影响的开发候选，原来的验收结论需要重验。"""
    revision = task["input_validity_revision"]
    previous = revision - 2  # 交还和确认各推进一次输入版本。
    rows = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state != "cancelled",
        work_items.c.run_requirements_json["assignment"]["key"].astext != "integration",
    ).with_for_update()).mappings()
    for row in rows:
        requirements = row["run_requirements_json"]
        continued = requirements.get("continued_through") == previous
        values = {}
        if row["state"] in ("submitted", "accepted"):
            start = requirements["continued_from"] if continued else previous
            if row["state"] == "accepted":
                values.update(state="submitted", accepted_input_set_key=None, acceptance_evidence_key=None)
        elif continued:
            # 保留之前确认过的接口适用性，新提交仍须来自交还后的版本。
            start = revision
        else:
            continue
        update_work_item(connection, task, row, **values,
            run_requirements_json={**requirements, "continued_from": start, "continued_through": revision})


def ready_initial_work_item(connection, task) -> None:
    """将当前声明下尚未分工的初始工作项置为 ready。"""
    initial = connection.execute(update(work_items).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state == "pending",
        work_items.c.run_requirements_json["assignment"].astext.is_(None),
    ).values(state="ready"))
    if initial.rowcount != 1:
        raise TaskBoundaryError("initial_work_item_missing")
