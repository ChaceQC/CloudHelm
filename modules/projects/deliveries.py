"""保存项目交付的起点、目标环境顺序，并按交付/任务/发布查询目标列表。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from sqlalchemy import insert, select, update

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.projects.tables import project_deliveries, projects
from modules.workflow.hooks import call_hook, require_hook
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.tasks.requests import TaskWorkflowPolicy

_UNSET = object()


def insert_project_delivery_in_uow(
    connection,
    *,
    delivery_id: str,
    project_id: str,
    command_id: str,
    origin: str,
    source_id: str,
    source_revision_id: str | None,
    source_commit: str,
    target_branch: str,
    release_id: str | None,
    project_revision: int,
    policy_json: dict[str, Any],
    binding_ids: Sequence[str],
    task_id: str | None = None,
    incident_id: str | None = None,
    parent_delivery_id: str | None = None,
    source_deployment_id: str | None = None,
    rework_limit: int | None = None,
    budget_limit_amount: str | None = None,
    budget_limit_currency: str | None = None,
) -> None:
    """在调用方事务内写入一条项目交付记录。"""
    require_transaction(connection)
    connection.execute(insert(project_deliveries).values(
        delivery_id=delivery_id,
        project_id=project_id,
        task_id=task_id,
        command_id=command_id,
        origin=origin,
        source_id=source_id,
        source_revision_id=source_revision_id,
        source_commit=source_commit,
        target_branch=target_branch,
        release_id=release_id,
        project_revision=project_revision,
        policy_json=policy_json,
        binding_ids=list(binding_ids),
        incident_id=incident_id,
        parent_delivery_id=parent_delivery_id,
        source_deployment_id=source_deployment_id,
        rework_limit=rework_limit,
        budget_limit_amount=budget_limit_amount,
        budget_limit_currency=budget_limit_currency,
    ))


def update_project_delivery_in_uow(
    connection,
    *,
    delivery_id: str,
    project_id: str | None = None,
    only_when_release_unset: bool = False,
    release_id: Any = _UNSET,
    incident_id: Any = _UNSET,
    parent_delivery_id: Any = _UNSET,
    source_deployment_id: Any = _UNSET,
    rework_limit: Any = _UNSET,
    budget_limit_amount: Any = _UNSET,
    budget_limit_currency: Any = _UNSET,
) -> None:
    """在调用方事务内按指定条件更新项目交付记录的关联字段。"""
    require_transaction(connection)
    values: dict[str, Any] = {}
    for field_name, field_value in (
        ("release_id", release_id),
        ("incident_id", incident_id),
        ("parent_delivery_id", parent_delivery_id),
        ("source_deployment_id", source_deployment_id),
        ("rework_limit", rework_limit),
        ("budget_limit_amount", budget_limit_amount),
        ("budget_limit_currency", budget_limit_currency),
    ):
        if field_value is not _UNSET:
            values[field_name] = field_value
    if not values:
        return
    conditions = [project_deliveries.c.delivery_id == delivery_id]
    if project_id is not None:
        conditions.append(project_deliveries.c.project_id == project_id)
    if only_when_release_unset:
        conditions.append(project_deliveries.c.release_id.is_(None))
    connection.execute(update(project_deliveries).where(*conditions).values(**values))


def record_delivery(
    connection,
    project_id,
    command_id,
    task_id,
    origin,
    source,
    target_branch,
    *,
    binding_id=None,
    binding_ids: Sequence[str] | None = None,
    workflow: TaskWorkflowPolicy | None = None,
    source_revision_id: str | None = None,
    release_id: str | None = None,
    incident_id: str | None = None,
    parent_delivery_id: str | None = None,
    source_deployment_id: str | None = None,
    rework_limit: int | None = None,
    budget_limit_amount: str | None = None,
    budget_limit_currency: str | None = None,
):
    project = connection.execute(select(
        projects.c.revision, projects.c.delivery_policy, projects.c.default_deployment_binding_ids,
    ).where(projects.c.project_id == project_id)).one()
    policy = DeliveryPolicy.model_validate(project.delivery_policy)
    if binding_ids is not None:
        targets = list(binding_ids)
    elif origin == "incident_repair" and binding_id is not None:
        targets = [binding_id]
    else:
        targets = list(project.default_deployment_binding_ids)
        if binding_id is not None:
            targets = [binding_id] if binding_id in targets else []
    if workflow is not None:
        if (
            workflow.after_code == "keep_candidate"
            or not workflow.run_build
            or workflow.release_mode == "manual"
            or (workflow.mode == "code_only" and workflow.release_mode == "inherit")
        ):
            policy = policy.model_copy(update={"release": "manual"})
            targets = []
        elif workflow.release_mode == "pack_only":
            policy = policy.model_copy(update={"release": "after_acceptance"})
            targets = []
        elif workflow.release_mode == "deploy":
            if policy.release == "manual":
                policy = policy.model_copy(update={"release": "after_acceptance"})
            if workflow.deployment_binding_ids is not None:
                if workflow.deployment_binding_ids and not require_hook("delivery.check_deployment_bindings")(
                    connection, project_id, workflow.deployment_binding_ids,
                ):
                    raise TaskBoundaryError("environment_binding_not_found", status_code=404)
                targets = list(workflow.deployment_binding_ids)
    delivery_id = uuid4().hex
    connection.execute(insert(project_deliveries).values(
        delivery_id=delivery_id,
        project_id=project_id,
        task_id=task_id,
        command_id=command_id,
        origin=origin,
        source_id=source.object_id,
        source_revision_id=source_revision_id,
        source_commit=source.revision,
        target_branch=target_branch,
        release_id=release_id,
        project_revision=project.revision,
        policy_json=policy.model_dump(mode="json"),
        binding_ids=targets,
        incident_id=incident_id,
        parent_delivery_id=parent_delivery_id,
        source_deployment_id=source_deployment_id,
        rework_limit=rework_limit,
        budget_limit_amount=budget_limit_amount,
        budget_limit_currency=budget_limit_currency,
    ))
    return delivery_id


def delivery_targets(
    connection,
    task_id: str | None = None,
    *,
    delivery_id: str | None = None,
    release_id: str | None = None,
) -> list[str]:
    """按交付、任务或发布查询明确选定的目标环境顺序，未选定目标时返回空列表。"""
    if delivery_id is not None:
        targets = connection.scalar(select(project_deliveries.c.binding_ids).where(
            project_deliveries.c.delivery_id == delivery_id,
        ))
        return list(targets) if targets else []
    if task_id is not None:
        targets = connection.scalar(select(project_deliveries.c.binding_ids).where(
            project_deliveries.c.task_id == task_id,
        ))
        return list(targets) if targets else []
    if release_id is not None:
        targets = connection.scalar(
            select(project_deliveries.c.binding_ids)
            .where(project_deliveries.c.release_id == release_id)
            .order_by(project_deliveries.c.created_at.desc(), project_deliveries.c.delivery_id.desc())
            .limit(1)
        )
        if targets is not None:
            return list(targets)
        owner = call_hook("releases.read_release_delivery_owner", connection, release_id)
        if owner is not None:
            owner_delivery_id, owner_task_id = owner
            if owner_delivery_id is not None:
                return delivery_targets(connection, delivery_id=owner_delivery_id)
            if owner_task_id is not None:
                return delivery_targets(connection, task_id=owner_task_id)
    return []
