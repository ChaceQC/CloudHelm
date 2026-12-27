"""先记下项目授权和操作编号，再访问 GitHub。重复命令只读本地记录。"""

import hashlib
import json
import os
from typing import Literal
from uuid import uuid4

from sqlalchemy import DateTime, func, select, update
from sqlalchemy.dialects.postgresql import insert

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource
from modules.identity.authorization import current_project_role, authorize_current
from modules.common.errors import IdentityError
from modules.integration import github_actions
from modules.integration.actions_tables import github_actions_operations as operations
from modules.projects.tables import projects
from modules.repositories.operations import SourceImportError
from modules.repositories.receipts import latest_registered_import_row, read_source_registration
from modules.repositories.tables import source_revisions
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.integration.actions import (
    ActionsCommandResult,
    ActionsOperation,
    ActionsOverview,
    ActionsResult,
    ActionsRunId,
    ActionsTarget,
)


class _ActionsCommand(Contract):
    target: ActionsTarget
    run_id: ActionsRunId | None
    operation_id: Identifier | None


def _target(db, project_id):
    if os.environ.get("CLOUDHELM_ACTIONS_PROJECT_ID") != project_id:
        return None, "not_configured"
    try:
        kwargs: dict = {
            "repository": os.environ["CLOUDHELM_ACTIONS_REPOSITORY"],
            "workflow_id": int(os.environ["CLOUDHELM_ACTIONS_WORKFLOW_ID"]),
            "commit": os.environ["CLOUDHELM_ACTIONS_COMMIT"],
        }
        api_base_url = os.environ.get("CLOUDHELM_ACTIONS_API_BASE_URL")
        if api_base_url is not None and api_base_url.strip():
            kwargs["api_base_url"] = api_base_url
        ref = os.environ.get("CLOUDHELM_ACTIONS_REF")
        if ref is not None and ref.strip():
            kwargs["ref"] = ref
        if "CLOUDHELM_ACTIONS_CORRELATION_INPUT" in os.environ:
            corr = os.environ["CLOUDHELM_ACTIONS_CORRELATION_INPUT"].strip()
            kwargs["correlation_input"] = corr or None
        if "CLOUDHELM_ACTIONS_TITLE_PREFIX" in os.environ:
            prefix = os.environ["CLOUDHELM_ACTIONS_TITLE_PREFIX"]
            kwargs["title_prefix"] = prefix if prefix != "" else None
        raw_inputs = os.environ.get("CLOUDHELM_ACTIONS_INPUTS_JSON")
        if raw_inputs is not None and raw_inputs.strip():
            parsed = json.loads(raw_inputs)
            if not isinstance(parsed, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) for k, v in parsed.items()
            ):
                raise ValueError("actions_inputs_invalid")
            kwargs["inputs"] = parsed
        target = ActionsTarget(**kwargs)
    except (KeyError, ValueError, TypeError):
        return None, "invalid_configuration"
    matched_revision = db.scalar(select(source_revisions.c.source_revision_id).where(
        source_revisions.c.project_id == project_id,
        source_revisions.c.commit_sha == target.commit,
    ).limit(1))
    if matched_revision is None:
        row = latest_registered_import_row(db, project_id)
        try:
            registration = read_source_registration(db, row) if row else None
        except SourceImportError:
            return None, "source_mismatch"
        if registration is None or registration.source_ref.revision != target.commit:
            return None, "source_mismatch"
    return target, "ready"


def _workflow(target: ActionsTarget) -> str:
    digest = hashlib.sha256(
        f"{target.api_base_url.lower()}|{target.repository.lower()}|{target.workflow_id}".encode("utf-8")
    ).hexdigest()[:32]
    return f"actions-{digest}"


def _has_dispatch_role(uow: UnitOfWork, actor: AuthenticatedActor, project_id: str) -> bool:
    project = uow.connection.execute(select(projects).where(
        projects.c.project_id == project_id,
    )).mappings().one()
    try:
        current_project_role(uow, actor.principal.subject_id, project, "actions.dispatch")
    except IdentityError as error:
        if error.code != "permission_denied":
            raise
        return False
    return True


def actions_overview(engine, actor: AuthenticatedActor, project_id: str) -> ActionsOverview:
    with UnitOfWork(engine) as uow:
        db = uow.connection
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        assert_schema_ready(db)
        target, reason = _target(db, project_id)
        op = operations.c
        rows = db.scalars(select(op.record_json).where(op.project_id == project_id).order_by(
            op.active_target.is_not(None).desc(), op.record_json["created_at"].astext.cast(DateTime(timezone=True)).desc(),
        ).limit(50)).all()
        can_dispatch = (target is not None and os.environ.get("CLOUDHELM_ACTIONS_ALLOW_DISPATCH") == "1"
                        and _has_dispatch_role(uow, actor, project_id)
                        and not db.scalar(select(op.operation_id).where(op.active_target == _workflow(target))))
        return ActionsOverview(target=target, reason=reason, can_dispatch=can_dispatch, operations=rows)


def _read_operation(db, project_id, operation_id):
    record = db.scalar(select(operations.c.record_json).where(
        operations.c.project_id == project_id, operations.c.operation_id == operation_id))
    if record is None:
        raise TaskBoundaryError("actions_operation_not_found", status_code=404)
    return ActionsOperation.model_validate(record)


def _event(db, command_id, operation):
    append_event(db, command_id=command_id, project_id=operation.project_id,
        aggregate_kind="github_actions", aggregate_id=operation.operation_id, aggregate_version=operation.revision,
        event_type="github_actions.observed" if operation.result else "github_actions.requested",
        schema_version="actions-event-r1", payload=operation)


def _observe(engine, operation: ActionsOperation, command_id: str, result: ActionsResult):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        record = db.scalar(select(operations.c.record_json).where(
            operations.c.project_id == operation.project_id,
            operations.c.operation_id == operation.operation_id,
        ).with_for_update())
        if record is None:
            raise TaskBoundaryError("actions_operation_not_found", status_code=404)
        current = ActionsOperation.model_validate(record)
        # 刷新可能比原请求先返回，旧结果不能覆盖新记录；原触发明确被拒且尚无运行记录时释放占用。
        if current.revision != operation.revision:
            if not (current.action == "dispatch" and result.state == "rejected" and current.run_id is None
                    and (current.result is None or current.result.state not in {"matched", "rejected"})):
                return current
        value = current.model_copy(update=dict(result=result, run_id=result.run_id or current.run_id,
            updated_at=db.scalar(select(func.clock_timestamp())), revision=current.revision + 1))
        changes = dict(record_json=value.model_dump(mode="json"))
        if result.state == "rejected" or result.status == "completed":
            changes["active_target"] = None
        db.execute(update(operations).where(
            operations.c.project_id == operation.project_id,
            operations.c.operation_id == operation.operation_id,
        ).values(**changes))
        _event(db, command_id, value)
        return value


def run_actions(engine, actor: AuthenticatedActor, project_id: str, key: str,
                action: Literal["link", "dispatch", "refresh"], *,
                run_id: ActionsRunId | None = None, operation_id: str | None = None,
                expected_target: ActionsTarget | None = None) -> ActionsCommandResult:
    with UnitOfWork(engine) as uow:
        db = uow.connection
        resource = AuthoritativeResource(project_id, "project", project_id)
        required = "actions.dispatch" if action == "dispatch" else "resource.read"
        auth = authorize_current(uow, actor, resource, required).envelope
        assert_schema_ready(db)
        target, reason = _target(db, project_id)
        if target is None:
            raise TaskBoundaryError("actions_" + reason)
        if action == "dispatch" and target != expected_target:
            raise TaskBoundaryError("actions_target_changed")
        intent = CommandIntent(request_schema_revision=f"actions-{action}-r1", caller=auth.caller,
            scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=0)
        body = _ActionsCommand(target=target, run_id=run_id, operation_id=operation_id)
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                  request_digest=request_digest(intent, body))
        if previous := lock_and_get(db, command):
            operation = _read_operation(db, project_id, previous.result["operation_id"])
            return operation.for_command(previous.envelope.command_id)

        if action == "refresh":
            operation = _read_operation(db, project_id, operation_id)
            if operation.target != target:
                raise TaskBoundaryError("actions_target_changed")
        else:
            if action == "dispatch" and os.environ.get("CLOUDHELM_ACTIONS_ALLOW_DISPATCH") != "1":
                raise IdentityError("permission_denied")
            now = db.scalar(select(func.clock_timestamp()))
            operation_id = "actions-" + command.command_id
            operation = ActionsOperation(operation_id=operation_id, project_id=project_id, action=action,
                target=target, correlation_id=operation_id if action == "dispatch" else None,
                run_id=run_id, created_at=now, updated_at=now)
            register_operation(
                db, operation_id=operation_id, project_id=project_id, kind="github_actions",
                owner_kind="project", owner_id=project_id, record_id=operation_id, command_id=command.command_id,
                request_digest=command.request_digest, authorization_action=required, input_version=target.commit,
            )
            created = db.scalar(insert(operations).values(operation_id=operation_id, project_id=project_id,
                command_id=command.command_id, active_target=_workflow(target) if action == "dispatch" else None,
                record_json=operation.model_dump(mode="json")).on_conflict_do_nothing(index_elements=["active_target"])
                .returning(operations.c.operation_id))
            if created is None:
                raise TaskBoundaryError("actions_dispatch_active")
            _event(db, command.command_id, operation)
        registered = operation.for_command(command.command_id)
        save_result(db, command, registered, status_code=200, authorization=auth)

    if action == "dispatch":
        result = github_actions.dispatch(target, operation.correlation_id, dispatched_at=operation.created_at)
    elif operation.run_id:
        result = github_actions.read_run(
            target, operation.run_id, correlation_id=operation.correlation_id,
            dispatched_at=operation.created_at,
        )
    elif operation.result and operation.result.state == "rejected":
        return registered
    else:
        result = github_actions.lookup_dispatch(
            target, operation.correlation_id, dispatched_at=operation.created_at,
        )
    observed = _observe(engine, operation, command.command_id, result)
    return observed.for_command(command.command_id)
