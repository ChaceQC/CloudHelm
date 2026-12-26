"""随多探针观测、容器运行状态和版本核对结果评估与更新故障，由调用方提交事务。"""

from __future__ import annotations

from datetime import timedelta
from math import ceil
import re
from uuid import uuid4

from sqlalchemy import func, select

from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import confirmed_plan_record, resolve_environment_runtime
from modules.delivery.target_facts import latest_observation
from modules.maintenance.conflicts import restart_unconfirmed
from modules.maintenance.tables import environment_restarts
from modules.operations.drift import latest_drift
from modules.operations.incident_store import persist_incident
from modules.operations.sampling import probe_entries
from modules.operations.tables import incidents, probe_samples
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentRuntimeState
from packages.contracts.operations.incidents import Incident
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
_SERVICE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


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


def _confirmed_services_snapshot(runtime: EnvironmentRuntimeState, required_services: frozenset[str], init_services: frozenset[str]) -> tuple[str, ...]:
    live_names = sorted(
        name
        for name, svc in runtime.services.items()
        if svc.status != "unverified" and svc.state != "missing"
    )
    if live_names:
        return _normalize_services(live_names)
    return _normalize_services(sorted(required_services | init_services))


def _context(connection, binding_id: str, *, lock: bool = False):
    query = select(environment_bindings).where(environment_bindings.c.binding_id == binding_id)
    row = connection.execute(query.with_for_update() if lock else query).mappings().one()
    binding = EnvironmentBinding.model_validate(row["value_json"])
    now = connection.scalar(select(func.clock_timestamp()))
    runtime = resolve_environment_runtime(connection, binding.project_id, row, now)
    deployed = bool(row["confirmed_plan_id"] or any(svc.state != "missing" for svc in runtime.services.values()))
    entries = tuple(item for item in probe_entries(connection, binding, now) if item.policy) if deployed else ()
    drift = latest_drift(connection, binding_id)
    observation = latest_observation(connection, binding, current_only=True)
    required_services, init_services = _service_roles(connection, row) if deployed else (frozenset(), frozenset())
    return row, binding, now, runtime, deployed, entries, drift, observation, required_services, init_services


def _streak(connection, entry: ProbeEntry):
    """从最新样本向前查，同一策略和执行器下，漏采或结果变化就重新计数。"""
    latest, settings = entry.latest, entry.policy.settings
    # 外部探针按分钟调度，末次成功略早于窗口终点时需等下一次采样。
    limit = (
        ceil(settings.recovery_seconds / settings.interval_seconds) + 1
        if latest.result.passed
        else settings.failure_threshold - 1
    )
    times = [latest.observed_at]
    if not limit:
        return times
    samples = probe_samples.c
    rows = connection.execute(
        select(
            samples.sequence,
            samples.observed_at,
            samples.received_at,
            samples.result_json["reason"].astext.label("reason"),
        )
        .where(
            samples.policy_id == latest.policy_id,
            samples.sequence < latest.sequence,
            samples.generation == latest.generation,
            samples.executor_instance == latest.executor_instance,
        )
        .order_by(samples.sequence.desc())
        .limit(limit)
    )
    received = latest.received_at
    interval = timedelta(seconds=settings.interval_seconds)
    for row in rows:
        if row.sequence != latest.sequence - len(times) or row.reason != latest.result.reason:
            break
        if entry.source.startswith("external_"):
            minute = times[-1].replace(second=0, microsecond=0)
            if minute - row.observed_at.replace(second=0, microsecond=0) > interval:
                break
        # 机内探测从上次接收时间起算，给节点下一轮轮询和上报留出 15 秒宽限。
        elif received - row.received_at > interval + timedelta(seconds=15):
            break
        received = row.received_at
        times.append(row.observed_at)
    return times


def _change(connection, incident: Incident, now, status: str):
    updated = incident.model_copy(
        update={
            "revision": incident.revision + 1,
            "status": status,
            "updated_at": now,
            "resolved_at": now if status == "resolved" else None,
        }
    )
    persist_incident(connection, updated, "reopened" if status == "investigating" else status)


def _failure(
    connection,
    binding: EnvironmentBinding,
    now,
    policy,
    *,
    runtime: EnvironmentRuntimeState,
    confirmed_services: tuple[str, ...],
    source: str,
    reason: str,
    group_key: str,
    impact: str,
    times,
    affected_services: tuple[str, ...] = (),
    drift_id: str | None = None,
    client=None,
):
    columns = incidents.c
    value = connection.scalar(
        select(columns.value_json)
        .where(columns.binding_id == binding.binding_id, columns.group_key == group_key)
        .order_by(columns.opened_at.desc())
        .limit(1)
    )
    previous = Incident.model_validate(value) if value else None
    if previous and previous.status in ("investigating", "observing"):
        return
    if policy is not None and not drift_id and len(times) < policy.settings.failure_threshold:
        return
    if previous and times[-1] <= (previous.closed_at or previous.resolved_at):
        return
    if previous and previous.status == "resolved":
        _change(connection, previous, now, "investigating")
        return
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
        affected_services=_normalize_services(affected_services),
        first_failed_at=times[-1],
        previous_id=previous.incident_id if previous else None,
        status="investigating",
        opened_at=now,
        updated_at=now,
        confirmed_plan_id=runtime.effective_plan_id or runtime.confirmed_plan_id,
        confirmed_operation_id=runtime.effective_operation_id or runtime.confirmed_operation_id,
        confirmed_release_id=runtime.effective_release_id or runtime.confirmed_release_id,
        confirmed_services=confirmed_services,
    )
    persist_incident(connection, incident, "opened", client=client)


def _recovery(
    connection,
    binding: EnvironmentBinding,
    now,
    entries: tuple[ProbeEntry, ...],
    drift,
    observation,
    required_services: frozenset[str],
    init_services: frozenset[str],
    since,
):
    blocked, waiting = [], []
    if restart_unconfirmed(connection, binding.binding_id):
        blocked.append("服务重启结果尚未核实")
    restarted = connection.scalar(
        select(func.max(environment_restarts.c.finished_at)).where(
            environment_restarts.c.binding_id == binding.binding_id
        )
    )
    if restarted and (not since or restarted > since):
        since = restarted

    observation_fresh = bool(
        observation and observation.observed_at <= now < observation.observed_at + timedelta(seconds=60)
    )
    if not observation_fresh:
        blocked.append("管理通道缺少近 60 秒的上报")
    elif not observation.reconciled or not observation.state.services:
        blocked.append("尚未核实容器状态")
    elif stopped := _unhealthy_services(observation, required_services, init_services):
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
    elif not since or since < drift.observed_at:
        since = drift.observed_at

    if not entries:
        # 无探针环境依赖近期健康观测和版本一致性判定恢复，不再因缺少探针策略而永久卡死。
        if observation_fresh and since and observation.observed_at < since:
            waiting.append("等待故障发生后的新一轮运行状态上报")
        return blocked, waiting

    for entry in entries:
        label = f"{_SOURCE[entry.source]}探测（{entry.probe_key}）"
        if entry.coverage != "current":
            blocked.append(label + ("结果已过期" if entry.coverage == "stale" else "缺少结果"))
        elif not entry.latest.result.passed:
            blocked.append(label + "仍未通过")
        elif since and entry.latest.observed_at < since:
            blocked.append(label + "等待新的成功结果")
        else:
            times = [time for time in _streak(connection, entry) if not since or time >= since]
            settings = entry.policy.settings
            deadline = times[-1] + timedelta(seconds=settings.recovery_seconds)
            needed = ceil(settings.recovery_seconds / settings.interval_seconds) + 1 - len(times)
            if times[0] < deadline or needed > 0:
                remaining = ceil((deadline - now).total_seconds())
                duration = f"观察 {remaining} 秒，" if remaining > 0 else ""
                waiting.append(f"{label}还需{duration}至少再成功 {max(1, needed)} 次")
    return blocked, waiting


def recovery_progress(connection, binding_id: str) -> tuple[str, ...]:
    _, binding, now, _, _, entries, drift, observation, required_services, init_services = _context(connection, binding_id)
    since = connection.scalar(
        select(func.max(incidents.c.opened_at)).where(
            incidents.c.binding_id == binding_id,
            incidents.c.status.in_(("investigating", "observing")),
        )
    )
    blocked, waiting = _recovery(
        connection,
        binding,
        now,
        entries,
        drift,
        observation,
        required_services,
        init_services,
        since,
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


def evaluate(connection, binding_id: str, *, client=None):
    row, binding, now, runtime, deployed, entries, drift, observation, required_services, init_services = _context(
        connection, binding_id, lock=True
    )
    confirmed_services = _confirmed_services_snapshot(runtime, required_services, init_services)

    # 1. 计划外漂移故障（无探针环境同样开单，policy_id=None, command_id=None）。
    if drift and drift.kind == "unexpected":
        drift_services = _normalize_services(diff.service for diff in drift.differences)
        _failure(
            connection,
            binding,
            now,
            None,
            runtime=runtime,
            confirmed_services=confirmed_services,
            source="drift",
            reason="unexpected",
            group_key="drift:unexpected",
            impact="线上版本或配置与交付记录不一致",
            times=[drift.observed_at],
            affected_services=drift_services,
            drift_id=drift.drift_id,
            client=client,
        )

    # 2. 容器崩溃 / 异常退出故障（放行 Init 服务的 completed 状态，无探针环境同样开单）。
    observation_fresh = bool(
        observation
        and observation.reconciled
        and observation.observed_at <= now < observation.observed_at + timedelta(seconds=60)
    )
    abnormal_services: tuple[str, ...] = ()
    if deployed and observation_fresh and row["active_operation_id"] is None and (not drift or drift.kind != "planned"):
        abnormal_services = _unhealthy_services(observation, required_services, init_services)
        if abnormal_services:
            _failure(
                connection,
                binding,
                now,
                None,
                runtime=runtime,
                confirmed_services=confirmed_services,
                source="container",
                reason="service_not_running",
                group_key="container:service_not_running",
                impact="服务容器未处于正常运行状态：" + "、".join(abnormal_services),
                times=[observation.observed_at],
                affected_services=abnormal_services,
                client=client,
            )

    # 3. 各命名探针失败故障。
    for entry in entries:
        if entry.coverage != "current" or entry.latest.result.passed:
            continue
        result, settings = entry.latest.result, entry.policy.settings
        group_key = f"{entry.source}:{entry.probe_key}:{result.reason}"[:160]
        _failure(
            connection,
            binding,
            now,
            entry.policy,
            runtime=runtime,
            confirmed_services=confirmed_services,
            source=entry.source,
            reason=result.reason,
            group_key=group_key,
            impact=_probe_failure_impact(entry),
            times=_streak(connection, entry),
            affected_services=(settings.service,),
            client=client,
        )

    # 4. 核对整组必需条件，统一推进该环境的活跃故障状态。
    active = [
        Incident.model_validate(value)
        for value in connection.scalars(
            select(incidents.c.value_json).where(
                incidents.c.binding_id == binding_id,
                incidents.c.status.in_(("investigating", "observing")),
            )
        )
    ]
    if not active:
        return
    blocked, waiting = _recovery(
        connection,
        binding,
        now,
        entries,
        drift,
        observation,
        required_services,
        init_services,
        max(item.opened_at for item in active),
    )
    if blocked:
        has_active_failure = bool(
            (drift and drift.kind == "unexpected")
            or abnormal_services
            or any(entry.coverage == "current" and not entry.latest.result.passed for entry in entries)
        )
        if has_active_failure:
            for item in active:
                if item.status == "observing":
                    _change(connection, item, now, "investigating")
        return
    for item in active:
        if not waiting:
            _change(connection, item, now, "resolved")
        elif item.status == "investigating":
            _change(connection, item, now, "observing")
