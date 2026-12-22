"""只允许查询当前调查任务对应的故障，模型不能选择项目、环境或远端地址。"""

from datetime import timedelta

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.target_facts import latest_observation
from modules.operations.evidence import read_window
from modules.operations.investigation_tables import incident_investigations
from modules.operations.sampling import probe_entries
from modules.operations.tables import incidents
from packages.contracts.p1.delivery_records import EnvironmentBinding
from packages.contracts.p1.incidents import Incident
from packages.contracts.p1.investigation import DiagnosisReport


def read_investigation_tool(db, task, route, arguments, now):
    project_id = task["project_id"]
    link, env = incident_investigations.c, environment_bindings.c
    row = db.execute(select(incidents.c.value_json.label("incident"), link.report_json,
                            env.value_json.label("binding"), env.release_id)
        .select_from(incident_investigations.join(incidents).join(environment_bindings))
        .where(link.task_id == task["task_id"], incidents.c.project_id == project_id, env.project_id == project_id)
        ).one_or_none()
    if row is None:
        raise TaskBoundaryError("investigation_not_found", status_code=404)
    incident = Incident.model_validate(row.incident)
    report = DiagnosisReport.model_validate(row.report_json)
    binding = EnvironmentBinding.model_validate(row.binding)
    if route in ("incident.read", "incident.version"):
        release = read_object(db, project_id, "release", report.release_id).value if report.release_id else None
    if route == "incident.read":
        return {"incident": incident.model_dump(mode="json", include={
                    "incident_id", "source", "reason", "impact", "status", "first_failed_at", "opened_at"}),
                "report": row.report_json, "now": now.isoformat(),
                "services": list(release.runtime.services) if release else [],
                "probes": [entry.model_dump(mode="json", include={"source", "coverage", "latest"})
                           for entry in probe_entries(db, binding, now)]}
    if route == "incident.version":
        observation = latest_observation(db, binding, current_only=True)
        return {"release_id_at_diagnosis": report.release_id, "source_commit": release.source_commit if release else None,
                "current_expected_release_id": row.release_id, "now": now.isoformat(),
                "observation": observation.model_dump(mode="json", include={
                    "observed_at": True, "reconciled": True, "state": {"services", "environment_revision"},
                }) if observation else None}
    if route == "incident.evidence":
        end = min(now, report.generated_at + timedelta(minutes=5))
        window = read_window(db, project_id, binding.binding_id, arguments.service, end_epoch=int(end.timestamp()))
        data = window.model_dump(mode="json", exclude={"logs", "events", "metrics"})
        data["truncated"] |= len(window.logs) > 12 or len(window.events) > 12 or len(window.metrics) > 30
        data["logs"] = [log.model_dump(mode="json") for log in window.logs[-12:]]
        data["events"] = [event.model_dump(mode="json") for event in window.events[-12:]]
        data["metrics"] = [metric.model_dump(mode="json") for metric in window.metrics[-30:]]
        return data
    raise TaskBoundaryError("agent_tool_not_allowed", status_code=403)
