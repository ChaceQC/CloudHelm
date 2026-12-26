"""项目级操作查询的通用时间标准化、文本脱敏与轻量批量关联辅助。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.engine import RowMapping

from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.tables import task_declarations, tasks
from modules.delivery.deployment_tables import environment_bindings
from modules.execution.tables import resource_reservations
from modules.projects.tables import projects

OperationRecords = dict[str, RowMapping]


def operation_fields(operation: RowMapping) -> dict[str, Any]:
    """列表和详情从同一条索引记录读取归属信息，来源任务不一定控制操作。"""
    return {key: operation[key] for key in (
        "operation_id", "kind", "owner_kind", "owner_id", "command_id", "record_id",
        "authorization_action", "input_version", "control_revision", "task_id",
    )}


@dataclass(frozen=True, slots=True)
class EnvBindingInfo:
    binding_id: str
    environment_id: str
    active_operation_id: str | None


@dataclass(frozen=True, slots=True)
class CollectorContext:
    project_id: str
    project_name: str | None
    env_bindings: Mapping[str, EnvBindingInfo]
    now: datetime


def to_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        parsed = value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def clean_text(value: str | None, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    sanitized = safe_context_text(value)
    collapsed = " ".join(sanitized.split())
    if not collapsed:
        return None
    return collapsed[:max_length]


def clean_identifier(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 160:
        return None
    return trimmed


def latest_utc(*values: datetime | str | None) -> datetime | None:
    parsed = [dt for item in values if (dt := to_utc(item)) is not None]
    return max(parsed) if parsed else None


def fetch_project_name(db, project_id: str) -> str | None:
    raw = db.scalar(select(projects.c.name).where(projects.c.project_id == project_id))
    return clean_text(raw, 160)


def fetch_env_bindings(db, project_id: str) -> dict[str, EnvBindingInfo]:
    eb = environment_bindings.c
    rows = db.execute(
        select(eb.binding_id, eb.environment_id, eb.active_operation_id)
        .where(eb.project_id == project_id)
    ).mappings().all()
    return {
        row["binding_id"]: EnvBindingInfo(
            binding_id=row["binding_id"],
            environment_id=row["environment_id"],
            active_operation_id=row["active_operation_id"],
        )
        for row in rows
    }


def fetch_task_titles(db, project_id: str, task_ids: Iterable[str | None]) -> dict[str, str]:
    ids = tuple(dict.fromkeys(tid for tid in task_ids if isinstance(tid, str) and tid))
    if not ids:
        return {}
    t, d = tasks.c, task_declarations.c
    rows = db.execute(
        select(t.task_id, d.declaration_json["title"].astext.label("title"))
        .select_from(
            tasks.join(
                task_declarations,
                and_(t.project_id == d.project_id, t.declaration_id == d.declaration_id),
            )
        )
        .where(t.project_id == project_id, t.task_id.in_(ids))
    ).mappings().all()
    titles: dict[str, str] = {}
    for row in rows:
        title = clean_text(row["title"], 160)
        if title is not None:
            titles[row["task_id"]] = title
    return titles


def build_artifacts_match(
    obs_artifacts: list[dict[str, Any]] | None,
    content_artifacts: list[dict[str, Any]] | None,
) -> bool:
    if not obs_artifacts or not content_artifacts or len(obs_artifacts) != len(content_artifacts):
        return False
    loaded = {item.get("role"): item for item in obs_artifacts if isinstance(item, dict) and item.get("role")}
    if len(loaded) != len(content_artifacts):
        return False
    for item in content_artifacts:
        if not isinstance(item, dict):
            return False
        actual = loaded.get(item.get("role"))
        if actual is None:
            return False
        identity_kind = actual.get("docker_identity_kind") or "oci_config"
        expected_id = item.get("manifest_digest") if identity_kind == "oci_manifest" else item.get("config_digest")
        if (
            actual.get("storage_id") != item.get("storage_id")
            or actual.get("manifest_digest") != item.get("manifest_digest")
            or actual.get("config_digest") != item.get("config_digest")
            or actual.get("platform") != item.get("platform")
            or actual.get("loaded_image_id") != expected_id
        ):
            return False
    return True


def pick_deployment_step_results(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """按 operation_id 与 step_id 聚合轻量步骤结果，终态优先于运行态。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        op_id = row["operation_id"]
        step_id = row["step_id"]
        if not op_id or not step_id:
            continue
        grouped.setdefault(op_id, []).append({
            "step_id": step_id,
            "status": row["status"],
            "reason_code": row["reason_code"],
            "observed_at": to_utc(row["observed_at"]),
        })
    resolved: dict[str, dict[str, dict[str, Any]]] = {}
    for op_id, items in grouped.items():
        latest: dict[str, dict[str, Any]] = {}
        items.sort(key=lambda item: (item["observed_at"] or datetime.min.replace(tzinfo=UTC), item["step_id"]))
        for item in items:
            step_id = item["step_id"]
            previous = latest.get(step_id)
            if previous is not None and previous["status"] in {"succeeded", "failed_known"}:
                continue
            if previous is not None and previous["status"] == "unknown" and item["status"] == "running":
                continue
            latest[step_id] = item
        resolved[op_id] = latest
    return resolved


def build_cancellation_state(db, unstarted: list[Any]) -> tuple[dict[str, int], set[str]]:
    task_ids = list({r["task_id"] for r in unstarted if r["task_id"] is not None})
    if not task_ids:
        return {}, set()
    t = tasks.c
    cancelled_tasks = {
        tr["task_id"]: int(tr["cancel_control_revision"])
        for tr in db.execute(
            select(t.task_id, t.cancel_control_revision).where(
                t.task_id.in_(task_ids),
                t.ordinary_progress_closed.is_(True),
                t.cancel_requested_at.is_not(None),
                t.cancel_control_revision.is_not(None),
            )
        ).mappings().all()
    }
    if not cancelled_tasks:
        return {}, set()
    reserved_ops = set(db.scalars(
        select(resource_reservations.c.operation_id).where(
            resource_reservations.c.operation_id.in_([r["operation_id"] for r in unstarted])
        )
    ).all())
    return cancelled_tasks, reserved_ops


def build_head_observation(obs_list: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not obs_list:
        return None
    superseded = {o.get("previous_observation_id") for o in obs_list if o.get("previous_observation_id")}
    heads = [o for o in obs_list if o.get("observation_id") not in superseded]
    return max(heads or obs_list, key=lambda o: str(o.get("observed_at") or ""))
