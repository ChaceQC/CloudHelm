"""只读查询模块共用的权限动作汇总、范围限定、文本裁剪与交付 ID 批量解析。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_plans,
    environment_revisions,
)
from modules.identity.actors import Actor, RecordedCommandActor
from modules.identity.policy import OWNER_ACTIONS, validate_delegation_actions, validate_role_actions
from modules.identity.tables import delegations, role_bindings
from modules.releases.tables import releases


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
    if not entries:
        return []

    op_ids = tuple(dict.fromkeys(op for _, op, _ in entries if op))
    op_to_plan: dict[str, str] = {}
    op_to_app_delivery: dict[str, str] = {}
    if op_ids:
        da = deployment_approvals.c
        op_expr = da.value_json["operation_id"].astext
        for row in connection.execute(
            select(
                op_expr.label("operation_id"),
                da.plan_id,
                da.value_json["delivery_id"].astext.label("delivery_id"),
            ).where(da.project_id == project_id, op_expr.in_(op_ids))
        ).mappings():
            if row["operation_id"]:
                op_to_plan[row["operation_id"]] = row["plan_id"]
                if row["delivery_id"]:
                    op_to_app_delivery[row["operation_id"]] = row["delivery_id"]

        missing_ops = tuple(op for op in op_ids if op not in op_to_plan)
        if missing_ops:
            er = environment_revisions.c
            for op_id, plan_id in connection.execute(
                select(er.operation_id, er.plan_id).where(er.operation_id.in_(missing_ops))
            ):
                op_to_plan[op_id] = plan_id

    all_plan_ids = tuple(
        dict.fromkeys(
            pid
            for plan_id, op_id, _ in entries
            if (pid := plan_id or (op_to_plan.get(op_id) if op_id else None))
        )
    )
    plan_delivery: dict[str, str | None] = {}
    plan_release: dict[str, str | None] = {}
    plan_app_delivery: dict[str, str | None] = {}
    if all_plan_ids:
        dp = deployment_plans.c
        for row in connection.execute(
            select(
                dp.plan_id,
                dp.delivery_id,
                dp.value_json["release_id"].astext.label("release_id"),
            ).where(dp.project_id == project_id, dp.plan_id.in_(all_plan_ids))
        ).mappings():
            plan_delivery[row["plan_id"]] = row["delivery_id"]
            plan_release[row["plan_id"]] = row["release_id"]

        da = deployment_approvals.c
        for row in connection.execute(
            select(da.plan_id, da.value_json["delivery_id"].astext.label("delivery_id")).where(
                da.project_id == project_id, da.plan_id.in_(all_plan_ids),
            )
        ).mappings():
            if row["delivery_id"]:
                plan_app_delivery[row["plan_id"]] = row["delivery_id"]

    all_release_ids = tuple(
        dict.fromkeys(
            rid
            for plan_id, op_id, release_id in entries
            if (
                rid := release_id
                or plan_release.get(plan_id or (op_to_plan.get(op_id) if op_id else ""))
            )
        )
    )
    release_delivery: dict[str, str] = {}
    if all_release_ids:
        for rel_id, del_id in connection.execute(
            select(releases.c.release_id, releases.c.delivery_id).where(
                releases.c.project_id == project_id,
                releases.c.release_id.in_(all_release_ids),
                releases.c.delivery_id.is_not(None),
            )
        ):
            release_delivery[rel_id] = del_id

    resolved: list[str | None] = []
    for plan_id, op_id, release_id in entries:
        eff_plan = plan_id or (op_to_plan.get(op_id) if op_id else None)
        delivery_id = plan_delivery.get(eff_plan) if eff_plan else None
        if not delivery_id and op_id:
            delivery_id = op_to_app_delivery.get(op_id)
        if not delivery_id and eff_plan:
            delivery_id = plan_app_delivery.get(eff_plan)
        if not delivery_id:
            eff_release = release_id or (plan_release.get(eff_plan) if eff_plan else None)
            if eff_release:
                delivery_id = release_delivery.get(eff_release)
        resolved.append(delivery_id)
    return resolved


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
