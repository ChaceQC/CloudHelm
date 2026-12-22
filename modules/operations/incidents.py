"""随正式探测和版本核对结果更新故障，由调用方提交事务。"""

from datetime import timedelta
from math import ceil
from uuid import uuid4

from sqlalchemy import func, select

from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.target_facts import latest_observation
from modules.operations.drift import latest_drift
from modules.operations.incident_store import persist_incident
from modules.operations.restart_tables import incident_restarts, restart_unconfirmed
from modules.operations.sampling import probe_entries
from modules.operations.tables import incidents, probe_samples
from packages.contracts.p1.delivery_records import EnvironmentBinding
from packages.contracts.p1.incidents import Incident
from packages.contracts.p1.probe_records import ProbeEntry

_SOURCE = {"internal_http": "机内", "external_http": "机外"}
_REASON = {
    "assertion_failed": "返回内容与预期不符",
    "timeout": "请求超时",
    "unreachable": "无法连接",
    "too_large": "响应过大",
    "invalid_response": "响应格式错误",
}


def _context(connection, binding_id, *, lock=False):
    query = select(environment_bindings).where(environment_bindings.c.binding_id == binding_id)
    row = connection.execute(query.with_for_update() if lock else query).mappings().one()
    binding = EnvironmentBinding.model_validate(row["value_json"])
    now = connection.scalar(select(func.clock_timestamp()))
    entries = ()
    if row["release_id"] or row["config_revision_id"]:
        entries = tuple(item for item in probe_entries(connection, binding, now) if item.policy)
    return binding, now, entries, latest_drift(connection, binding_id) if entries else None


def _streak(connection, entry: ProbeEntry):
    """从最新样本向前查，同一策略和执行器下，漏采或结果变化就重新计数。"""
    latest, settings = entry.latest, entry.policy.settings
    # 机外任务按分钟调度，末次成功略早于窗口终点时还要等下一次。
    limit = (ceil(settings.recovery_seconds / settings.interval_seconds) + 1
             if latest.result.passed else settings.failure_threshold - 1)
    times = [latest.observed_at]
    if not limit:
        return times
    samples = probe_samples.c
    rows = connection.execute(select(
        samples.sequence, samples.observed_at, samples.received_at, samples.result_json["reason"].astext.label("reason"),
    ).where(
        samples.policy_id == latest.policy_id, samples.sequence < latest.sequence,
        samples.generation == latest.generation, samples.executor_instance == latest.executor_instance,
    ).order_by(samples.sequence.desc()).limit(limit))
    received = latest.received_at
    interval = timedelta(seconds=settings.interval_seconds)
    for row in rows:
        if row.sequence != latest.sequence - len(times) or row.reason != latest.result.reason:
            break
        if entry.source == "external_http":
            minute = times[-1].replace(second=0, microsecond=0)
            if minute - row.observed_at.replace(second=0, microsecond=0) > interval:
                break
        # 机内从上次接收时间起算，给节点下一轮轮询和请求留出 15 秒。
        elif received - row.received_at > interval + timedelta(seconds=15):
            break
        received = row.received_at
        times.append(row.observed_at)
    return times


def _change(connection, incident, now, status):
    updated = incident.model_copy(update={
        "revision": incident.revision + 1, "status": status, "updated_at": now,
        "resolved_at": now if status == "resolved" else None,
    })
    persist_incident(connection, updated, "reopened" if status == "investigating" else status)


def _failure(connection, binding, now, policy, *, source, reason, group_key, impact, times, drift_id=None, client=None):
    columns = incidents.c
    value = connection.scalar(select(columns.value_json).where(
        columns.binding_id == binding.binding_id, columns.group_key == group_key,
    ).order_by(columns.opened_at.desc()).limit(1))
    previous = Incident.model_validate(value) if value else None
    if previous and previous.status in ("investigating", "observing"):
        return
    if not drift_id and len(times) < policy.settings.failure_threshold:
        return
    if previous and times[-1] <= (previous.closed_at or previous.resolved_at):
        return
    if previous and previous.status == "resolved":
        _change(connection, previous, now, "investigating")
        return
    incident = Incident(
        incident_id="incident-" + uuid4().hex, binding_id=binding.binding_id, project_id=binding.project_id,
        environment_id=binding.environment_id, source=source, reason=reason, group_key=group_key,
        impact=impact, severity="warning" if drift_id else "critical", drift_id=drift_id,
        policy_id=policy.policy_id, command_id=policy.command_id, first_failed_at=times[-1],
        previous_id=previous.incident_id if previous else None, status="investigating", opened_at=now, updated_at=now,
    )
    persist_incident(connection, incident, "opened", client=client)


def _recovery(connection, binding, now, entries, drift, since):
    blocked, waiting = [], []
    if restart_unconfirmed(connection, binding.binding_id):
        blocked.append("后端重启结果尚未核实")
    restarted = connection.scalar(select(func.max(incident_restarts.c.finished_at)).where(
        incident_restarts.c.binding_id == binding.binding_id))
    if restarted and (not since or restarted > since):
        since = restarted
    observation = latest_observation(connection, binding, current_only=True)
    if not observation or not observation.observed_at <= now < observation.observed_at + timedelta(seconds=60):
        blocked.append("管理通道缺少近 60 秒的上报")
    elif not observation.reconciled or not observation.state.services:
        blocked.append("尚未核实容器状态")
    elif stopped := [name for name, service in observation.state.services.items() if service.state != "running"]:
        blocked.append("容器未运行：" + "、".join(stopped))
    if not drift:
        blocked.append("尚无版本核对结果")
    elif drift.kind != "matched":
        blocked.append({"unexpected": "线上版本或配置仍有计划外变化", "partial": "部署只完成了一部分",
                        "planned": "正在部署，等待版本核对"}[drift.kind])
    elif not since or since < drift.observed_at:
        since = drift.observed_at
    if not entries:
        blocked.append("尚无可用的正式探测策略")
    for entry in entries:
        label = _SOURCE[entry.source] + "探测"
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


def recovery_progress(connection, binding_id) -> tuple[str, ...]:
    context = _context(connection, binding_id)
    since = connection.scalar(select(func.max(incidents.c.opened_at)).where(
        incidents.c.binding_id == binding_id, incidents.c.status.in_(("investigating", "observing"))))
    blocked, waiting = _recovery(connection, *context, since)
    return (*blocked, *waiting)


def evaluate(connection, binding_id, *, client=None):
    binding, now, entries, drift = _context(connection, binding_id, lock=True)
    if not entries:
        return
    if drift and drift.kind == "unexpected":
        _failure(connection, binding, now, entries[0].policy, source="drift", reason="unexpected",
                 group_key="drift:unexpected", impact="线上版本或配置与交付记录不一致",
                 times=[drift.observed_at], drift_id=drift.drift_id, client=client)
    for entry in entries:
        if entry.coverage != "current" or entry.latest.result.passed:
            continue
        result, settings = entry.latest.result, entry.policy.settings
        path = settings.path
        reason = f"返回 HTTP {result.status_code}" if result.reason == "http_status" else _REASON[result.reason]
        if settings.expected_ids is not None and result.reason == "assertion_failed":
            first, second = settings.expected_ids
            reason = f"返回 HTTP 200，搜索结果与预期不符。应仅按顺序返回 ID 为 {first}、{second} 的两条便签"
        _failure(connection, binding, now, entry.policy, source=entry.source, reason=result.reason,
                 group_key=f"{entry.source}:{path}:{result.reason}", impact=f"{_SOURCE[entry.source]}访问 {path} {reason}",
                 times=_streak(connection, entry), client=client)

    # 先核对整组必需检查，再一起推进该环境的故障，避免两条已达标的故障互相等待。
    active = [Incident.model_validate(value) for value in connection.scalars(select(incidents.c.value_json).where(
        incidents.c.binding_id == binding_id, incidents.c.status.in_(("investigating", "observing"))))]
    if not active:
        return
    blocked, waiting = _recovery(connection, binding, now, entries, drift, max(item.opened_at for item in active))
    if blocked:
        # 观察中同一路径可能先返回 503，随后超时。即使原因改变，也要立即退回排查。
        if (drift and drift.kind == "unexpected") or any(
                entry.coverage == "current" and not entry.latest.result.passed for entry in entries):
            for item in active:
                if item.status == "observing":
                    _change(connection, item, now, "investigating")
        return
    for item in active:
        if not waiting:
            _change(connection, item, now, "resolved")
        elif item.status == "investigating":
            _change(connection, item, now, "observing")
