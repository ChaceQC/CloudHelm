"""正式策略触发告警时，保留当时的交付记录、探测和容器状态。"""

from datetime import timedelta

from sqlalchemy.dialects.postgresql import insert

from modules.delivery.deployment_store import lock_binding
from modules.delivery.target_facts import latest_observation
from modules.operations.investigation_tables import incident_investigations
from modules.operations.sampling import probe_entries
from packages.contracts.p1.investigation import DiagnosisReport


def diagnose(incident, release_id, observation, probes):
    now = incident.updated_at
    evidence, unknowns = [incident.impact], []
    results = {}
    for entry in probes:
        name = "机内" if entry.source == "internal_http" else "机外"
        if entry.coverage != "current":
            unknowns.append(f"{name}探测缺少有效的近期样本。")
            continue
        sample = entry.latest
        results[entry.source] = sample.result
        result = "通过" if sample.result.passed else "失败"
        evidence.append(f"{name}探测在 {sample.observed_at.isoformat()} {result}，耗时 {sample.result.duration_ms} 毫秒。")
    services = {}
    if (observation and observation.reconciled and
            observation.observed_at <= now < observation.observed_at + timedelta(seconds=60)):
        services = observation.state.services
        evidence.append(f"目标机在 {observation.observed_at.isoformat()} 上报了现场状态。")
    backend = services.get("backend") if "postgres" in services else None
    if backend:
        evidence.append("后端容器已停止。" if backend.state == "stopped" else "后端容器正在运行。")
    elif services:
        evidence.extend(f"{role} 服务" + ("正在运行。" if live.state == "running" else "已停止。")
                        for role, live in services.items())
    else:
        unknowns.append("近 60 秒没有核实服务状态。")
    internal, external = results.get("internal_http"), results.get("external_http")
    recommendation = "inspect"
    if incident.source == "drift":
        inference = "现场和交付记录不一致，可能发生了计划外变更。"
        suggestion = "先核对各服务镜像、配置和最近的部署操作。"
    elif backend and backend.state == "stopped":
        recommendation = "request_restart"
        inference = "后端停止可以解释业务请求失败。"
        unknowns.append("尚未确定退出原因，重启后是否能持续提供服务仍需观察。")
        suggestion = "检查退出日志和依赖。确认版本、配置和数据库状态后，可申请按原镜像重启后端。"
    elif external and not external.passed and internal and internal.passed:
        recommendation = "inspect_entry"
        inference = "机内请求成功，优先排查机外入口到服务之间的路径。"
        unknowns.append("还需区分入口转发、网络和探测端自身的问题。")
        suggestion = "对照两侧探测路径，检查入口转发、域名解析和网络连通性，先保留服务现场。"
    elif backend and internal and internal.reason == "assertion_failed":
        recommendation = "request_repair"
        inference = "后端在运行，但机内收到的业务内容不符合预期。"
        unknowns.append("尚未区分数据、配置、断言和代码问题。")
        suggestion = "核对预期值与线上数据。若在相同版本上能复现代码错误，可申请修复。"
    else:
        inference = "现有信息不足以确定故障发生在哪一层。"
        unknowns.append("仍需核对服务依赖和故障前后的变化。")
        suggestion = "对照服务日志、指标和最近的部署记录，补齐缺失的探测样本。"
    return DiagnosisReport(generated_at=now, release_id=release_id, evidence=tuple(evidence),
        inferences=(inference,), unknowns=tuple(unknowns), suggestions=(suggestion,), recommendation=recommendation)


def record_diagnosis(connection, incident):
    row, binding = lock_binding(connection, incident.project_id, incident.binding_id)
    observation = latest_observation(connection, binding, current_only=True)
    probes = probe_entries(connection, binding, incident.updated_at)
    report = diagnose(incident, row["release_id"], observation, probes).model_dump(mode="json")
    connection.execute(insert(incident_investigations).values(
        incident_id=incident.incident_id, report_json=report).on_conflict_do_update(
            index_elements=[incident_investigations.c.incident_id], set_={"report_json": report}))
