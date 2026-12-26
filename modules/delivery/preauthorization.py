"""每次授权、换版、撤销都保留一条记录，按环境读取最新版本。"""

from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import cancellation_status, request_stop
from modules.delivery.closeout_application import operation_closed
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import (
    deployment_approvals,
    environment_authorizations,
    environment_revisions,
)
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.maintenance.tables import environment_backups, environment_restarts
from modules.operations.repair_tables import incident_repairs
from modules.operations.tables import incidents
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


def _intercept_uncovered_active_operations_in_uow(
    db,
    *,
    project_id: str,
    binding_row,
    new_grant: EnvironmentAuthorization,
    command_id: str,
    now,
) -> None:
    """修改或撤销预授权的同一事务内，立刻拦截不再被新预授权覆盖的活跃部署与待执行维护操作。"""
    binding_id = binding_row["binding_id"]
    active_op = binding_row["active_operation_id"]
    if active_op:
        plan_id = db.scalar(
            select(environment_revisions.c.plan_id).where(
                environment_revisions.c.binding_id == binding_id,
                environment_revisions.c.operation_id == active_op,
            )
        )
        if plan_id:
            approved = db.scalar(
                select(deployment_approvals.c.plan_id).where(
                    deployment_approvals.c.project_id == project_id,
                    deployment_approvals.c.plan_id == plan_id,
                )
            )
            if approved is not None:
                plan_obj = read_object(db, project_id, "plan", plan_id)
                approval = read_object(db, project_id, "approval", plan_id).value
                if (
                    approval.operation_id == active_op
                    and approval.preauthorization_revision is not None
                    and not operation_closed(db, active_op)
                    and not cancellation_status(db, active_op)
                ):
                    manifest = read_object(db, project_id, "release", plan_obj.value.release_id).value
                    still_covered = new_grant.scope is not None and covers_plan(
                        db,
                        new_grant,
                        plan_obj.value,
                        manifest,
                        now,
                        delivery_id=approval.delivery_id,
                    )
                    if not still_covered:
                        request_stop(
                            db,
                            plan_obj,
                            active_op,
                            command_id,
                            "deployment_policy_changed",
                            active=True,
                        )

    allowed_actions = set(new_grant.scope.actions) if new_grant.scope is not None else set()
    if "restart" not in allowed_actions:
        r = environment_restarts.c
        db.execute(
            update(environment_restarts)
            .where(
                r.project_id == project_id,
                r.binding_id == binding_id,
                r.status == "approved",
                r.preauthorization_revision.is_not(None),
            )
            .values(status="invalidated", updated_at=now)
        )
    if "backup" not in allowed_actions:
        b = environment_backups.c
        db.execute(
            update(environment_backups)
            .where(
                b.project_id == project_id,
                b.binding_id == binding_id,
                b.status == "approved",
                b.preauthorization_revision.is_not(None),
            )
            .values(status="invalidated")
        )


def environment_authorization(engine, actor, project_id, binding_id, request=None, key=None):
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, resource, "project.manage")
        auth = authorize_current(uow, actor, resource, "deployment.approve").envelope
        if (
            request is not None
            and request.scope is not None
            and ({"restart", "backup"} & set(request.scope.actions))
        ):
            authorize_current(uow, actor, resource, "maintenance.approve")
        assert_schema_ready(db)
        binding_row, _ = lock_binding(db, project_id, binding_id)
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
        _intercept_uncovered_active_operations_in_uow(
            db,
            project_id=project_id,
            binding_row=binding_row,
            new_grant=result,
            command_id=command.command_id,
            now=now,
        )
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
        delivery.task_id,
        delivery.source_id,
        delivery.source_revision_id,
        delivery.target_branch,
        delivery.binding_ids,
        delivery.policy_json,
        delivery.origin,
        delivery.incident_id,
        delivery.parent_delivery_id,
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


_REPAIR_BRANCH_PREFIX = "refs/heads/cloudhelm/repair-"


def _incident_repair_matches_scope(connection, grant, row, scope, *, require_binding_match: bool) -> bool:
    """核对故障修复维护分支交付的原仓库、原分支及故障归属环境是否符合预授权范围。"""
    if row.source_id != scope.source_id or not str(row.target_branch or "").startswith(_REPAIR_BRANCH_PREFIX):
        return False

    incident_id = row.incident_id
    repair_row = None
    if row.task_id is not None:
        repair_row = connection.execute(
            select(incident_repairs.c.incident_id, incident_repairs.c.repository_id, incident_repairs.c.value_json).where(
                incident_repairs.c.project_id == grant.project_id,
                incident_repairs.c.task_id == row.task_id,
            )
        ).mappings().one_or_none()
    if repair_row is None:
        repair_row = connection.execute(
            select(incident_repairs.c.incident_id, incident_repairs.c.repository_id, incident_repairs.c.value_json).where(
                incident_repairs.c.project_id == grant.project_id,
                incident_repairs.c.delivery_id == row.delivery_id,
            )
        ).mappings().one_or_none()
    if incident_id is None and repair_row is not None:
        incident_id = repair_row["incident_id"]
    if not incident_id:
        return False
    if repair_row is not None and repair_row["repository_id"] != scope.source_id:
        return False

    if require_binding_match:
        incident_binding_id = connection.scalar(
            select(incidents.c.binding_id).where(
                incidents.c.project_id == grant.project_id,
                incidents.c.incident_id == incident_id,
            )
        )
        if incident_binding_id is None or grant.binding_id != incident_binding_id:
            return False
        binding_ids = list(row.binding_ids or ())
        if grant.binding_id not in binding_ids or set(binding_ids) != {incident_binding_id}:
            return False

    # 1. 优先沿 parent_delivery_id 向上核对原线上交付的仓库和分支。
    seen: set[str] = {row.delivery_id}
    parent_id = row.parent_delivery_id
    for _ in range(8):
        if not parent_id or parent_id in seen:
            break
        seen.add(parent_id)
        parent = connection.execute(
            select(
                project_deliveries.c.source_id,
                project_deliveries.c.target_branch,
                project_deliveries.c.origin,
                project_deliveries.c.parent_delivery_id,
            ).where(
                project_deliveries.c.project_id == grant.project_id,
                project_deliveries.c.delivery_id == parent_id,
            )
        ).one_or_none()
        if parent is None:
            break
        if parent.origin != "incident_repair":
            return parent.source_id == scope.source_id and parent.target_branch == scope.target_branch
        parent_id = parent.parent_delivery_id

    # 2. 回退核对源码修订记录上的原分支；若原修订本身也在维护分支上则核对仓库受管主分支。
    source_rev_id = row.source_revision_id
    if not source_rev_id and repair_row is not None:
        source_json = (repair_row["value_json"] or {}).get("source") or {}
        source_rev_id = source_json.get("source_revision_id")
    if source_rev_id:
        rev = connection.execute(
            select(source_revisions.c.repository_id, source_revisions.c.branch).where(
                source_revisions.c.project_id == grant.project_id,
                source_revisions.c.source_revision_id == source_rev_id,
            )
        ).one_or_none()
        if rev is not None and rev.repository_id == scope.source_id:
            if not str(rev.branch or "").startswith(_REPAIR_BRANCH_PREFIX):
                return rev.branch == scope.target_branch

    repo_branch = connection.scalar(
        select(repositories.c.target_branch).where(
            repositories.c.project_id == grant.project_id,
            repositories.c.repository_id == scope.source_id,
        )
    )
    return repo_branch == scope.target_branch


def _parameters_covered_by_defaults(runtime, config) -> bool:
    if runtime.secret_reference_contract or runtime.config_file_contract:
        return False
    if config.configuration.secret_refs or config.configuration.config_files:
        return False
    params = config.configuration.parameters
    if set(params) - set(runtime.parameter_contract):
        return False
    for name, slot in runtime.parameter_contract.items():
        if slot.default is None:
            return False
        if params.get(name, slot.default) != slot.default:
            return False
    return True


def _semantic_configuration_matches(connection, project_id: str, previous, plan, manifest) -> bool:
    """按语义比对配置与规范化运行规格：忽略等价重存的新 config_revision_id，严拦密钥扩权与挂载变更。"""
    prev_cfg = previous.configuration
    curr_cfg = plan.configuration
    if (
        prev_cfg.configuration.secret_refs != curr_cfg.configuration.secret_refs
        or prev_cfg.secret_digests != curr_cfg.secret_digests
        or prev_cfg.configuration.config_files != curr_cfg.configuration.config_files
        or prev_cfg.resources != curr_cfg.resources
    ):
        return False
    if (
        previous.normalized_spec.secret_file_mounts != plan.normalized_spec.secret_file_mounts
        or previous.normalized_spec.config_file_mounts != plan.normalized_spec.config_file_mounts
    ):
        return False

    prev_manifest = read_object(connection, project_id, "release", previous.release_id).value
    runtime = manifest.runtime
    prev_runtime = prev_manifest.runtime

    # 严拦新增密钥槽位、密钥读取方扩大或挂载目标/权限变更。
    for slot_name, slot in runtime.secret_reference_contract.items():
        prev_slot = prev_runtime.secret_reference_contract.get(slot_name)
        if (
            prev_slot is None
            or prev_slot.kind != slot.kind
            or prev_slot.target != slot.target
            or prev_slot.mode != slot.mode
            or not set(slot.services) <= set(prev_slot.services)
        ):
            return False

    for slot_name, slot in runtime.config_file_contract.items():
        if slot_name not in curr_cfg.configuration.config_files:
            continue
        prev_slot = prev_runtime.config_file_contract.get(slot_name)
        if (
            prev_slot is None
            or prev_slot.target != slot.target
            or prev_slot.mode != slot.mode
            or not set(slot.services) <= set(prev_slot.services)
        ):
            return False

    # 普通参数：已有参数值必须保持一致；新增参数必须带有安全默认值且采用默认值。
    prev_params = prev_cfg.configuration.parameters
    curr_params = curr_cfg.configuration.parameters
    added_default_env_keys: dict[str, set[str]] = {}
    for name, val in curr_params.items():
        if name in prev_params:
            if prev_params[name] != val:
                return False
            continue
        slot = runtime.parameter_contract.get(name)
        if slot is None or slot.default is None or val != slot.default:
            return False
        for svc in slot.services:
            for env_key, _ in runtime._service_param_bindings(svc, name, slot):
                added_default_env_keys.setdefault(svc, set()).add(env_key)

    release_fields = {
        "plan_id": True,
        "plan_digest": True,
        "release_id": True,
        "release_digest": True,
        "config_revision_id": True,
        "config_digest": True,
        "services": {"__all__": {"image"}},
    }
    prev_dump = previous.normalized_spec.model_dump(exclude=release_fields)
    curr_dump = plan.normalized_spec.model_dump(exclude=release_fields)
    if added_default_env_keys:
        for svc, env_keys in added_default_env_keys.items():
            curr_svc = curr_dump.get("services", {}).get(svc)
            prev_svc = prev_dump.get("services", {}).get(svc)
            if not isinstance(curr_svc, dict) or not isinstance(prev_svc, dict):
                return False
            curr_env = dict(curr_svc.get("environment") or {})
            prev_env = prev_svc.get("environment") or {}
            for key in env_keys:
                if key not in prev_env and key in curr_env:
                    curr_env.pop(key, None)
            curr_svc["environment"] = curr_env
    if prev_dump != curr_dump:
        return False

    readers = {
        role for slots in (runtime.parameter_contract, runtime.secret_reference_contract, runtime.config_file_contract)
        for slot in slots.values() for role in slot.services
    }
    old = previous.step_inputs["health_verify"]
    new = plan.step_inputs["health_verify"]
    if old["probes"] != new["probes"]:
        return False
    if readers & (set(old["init_services"]) ^ set(new["init_services"])):
        return False
    for key in ("database_service", "migration_service"):
        if old.get(key) != new.get(key) and readers.intersection((old.get(key), new.get(key))):
            return False
    return True


def covers_plan(connection, grant, plan, manifest, now, *, for_repair=False, delivery_id=None):
    scope = grant.scope
    if scope is None or now >= scope.expires_at:
        return False
    is_rollback = bool(plan.rollback_source_deployment_id or plan.rollback_skip_migrations)
    row = _resolve_plan_delivery(connection, grant.project_id, manifest, delivery_id=delivery_id)
    is_incident_repair = bool(not is_rollback and row is not None and row.origin == "incident_repair")

    if is_rollback:
        if "rollback" not in scope.actions:
            return False
        # 存在跳过迁移或未确认迁移风险的回滚必须人工审批，绝不由预授权自动放行。
        if plan.rollback_skip_migrations or plan.rollback_risk_summary:
            return False
    elif is_incident_repair:
        if "repair" not in scope.actions:
            return False
    elif "deploy" not in scope.actions:
        return False

    if (
        plan.recovery_of
        or plan.allow_database_restart
        or plan.registry_sources
        or plan.step_inputs["service_update"].get("rollback_skip_migrations")
    ):
        return False
    db_prepare = plan.step_inputs.get("database_prepare")
    if db_prepare is not None and db_prepare.get("mode") == "rotate":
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
        if not _semantic_configuration_matches(connection, grant.project_id, previous, plan, manifest):
            return False
    elif not _parameters_covered_by_defaults(runtime, plan.configuration):
        return False

    project_row = connection.execute(select(
        projects.c.default_deployment_binding_ids,
        projects.c.delivery_policy,
    ).where(projects.c.project_id == grant.project_id)).one_or_none()
    if project_row is None:
        return False

    project_policy = project_row.delivery_policy or {}
    project_auto_deploy = bool(project_policy.get("auto_deploy", False))
    project_incident_actions = set(project_policy.get("incident_actions") or ())

    if is_incident_repair:
        delivery_policy = row.policy_json or {}
        delivery_incident_actions = set(delivery_policy.get("incident_actions") or ())
        if "repair" not in delivery_incident_actions or "repair" not in project_incident_actions:
            return False
        return _incident_repair_matches_scope(connection, grant, row, scope, require_binding_match=True)

    if not is_rollback and not project_auto_deploy:
        return False
    if is_rollback and not (project_auto_deploy or "rollback" in project_incident_actions):
        return False

    rollback_history_verified = False
    if is_rollback and plan.rollback_source_deployment_id:
        rollback_history_verified = bool(
            connection.scalar(
                select(environment_revisions.c.operation_id).where(
                    environment_revisions.c.binding_id == grant.binding_id,
                    environment_revisions.c.operation_id == plan.rollback_source_deployment_id,
                )
            )
            is not None
        )

    if row is not None:
        if is_rollback and row.origin == "incident_repair":
            if not _incident_repair_matches_scope(connection, grant, row, scope, require_binding_match=False):
                return False
        elif row.source_id != scope.source_id or row.target_branch != scope.target_branch:
            return False
        delivery_policy = row.policy_json or {}
        delivery_incident_actions = set(delivery_policy.get("incident_actions") or ())
        if (for_repair or row.origin == "deployment_rework") and (
            "repair" not in scope.actions
            or "repair" not in delivery_incident_actions
            or "repair" not in project_incident_actions
        ):
            return False
        if is_rollback:
            binding_allowed = grant.binding_id in row.binding_ids or rollback_history_verified
            return bool(
                binding_allowed
                and (
                    (delivery_policy.get("auto_deploy", False) and project_auto_deploy)
                    or "rollback" in project_incident_actions
                )
            )
        if row.origin in {"source_revision", "release"}:
            return bool(
                grant.binding_id in row.binding_ids
                and delivery_policy.get("auto_deploy", False)
                and project_auto_deploy
            )
        return bool(
            grant.binding_id in row.binding_ids
            and grant.binding_id in project_row.default_deployment_binding_ids
            and delivery_policy.get("auto_deploy", False)
            and project_auto_deploy
        )

    # 无关联交付记录的直接源码 Release 或独立回滚计划：直接核对 source_revisions 与 repositories。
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
        or "repair" not in project_incident_actions
    ):
        return False
    if is_rollback:
        return bool(
            (grant.binding_id in project_row.default_deployment_binding_ids or rollback_history_verified)
            and (project_auto_deploy or "rollback" in project_incident_actions)
        )
    return bool(
        grant.binding_id in project_row.default_deployment_binding_ids
        and project_auto_deploy
    )
