"""提交需求时保存本次交付的起点和目标。"""

from uuid import uuid4

from sqlalchemy import insert, select

from modules.projects.tables import project_deliveries, projects
from packages.contracts.projects.settings import DeliveryPolicy


def record_delivery(connection, project_id, command_id, task_id, origin, source, target_branch, *, binding_id=None):
    project = connection.execute(select(
        projects.c.revision, projects.c.delivery_policy, projects.c.default_deployment_binding_ids,
    ).where(projects.c.project_id == project_id)).one()
    policy = DeliveryPolicy.model_validate(project.delivery_policy)
    targets = project.default_deployment_binding_ids
    if binding_id is not None:
        targets = [binding_id] if binding_id in targets else []
    delivery_id = uuid4().hex
    connection.execute(insert(project_deliveries).values(
        delivery_id=delivery_id, project_id=project_id, task_id=task_id, command_id=command_id,
        origin=origin, source_id=source.object_id, source_commit=source.revision, target_branch=target_branch,
        project_revision=project.revision, policy_json=policy.model_dump(mode="json"), binding_ids=targets,
    ))
    return delivery_id


def delivery_targets(connection, task_id):
    return connection.scalar(select(project_deliveries.c.binding_ids).where(
        project_deliveries.c.task_id == task_id,
    )) or []
