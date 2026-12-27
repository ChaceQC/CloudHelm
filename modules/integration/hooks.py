"""集成域钩子注册：为仓库、构建和工作区域提供合并队列与候选校验能力。"""

from __future__ import annotations

from sqlalchemy import select

from modules.integration.composition import require_composition_workspace
from modules.integration.merge_builds import (
    integration_candidate,
    is_integration_build,
    verify_integration_snapshot,
)
from modules.integration.merge_tables import merge_queue
from modules.integration.validity import mark_verification_dependencies_stale_in_uow
from modules.projects.tables import project_deliveries
from modules.sync.tables import event_log
from modules.workflow.hooks import register_hook


def _has_active_merge_queue(
    connection,
    project_id: str,
    repository_id: str,
    resolved_branch: str | None,
) -> bool:
    filters = [
        merge_queue.c.project_id == project_id,
        merge_queue.c.source_id == repository_id,
        merge_queue.c.state.not_in(("merged", "withdrawn")),
    ]
    if resolved_branch is not None:
        filters.append(merge_queue.c.target_branch == resolved_branch)
    return connection.scalar(select(merge_queue.c.entry_id).where(*filters).limit(1)) is not None


def _read_merged_delivery_push_target(
    connection,
    *,
    project_id: str,
    delivery_id: str,
    source_id: str,
) -> tuple[str, str, str, str | None] | None:
    d, m, e = project_deliveries.c, merge_queue.c, event_log.c
    row = connection.execute(
        select(
            m.target_branch,
            e.event_id,
            e.payload["snapshot"]["candidate_commit"].astext.label("commit"),
            d.task_id,
        )
        .select_from(
            project_deliveries.join(merge_queue, m.task_id == d.task_id).join(
                event_log, e.event_id == m.record_json["attempt_id"].astext
            )
        )
        .where(
            d.delivery_id == delivery_id,
            d.project_id == project_id,
            d.source_id == source_id,
            m.project_id == project_id,
            m.source_id == d.source_id,
            m.target_branch == d.target_branch,
            m.state == "merged",
            e.project_id == project_id,
            e.event_type == "integration.prepared",
        )
        .order_by(m.position.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    return row.target_branch, row.event_id, row.commit, row.task_id


def register_integration_hooks() -> None:
    """注册集成域对外提供的命名钩子。"""
    register_hook("integration.has_active_merge_queue", _has_active_merge_queue)
    register_hook("integration.is_integration_build", is_integration_build)
    register_hook("integration.mark_verification_dependencies_stale_in_uow", mark_verification_dependencies_stale_in_uow)
    register_hook("integration.read_integration_candidate", integration_candidate)
    register_hook("integration.read_merged_delivery_push_target", _read_merged_delivery_push_target)
    register_hook("integration.require_composition_workspace", require_composition_workspace)
    register_hook("integration.verify_integration_snapshot", verify_integration_snapshot)
