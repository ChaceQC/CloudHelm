"""预留和启动都从工程操作查归属、当前权限与执行输入。"""

from datetime import datetime

from sqlalchemy import func, select

from database.commands import get_by_id
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import check_ordinary_progress, read_task, task_resource
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.projects.tables import projects
from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, STORAGE_BACKEND
from .operation_index import read_operation


def authorize_operation(uow, actor, operation, action):
    """按登记的归属加锁。项目操作只用来源任务追溯，不受任务取消控制。"""
    db = uow.connection
    kind, owner_id = operation["owner_kind"], operation["owner_id"]
    project_id = operation["project_id"]
    if kind == "task":
        task, grant = lock_task_access(uow, actor, owner_id, action)
        if action not in {"resource.read", "operation.request"}:
            authorize_current(uow, actor, task_resource(task), "operation.request")
        return task, grant
    if kind == "human_test":
        resource = AuthoritativeResource(project_id, "human_test_session", owner_id, task_id=operation["task_id"])
    elif operation["kind"] == "storage" and operation["task_id"]:
        # 用首次申请工作盘的任务命令检查权限，不扩大原命令的授权范围。
        resource = AuthoritativeResource(project_id, "task", operation["task_id"])
    else:
        resource = AuthoritativeResource(project_id, "project", project_id)
    grant = authorize_current(uow, actor, resource, action)
    if action != "resource.read":
        authorize_current(uow, actor, resource, "resource.read")
    if kind == "human_test":
        from modules.integration.human_test_records import read_session

        if action == "operation.request":
            authorize_current(uow, actor, resource, "task.command")
        task = read_task(db, operation["task_id"], for_update=True)
        session = read_session(db, owner_id, for_update=True)
        if session.project_id != project_id or session.task_id != task["task_id"]:
            raise IdentityError("authorization_binding_mismatch")
        owner = task, session
    elif kind == "environment":
        from modules.delivery.deployment_application import DeliveryContext
        from modules.delivery.deployment_store import lock_binding

        binding, _ = lock_binding(db, project_id, owner_id)
        owner = binding, DeliveryContext(uow, actor, project_id, grant)
    elif kind == "project" and owner_id == project_id:
        owner = db.execute(select(projects).where(projects.c.project_id == project_id)
                           .with_for_update()).mappings().one()
    else:
        raise IdentityError("authorization_binding_mismatch")
    return owner, grant


def lock_resource_operation(uow, actor, request):
    operation = read_operation(uow.connection, request.resources.identity.operation_id)
    if operation is None:
        raise TaskBoundaryError("operation_not_found", status_code=404)
    owner, grant = authorize_operation(uow, actor, operation, operation["authorization_action"])
    if operation["request_digest"] != request.operation_request_digest:
        raise ValueError("resource_operation_digest_mismatch")
    original = get_by_id(uow.connection, operation["command_id"])
    if original is None or original.envelope.caller != actor.principal:
        raise IdentityError("authorization_binding_mismatch")
    return operation, owner, grant


def require_resource_progress(uow, operation, owner, request):
    db = uow.connection
    kind = operation["kind"]
    if operation["owner_kind"] == "task":
        if kind not in {"build", "development", "sandbox", "preview", "final_check"}:
            raise ValueError("resource_operation_kind_invalid")
        check_ordinary_progress(owner, expected_version=owner["version"],
            expected_control_revision=operation["control_revision"],
            expected_input_validity_revision=int(operation["input_version"]), allowed_states=("draft", "active"))
    if kind == "storage":
        if request.backend != STORAGE_BACKEND or operation["record_id"] != request.resources.identity.reservation_id:
            raise ValueError("resource_storage_binding_mismatch")
    elif request.backend == STORAGE_BACKEND:
        raise ValueError("resource_storage_owner_required")
    elif kind == "runner_warmup":
        identity = request.resources.identity
        if (request.backend != DEVELOPMENT_BACKEND or operation["record_id"] != identity.executor_instance_id
                or operation["input_version"] != identity.resource_group_digest):
            raise ValueError("resource_warmup_runner_mismatch")
    elif kind == "preview":
        _require_preview(db, operation, owner, request)
    elif kind == "release_check":
        from modules.releases.validation import require_release_validation_progress

        validation = require_release_validation_progress(
            db, operation["project_id"], operation["operation_id"],
        )
        if validation.build_operation_id != operation["input_version"]:
            raise ValueError("release_check_not_current")
    elif operation["owner_kind"] == "project" and kind == "build":
        from modules.builds.commands import resolve_build_operation_in_uow

        record = resolve_build_operation_in_uow(uow, operation["operation_id"])
        if record.source_kind != "source_revision" or record.source_revision_id != operation["input_version"]:
            raise ValueError("resource_build_not_current")
    elif kind == "final_check":
        from modules.integration.product_checks import final_inputs, last_check
        from modules.sync.tables import event_log

        run = last_check(db, event_log.c.command_id == operation["record_id"])
        if (run is None or run.state != "running" or run.stage in {"cleaning", "cleanup"}
                or run.reservation_id != request.resources.identity.reservation_id):
            raise ValueError("verification_not_running")
        final_inputs(db, owner, run.request)
    elif operation["owner_kind"] == "environment":
        _require_environment(operation, *owner)
    elif operation["owner_kind"] != "task":
        raise ValueError("resource_operation_kind_invalid")


def _require_preview(db, operation, owner, request):
    from modules.integration.human_test_records import current_verification
    from modules.sandboxes.preview_access_tables import preview_environments
    from modules.sandboxes.preview_environment_tables import preview_environment_intents as intents

    env = preview_environments.c
    payload = db.scalar(select(intents.c.request_json).join(preview_environments).where(
        intents.c.operation_id == operation["operation_id"], intents.c.action == "prepare",
        env.environment_id == operation["record_id"], env.state == "preparing",
    ).with_for_update())
    if (not payload or payload["purpose"] == "development" or not payload.get("resource_deadline")
            or datetime.fromisoformat(payload["resource_deadline"]) != request.expires_at_utc
            or request.backend != DEVELOPMENT_BACKEND or request.resources.hard_limits.preview_slots != 1):
        raise ValueError("resource_preview_not_current")
    if operation["owner_kind"] == "human_test":
        task, session = owner
        if (session.state != "preparing" or session.command_id != operation["command_id"]
                or session.environment_id != operation["record_id"] or session.session_id != payload["session_id"]
                or session.candidate_id != payload["candidate_id"]
                or str(session.input_validity_revision) != operation["input_version"]):
            raise ValueError("resource_human_test_not_current")
        current_verification(db, task, session)


def _require_environment(operation, binding, context):
    db = context.uow.connection
    kind, operation_id = operation["kind"], operation["operation_id"]
    now = db.scalar(select(func.clock_timestamp()))
    if kind == "deployment":
        from modules.delivery.closeout_application import require_open_operation
        from modules.delivery.deployment_control import check_approval_current
        from modules.delivery.deployment_store import read_object

        project_id, plan_id = operation["project_id"], operation["record_id"]
        require_open_operation(db, operation_id)
        plan = read_object(db, project_id, "plan", plan_id)
        approval = read_object(db, project_id, "approval", plan_id).value
        if (binding["active_operation_id"] != operation_id or approval.operation_id != operation_id
                or plan.digest != operation["input_version"]):
            raise ValueError("resource_environment_operation_not_current")
        check_approval_current(context, plan, approval, now)
        return
    from modules.maintenance.tables import (
        environment_backups,
        environment_restarts,
        environment_restores,
    )

    if kind == "restart":
        row = db.execute(select(
            environment_restarts.c.status,
            environment_restarts.c.plan_digest,
            environment_restarts.c.value_json,
        ).where(
            environment_restarts.c.operation_id == operation_id,
            environment_restarts.c.binding_id == binding["binding_id"],
            environment_restarts.c.status.in_(("approved", "issued")),
        ).with_for_update()).mappings().one_or_none()
        if row is None or binding["active_operation_id"] or row["plan_digest"] != operation["input_version"]:
            raise ValueError("resource_environment_operation_not_current")
        if row["status"] == "approved":
            expiry = ((row["value_json"] or {}).get("plan") or {}).get("expires_at")
            if not expiry or now >= datetime.fromisoformat(expiry):
                raise ValueError("resource_environment_operation_not_current")
        return

    if kind == "backup":
        job, inputs = environment_backups.c, environment_backups.c.manifest_json
    elif kind == "restore":
        job, inputs = environment_restores.c, environment_restores.c.plan_json
    else:
        raise ValueError("resource_operation_kind_invalid")

    row = db.execute(select(job.status, job.plan_digest, inputs.label("payload")).where(
        job.operation_id == operation_id,
        job.binding_id == binding["binding_id"],
        job.status.in_(("approved", "issued", "running")),
    ).with_for_update()).mappings().one_or_none()
    if row is None or binding["active_operation_id"]:
        raise ValueError("resource_environment_operation_not_current")
    expected_version = row["plan_digest"] or str(binding["environment_revision"])
    if operation["input_version"] != expected_version:
        raise ValueError("resource_environment_operation_not_current")
    if row["status"] == "approved":
        payload = row["payload"] or {}
        plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
        deadlines = [
            datetime.fromisoformat(raw)
            for raw in (plan.get("start_before"), payload.get("start_before"), payload.get("expires_at"))
            if isinstance(raw, str)
        ]
        if not deadlines or now >= min(deadlines):
            raise ValueError("resource_environment_operation_not_current")
