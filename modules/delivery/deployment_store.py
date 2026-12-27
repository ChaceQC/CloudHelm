"""Exact typed reads and immutable writes inside the caller's transaction."""

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_tables import (
    delivery_archive_stores,
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_bindings,
    environment_configs,
)
from modules.releases.tables import releases
from modules.compose.validation_recipe import delivery_digest
from modules.execution.operation_index import register_operation
from packages.contracts.deployments.closeout import DeploymentCloseout
from packages.contracts.deployments.records import (
    DeliveryObject,
    DeploymentApproval,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentConfigRevision,
    ReleaseManifest,
)

WRITABLE_OBJECTS = {
    "configuration": (environment_configs, "config_revision_id", EnvironmentConfigRevision),
    "plan": (deployment_plans, "plan_id", DeploymentPlan),
    "approval": (deployment_approvals, "plan_id", DeploymentApproval),
    "closeout": (deployment_closeouts, "operation_id", DeploymentCloseout),
}

OBJECTS = {
    "release": (releases, "release_id", ReleaseManifest),
    **WRITABLE_OBJECTS,
}


def read_object(connection, project_id, kind, object_id):
    table, key, schema = OBJECTS[kind]
    row = connection.execute(select(table).where(
        table.c[key] == object_id, table.c.project_id == project_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    try:
        value = schema.model_validate(row["value_json"])
        expected_id = value.configuration.config_revision_id if kind == "configuration" else getattr(value, key)
        if expected_id != object_id or delivery_digest(value) != row["digest"]:
            raise ValueError
    except ValueError:
        raise TaskBoundaryError("delivery_object_invalid") from None
    return DeliveryObject(object_id=object_id, digest=row["digest"], value=value)


def write_object(context, kind, object_id, value, *, task_id=None, delivery_id=None):
    if kind not in WRITABLE_OBJECTS:
        raise TaskBoundaryError("delivery_object_write_forbidden")
    table, key, schema = WRITABLE_OBJECTS[kind]
    value = schema.model_validate(value.model_dump(mode="python"))
    digest = delivery_digest(value)
    existing = context.uow.connection.execute(select(table.c.digest).where(table.c[key] == object_id)).scalar_one_or_none()
    if existing is not None:
        if existing != digest:
            raise TaskBoundaryError("delivery_identity_conflict")
        return read_object(context.uow.connection, context.project_id, kind, object_id)
    if kind in {"plan", "approval"}:
        # 审批之前可按计划 ID 查进度。审批后执行器使用独立的部署操作 ID。
        register_operation(
            context.uow.connection, project_id=context.project_id, kind="deployment",
            operation_id=value.plan_id if kind == "plan" else value.operation_id,
            owner_kind="environment", owner_id=value.binding.binding_id if kind == "plan" else value.binding_id,
            record_id=value.plan_id, command_id=context.envelope.command_id, task_id=task_id,
            request_digest=context.envelope.request_digest, authorization_action=context.envelope.action,
            input_version=digest if kind == "plan" else value.plan_digest,
        )
    values = {
        key: object_id,
        "project_id": context.project_id,
        "digest": digest,
        "value_json": value.model_dump(mode="json"),
        "command_id": context.envelope.command_id,
        "authorization_decision_id": context.authorization.envelope.decision_id,
    }
    if kind == "plan":
        values["binding_id"] = value.binding.binding_id
        values["release_id"] = value.release_id
        values["config_revision_id"] = value.configuration.configuration.config_revision_id
        if delivery_id is not None:
            values["delivery_id"] = delivery_id
    elif kind == "approval":
        values["operation_id"] = value.operation_id
        if value.delivery_id is not None:
            values["delivery_id"] = value.delivery_id
    context.uow.connection.execute(insert(table).values(**values))
    return DeliveryObject(object_id=object_id, digest=digest, value=value)


def plan_binding_id():
    return deployment_plans.c.binding_id


def plan_release_id():
    return deployment_plans.c.release_id


def plan_config_revision_id():
    return deployment_plans.c.config_revision_id


def approval_operation_id():
    return deployment_approvals.c.operation_id


def approval_delivery_id():
    return deployment_approvals.c.delivery_id


def binding_target_id():
    return environment_bindings.c.target_id


def binding_installation_id():
    return environment_bindings.c.installation_id


def _parse_binding_row(row, project_id, binding_id):
    if row is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    binding = EnvironmentBinding.model_validate(row["value_json"])
    if binding.binding_id != binding_id or binding.project_id != project_id or delivery_digest(binding) != row["digest"]:
        raise TaskBoundaryError("environment_binding_invalid")
    return row, binding


def read_binding(connection, project_id, binding_id):
    row = connection.execute(select(environment_bindings).where(
        environment_bindings.c.binding_id == binding_id, environment_bindings.c.project_id == project_id,
    )).mappings().one_or_none()
    return _parse_binding_row(row, project_id, binding_id)


def lock_binding(connection, project_id, binding_id):
    row = connection.execute(select(environment_bindings).where(
        environment_bindings.c.binding_id == binding_id, environment_bindings.c.project_id == project_id,
    ).with_for_update()).mappings().one_or_none()
    return _parse_binding_row(row, project_id, binding_id)


def ensure_archive_store_in_uow(
    connection,
    *,
    archive_store_id: str,
    physical_host_id: str,
    runner_id: str,
) -> str | None:
    """登记 Runner 关联的交付归档存储，已存在冲突记录时返回 None。"""
    require_transaction(connection)
    return connection.scalar(
        pg_insert(delivery_archive_stores)
        .values(
            archive_store_id=archive_store_id,
            physical_host_id=physical_host_id,
            runner_id=runner_id,
        )
        .on_conflict_do_nothing()
        .returning(delivery_archive_stores.c.archive_store_id)
    )
