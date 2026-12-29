"""只读查询模块共用的权限动作汇总、范围限定、文本裁剪与交付 ID 批量解析。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.common.text_safety import safe_context_text
from modules.delivery.environment_state import (
    resolve_plan_delivery_ids_batch as _resolve_plan_delivery_ids_batch,
)
from modules.identity.actors import Actor, RecordedCommandActor
from modules.identity.policy import OWNER_ACTIONS, validate_delegation_actions, validate_role_actions
from modules.identity.tables import delegations, role_bindings
from packages.contracts.tasks.requests import (
    TaskWorkflowPolicy,
    TaskWorkflowStage,
    resolve_workflow_stages,
)


def trim_text(text: str | None, limit: int, *, fallback: str | None = None) -> str | None:
    if not isinstance(text, str):
        return fallback
    cleaned = " ".join(safe_context_text(text).split())
    if not cleaned:
        return fallback
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def user_project_actions(uow: UnitOfWork, actor: Actor, project) -> set[str]:
    """复用 UoW 事务内鉴权缓存，计算当前调用者在项目内拥有的动作集合。"""
    project_id = project.project_id
    is_agent = actor.principal.kind == "agent"
    user_id = actor.principal.delegator_id if is_agent else actor.principal.subject_id
    if not user_id:
        return set()

    actions: set[str] = set(OWNER_ACTIONS) if user_id == project.owner_user_id else set()
    bindings_cache: dict[tuple[str, str], tuple[Mapping[str, Any], ...]] = uow.auth_cache.setdefault(
        "role_bindings", {},
    )
    key = (project_id, user_id)
    bindings = bindings_cache.get(key)
    if bindings is None:
        bindings = tuple(
            uow.connection.execute(
                select(role_bindings)
                .where(
                    role_bindings.c.project_id == project_id,
                    role_bindings.c.user_id == user_id,
                    role_bindings.c.revoked_at.is_(None),
                )
                .order_by(role_bindings.c.binding_id)
            )
            .mappings()
            .all()
        )
        bindings_cache[key] = bindings
    for binding in bindings:
        actions.update(validate_role_actions(binding["role"], binding["actions"]))

    if is_agent and isinstance(actor, RecordedCommandActor) and actor.delegation_id is not None:
        delegation_cache: dict[str, Mapping[str, Any]] = uow.auth_cache.setdefault("delegations", {})
        row = delegation_cache.get(actor.delegation_id)
        if row is None:
            row = uow.connection.execute(
                select(delegations).where(delegations.c.delegation_id == actor.delegation_id)
            ).mappings().one_or_none()
            if row is not None:
                delegation_cache[actor.delegation_id] = row
        if row is not None and row.get("revoked_at") is None:
            actions &= set(validate_delegation_actions(row["actions"]))
        else:
            actions.clear()
    return actions


def scoped_agent_task_id(uow: UnitOfWork, actor: Actor) -> str | None:
    """当调用方是带单任务委托的 Agent 时返回其限定的 task_id，否则返回 None。"""
    if actor.principal.kind != "agent" or not isinstance(actor, RecordedCommandActor):
        return None
    if actor.source_scope.resource_kind == "task":
        return actor.source_scope.resource_id
    if actor.delegation_id is None:
        return None
    delegation_cache: dict[str, Mapping[str, Any]] = uow.auth_cache.setdefault("delegations", {})
    row = delegation_cache.get(actor.delegation_id)
    if row is None:
        row = uow.connection.execute(
            select(delegations).where(delegations.c.delegation_id == actor.delegation_id)
        ).mappings().one_or_none()
        if row is not None:
            delegation_cache[actor.delegation_id] = row
    if row is None:
        return None
    return row.get("task_id")


def resolve_plan_delivery_ids_batch(
    connection: Connection,
    project_id: str,
    entries: Sequence[tuple[str | None, str | None, str | None]],
) -> list[str | None]:
    """按 (plan_id, operation_id, release_id) 批量解析交付 ID，避免循环查库。"""
    return _resolve_plan_delivery_ids_batch(connection, project_id, entries)


def batch_delivery_ids_by_task(connection: Connection, project_id: str, task_ids: Iterable[str]) -> dict[str, str]:
    ids = tuple(dict.fromkeys(tid for tid in task_ids if tid))
    if not ids:
        return {}
    from modules.projects.tables import project_deliveries

    rows = connection.execute(
        select(project_deliveries.c.task_id, project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.task_id.in_(ids),
        )
    ).all()
    return {task_id: delivery_id for task_id, delivery_id in rows if task_id}


def parse_task_workflow(declaration_json: Any) -> TaskWorkflowPolicy:
    """从任务声明 JSON 安全解析流程策略，旧记录缺少 workflow 字段时回退默认 full 策略。"""
    if isinstance(declaration_json, Mapping):
        raw = declaration_json.get("workflow")
        if raw is not None:
            try:
                return TaskWorkflowPolicy.model_validate(raw)
            except ValidationError:
                pass
    return TaskWorkflowPolicy()


def resolve_delivery_workflow_stages(
    origin: str,
    workflow: TaskWorkflowPolicy | None,
    *,
    policy_release: str | None = None,
    binding_ids: Sequence[str] = (),
    include_deploy: bool = True,
) -> tuple[TaskWorkflowStage, ...]:
    """统一计算任务或无任务直接交付实际包含的阶段顺序。"""
    if workflow is not None:
        return resolve_workflow_stages(
            workflow,
            policy_release=policy_release,
            include_deploy=include_deploy,
            has_deploy_targets=bool(binding_ids),
        )
    if origin == "release":
        return ("release", "deploy") if (include_deploy and binding_ids) else ("release",)
    return ("verify", "release", "deploy") if (include_deploy and binding_ids) else ("verify", "release")
