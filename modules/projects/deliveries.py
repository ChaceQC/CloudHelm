"""保存项目交付的起点、目标环境顺序，并按交付/任务/发布查询目标列表。"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

from sqlalchemy import insert, select

from modules.projects.tables import project_deliveries, projects
from modules.releases.tables import releases
from packages.contracts.projects.settings import DeliveryPolicy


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
        rel = connection.execute(select(
            releases.c.delivery_id, releases.c.task_id,
        ).where(releases.c.release_id == release_id)).one_or_none()
        if rel is not None:
            if rel.delivery_id is not None:
                return delivery_targets(connection, delivery_id=rel.delivery_id)
            if rel.task_id is not None:
                return delivery_targets(connection, task_id=rel.task_id)
    return []
