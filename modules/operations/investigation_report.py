"""故障建单时综合建单固化来源、多探针结果、容器状态、重启记录与可回滚版本生成初诊报告。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.environment_state import confirmed_plan_record, resolve_environment_runtime
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import latest_observation
from modules.maintenance.tables import environment_restarts
from modules.operations.investigation_tables import incident_investigations
from modules.operations.sampling import probe_entries
from modules.releases.tables import releases
from packages.contracts.operations.investigation import DiagnosisReport

_PROBE_LABELS = {
    "internal_http": "机内 HTTP",
    "internal_tcp": "机内 TCP",
    "external_http": "机外 HTTP",
    "external_tcp": "机外 TCP",
}
_CONTENT_FAILURE_REASONS = frozenset({"assertion_failed", "http_status", "invalid_response", "too_large"})
_CONNECTIVITY_FAILURE_REASONS = frozenset({"timeout", "unreachable", "tcp_refused"})
_RECENT_RELEASE_ROLLBACK_WINDOW = timedelta(minutes=30)


def _collect_probes(probes, evidence: list[str], unknowns: list[str]):
    internal_entries = []
    external_entries = []
    failed_probes = []
    for entry in probes:
        label = _PROBE_LABELS.get(entry.source, entry.source)
        target_svc = entry.policy.settings.service if entry.policy else None
        key_text = f"服务 {target_svc} / 探针 {entry.probe_key}" if target_svc else f"探针 {entry.probe_key}"
        if entry.coverage != "current" or entry.latest is None:
            unknowns.append(f"{label}探测（{key_text}）缺少有效的近期样本。")
            continue
        sample = entry.latest
        if entry.source.startswith("internal_"):
            internal_entries.append(entry)
        else:
            external_entries.append(entry)
        if sample.result.passed:
            evidence.append(
                f"{label}探测（{key_text}）在 {sample.observed_at.isoformat()} 通过，耗时 {sample.result.duration_ms} 毫秒。",
            )
        else:
            failed_probes.append((entry, target_svc))
            status_note = f"，HTTP {sample.result.status_code}" if sample.result.status_code is not None else ""
            evidence.append(
                f"{label}探测（{key_text}）在 {sample.observed_at.isoformat()} 失败（原因：{sample.result.reason}{status_note}），"
                f"耗时 {sample.result.duration_ms} 毫秒。",
            )
    return internal_entries, external_entries, failed_probes


def _collect_services(observation, now, init_services: set[str], evidence: list[str], unknowns: list[str]):
    services = {}
    if (
        observation
        and observation.reconciled
        and observation.observed_at <= now < observation.observed_at + timedelta(seconds=60)
    ):
        services = observation.state.services
        evidence.append(f"目标机在 {observation.observed_at.isoformat()} 上报了现场状态。")
    stopped_services: list[str] = []
    if not services:
        unknowns.append("近 60 秒没有核实服务状态。")
        return services, stopped_services
    for role in sorted(services):
        live = services[role]
        if role in init_services:
            if live.state == "completed":
                evidence.append(f"初始化服务 {role} 已执行完成。")
            elif live.state == "running":
                evidence.append(f"初始化服务 {role} 正在运行。")
            else:
                stopped_services.append(role)
                evidence.append(f"初始化服务 {role} 异常停止。")
        elif live.state == "running":
            evidence.append(f"服务 {role} 正在运行。")
        else:
            stopped_services.append(role)
            evidence.append(f"服务 {role} 未处于运行状态（当前状态：{live.state}）。")
    return services, stopped_services


def _collect_recent_restarts(recent_restarts, evidence: list[str]) -> set[str]:
    restarted_services: set[str] = set()
    if not recent_restarts:
        return restarted_services
    for item in recent_restarts:
        plan = item.get("plan") if isinstance(item, dict) else None
        status = item.get("status") if isinstance(item, dict) else None
        svcs = tuple((plan or {}).get("services") or ())
        if not svcs:
            continue
        joined = "、".join(svcs)
        evidence.append(f"近期曾对服务 {joined} 发起重启操作（当前状态：{status}）。")
        if status in {"succeeded", "unknown", "issued"}:
            restarted_services.update(svcs)
    return restarted_services


def _resolve_live_source_release(incident, runtime) -> tuple[str | None, tuple[str, ...]]:
    """优先从建单固化的 incident.live_source 解析版本与未核验服务，缺失时回退环境运行态。"""
    live = incident.live_source
    if live is not None:
        unverified = tuple(live.unverified_services)
        if live.confirmed_release_id:
            return live.confirmed_release_id, unverified
        if live.version_status == "mixed" and live.services:
            by_name = {svc.service: svc for svc in live.services}
            selected = incident.affected_services or tuple(svc.service for svc in live.services)
            matched_releases: set[str] = set()
            valid = bool(selected)
            for name in selected:
                origin = by_name.get(name)
                if origin is None or origin.status != "confirmed" or not origin.origin_release_id:
                    valid = False
                    break
                matched_releases.add(origin.origin_release_id)
            if valid and len(matched_releases) == 1:
                return next(iter(matched_releases)), unverified
        if incident.confirmed_release_id:
            return incident.confirmed_release_id, unverified
        return None, unverified

    unverified = tuple(
        sorted(name for name, svc in runtime.services.items() if svc.status == "unverified")
    )
    release_id = incident.confirmed_release_id or runtime.effective_release_id or runtime.confirmed_release_id
    return release_id, unverified


def _rollback_candidate_release(connection, project_id: str, binding_row, current_release_id: str | None, now) -> str | None:
    """新版本刚上线且存在历史成功部署的不同有效 Release 时，返回可回滚的历史 Release ID。"""
    if not current_release_id:
        return None
    confirmed_at = binding_row.get("confirmed_at")
    if confirmed_at is None:
        return None
    elapsed = now - confirmed_at
    if elapsed < timedelta(0) or elapsed > _RECENT_RELEASE_ROLLBACK_WINDOW:
        return None
    revs = environment_revisions.c
    rows = connection.execute(
        select(revs.operation_id, revs.plan_id)
        .where(revs.binding_id == binding_row["binding_id"])
        .order_by(revs.environment_revision.desc())
        .limit(20)
    ).all()
    for rev in rows:
        try:
            plan = read_object(connection, project_id, "plan", rev.plan_id).value
        except Exception:
            continue
        if plan.release_id == current_release_id:
            continue
        revoked = connection.scalar(
            select(releases.c.revoked_at).where(
                releases.c.project_id == project_id,
                releases.c.release_id == plan.release_id,
            )
        )
        if revoked is not None:
            continue
        results = step_results(connection, rev.operation_id)
        if plan.steps and all(
            step.step_id in results and results[step.step_id].status == "succeeded"
            for step in plan.steps
        ):
            return plan.release_id
    return None


def diagnose(
    incident,
    release_id,
    observation,
    probes,
    *,
    now=None,
    init_services=(),
    recent_restarts=(),
    unverified_services=(),
    rollback_release_id: str | None = None,
):
    effective_now = now or incident.updated_at
    evidence, unknowns = [incident.impact], []
    live = incident.live_source
    if live is not None:
        if live.version_status == "mixed":
            evidence.append("建单时环境处于混合版本状态，已按服务记录各自来源。")
        elif live.version_status in {"unverified", "not_deployed"}:
            unknowns.append("建单时线上版本来源尚未核实，需先核对部署记录与节点上报。")
    if unverified_services:
        unknowns.append(f"存在来源未核验的服务：{'、'.join(unverified_services)}。")
    if rollback_release_id:
        evidence.append(f"当前版本 {release_id} 为近期刚上线版本，环境存在历史成功版本 {rollback_release_id} 可供回滚。")

    internal_entries, external_entries, failed_probes = _collect_probes(probes, evidence, unknowns)
    _, stopped_services = _collect_services(observation, effective_now, set(init_services), evidence, unknowns)
    restarted_services = _collect_recent_restarts(recent_restarts, evidence)

    failed_probe_services = [svc for _, svc in failed_probes if svc]
    affected = list(dict.fromkeys([*stopped_services, *failed_probe_services, *incident.affected_services]))
    if affected:
        evidence.append(f"受影响服务：{'、'.join(affected)}。")

    recommendation = "inspect"
    ext_failed = [e for e in external_entries if not e.latest.result.passed]
    int_failed = [e for e in internal_entries if not e.latest.result.passed]
    int_passed = [e for e in internal_entries if e.latest.result.passed]

    if incident.source == "drift":
        inference = "现场状态与交付记录不一致，可能发生了计划外变更。"
        suggestion = "先核对各服务镜像、配置和最近的部署操作，再决定是否重新部署或回滚。"
    elif stopped_services:
        svc_text = "、".join(stopped_services)
        if rollback_release_id:
            recommendation = "request_rollback"
            inference = f"新版本上线后服务 {svc_text} 异常停止，可能由本次发布变更引起。"
            unknowns.append("尚未确认具体崩溃根因，回滚前需核对是否存在不可逆数据库迁移。")
            suggestion = (
                f"优先评估回滚至历史稳定版本 {rollback_release_id} 恢复业务，"
                f"同时保留服务 {svc_text} 的退出日志用于后续修复。"
            )
        elif set(stopped_services) & restarted_services:
            recommendation = "request_repair"
            inference = f"服务 {svc_text} 仍未运行，且近期重启后未能稳定恢复，可能存在代码缺陷或配置错误。"
            unknowns.append("尚未确认具体退出原因，需结合实时日志和错误堆栈排查。")
            suggestion = f"先查看服务 {svc_text} 的近期日志，基于当前线上版本创建修复任务定位并修复问题。"
        else:
            recommendation = "request_restart"
            inference = f"服务 {svc_text} 已停止运行，可能导致业务请求失败或下游依赖异常。"
            unknowns.append("尚未确定退出原因，重启后是否能持续稳定运行仍需继续观察。")
            suggestion = f"检查服务 {svc_text} 的退出日志和依赖状态；确认镜像与配置无误后，可申请重启服务 {svc_text}。"
    elif ext_failed and int_passed and not int_failed:
        recommendation = "inspect_entry"
        inference = "机内探测全部通过，但机外探测失败，优先排查外部入口转发与网络连通性。"
        unknowns.append("还需区分反向代理、域名解析、防火墙与探测端自身的问题。")
        suggestion = "对照机内与机外探测路径，检查入口转发、端口映射和网络连通性，先保留当前服务现场。"
    elif failed_probes:
        target_svcs = list(dict.fromkeys(failed_probe_services or affected))
        svc_text = "、".join(target_svcs) if target_svcs else "目标服务"
        reasons = {entry.latest.result.reason for entry, _ in failed_probes}
        if reasons & _CONTENT_FAILURE_REASONS:
            if rollback_release_id:
                recommendation = "request_rollback"
                inference = f"新版本上线后服务 {svc_text} 响应状态码或内容不符合预期，疑似新版本引入回归缺陷。"
                unknowns.append("尚未区分业务代码回归与新版本配置差异，回滚前需核对数据库迁移兼容性。")
                suggestion = (
                    f"建议优先申请回滚至历史稳定版本 {rollback_release_id} 止损，"
                    f"随后结合服务 {svc_text} 日志创建修复任务定位问题。"
                )
            else:
                recommendation = "request_repair"
                inference = f"服务 {svc_text} 正在运行，但探测返回的状态码或响应内容不符合预期。"
                unknowns.append("尚未区分业务代码缺陷、线上数据状态、环境配置与探测断言设置本身的问题。")
                suggestion = f"查看服务 {svc_text} 的实时日志并核对响应与预期值；若在当前版本上可复现问题，可申请创建修复任务。"
        elif reasons & _CONNECTIVITY_FAILURE_REASONS:
            if rollback_release_id and (set(target_svcs) & restarted_services):
                recommendation = "request_rollback"
                inference = f"新版本上线后服务 {svc_text} 重启仍持续超时或拒绝连接，建议优先回滚恢复。"
                unknowns.append("尚未定位具体阻塞点，回滚前需核对数据库迁移版本。")
                suggestion = f"建议先回滚至历史稳定版本 {rollback_release_id}，再排查新版本的启动和连接异常。"
            elif set(target_svcs) & restarted_services:
                recommendation = "request_repair"
                inference = f"服务 {svc_text} 近期重启后仍持续超时或拒绝连接，可能存在启动缺陷、死锁或资源瓶颈。"
                unknowns.append("尚未定位具体阻塞点，需结合实时日志和资源使用情况排查。")
                suggestion = f"查看服务 {svc_text} 的日志与资源占用，建议基于线上版本创建修复任务排查根因。"
            else:
                recommendation = "request_restart"
                inference = f"服务 {svc_text} 进程仍在运行，但探测连接失败或超时，服务可能已无响应或端口未就绪。"
                unknowns.append("尚未确定是服务进程阻塞还是内部网络与依赖异常所致。")
                suggestion = f"先查看服务 {svc_text} 的实时日志和依赖状态；确认服务假死或无响应后，可申请重启服务 {svc_text}。"
        else:
            recommendation = "inspect"
            inference = f"服务 {svc_text} 的探测未通过，需进一步核查具体故障原因。"
            unknowns.append("现有探测结果不足以区分代码、配置或基础设施问题。")
            suggestion = f"结合服务 {svc_text} 的日志与近期变更记录进一步排查。"
    else:
        inference = "现有信息不足以确定故障发生在哪一层。"
        unknowns.append("仍需核对服务依赖、日志和故障前后的变化。")
        suggestion = "对照服务日志、指标和最近的部署记录，补齐缺失的探测样本。"
    return DiagnosisReport(
        generated_at=effective_now,
        release_id=release_id,
        evidence=tuple(evidence),
        inferences=(inference,),
        unknowns=tuple(unknowns),
        suggestions=(suggestion,),
        recommendation=recommendation,
    )


def _deployed_init_services(connection, binding_row) -> tuple[str, ...]:
    plan_obj = confirmed_plan_record(connection, binding_row)
    if plan_obj is None:
        return ()
    return tuple((plan_obj.value.step_inputs.get("health_verify") or {}).get("init_services") or ())


def record_diagnosis(connection, incident, now=None):
    effective_now = now or incident.updated_at
    row, binding = lock_binding(connection, incident.project_id, incident.binding_id)
    runtime = resolve_environment_runtime(connection, incident.project_id, row, effective_now)
    observation = latest_observation(connection, binding, current_only=True)
    probes = probe_entries(connection, binding, effective_now)
    init_services = _deployed_init_services(connection, row)
    since = effective_now - timedelta(minutes=30)
    restarts = tuple(
        connection.scalars(
            select(environment_restarts.c.value_json)
            .where(
                environment_restarts.c.binding_id == incident.binding_id,
                environment_restarts.c.created_at >= since,
            )
            .order_by(environment_restarts.c.created_at.desc())
            .limit(8)
        )
    )
    release_id, unverified_services = _resolve_live_source_release(incident, runtime)
    rollback_release_id = _rollback_candidate_release(
        connection, incident.project_id, row, release_id, effective_now,
    )
    report = diagnose(
        incident,
        release_id,
        observation,
        probes,
        now=effective_now,
        init_services=init_services,
        recent_restarts=restarts,
        unverified_services=unverified_services,
        rollback_release_id=rollback_release_id,
    ).model_dump(mode="json")

    # 建单时写入初诊报告；若已有已登记的调查轮次或预算，绝不覆盖历史字段。
    inserted = connection.execute(
        insert(incident_investigations)
        .values(
            incident_id=incident.incident_id,
            project_id=incident.project_id,
            report_json=report,
        )
        .on_conflict_do_nothing(index_elements=[incident_investigations.c.incident_id])
    )
    if inserted.rowcount == 0:
        inv = incident_investigations.c
        connection.execute(
            update(incident_investigations)
            .where(
                inv.incident_id == incident.incident_id,
                inv.command_id.is_(None),
                inv.latest_response_id.is_(None),
            )
            .values(report_json=report)
        )
