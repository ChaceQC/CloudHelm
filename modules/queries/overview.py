"""项目首页轻量概览查询：单事务一致性快照、常数级计数聚合与批量环境摘要。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, DateTime, and_, cast, func, select

from database.uow import UnitOfWork
from modules.collaboration.tables import tasks
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    delivery_targets,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
    target_observations,
)
from modules.delivery.target_facts import current_executor_observation
from modules.identity.actors import Actor
from modules.integration.human_test_tables import human_test_sessions
from modules.operations.tables import incidents
from modules.queries._helpers import (
    resolve_plan_delivery_ids_batch,
    scoped_agent_task_id,
    user_project_actions,
)
from modules.releases.tables import releases
from modules.sync.tables import event_log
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
        dp.value_json["start_before"].astext.cast(DateTime(timezone=True)) > now,
        cast(dp.value_json["expected_state"]["environment_revision"].astext, BigInteger) == eb.environment_revision,
        eb.active_operation_id.is_not_distinct_from(dp.value_json["recovery_of"].astext),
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
                    eb.binding_id == dp.value_json["binding"]["binding_id"].astext,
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


def _derive_env_status(
    row: Mapping[str, Any],
    target_info: Mapping[str, Any] | None,
    recon_pending: bool,
    current_obs: Mapping[str, Any] | None,
    has_any_obs: bool,
    now: datetime,
) -> tuple[str, str, str | None]:
    """根据批量读取的环境绑定与观测字段，轻量计算 (version_status, observation_status, live_release_id)。"""
    confirmed_release_id = row["confirmed_release_id"]
    confirmed_plan_id = row["confirmed_plan_id"]
    confirmed_state_source = row["confirmed_state_source"] or "none"
    active_operation_id = row["active_operation_id"]

    if target_info is None:
        return "unknown", "missing", None
    if recon_pending or (current_obs is None and has_any_obs):
        return "unknown", "executor_takeover_pending", None
    if current_obs is None:
        uninitialized = (
            confirmed_plan_id is None
            and confirmed_release_id is None
            and confirmed_state_source == "none"
            and active_operation_id is None
        )
        return ("uninitialized" if uninitialized else "unknown"), "missing", None

    observed_at = current_obs["observed_at"]
    obs_val = current_obs["value_json"] if isinstance(current_obs["value_json"], Mapping) else {}
    reconciled = bool(obs_val.get("reconciled", False))
    fresh = observed_at is not None and (observed_at <= now < observed_at + timedelta(seconds=60))
    if not reconciled:
        obs_status = "unknown"
    elif fresh:
        obs_status = "current"
    else:
        obs_status = "stale"

    state_obj = obs_val.get("state") if isinstance(obs_val.get("state"), Mapping) else {}
    services_map = state_obj.get("services") if isinstance(state_obj.get("services"), Mapping) else {}
    unregistered = state_obj.get("unregistered_resources") or ()
    observed_db_rev = state_obj.get("database_revision")

    if (
        not services_map
        and confirmed_plan_id is None
        and confirmed_release_id is None
        and confirmed_state_source == "none"
        and observed_db_rev is None
        and not unregistered
    ):
        return ("uninitialized" if obs_status == "current" else "unknown"), obs_status, None

    if unregistered or not services_map:
        return "unknown", obs_status, None

    svc_releases: set[str | None] = set()
    svc_ops: set[str | None] = set()
    any_unverified = False
    for svc in services_map.values():
        if not isinstance(svc, Mapping) or not svc.get("operation_id") or not svc.get("release_id"):
            any_unverified = True
            break
        svc_releases.add(svc.get("release_id"))
        svc_ops.add(svc.get("operation_id"))

    if any_unverified:
        return "unknown", obs_status, None

    if active_operation_id and active_operation_id in svc_ops:
        return "mixed", obs_status, None
    if confirmed_state_source == "emergency_handback" and confirmed_release_id is None:
        return "mixed", obs_status, None
    if len(svc_releases) > 1:
        return "mixed", obs_status, None

    only_release = next(iter(svc_releases), None)
    if (
        obs_status == "current"
        and confirmed_release_id is not None
        and only_release == confirmed_release_id
    ):
        return "confirmed", obs_status, confirmed_release_id
    return "unknown", obs_status, None


def _load_environments(connection, project_id: str, now: datetime) -> tuple[ProjectEnvironmentRef, ...]:
    eb = environment_bindings.c
    env_rows = connection.execute(
        select(
            eb.binding_id,
            eb.environment_id,
            eb.digest,
            eb.environment_revision,
            eb.confirmed_plan_id,
            eb.confirmed_operation_id,
            eb.confirmed_release_id,
            eb.confirmed_state_source,
            eb.target_plan_id,
            eb.target_release_id,
            eb.active_operation_id,
            eb.value_json["target_id"].astext.label("target_id"),
            eb.value_json["installation_id"].astext.label("installation_id"),
        )
        .where(eb.project_id == project_id)
        .order_by(eb.environment_id.asc(), eb.binding_id.asc())
        .limit(128)
    ).mappings().all()
    if not env_rows:
        return ()

    binding_ids = tuple(row["binding_id"] for row in env_rows)
    inst_ids = tuple(dict.fromkeys(row["installation_id"] for row in env_rows if row["installation_id"]))

    # 1. 批量拉取目标登记与执行器换代挂起状态
    dt = delivery_targets.c
    target_rows = connection.execute(
        select(
            dt.target_id,
            dt.installation_id,
            dt.executor_reconciliation["pending"].astext.label("pending_recon"),
        ).where(dt.project_id == project_id)
    ).mappings().all()
    targets_by_key = {(r["target_id"], r["installation_id"]): r for r in target_rows}
    pending_recon_insts = {r["installation_id"] for r in target_rows if r["pending_recon"] is not None}

    # 2. 批量查未交还的本机应急维护安装 ID
    if inst_ids:
        ev = event_log.c
        unlocked = event_log.alias("unlocked_maint")
        maint_insts = set(
            connection.scalars(
                select(ev.payload["report"]["gate"]["installation_id"].astext).where(
                    ev.event_type == "maintenance.reported",
                    ev.payload["report"]["gate"]["installation_id"].astext.in_(inst_ids),
                    ~select(unlocked.c.event_id)
                    .where(unlocked.c.event_id == ev.event_id + "-unlocked")
                    .exists(),
                )
            )
        )
        pending_recon_insts.update(inst for inst in maint_insts if inst)

    # 3. 批量拉取当前执行器最新观测与历史观测存在标记
    obs = target_observations.c
    current_obs_rows = connection.execute(
        select(obs.binding_id, obs.observed_at, obs.value_json)
        .select_from(target_observations.join(delivery_targets, current_executor_observation(project_id)))
        .where(
            obs.binding_id.in_(binding_ids),
            dt.executor_reconciliation["pending"].astext.is_(None),
        )
        .distinct(obs.binding_id)
        .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
    ).mappings().all()
    current_obs_by_binding = {r["binding_id"]: r for r in current_obs_rows}

    missing_current = tuple(bid for bid in binding_ids if bid not in current_obs_by_binding)
    has_any_obs_set: set[str] = set()
    if missing_current:
        has_any_obs_set = set(
            connection.scalars(
                select(obs.binding_id).where(obs.binding_id.in_(missing_current)).distinct()
            )
        )

    # 4. 批量解析每个环境的 active_delivery_id 与 confirmed_delivery_id
    delivery_queries: list[tuple[str | None, str | None, str | None]] = []
    for row in env_rows:
        if row["active_operation_id"] is not None:
            delivery_queries.append((row["target_plan_id"], row["active_operation_id"], row["target_release_id"]))
        else:
            delivery_queries.append((None, None, None))
        if row["confirmed_plan_id"] is not None or row["confirmed_operation_id"] is not None:
            delivery_queries.append((row["confirmed_plan_id"], row["confirmed_operation_id"], row["confirmed_release_id"]))
        else:
            delivery_queries.append((None, None, None))
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    refs: list[ProjectEnvironmentRef] = []
    for idx, row in enumerate(env_rows):
        bid = row["binding_id"]
        target_id = row["target_id"]
        inst_id = row["installation_id"]
        target_info = targets_by_key.get((target_id, inst_id))
        version_status, obs_status, live_release_id = _derive_env_status(
            row,
            target_info,
            inst_id in pending_recon_insts,
            current_obs_by_binding.get(bid),
            bid in has_any_obs_set,
            now,
        )
        active_delivery_id = resolved_deliveries[idx * 2] if row["active_operation_id"] is not None else None
        confirmed_delivery_id = (
            resolved_deliveries[idx * 2 + 1]
            if (row["confirmed_plan_id"] is not None or row["confirmed_operation_id"] is not None)
            else None
        )
        refs.append(
            ProjectEnvironmentRef(
                binding_id=bid,
                environment_id=row["environment_id"],
                target_id=target_id,
                revision=int(row["environment_revision"]),
                digest=row["digest"],
                live_release_id=live_release_id,
                active_operation_id=row["active_operation_id"],
                active_delivery_id=active_delivery_id,
                confirmed_delivery_id=confirmed_delivery_id,
                version_status=version_status,
                observation_status=obs_status,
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
