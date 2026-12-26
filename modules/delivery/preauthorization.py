"""每次授权、换版、撤销都保留一条记录，按环境读取最新版本。"""

from uuid import uuid4

from sqlalchemy import func, insert, select

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_authorizations
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.projects.tables import project_deliveries, projects
from modules.repositories.tables import repositories, source_revisions
from modules.sync.events import append_event
from packages.contracts.deployments.preauthorization import EnvironmentAuthorization
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest


def current_authorization(connection, project_id, binding_id):
    table = environment_authorizations
    row = connection.execute(select(table).where(
        table.c.project_id == project_id, table.c.binding_id == binding_id,
    ).order_by(table.c.revision.desc()).limit(1)).mappings().one_or_none()
    if row is None:
        return EnvironmentAuthorization(project_id=project_id, binding_id=binding_id)
    return EnvironmentAuthorization.model_validate(row)


def environment_authorization(engine, actor, project_id, binding_id, request=None, key=None):
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, resource, "project.manage")
        auth = authorize_current(uow, actor, resource, "deployment.approve").envelope
        assert_schema_ready(db)
        lock_binding(db, project_id, binding_id)
        current = current_authorization(db, project_id, binding_id)
        if request is None:
            return current
        intent = CommandIntent(
            request_schema_revision="environment-authorization-r1", caller=actor.principal,
            scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=request.expected_revision,
        )
        body = DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json"))
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                  request_digest=request_digest(intent, body))
        if previous := lock_and_get(db, command):
            return EnvironmentAuthorization.model_validate(previous.result)
        if current.revision != request.expected_revision:
            raise TaskBoundaryError("resource_revision_conflict")
        now = db.scalar(select(func.clock_timestamp()))
        scope = request.scope
        if scope is None:
            if current.scope is None:
                raise TaskBoundaryError("environment_authorization_missing")
            action = "revoked"
        else:
            source = db.scalar(select(repositories.c.repository_id).where(
                repositories.c.project_id == project_id,
                repositories.c.repository_id == scope.source_id,
            ))
            if scope.source_id != source:
                raise TaskBoundaryError("environment_authorization_source_invalid", status_code=422)
            if scope.expires_at <= now:
                raise TaskBoundaryError("deployment_approval_expiry_invalid", status_code=422)
            if scope.configuration_plan_id:
                plan = read_object(db, project_id, "plan", scope.configuration_plan_id).value
                if plan.binding.binding_id != binding_id:
                    raise TaskBoundaryError("environment_authorization_plan_mismatch", status_code=422)
            action = "created" if current.scope is None else "updated"
        result = EnvironmentAuthorization(
            project_id=project_id, binding_id=binding_id, revision=current.revision + 1,
            command_id=command.command_id, scope=scope, updated_at=now, updated_by=actor.principal.subject_id,
        )
        db.execute(insert(environment_authorizations).values(
            **result.model_dump(mode="json", exclude={"updated_at"}), updated_at=now,
        ))
        save_result(db, command, result, status_code=200, authorization=auth)
        append_event(db, command_id=command.command_id, project_id=project_id,
                     aggregate_kind="environment_authorization", aggregate_id=binding_id,
                     aggregate_version=result.revision, event_type="environment_authorization." + action,
                     schema_version="environment-authorization-r1", payload=result)
        return result


def _resolve_plan_delivery(connection, project_id: str, manifest, *, delivery_id: str | None = None):
    delivery = project_deliveries.c
    columns = (
        delivery.delivery_id,
        delivery.source_id,
        delivery.target_branch,
        delivery.binding_ids,
        delivery.policy_json,
        delivery.origin,
    )
    effective_delivery_id = delivery_id or manifest.delivery_id
    if effective_delivery_id is not None:
        row = connection.execute(select(*columns).where(
            delivery.project_id == project_id,
            delivery.delivery_id == effective_delivery_id,
        )).one_or_none()
        if row is not None:
            return row
    if manifest.task_id is not None:
        row = connection.execute(select(*columns).where(
            delivery.project_id == project_id,
            delivery.task_id == manifest.task_id,
        )).one_or_none()
        if row is not None:
            return row
    return connection.execute(select(*columns).where(
        delivery.project_id == project_id,
        delivery.release_id == manifest.release_id,
    ).order_by(delivery.created_at.desc(), delivery.delivery_id.desc()).limit(1)).one_or_none()


def covers_plan(connection, grant, plan, manifest, now, *, for_repair=False, delivery_id=None):
    scope = grant.scope
    if scope is None or now >= scope.expires_at or "deploy" not in scope.actions:
        return False
    if (plan.recovery_of or plan.allow_database_restart or plan.registry_sources
            or plan.step_inputs["service_update"].get("rollback_skip_migrations")):
        return False
    migration = plan.step_inputs.get("database_migrate")
    if migration is not None and (
        scope.migration != "alembic" or not manifest.definition.migration_chain
        or migration["command"] != ["alembic", "upgrade", "head"]
        or migration.get("version_command") not in (None, ["alembic", "current"])
    ):
        return False
    if any(getattr(plan.configuration.resources, k) > getattr(scope.resources, k) for k in ResourceVector.model_fields):
        return False
    runtime = manifest.runtime
    if scope.configuration_plan_id:
        previous = read_object(connection, grant.project_id, "plan", scope.configuration_plan_id).value
        # 配置修订只覆盖环境输入。新版本可以换镜像，启动命令、挂载等运行配置仍需与授权计划一致。
        release_fields = {
            "plan_id": True, "plan_digest": True, "release_id": True, "release_digest": True,
            "services": {"__all__": {"image"}},
        }
        if (previous.configuration != plan.configuration
                or previous.normalized_spec.model_dump(exclude=release_fields)
                != plan.normalized_spec.model_dump(exclude=release_fields)):
            return False
        readers = {
            role for slots in (runtime.parameter_contract, runtime.secret_reference_contract, runtime.config_file_contract)
            for slot in slots.values() for role in slot.services
        }
        old = previous.step_inputs["health_verify"]
        new = plan.step_inputs["health_verify"]
        # 项目描述也能指定容器内执行的探针命令，单比对 Compose 会漏掉这类变更。
        if old["probes"] != new["probes"]:
            return False
        if readers & (set(old["init_services"]) ^ set(new["init_services"])):
            return False
        for key in ("database_service", "migration_service"):
            if old.get(key) != new.get(key) and readers.intersection((old.get(key), new.get(key))):
                return False
    elif runtime.parameter_contract or runtime.secret_reference_contract or runtime.config_file_contract:
        return False

    project_row = connection.execute(select(
        projects.c.default_deployment_binding_ids,
        projects.c.delivery_policy,
    ).where(projects.c.project_id == grant.project_id)).one_or_none()
    if project_row is None:
        return False

    row = _resolve_plan_delivery(connection, grant.project_id, manifest, delivery_id=delivery_id)
    if row is not None:
        if row.source_id != scope.source_id or row.target_branch != scope.target_branch:
            return False
        if (for_repair or row.origin in {"incident_repair", "deployment_rework"}) and (
            "repair" not in scope.actions or "repair" not in row.policy_json.get("incident_actions", ())
            or "repair" not in project_row.delivery_policy.get("incident_actions", ())
        ):
            return False
        if row.origin in {"source_revision", "release"}:
            return bool(
                grant.binding_id in row.binding_ids
                and row.policy_json.get("auto_deploy", False)
                and project_row.delivery_policy.get("auto_deploy", False)
            )
        return bool(
            grant.binding_id in row.binding_ids
            and grant.binding_id in project_row.default_deployment_binding_ids
            and row.policy_json.get("auto_deploy", False)
            and project_row.delivery_policy.get("auto_deploy", False)
        )

    # 无关联交付记录的直接源码 Release：直接核对 source_revisions 与 repositories。
    if not manifest.source_revision_id:
        return False
    rev = connection.execute(
        select(
            source_revisions.c.repository_id,
            source_revisions.c.branch,
            repositories.c.repository_id.label("repo_id"),
        )
        .select_from(
            source_revisions.join(
                repositories,
                (repositories.c.project_id == source_revisions.c.project_id)
                & (repositories.c.repository_id == source_revisions.c.repository_id),
            )
        )
        .where(
            source_revisions.c.project_id == grant.project_id,
            source_revisions.c.source_revision_id == manifest.source_revision_id,
        )
    ).one_or_none()
    if rev is None or rev.repository_id != manifest.repository_id:
        return False
    if rev.repository_id != scope.source_id or rev.branch != scope.target_branch:
        return False
    if for_repair and (
        "repair" not in scope.actions
        or "repair" not in project_row.delivery_policy.get("incident_actions", ())
    ):
        return False
    return bool(
        grant.binding_id in project_row.default_deployment_binding_ids
        and project_row.delivery_policy.get("auto_deploy", False)
    )
