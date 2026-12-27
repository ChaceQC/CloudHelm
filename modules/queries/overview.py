"""项目首页轻量概览查询：单事务一致性快照、常数级计数聚合与批量环境摘要。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, and_, func, select

from database.json_access import json_int, json_text
from database.uow import UnitOfWork
from modules.collaboration.tables import tasks
from modules.delivery.deployment_store import plan_binding_id
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
)
from modules.delivery.environment_state import resolve_environment_runtimes_batch
from modules.identity.actors import Actor
from modules.integration.human_test_tables import human_test_sessions
from modules.operations.tables import incidents
from modules.queries._helpers import scoped_agent_task_id, user_project_actions
from modules.releases.tables import releases
from packages.contracts.projects.settings import ProjectView
from packages.contracts.queries.overview import (
    ProjectEnvironmentRef,
    ProjectOverview,
    ProjectOverviewCounts,
)


def _count_overview(
    connection,
    project_id: str,
    now: datetime,
    *,
    scoped_task_id: str | None,
) -> ProjectOverviewCounts:
    t = tasks.c
    task_filters = [t.project_id == project_id, t.deleted_at.is_(None)]
    if scoped_task_id is not None:
        task_filters.append(t.task_id == scoped_task_id)
    tasks_total, tasks_active = connection.execute(
        select(
            func.count(t.task_id),
            func.count(t.task_id).filter(t.state.notin_(("completed", "cancelled"))),
        ).where(*task_filters)
    ).one()

    environments_total = connection.scalar(
        select(func.count(environment_bindings.c.binding_id)).where(
            environment_bindings.c.project_id == project_id,
        )
    ) or 0

    releases_total = connection.scalar(
        select(func.count(releases.c.release_id)).where(releases.c.project_id == project_id)
    ) or 0

    dp, da, eb = deployment_plans.c, deployment_approvals.c, environment_bindings.c
    pending_cond = and_(
        da.plan_id.is_(None),
        eb.binding_id.is_not(None),
        json_text(dp.value_json, "start_before").cast(DateTime(timezone=True)) > now,
        json_int(dp.value_json, "expected_state", "environment_revision") == eb.environment_revision,
        eb.active_operation_id.is_not_distinct_from(json_text(dp.value_json, "recovery_of")),
    )
    plans_total, plans_pending = connection.execute(
        select(
            func.count(dp.plan_id),
            func.count(dp.plan_id).filter(pending_cond),
        )
        .select_from(
            deployment_plans
            .outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
            .outerjoin(
                environment_bindings,
                and_(
                    eb.project_id == dp.project_id,
                    eb.binding_id == plan_binding_id(),
                ),
            )
        )
        .where(dp.project_id == project_id)
    ).one()

    incidents_open = connection.scalar(
        select(func.count(incidents.c.incident_id)).where(
            incidents.c.project_id == project_id,
            incidents.c.status.notin_(("resolved", "closed")),
        )
    ) or 0

    config_todos_open = connection.scalar(
        select(func.count(delivery_config_todos.c.todo_id)).where(
            delivery_config_todos.c.project_id == project_id,
            delivery_config_todos.c.state == "open",
        )
    ) or 0

    ht = human_test_sessions.c
    ht_filters = [
        ht.project_id == project_id,
        ht.state.in_(("preparing", "awaiting_human", "testing")),
        t.project_id == project_id,
        t.deleted_at.is_(None),
        t.state.notin_(("completed", "cancelled")),
    ]
    if scoped_task_id is not None:
        ht_filters.append(ht.task_id == scoped_task_id)
    human_tests_pending = connection.scalar(
        select(func.count(ht.session_id))
        .select_from(human_test_sessions.join(tasks, and_(t.project_id == ht.project_id, t.task_id == ht.task_id)))
        .where(*ht_filters)
    ) or 0

    return ProjectOverviewCounts(
        tasks_total=int(tasks_total or 0),
        tasks_active=int(tasks_active or 0),
        environments_total=int(environments_total),
        releases_total=int(releases_total),
        plans_total=int(plans_total or 0),
        plans_pending_approval=int(plans_pending or 0),
        incidents_open=int(incidents_open),
        config_todos_open=int(config_todos_open),
        human_tests_pending=int(human_tests_pending),
    )


def _load_environments(connection, project_id: str, now: datetime) -> tuple[ProjectEnvironmentRef, ...]:
    eb = environment_bindings.c
    env_rows = connection.execute(
        select(environment_bindings)
        .where(eb.project_id == project_id)
        .order_by(eb.environment_id.asc(), eb.binding_id.asc())
        .limit(128)
    ).mappings().all()
    if not env_rows:
        return ()

    runtimes = resolve_environment_runtimes_batch(connection, project_id, env_rows, now)
    refs: list[ProjectEnvironmentRef] = []
    for row in env_rows:
        bid = row["binding_id"]
        runtime = runtimes[bid]
        refs.append(
            ProjectEnvironmentRef(
                binding_id=bid,
                environment_id=row["environment_id"],
                target_id=row["target_id"],
                revision=int(row["environment_revision"]),
                digest=row["digest"],
                live_release_id=runtime.effective_release_id,
                active_operation_id=runtime.active_operation_id,
                active_delivery_id=runtime.active_delivery_id,
                confirmed_delivery_id=runtime.confirmed_delivery_id,
                version_status=runtime.version_status,
                observation_status=runtime.observation_status,
            )
        )
    return tuple(refs)


def build_project_overview(
    uow: UnitOfWork,
    actor: Actor,
    project: ProjectView,
    head: Mapping[str, Any],
    stream_id: str,
) -> ProjectOverview:
    """在调用方已开启的可重复读事务内组装项目首页概览。"""
    connection = uow.connection
    now = connection.scalar(select(func.clock_timestamp()))
    actions = tuple(sorted(user_project_actions(uow, actor, project)))
    scoped_task = scoped_agent_task_id(uow, actor)
    counts = _count_overview(connection, project.project_id, now, scoped_task_id=scoped_task)
    environments = _load_environments(connection, project.project_id, now)
    return ProjectOverview(
        stream_id=stream_id,
        cursor=int(head["last_cursor"]),
        permission_revision=project.permission_revision,
        captured_at=now,
        project=project,
        available_actions=actions,
        counts=counts,
        environments=environments,
    )
