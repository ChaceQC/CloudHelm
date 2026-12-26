"""调查工具只读本轮授权的故障、建单固化来源、当前环境运行态与诊断证据。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import resolve_environment_runtime
from modules.delivery.target_facts import latest_observation
from modules.operations.evidence import read_window
from modules.operations.sampling import probe_entries
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import DiagnosisReport


def _incident_live_source_snapshot(incident: Incident) -> dict:
    """提取建单时固化的线上来源，与环境当前实际运行态分开展示。"""
    if incident.live_source is not None:
        return incident.live_source.model_dump(mode="json")
    return {
        "version_status": "confirmed" if incident.confirmed_release_id else "unverified",
        "confirmed_plan_id": incident.confirmed_plan_id,
        "confirmed_operation_id": incident.confirmed_operation_id,
        "confirmed_release_id": incident.confirmed_release_id,
        "confirmed_services": list(incident.confirmed_services),
    }


def _current_runtime_snapshot(runtime) -> dict | None:
    if runtime is None:
        return None
    return {
        "version_status": runtime.version_status,
        "observation_status": runtime.observation_status,
        "observation_id": runtime.observation_id,
        "observed_at": runtime.observed_at.isoformat() if runtime.observed_at else None,
        "confirmed_release_id": runtime.confirmed_release_id,
        "effective_release_id": runtime.effective_release_id,
        "active_operation_id": runtime.active_operation_id,
        "observation_issues": list(runtime.observation_issues),
        "services": {
            name: {
                "state": svc.state,
                "status": svc.status,
                "origin_release_id": svc.origin_release_id,
                "origin_config_revision_id": svc.origin_config_revision_id,
                "origin_plan_id": svc.origin_plan_id,
                "origin_operation_id": svc.origin_operation_id,
                "issue_codes": list(svc.issue_codes),
            }
            for name, svc in sorted(runtime.services.items())
        },
    }


def _load_current_runtime(db, project_id: str, binding_id: str, now):
    binding_row = db.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if binding_row is None:
        return None
    return resolve_environment_runtime(db, project_id, binding_row, now)


def read_investigation_tool(db, row, route, arguments, now):
    project_id, release = row["project_id"], row["release"]
    incident = Incident.model_validate(row["incident_json"])
    report = DiagnosisReport.model_validate(row["report_json"])
    binding = EnvironmentBinding.model_validate(row["binding_json"])
    if route == "incident.read":
        runtime = _load_current_runtime(db, project_id, binding.binding_id, now)
        return {
            "incident": incident.model_dump(
                mode="json",
                include={
                    "incident_id",
                    "source",
                    "reason",
                    "impact",
                    "status",
                    "affected_services",
                    "first_failed_at",
                    "opened_at",
                },
            ),
            "incident_live_source": _incident_live_source_snapshot(incident),
            "current_runtime": _current_runtime_snapshot(runtime),
            "report": row["report_json"],
            "now": now.isoformat(),
            "services": list(release.runtime.services),
            "probes": [
                entry.model_dump(mode="json", include={"source", "coverage", "latest"})
                for entry in probe_entries(db, binding, now)
            ],
        }
    if route == "incident.version":
        runtime = _load_current_runtime(db, project_id, binding.binding_id, now)
        observation = latest_observation(db, binding, current_only=True)
        return {
            "release_id_at_diagnosis": report.release_id,
            "investigation_release_id": row["release_id"],
            "source_commit": release.source_commit,
            "current_confirmed_release_id": (
                runtime.confirmed_release_id if runtime is not None else row["current_release_id"]
            ),
            "current_effective_release_id": runtime.effective_release_id if runtime is not None else None,
            "version_status": runtime.version_status if runtime is not None else "unknown",
            "incident_live_source": _incident_live_source_snapshot(incident),
            "current_runtime": _current_runtime_snapshot(runtime),
            "now": now.isoformat(),
            "observation": (
                observation.model_dump(
                    mode="json",
                    include={"observed_at": True, "reconciled": True, "state": {"services", "environment_revision"}},
                )
                if observation
                else None
            ),
        }
    if route == "incident.evidence":
        if arguments.service not in release.runtime.services:
            return {"status": "rejected", "code": "incident_service_unavailable"}
        end = min(now, report.generated_at + timedelta(minutes=5))
        window = read_window(db, project_id, binding.binding_id, arguments.service, end_epoch=int(end.timestamp()))
        data = window.model_dump(mode="json", exclude={"logs", "events", "metrics"})
        data["truncated"] |= len(window.logs) > 12 or len(window.events) > 12 or len(window.metrics) > 30
        data["logs"] = [log.model_dump(mode="json") for log in window.logs[-12:]]
        data["events"] = [event.model_dump(mode="json") for event in window.events[-12:]]
        data["metrics"] = [metric.model_dump(mode="json") for metric in window.metrics[-30:]]
        return data
    raise TaskBoundaryError("agent_tool_not_allowed", status_code=403)
