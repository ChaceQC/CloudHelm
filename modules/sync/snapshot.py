"""A bounded consistent read, using domain projections rather than event payloads."""

from datetime import UTC, datetime

from sqlalchemy import func, select

from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.command_support import TaskAccessContext
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import task_resource
from modules.collaboration.queries import task_view
from modules.collaboration.tables import task_declarations, tasks
from modules.delivery.deployment_application import project_deployment_status
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    deployment_approvals, deployment_plans, environment_bindings, environment_configs, environment_revisions,
)
from modules.identity.authorization import authorize_current
from modules.identity.policy import OWNER_ACTIONS, validate_role_actions
from modules.identity.tables import role_bindings
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from packages.contracts.queries.sync import SyncObject, SyncSnapshot


def _utc_timestamp(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean_task_title(raw: str | None) -> str | None:
    if not raw:
        return None
    sanitized = safe_context_text(raw)
    cleaned = " ".join(
        "".join(ch if (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in sanitized).split()
    )
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= 160 else cleaned[:159] + "…"


def _load_release_task_titles(connection, project_id, release_rows, plan_rows):
    release_task_ids: dict[str, str] = {}
    for row in release_rows:
        task_id = row["value_json"].get("task_id")
        if isinstance(task_id, str) and task_id:
            release_task_ids[row["release_id"]] = task_id

    missing_release_ids = {
        release_id
        for row in plan_rows
        if isinstance((release_id := row["value_json"].get("release_id")), str)
        and release_id
        and release_id not in release_task_ids
    }
    if missing_release_ids:
        extra_rows = connection.execute(
            select(releases.c.release_id, releases.c.task_id)
            .where(
                releases.c.project_id == project_id,
                releases.c.release_id.in_(missing_release_ids),
            )
        ).mappings().all()
        for row in extra_rows:
            if row["task_id"]:
                release_task_ids[row["release_id"]] = row["task_id"]

    task_ids = set(release_task_ids.values())
    task_titles: dict[str, str] = {}
    if task_ids:
        title_rows = connection.execute(
            select(
                tasks.c.task_id,
                task_declarations.c.declaration_json["title"].astext.label("title"),
            )
            .select_from(
                tasks.join(
                    task_declarations,
                    (task_declarations.c.project_id == tasks.c.project_id)
                    & (task_declarations.c.declaration_id == tasks.c.declaration_id),
                )
            )
            .where(
                tasks.c.project_id == project_id,
                tasks.c.task_id.in_(task_ids),
            )
        ).mappings().all()
        for row in title_rows:
            title = _clean_task_title(row["title"])
            if title is not None:
                task_titles[row["task_id"]] = title
    return release_task_ids, task_titles


def bounded(connection, statement):
    rows = connection.execute(statement.limit(101)).mappings().all()
    if len(rows) > 100:
        raise TaskBoundaryError("snapshot_scope_too_large", status_code=409)
    return rows


def task_views(uow, actor, project_id):
    views = []
    query = select(tasks, project_deliveries.c.delivery_id).outerjoin(
        project_deliveries, project_deliveries.c.task_id == tasks.c.task_id,
    ).where(
        tasks.c.project_id == project_id,
        tasks.c.deleted_at.is_(None),
    ).order_by(tasks.c.task_id)
    for task in bounded(uow.connection, query):
        decision = authorize_current(uow, actor, task_resource(task), "resource.read")
        views.append(task_view(TaskAccessContext(uow, actor, task, decision), task["delivery_id"]))
    return tuple(views)


def deleted_task_tombstones(connection, project_id):
    rows = connection.scalars(select(tasks.c.task_id).where(
        tasks.c.project_id == project_id,
        tasks.c.deleted_at.is_not(None),
    ).order_by(tasks.c.deleted_at.desc(), tasks.c.task_id.desc()).limit(100)).all()
    return tuple(rows)


def delivery_objects(connection, project_id):
    objects = []
    env_rows = bounded(connection, select(environment_bindings).where(
        environment_bindings.c.project_id == project_id).order_by(environment_bindings.c.binding_id))
    bindings_by_id = {row["binding_id"]: row for row in env_rows}
    release_rows = bounded(
        connection,
        select(releases)
        .where(releases.c.project_id == project_id)
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc()),
    )
    config_rows = bounded(
        connection,
        select(environment_configs)
        .where(environment_configs.c.project_id == project_id)
        .order_by(environment_configs.c.config_revision_id),
    )
    plan_rows = bounded(
        connection,
        select(deployment_plans)
        .where(deployment_plans.c.project_id == project_id)
        .order_by(deployment_plans.c.created_at.desc(), deployment_plans.c.plan_id.desc()),
    )
    release_task_ids, task_titles = _load_release_task_titles(connection, project_id, release_rows, plan_rows)
    plan_revisions: dict[str, int] = {}
    if plan_rows:
        rev_rows = connection.execute(
            select(environment_revisions.c.plan_id, environment_revisions.c.environment_revision)
            .where(environment_revisions.c.plan_id.in_([row["plan_id"] for row in plan_rows]))
        ).all()
        plan_revisions = {plan_id: int(env_rev) for plan_id, env_rev in rev_rows}

    for kind, rows, key in (
        ("release", release_rows, "release_id"),
        ("configuration", config_rows, "config_revision_id"),
        ("environment", env_rows, "binding_id"),
        ("plan", plan_rows, "plan_id"),
    ):
        total_rows = len(rows)
        for idx, row in enumerate(rows):
            value = row["value_json"]
            extra = {}
            if kind == "release":
                task_id = release_task_ids.get(row["release_id"])
                extra = dict(
                    revision=total_rows - idx,
                    environment_id=None,
                    created_at=_utc_timestamp(row["created_at"]),
                    task_title=task_titles.get(task_id) if task_id else None,
                )
            elif kind == "plan":
                # Decode through the immutable domain reader before projecting approval and execution status.
                plan = read_object(connection, project_id, "plan", row[key]).value
                approval_row = connection.scalar(select(deployment_approvals.c.plan_id).where(
                    deployment_approvals.c.plan_id == row[key], deployment_approvals.c.project_id == project_id))
                approval = read_object(connection, project_id, "approval", approval_row).value if approval_row else None
                binding_row = bindings_by_id.get(plan.binding.binding_id)
                status = project_deployment_status(connection, project_id, plan, binding_row, approval)
                release_task_id = release_task_ids.get(plan.release_id)
                extra = dict(revision=plan_revisions.get(row[key], 0),
                             binding_id=plan.binding.binding_id, release_id=plan.release_id,
                             target_id=plan.binding.target_id,
                             config_revision_id=plan.configuration.configuration.config_revision_id,
                             approved=approval is not None, operation_id=approval.operation_id if approval else None,
                             status=status,
                             environment_id=plan.binding.environment_id,
                             created_at=_utc_timestamp(row["created_at"]),
                             task_title=task_titles.get(release_task_id) if release_task_id else None)
            elif kind == "environment":
                extra = dict(binding_id=row["binding_id"], revision=row["environment_revision"],
                             release_id=row["confirmed_release_id"],
                             config_revision_id=row["confirmed_config_revision_id"],
                             target_id=value["target_id"], operation_id=row["active_operation_id"],
                             environment_id=row["environment_id"], created_at=None, task_title=None)
            elif kind == "configuration":
                binding_id = value.get("binding_id")
                binding_row = bindings_by_id.get(binding_id) if binding_id else None
                extra = dict(revision=value["revision"], binding_id=binding_id,
                             target_id=binding_row["value_json"]["target_id"] if binding_row else None,
                             environment_id=binding_row["environment_id"] if binding_row else None,
                             created_at=_utc_timestamp(row["created_at"]),
                             task_title=None)
            objects.append(SyncObject(kind=kind, object_id=row[key], digest=row["digest"], **extra))
    return tuple(objects)


def build_snapshot(uow, actor, project, head, stream_id):
    actions = set(OWNER_ACTIONS) if actor.principal.subject_id == project.owner_user_id else set()
    bindings = uow.connection.execute(select(role_bindings).where(
        role_bindings.c.project_id == project.project_id,
        role_bindings.c.user_id == actor.principal.subject_id, role_bindings.c.revoked_at.is_(None),
    )).mappings().all()
    for binding in bindings:
        actions.update(validate_role_actions(binding["role"], binding["actions"]))
    snapshot = SyncSnapshot(
        stream_id=stream_id, cursor=head["last_cursor"], project=project,
        available_actions=tuple(sorted(actions)),
        captured_at=uow.connection.scalar(select(func.clock_timestamp())),
        tasks=task_views(uow, actor, project.project_id),
        objects=delivery_objects(uow.connection, project.project_id),
        tombstones=deleted_task_tombstones(uow.connection, project.project_id),
    )
    if len(snapshot.model_dump_json().encode("utf-8")) > 2 * 1024 * 1024:
        raise TaskBoundaryError("snapshot_scope_too_large", status_code=409)
    return snapshot
