"""随多探针观测、容器运行状态和版本核对结果评估与更新故障，由调用方提交事务。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
import re
from uuid import uuid4

from sqlalchemy import func, select

from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import confirmed_plan_record, resolve_environment_runtime
from modules.delivery.target_facts import latest_observation
from modules.maintenance.conflicts import backup_unconfirmed, restart_unconfirmed, restore_unconfirmed
from modules.maintenance.tables import environment_restarts, environment_restores
from modules.operations.drift import latest_drift
from modules.operations.incident_store import persist_incident
from modules.operations.sampling import probe_entries
from modules.operations.tables import incidents, probe_samples
from modules.projects.tables import projects
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentRuntimeState
from packages.contracts.operations.incidents import (
    Incident,
    IncidentLiveSource,
    IncidentServiceOrigin,
    TriggerSampleRef,
)
from packages.contracts.operations.probes import ProbeEntry

_SOURCE = {
    "internal_http": "机内 HTTP",
    "external_http": "机外 HTTP",
    "internal_tcp": "机内 TCP",
    "external_tcp": "机外 TCP",
}
_REASON = {
    "assertion_failed": "返回内容与预期不符",
    "timeout": "请求超时",
    "unreachable": "无法连接",
    "too_large": "响应过大",
    "invalid_response": "响应格式错误",
    "tcp_refused": "端口拒绝连接",
}
_GAP_REASON = {
    "missed_window": "存在漏采缺口",
    "node_unreachable": "节点失联导致漏采",
    "sampler_error": "采样执行异常",
    "worker_restart": "Worker 重启导致采样中断",
    "executor_changed": "执行器变更待重新采样",
    "policy_disabled": "探针策略已停用",
    "expired": "采样任务已过期",
}
_VERSION_STATUS_MAP = {
    "confirmed": "confirmed",
    "mixed": "mixed",
    "uninitialized": "not_deployed",
    "unknown": "unverified",
}
_SERVICE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_JITTER_TOLERANCE_SECONDS = 5
_OBSERVATION_FRESH_SECONDS = 60


@dataclass(frozen=True)
class _StreakPoint:
    sequence: int
    scheduled_at: datetime | None
    observed_at: datetime
    anchor_at: datetime
    gap_before: bool
    gap_reason: str | None
    sampler_error: str | None


@dataclass(frozen=True)
class _StreakSummary:
    count: int
    passed: bool
    reason: str | None
    first_scheduled_at: datetime | None
    first_observed_at: datetime | None
    last_scheduled_at: datetime | None
    last_observed_at: datetime | None
    trigger_sample: TriggerSampleRef | None
    points: tuple[_StreakPoint, ...]


_EMPTY_STREAK = _StreakSummary(
    count=0,
    passed=False,
    reason=None,
    first_scheduled_at=None,
    first_observed_at=None,
    last_scheduled_at=None,
    last_observed_at=None,
    trigger_sample=None,
    points=(),
)


def _resolve_now(connection, now: datetime | None) -> datetime:
    if now is not None:
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    db_now = connection.scalar(select(func.clock_timestamp()))
    return db_now if db_now is not None else datetime.now(UTC)


def _normalize_services(names) -> tuple[str, ...]:
    seen: list[str] = []
    for name in names:
        if (
            isinstance(name, str)
            and name != "environment"
            and _SERVICE_KEY_RE.fullmatch(name)
            and name not in seen
        ):
            seen.append(name)
            if len(seen) >= 16:
                break
    return tuple(seen)


def _service_roles(connection, binding_row) -> tuple[frozenset[str], frozenset[str]]:
    plan_obj = confirmed_plan_record(connection, binding_row)
    if plan_obj is None:
        return frozenset(), frozenset()
    health = plan_obj.value.step_inputs.get("health_verify") or {}
    required = frozenset(str(item) for item in (health.get("required_services") or ()))
    init_services = frozenset(str(item) for item in (health.get("init_services") or ()))
    return required, init_services


def _unhealthy_services(
    observation,
    required_services: frozenset[str],
    init_services: frozenset[str],
) -> tuple[str, ...]:
    services = observation.state.services
    abnormal: list[str] = []
    for name, live in services.items():
        if name in init_services:
            if live.state not in {"completed", "running"}:
                abnormal.append(name)
        elif live.state != "running":
            abnormal.append(name)
    for required in required_services:
        if required not in services and required not in abnormal:
            abnormal.append(required)
    return _normalize_services(sorted(abnormal))


def _confirmed_services_snapshot(
    runtime: EnvironmentRuntimeState,
    required_services: frozenset[str],
    init_services: frozenset[str],
) -> tuple[str, ...]:
    live_names = sorted(
        name
        for name, svc in runtime.services.items()
        if svc.status != "unverified" and svc.state != "missing"
    )
    if live_names:
        return _normalize_services(live_names)
    return _normalize_services(sorted(required_services | init_services))


def build_live_source(
    runtime: EnvironmentRuntimeState,
    observation,
    *,
    environment_revision: int | None = None,
) -> IncidentLiveSource:
    """将环境运行态与现场观测组装为可持久化的线上来源快照。"""
    service_origins: list[IncidentServiceOrigin] = []
    unverified: list[str] = []
    for role in sorted(runtime.services):
        if not _SERVICE_KEY_RE.fullmatch(role):
            continue
        svc = runtime.services[role]
        if svc.state == "missing":
            origin_status = "missing"
        elif svc.status == "unverified":
            origin_status = "unverified"
            unverified.append(role)
        elif svc.status == "drifted":
            origin_status = "drifted"
        else:
            origin_status = "confirmed"
        service_origins.append(
            IncidentServiceOrigin(
                service=role,
                status=origin_status,
                origin_release_id=svc.origin_release_id,
                origin_config_revision_id=svc.origin_config_revision_id,
                origin_plan_id=svc.origin_plan_id,
                origin_operation_id=svc.origin_operation_id,
                running_state=svc.state,
            )
        )
        if len(service_origins) >= 32:
            break

    env_rev = (
        int(observation.state.environment_revision)
        if observation is not None
        else (int(environment_revision) if environment_revision is not None else None)
    )
    return IncidentLiveSource(
        version_status=_VERSION_STATUS_MAP.get(runtime.version_status, "unverified"),
        observation_id=runtime.observation_id or (observation.observation_id if observation is not None else None),
        observed_at=runtime.observed_at or (observation.observed_at if observation is not None else None),
        environment_revision=env_rev,
        confirmed_plan_id=runtime.confirmed_plan_id,
        confirmed_operation_id=runtime.confirmed_operation_id,
        confirmed_release_id=runtime.confirmed_release_id,
        confirmed_config_revision_id=runtime.confirmed_config_revision_id,
        active_operation_id=runtime.active_operation_id,
        services=tuple(service_origins),
        unverified_services=tuple(unverified[:32]),
    )


_build_live_source = build_live_source


def _context(connection, binding_id: str, *, lock: bool = False, now: datetime | None = None):
    query = select(environment_bindings).where(environment_bindings.c.binding_id == binding_id)
    row = connection.execute(query.with_for_update() if lock else query).mappings().one()
    binding = EnvironmentBinding.model_validate(row["value_json"])
    effective_now = _resolve_now(connection, now)
    runtime = resolve_environment_runtime(connection, binding.project_id, row, effective_now)
    deployed = bool(row["confirmed_plan_id"] or any(svc.state != "missing" for svc in runtime.services.values()))
    entries = tuple(item for item in probe_entries(connection, binding, effective_now) if item.policy) if deployed else ()
    drift = latest_drift(connection, binding_id)
    observation = latest_observation(connection, binding, current_only=True)
    required_services, init_services = _service_roles(connection, row) if deployed else (frozenset(), frozenset())
    return row, binding, effective_now, runtime, deployed, entries, drift, observation, required_services, init_services


def _streak(connection, entry: ProbeEntry, now: datetime) -> _StreakSummary:
    """按计划时间、执行器代次、连续序号与漏采标记计算探针当前连续段。"""
    del now
    if entry.policy is None or entry.latest is None:
        return _EMPTY_STREAK
    latest = entry.latest
    settings = entry.policy.settings
    limit = max(
        settings.failure_threshold,
        ceil(settings.recovery_seconds / settings.interval_seconds) + 4,
    ) + 2
    s = probe_samples.c
    rows = connection.execute(
        select(
            s.sequence,
            s.executor_instance,
            s.generation,
            s.scheduled_at,
            s.observed_at,
            s.received_at,
            s.passed,
            s.result_json,
            s.gap_before,
            s.gap_reason,
            s.sampler_error,
        )
        .where(s.policy_id == latest.policy_id, s.sequence <= latest.sequence)
        .order_by(s.sequence.desc())
        .limit(limit)
    ).all()
    if not rows or rows[0].sequence != latest.sequence:
        return _EMPTY_STREAK

    head = rows[0]
    target_exec = head.executor_instance
    target_gen = head.generation
    target_passed = bool(head.passed)
    head_result = head.result_json if isinstance(head.result_json, dict) else {}
    target_reason = head_result.get("reason")
    if target_passed and head.sampler_error:
        return _EMPTY_STREAK

    max_step = timedelta(seconds=settings.interval_seconds + _JITTER_TOLERANCE_SECONDS)
    points: list[_StreakPoint] = []
    for index, row in enumerate(rows):
        row_anchor = row.scheduled_at or row.observed_at
        if index > 0:
            newer = points[-1]
            if (row.executor_instance, row.generation) != (target_exec, target_gen):
                break
            if bool(row.passed) != target_passed:
                break
            row_result = row.result_json if isinstance(row.result_json, dict) else {}
            if not target_passed and row_result.get("reason") != target_reason:
                break
            if target_passed and row.sampler_error:
                break
            if newer.sequence - row.sequence != 1:
                break
            delta = newer.anchor_at - row_anchor
            if delta < timedelta(0) or delta > max_step:
                break
        points.append(
            _StreakPoint(
                sequence=int(row.sequence),
                scheduled_at=row.scheduled_at,
                observed_at=row.observed_at,
                anchor_at=row_anchor,
                gap_before=bool(row.gap_before),
                gap_reason=row.gap_reason,
                sampler_error=row.sampler_error,
            )
        )
        # 带 gap_before 的样本是新连续段的起点，计入当前段后立即停止向前累加。
        if row.gap_before:
            break

    first = points[-1]
    last = points[0]
    trigger = TriggerSampleRef(
        kind="probe",
        policy_id=entry.policy.policy_id,
        probe_key=entry.probe_key,
        sequence=last.sequence,
        scheduled_at=last.scheduled_at,
        observed_at=last.observed_at,
    )
    return _StreakSummary(
        count=len(points),
        passed=target_passed,
        reason=target_reason,
        first_scheduled_at=first.scheduled_at,
        first_observed_at=first.observed_at,
        last_scheduled_at=last.scheduled_at,
        last_observed_at=last.observed_at,
        trigger_sample=trigger,
        points=tuple(points),
    )


def _incident_target_entries(incident: Incident, entries: tuple[ProbeEntry, ...]) -> tuple[ProbeEntry, ...]:
    """筛选与事故受影响服务相关的启用探针；影响全环境或无法收窄时检查全部启用探针。"""
    if not entries:
        return ()
    if incident.source == "drift" or not incident.affected_services:
        return entries
    affected = set(incident.affected_services)
    matched = [
        entry
        for entry in entries
        if entry.policy is not None and (
            entry.policy.settings.service in affected
            or (incident.policy_id is not None and entry.policy.policy_id == incident.policy_id)
        )
    ]
    return tuple(matched) if matched else entries


def _required_probe_keys_for_signal(
    source: str,
    affected_services: tuple[str, ...],
    entries: tuple[ProbeEntry, ...],
    *,
    policy_id: str | None = None,
) -> tuple[str, ...]:
    if not entries:
        return ()
    if source == "drift" or not affected_services:
        return tuple(sorted({entry.probe_key for entry in entries}))[:64]
    affected = set(affected_services)
    matched = sorted(
        {
            entry.probe_key
            for entry in entries
            if entry.policy is not None and (
                entry.policy.settings.service in affected
                or (policy_id is not None and entry.policy.policy_id == policy_id)
            )
        }
    )
    if matched:
        return tuple(matched)[:64]
    return tuple(sorted({entry.probe_key for entry in entries}))[:64]


def _auto_close_enabled(connection, project_id: str) -> bool:
    policy_json = connection.scalar(
        select(projects.c.delivery_policy).where(projects.c.project_id == project_id)
    )
    return isinstance(policy_json, dict) and bool(policy_json.get("auto_close_resolved_incidents", False))


def _transition(
    connection,
    incident: Incident,
    now: datetime,
    status: str,
    change: str,
    *,
    last_observed_at: datetime | None = None,
    client=None,
) -> Incident:
    fields: dict[str, object] = {
        "revision": incident.revision + 1,
        "status": status,
        "updated_at": now,
    }
    if last_observed_at is not None:
        prev_last = incident.last_observed_at or incident.first_failed_at
        fields["last_observed_at"] = max(prev_last, last_observed_at)
    if status == "resolved":
        fields["resolved_at"] = now
    elif status == "closed":
        fields["closed_at"] = now
    updated = incident.model_copy(update=fields)
    persist_incident(connection, updated, change, client=client, now=now)
    return updated


def _failure(
    connection,
    binding: EnvironmentBinding,
    now: datetime,
    policy,
    *,
    runtime: EnvironmentRuntimeState,
    live_source: IncidentLiveSource,
    confirmed_services: tuple[str, ...],
    entries: tuple[ProbeEntry, ...],
    source: str,
    reason: str,
    group_key: str,
    impact: str,
    streak_count: int,
    first_observed_at: datetime,
    first_anchor_at: datetime,
    last_observed_at: datetime,
    trigger_sample: TriggerSampleRef,
    affected_services: tuple[str, ...] = (),
    drift_id: str | None = None,
    client=None,
) -> None:
    normalized_services = _normalize_services(affected_services)
    columns = incidents.c
    value = connection.scalar(
        select(columns.value_json)
        .where(columns.binding_id == binding.binding_id, columns.group_key == group_key)
        .order_by(columns.opened_at.desc(), columns.incident_id.desc())
        .limit(1)
    )
    previous = Incident.model_validate(value) if value else None

    if previous and previous.status == "investigating":
        prev_last = previous.last_observed_at or previous.first_failed_at
        new_last = max(prev_last, last_observed_at)
        merged_services = _normalize_services((*previous.affected_services, *normalized_services))
        if (
            new_last == previous.last_observed_at
            and merged_services == previous.affected_services
            and impact == previous.impact
        ):
            return
        updated = previous.model_copy(
            update={
                "revision": previous.revision + 1,
                "updated_at": now,
                "last_observed_at": new_last,
                "affected_services": merged_services,
                "impact": impact,
            }
        )
        persist_incident(connection, updated, "updated", now=now)
        return

    if previous and previous.status == "observing":
        if previous.last_observed_at is not None and last_observed_at <= previous.last_observed_at:
            return
        merged_services = _normalize_services((*previous.affected_services, *normalized_services))
        updated = previous.model_copy(
            update={
                "revision": previous.revision + 1,
                "status": "investigating",
                "updated_at": now,
                "last_observed_at": last_observed_at,
                "affected_services": merged_services,
                "impact": impact,
            }
        )
        persist_incident(connection, updated, "regressed", client=client, now=now)
        return

    if policy is not None and not drift_id and streak_count < policy.settings.failure_threshold:
        return
    if previous is not None:
        cutoff = previous.resolved_at or previous.closed_at or previous.updated_at
        if first_anchor_at <= cutoff or first_observed_at <= cutoff:
            return

    required_probe_keys = _required_probe_keys_for_signal(
        source,
        normalized_services,
        entries,
        policy_id=policy.policy_id if policy is not None else None,
    )
    incident = Incident(
        incident_id="incident-" + uuid4().hex,
        binding_id=binding.binding_id,
        project_id=binding.project_id,
        environment_id=binding.environment_id,
        source=source,  # type: ignore[arg-type]
        reason=reason,
        group_key=group_key,
        impact=impact,
        severity="warning" if source == "drift" else "critical",
        drift_id=drift_id,
        policy_id=policy.policy_id if policy is not None else None,
        command_id=policy.command_id if policy is not None else None,
        affected_services=normalized_services,
        first_failed_at=first_observed_at,
        last_observed_at=last_observed_at,
        trigger_sample=trigger_sample,
        live_source=live_source,
        has_business_probes=bool(entries),
        required_probe_keys=required_probe_keys,
        previous_id=previous.incident_id if previous else None,
        status="investigating",
        opened_at=now,
        updated_at=now,
        confirmed_plan_id=runtime.effective_plan_id or runtime.confirmed_plan_id,
        confirmed_operation_id=runtime.effective_operation_id or runtime.confirmed_operation_id,
        confirmed_release_id=runtime.effective_release_id or runtime.confirmed_release_id,
        delivery_id=runtime.confirmed_delivery_id,
        confirmed_services=confirmed_services,
    )
    persist_incident(connection, incident, "opened", client=client, now=now)


def _recovery_since(
    connection,
    binding_id: str,
    runtime: EnvironmentRuntimeState,
    drift,
    incident: Incident | None,
    fallback_since: datetime | None = None,
) -> datetime | None:
    candidates: list[datetime] = []
    if incident is not None:
        candidates.append(incident.opened_at)
        if incident.last_observed_at is not None:
            candidates.append(incident.last_observed_at)
    elif fallback_since is not None:
        candidates.append(fallback_since)

    restarted = connection.scalar(
        select(func.max(environment_restarts.c.finished_at)).where(
            environment_restarts.c.binding_id == binding_id,
            environment_restarts.c.status == "succeeded",
            environment_restarts.c.finished_at.is_not(None),
        )
    )
    if restarted is not None:
        candidates.append(restarted)

    if runtime.confirmed_at is not None:
        candidates.append(runtime.confirmed_at)

    restored = connection.scalar(
        select(func.max(environment_restores.c.finished_at)).where(
            environment_restores.c.binding_id == binding_id,
            environment_restores.c.status == "succeeded",
            environment_restores.c.finished_at.is_not(None),
        )
    )
    if restored is not None:
        candidates.append(restored)

    if (incident is None or incident.source == "drift") and drift is not None and drift.kind == "matched":
        candidates.append(drift.observed_at)

    return max(candidates) if candidates else None


def _check_probe_recovery(
    connection,
    entry: ProbeEntry,
    now: datetime,
    since: datetime | None,
    blocked: list[str],
    waiting: list[str],
) -> None:
    label = f"{_SOURCE[entry.source]}探测（{entry.probe_key}）"
    if entry.coverage != "current" or entry.latest is None:
        if entry.gap_reason:
            blocked.append(label + _GAP_REASON.get(entry.gap_reason, "出现采样缺口"))
        else:
            blocked.append(label + ("结果已过期" if entry.coverage == "stale" else "缺少结果"))
        return
    if entry.consecutive_gaps > 0:
        reason_text = _GAP_REASON.get(entry.gap_reason or "", "存在未恢复的漏采缺口")
        blocked.append(label + reason_text)
        return
    if not entry.latest.result.passed:
        blocked.append(label + "仍未通过")
        return
    latest_anchor = entry.latest.scheduled_at or entry.latest.observed_at
    if entry.gap_reason and entry.last_gap_at is not None and latest_anchor <= entry.last_gap_at:
        blocked.append(label + _GAP_REASON.get(entry.gap_reason, "存在采样缺口"))
        return
    if since is not None and latest_anchor < since and entry.latest.observed_at < since:
        blocked.append(label + "等待新的成功结果")
        return

    streak = _streak(connection, entry, now)
    if not streak.count or not streak.passed:
        blocked.append(label + "缺少有效连续成功样本")
        return
    valid = [point for point in streak.points if since is None or point.anchor_at >= since]
    if not valid:
        blocked.append(label + "等待新的成功结果")
        return

    settings = entry.policy.settings
    first_anchor = valid[-1].anchor_at
    last_anchor = valid[0].anchor_at
    deadline = first_anchor + timedelta(seconds=settings.recovery_seconds)
    min_count = max(1, ceil(settings.recovery_seconds / settings.interval_seconds))
    if last_anchor < deadline or len(valid) < min_count:
        remaining = ceil((deadline - now).total_seconds())
        span_needed = ceil(max(0.0, (deadline - last_anchor).total_seconds()) / settings.interval_seconds)
        needed = max(1, span_needed, min_count - len(valid))
        duration = f"观察 {remaining} 秒，" if remaining > 0 else ""
        waiting.append(f"{label}还需{duration}至少再成功 {needed} 次")


def _recovery(
    connection,
    binding: EnvironmentBinding,
    now: datetime,
    runtime: EnvironmentRuntimeState,
    deployed: bool,
    entries: tuple[ProbeEntry, ...],
    drift,
    observation,
    required_services: frozenset[str],
    init_services: frozenset[str],
    *,
    incident: Incident | None = None,
    fallback_since: datetime | None = None,
) -> tuple[list[str], list[str], bool, str | None]:
    blocked: list[str] = []
    waiting: list[str] = []

    if runtime.active_operation_id is not None:
        blocked.append("环境存在进行中的部署或变更操作")
    if restart_unconfirmed(connection, binding.binding_id):
        blocked.append("服务重启结果尚未核实")
    if restore_unconfirmed(connection, binding.binding_id):
        blocked.append("数据恢复操作尚未结束或结果不明")
    if backup_unconfirmed(connection, binding.binding_id):
        blocked.append("环境备份操作尚未结束或结果不明")

    since = _recovery_since(
        connection,
        binding.binding_id,
        runtime,
        drift,
        incident,
        fallback_since=fallback_since,
    )

    observation_fresh = bool(
        observation is not None
        and observation.observed_at <= now
        and (now - observation.observed_at) <= timedelta(seconds=_OBSERVATION_FRESH_SECONDS)
    )
    if runtime.observation_status == "executor_takeover_pending":
        blocked.append("执行器切换后尚未收到新观测")
    elif not observation_fresh:
        blocked.append("管理通道缺少近 60 秒的上报")
    elif not observation.reconciled or (deployed and not observation.state.services):
        blocked.append("尚未核实容器状态")
    else:
        unhealthy = _unhealthy_services(observation, required_services, init_services)
        if incident is not None and incident.source != "drift" and incident.affected_services:
            stopped = tuple(svc for svc in unhealthy if svc in incident.affected_services)
        else:
            stopped = unhealthy
        if stopped:
            blocked.append("服务未运行：" + "、".join(stopped))

    if not drift:
        blocked.append("尚无版本核对结果")
    elif drift.kind != "matched":
        blocked.append(
            {
                "unexpected": "线上版本或配置仍有计划外变化",
                "partial": "部署只完成了一部分",
                "planned": "正在部署，等待版本核对",
            }[drift.kind]
        )

    unverified_services = tuple(
        role for role, svc in sorted(runtime.services.items()) if svc.status == "unverified"
    )
    if unverified_services:
        blocked.append("存在来源未核实的服务：" + "、".join(unverified_services))

    if not entries:
        if observation_fresh and since is not None and observation.observed_at < since:
            waiting.append("等待变更或故障后的新一轮运行状态上报")
        if blocked:
            note = "当前环境未配置业务探针；恢复判断受阻：" + "；".join(blocked)
        elif waiting:
            note = "当前环境未配置业务探针；" + "；".join(waiting)
        else:
            note = "当前环境未配置业务探针，已按容器运行状态与版本核对判定"
        return blocked, waiting, False, note

    target_entries = _incident_target_entries(incident, entries) if incident is not None else entries
    for entry in target_entries:
        _check_probe_recovery(connection, entry, now, since, blocked, waiting)

    if blocked:
        note = "恢复判断受阻：" + "；".join(blocked)
    elif waiting:
        note = "恢复观察中：" + "；".join(waiting)
    else:
        note = None
    return blocked, waiting, True, note


def evaluate_incident_recovery(
    connection,
    binding_id: str,
    incident: Incident,
    *,
    now: datetime | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], bool, str | None]:
    """评估单条事故当前的阻塞项、观察等待项、探针覆盖与恢复说明。"""
    _, binding, effective_now, runtime, deployed, entries, drift, observation, required_services, init_services = (
        _context(connection, binding_id, now=now)
    )
    blocked, waiting, has_probes, note = _recovery(
        connection,
        binding,
        effective_now,
        runtime,
        deployed,
        entries,
        drift,
        observation,
        required_services,
        init_services,
        incident=incident,
    )
    return tuple(blocked), tuple(waiting), has_probes, note


def recovery_progress(
    connection,
    binding_id: str,
    *,
    incident: Incident | None = None,
    now: datetime | None = None,
) -> tuple[str, ...]:
    _, binding, effective_now, runtime, deployed, entries, drift, observation, required_services, init_services = (
        _context(connection, binding_id, now=now)
    )
    fallback_since = None
    if incident is None:
        fallback_since = connection.scalar(
            select(func.max(incidents.c.opened_at)).where(
                incidents.c.binding_id == binding_id,
                incidents.c.status.in_(("investigating", "observing")),
            )
        )
    blocked, waiting, _, _ = _recovery(
        connection,
        binding,
        effective_now,
        runtime,
        deployed,
        entries,
        drift,
        observation,
        required_services,
        init_services,
        incident=incident,
        fallback_since=fallback_since,
    )
    return (*blocked, *waiting)


def _probe_failure_impact(entry: ProbeEntry) -> str:
    result, settings = entry.latest.result, entry.policy.settings
    reason_text = f"返回 HTTP {result.status_code}" if result.reason == "http_status" else _REASON[result.reason]
    label = f"{_SOURCE[entry.source]}探测（{entry.probe_key}）"
    if settings.kind == "tcp":
        target = settings.external_url if settings.source == "external_tcp" else f"{settings.service}:{settings.port}"
        return f"{label}连接 {target} {reason_text}"
    target = f"{settings.service} {settings.path}"
    return f"{label}访问 {target} {reason_text}"


def _incident_active_failure_at(
    incident: Incident,
    drift,
    observation,
    abnormal_services: tuple[str, ...],
    entries: tuple[ProbeEntry, ...],
) -> datetime | None:
    times: list[datetime] = []
    if incident.source == "drift":
        if drift is not None and drift.kind == "unexpected":
            times.append(drift.observed_at)
    else:
        if observation is not None and incident.affected_services and any(
            svc in abnormal_services for svc in incident.affected_services
        ):
            times.append(observation.observed_at)
        for entry in _incident_target_entries(incident, entries):
            if entry.coverage == "current" and entry.latest is not None and not entry.latest.result.passed:
                times.append(entry.latest.observed_at)
    return max(times) if times else None


def evaluate(connection, binding_id: str, *, client=None, now: datetime | None = None) -> None:
    row, binding, effective_now, runtime, deployed, entries, drift, observation, required_services, init_services = (
        _context(connection, binding_id, lock=True, now=now)
    )
    confirmed_services = _confirmed_services_snapshot(runtime, required_services, init_services)
    live_source = build_live_source(
        runtime,
        observation,
        environment_revision=int(row["environment_revision"]),
    )

    # 1. 计划外漂移故障（无探针环境同样开单）。
    if drift and drift.kind == "unexpected":
        drift_services = _normalize_services(diff.service for diff in drift.differences)
        _failure(
            connection,
            binding,
            effective_now,
            None,
            runtime=runtime,
            live_source=live_source,
            confirmed_services=confirmed_services,
            entries=entries,
            source="drift",
            reason="unexpected",
            group_key="drift:unexpected",
            impact="线上版本或配置与交付记录不一致",
            streak_count=1,
            first_observed_at=drift.observed_at,
            first_anchor_at=drift.observed_at,
            last_observed_at=drift.observed_at,
            trigger_sample=TriggerSampleRef(
                kind="drift",
                observed_at=drift.observed_at,
                observation_id=drift.observation_id,
                drift_id=drift.drift_id,
            ),
            affected_services=drift_services,
            drift_id=drift.drift_id,
            client=client,
        )

    # 2. 容器崩溃 / 异常退出故障（按受影响服务拆分独立 group_key，避免不同服务混用事故单）。
    observation_fresh = bool(
        observation is not None
        and observation.reconciled
        and observation.observed_at <= effective_now
        and (effective_now - observation.observed_at) <= timedelta(seconds=_OBSERVATION_FRESH_SECONDS)
    )
    abnormal_services: tuple[str, ...] = ()
    if (
        deployed
        and observation_fresh
        and row["active_operation_id"] is None
        and (not drift or drift.kind != "planned")
    ):
        abnormal_services = _unhealthy_services(observation, required_services, init_services)
        container_trigger = TriggerSampleRef(
            kind="container",
            observed_at=observation.observed_at,
            observation_id=observation.observation_id,
        )
        for service in abnormal_services:
            live_svc = observation.state.services.get(service)
            state_label = live_svc.state if live_svc is not None else "missing"
            _failure(
                connection,
                binding,
                effective_now,
                None,
                runtime=runtime,
                live_source=live_source,
                confirmed_services=confirmed_services,
                entries=entries,
                source="container",
                reason="service_not_running",
                group_key=f"container:{service}:service_not_running"[:160],
                impact=f"服务容器 {service} 未处于正常运行状态（当前状态：{state_label}）",
                streak_count=1,
                first_observed_at=observation.observed_at,
                first_anchor_at=observation.observed_at,
                last_observed_at=observation.observed_at,
                trigger_sample=container_trigger,
                affected_services=(service,),
                client=client,
            )

    # 3. 各命名探针失败故障。
    for entry in entries:
        if entry.coverage != "current" or entry.latest is None or entry.latest.result.passed:
            continue
        streak = _streak(connection, entry, effective_now)
        if not streak.count or streak.passed or streak.trigger_sample is None:
            continue
        result, settings = entry.latest.result, entry.policy.settings
        group_key = f"{entry.source}:{entry.probe_key}:{result.reason}"[:160]
        _failure(
            connection,
            binding,
            effective_now,
            entry.policy,
            runtime=runtime,
            live_source=live_source,
            confirmed_services=confirmed_services,
            entries=entries,
            source=entry.source,
            reason=result.reason,
            group_key=group_key,
            impact=_probe_failure_impact(entry),
            streak_count=streak.count,
            first_observed_at=streak.first_observed_at or entry.latest.observed_at,
            first_anchor_at=streak.points[-1].anchor_at,
            last_observed_at=streak.last_observed_at or entry.latest.observed_at,
            trigger_sample=streak.trigger_sample,
            affected_services=(settings.service,),
            client=client,
        )

    # 4. 按单条活跃事故独立核算恢复条件，推进 observing / resolved / closed。
    active = [
        Incident.model_validate(value)
        for value in connection.scalars(
            select(incidents.c.value_json)
            .where(
                incidents.c.binding_id == binding_id,
                incidents.c.status.in_(("investigating", "observing")),
            )
            .order_by(incidents.c.opened_at.asc(), incidents.c.incident_id.asc())
        )
    ]
    if not active:
        return
    auto_close = _auto_close_enabled(connection, binding.project_id)
    for item in active:
        blocked, waiting, _, _ = _recovery(
            connection,
            binding,
            effective_now,
            runtime,
            deployed,
            entries,
            drift,
            observation,
            required_services,
            init_services,
            incident=item,
        )
        if blocked:
            if item.status == "observing":
                failed_at = _incident_active_failure_at(
                    item, drift, observation, abnormal_services, entries
                )
                if failed_at is not None:
                    _transition(
                        connection,
                        item,
                        effective_now,
                        "investigating",
                        "regressed",
                        last_observed_at=failed_at,
                        client=client,
                    )
            continue
        if waiting:
            if item.status == "investigating":
                _transition(connection, item, effective_now, "observing", "observing", client=client)
            continue
        resolved_item = _transition(connection, item, effective_now, "resolved", "resolved", client=client)
        if auto_close:
            _transition(connection, resolved_item, effective_now, "closed", "closed", client=client)
