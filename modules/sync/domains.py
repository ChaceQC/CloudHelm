"""同步事件受影响查询域与环境绑定 ID 的唯一计算规则。"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from packages.contracts.queries.sync import SyncDomain

_VALID_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")

_TASK_KINDS = frozenset({
    "task",
    "agent_run",
    "agent_session",
    "workspace",
    "workspace_development_environment",
    "candidate",
    "verification",
    "product_check",
    "human_test",
    "human_test_session",
    "preview",
    "preview_authorization",
    "rework_issue",
    "build",
    "resource_reservation",
})

_MERGE_QUEUE_KINDS = frozenset({
    "integration",
    "git_push",
    "git_push_config",
})

_RELEASE_KINDS = frozenset({
    "release",
    "release_validation",
    "source_acceptance",
    "build",
    "artifact_runtime",
})

_DEPLOYMENT_KINDS = frozenset({
    "deployment",
    "deployment_plan",
    "delivery",
    "delivery_config",
    "config_todo",
    "maintenance",
    "environment_restart",
    "environment_backup",
    "environment_restore",
    "environment_authorization",
    "probe-policy",
    "probe_policy",
    "notification-policy",
    "notification_policy",
    "artifact_runtime",
})

_ENVIRONMENT_KINDS = frozenset({
    "delivery",
    "delivery_config",
    "deployment",
    "deployment_plan",
    "config_todo",
    "environment_restart",
    "environment_backup",
    "environment_restore",
    "environment_authorization",
    "probe-policy",
    "probe_policy",
    "notification-policy",
    "notification_policy",
    "maintenance",
    "incident",
    "incident_restart",
})

_INCIDENT_KINDS = frozenset({
    "incident",
    "incident_investigation",
    "incident_repair",
    "incident_restart",
    "incident_response",
    "environment_restart",
    "emergency_budget",
    "emergency_priority",
    "probe-policy",
    "probe_policy",
    "notification-policy",
    "notification_policy",
})

_OPERATION_KINDS = frozenset({
    "build",
    "workspace",
    "workspace_development_environment",
    "repository",
    "source_revision",
    "deployment",
    "deployment_plan",
    "release_validation",
    "verification",
    "integration",
    "preview",
    "preview_authorization",
    "git_push",
    "github_actions",
    "environment_restart",
    "environment_backup",
    "environment_restore",
    "resource_reservation",
    "runner_warmup",
})

_DELIVERY_KINDS = frozenset({
    "delivery",
    "delivery_config",
    "task",
    "integration",
    "git_push",
    "build",
    "verification",
    "release_validation",
    "source_acceptance",
    "release",
    "deployment_plan",
    "deployment",
    "config_todo",
    "incident",
    "incident_repair",
    "incident_restart",
    "human_test",
    "human_test_session",
})

_PROJECT_KINDS = frozenset({
    "project",
    "repository",
    "source_revision",
    "source_acceptance",
    "deployment_analysis",
})

_OVERVIEW_KINDS = frozenset({
    "project",
    "task",
    "release",
    "deployment_plan",
    "deployment",
    "delivery",
    "delivery_config",
    "config_todo",
    "incident",
    "human_test",
    "human_test_session",
    "maintenance",
    "environment_authorization",
    "environment_restart",
})

_INBOX_KINDS = frozenset({
    "task",
    "agent_run",
    "agent_session",
    "work_item",
    "human_test",
    "human_test_session",
    "rework_issue",
    "deployment_plan",
    "deployment",
    "delivery",
    "delivery_config",
    "config_todo",
    "incident",
    "incident_investigation",
    "incident_repair",
    "incident_restart",
    "integration",
    "release",
    "release_validation",
})

_DOMAIN_RULES: tuple[tuple[SyncDomain, frozenset[str]], ...] = (
    ("actions", frozenset({"github_actions"})),
    ("deliveries", _DELIVERY_KINDS),
    ("deployments", _DEPLOYMENT_KINDS),
    ("environments", _ENVIRONMENT_KINDS),
    ("inbox", _INBOX_KINDS),
    ("incidents", _INCIDENT_KINDS),
    ("merge_queue", _MERGE_QUEUE_KINDS),
    ("operations", _OPERATION_KINDS),
    ("overview", _OVERVIEW_KINDS),
    ("project", _PROJECT_KINDS),
    ("releases", _RELEASE_KINDS),
    ("tasks", _TASK_KINDS),
)

# 这些聚合类型本身的 aggregate_id 即为环境绑定 ID。
_DIRECT_BINDING_AGGREGATE_KINDS = frozenset({
    "delivery_config",
    "probe-policy",
    "probe_policy",
    "notification-policy",
    "notification_policy",
    "environment_authorization",
})

# 这些聚合类型优先从 payload 提取 binding_id；若未提取到且 aggregate_id 符合绑定前缀则一并收入。
_CONTEXTUAL_BINDING_AGGREGATE_KINDS = frozenset({
    "environment_restart",
    "environment_backup",
    "environment_restore",
    "deployment",
    "deployment_plan",
    "delivery",
    "config_todo",
    "maintenance",
    "incident",
    "incident_restart",
})


def _add_binding_id(bucket: set[str], value: Any) -> None:
    if isinstance(value, str):
        candidate = value.strip()
        if _VALID_IDENTIFIER_RE.fullmatch(candidate):
            bucket.add(candidate)


def _extract_binding_ids_from_mapping(mapping: Mapping[str, Any], bucket: set[str], *, depth: int = 0) -> None:
    if depth > 3:
        return
    for key in ("binding_id", "environment_binding_id"):
        if key in mapping:
            _add_binding_id(bucket, mapping.get(key))
    raw_list = mapping.get("binding_ids")
    if isinstance(raw_list, (list, tuple)):
        for item in raw_list:
            _add_binding_id(bucket, item)
    for nested_key in ("binding", "plan", "value", "report", "object"):
        nested = mapping.get(nested_key)
        if isinstance(nested, Mapping):
            _extract_binding_ids_from_mapping(nested, bucket, depth=depth + 1)


def resolve_event_effects(
    aggregate_kind: str,
    aggregate_id: str,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
) -> tuple[tuple[SyncDomain, ...], tuple[str, ...]]:
    """根据事件聚合类型、聚合 ID、事件名和载荷，计算受影响同步域与环境绑定 ID。"""
    del event_type
    domains: list[SyncDomain] = [
        domain for domain, kinds in _DOMAIN_RULES if aggregate_kind in kinds
    ]

    binding_ids: set[str] = set()
    if isinstance(payload, Mapping):
        _extract_binding_ids_from_mapping(payload, binding_ids)

    if aggregate_kind in _DIRECT_BINDING_AGGREGATE_KINDS:
        _add_binding_id(binding_ids, aggregate_id)
    elif aggregate_kind in _CONTEXTUAL_BINDING_AGGREGATE_KINDS:
        if isinstance(aggregate_id, str) and aggregate_id.startswith("binding-"):
            _add_binding_id(binding_ids, aggregate_id)
        elif not binding_ids and aggregate_kind in {
            "environment_restart",
            "environment_backup",
            "environment_restore",
        } and isinstance(aggregate_id, str) and not aggregate_id.startswith(("restart-", "backup-", "restore-")):
            _add_binding_id(binding_ids, aggregate_id)

    if binding_ids and "environments" not in domains:
        domains.append("environments")
        domains.sort()

    return tuple(domains), tuple(sorted(binding_ids))
