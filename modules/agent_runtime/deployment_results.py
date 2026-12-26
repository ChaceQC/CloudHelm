"""部署分析只接受委托中指定的引用。返回已登记的结构化结果，不转发命令、原始日志或连接资料。"""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_queries import deployment_view
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import deployment_approvals, deployment_plans
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.tables import build_runs
from modules.delivery.target_facts import latest_observation, read_target
from modules.sync.tables import event_log
from packages.contracts.agent.deployment_agent import DeploymentReadTarget
from packages.contracts.integration.verification import VerificationReport


def _plan_id(db, project_id, ref):
    if ref.startswith("plan-"):
        p = deployment_plans.c
        return db.scalar(select(p.plan_id).where(p.project_id == project_id, p.plan_id == ref))
    a = deployment_approvals.c
    return db.scalar(select(a.plan_id).where(a.project_id == project_id, a.value_json["operation_id"].astext == ref))


def check_selection(db, project_id, binding_id, result_id):
    if binding_id:
        lock_binding(db, project_id, binding_id)
    if not result_id:
        return
    if result_id.startswith("build-operation-"):
        b = build_runs.c
        found = db.scalar(select(b.operation_id).where(b.project_id == project_id, b.operation_id == result_id))
    elif result_id.startswith("verification-"):
        e = event_log.c
        found = db.scalar(select(e.event_id).where(e.project_id == project_id, e.event_id == result_id,
                                                    e.event_type == "verification.reported"))
    else:
        found = _plan_id(db, project_id, result_id)
        if found and binding_id:
            p = deployment_plans.c
            found = db.scalar(select(p.plan_id).where(p.plan_id == found,
                p.value_json["binding"]["binding_id"].astext == binding_id))
    if not found:
        raise TaskBoundaryError("deployment_result_not_found", status_code=404)


def read_selected(db, project_id, selection, query, observed_refs):
    denied = {"status": "rejected", "code": "deployment_reference_unavailable"}
    if isinstance(query, DeploymentReadTarget):
        if query.binding_id != selection["binding_id"]:
            return denied
        _, binding = lock_binding(db, project_id, query.binding_id)
        target = read_target(db, project_id, binding.target_id, binding.installation_id)
        observation = latest_observation(db, binding, current_only=True)
        if observation is None:
            return {"status": "missing", "code": "target_observation_missing"}
        release_id = observation.state.release_id
        source = read_object(db, project_id, "release", release_id).value.source_commit if release_id else None
        observed_refs.add(observation.observation_id)
        return {"binding_id": binding.binding_id, "platform": target.platform,
                "release_source_commit": source,
                "capacity": target.capacity.model_dump(mode="json"), "steps": target.supported_steps,
                **observation.model_dump(mode="json", include={"observation_id", "observed_at", "reconciled", "state"})}

    ref = query.result_id
    if ref != selection["result_id"]:
        return denied
    if ref.startswith("verification-"):
        e = event_log.c
        report = VerificationReport.model_validate(db.scalar(select(e.payload).where(e.project_id == project_id,
            e.event_id == ref, e.event_type == "verification.reported")))
        checks = [key for key in report.expected_check_ids if (not query.check_id or query.check_id == key)
                  and (not query.service or key.startswith(query.service + "."))]
        if not checks:
            return denied
        data = {"commit": report.source_ref.revision, "build_operation_id": report.build_operation_id,
                "checks": {key: "passed" if key in report.passed_check_ids else
                           "failed" if key in report.failed_check_ids else "missing" for key in checks},
                "failures": [phase.failure_detail for phase in report.phases
                             if phase.failure_detail and set(phase.failed_check_ids).intersection(checks)]}
    elif ref.startswith("build-operation-"):
        _, record = read_build_intent(db, ref)
        roles = record.fixed_inputs.definition.output_roles
        if record.project_id != project_id or query.check_id or query.service and query.service not in roles:
            return denied
        view = build_view(db, record)
        data = {"state": view.state, "commit": record.fixed_inputs.candidate.candidate_commit,
                "services": [query.service] if query.service else roles,
                "exit_code": view.execution.observation.exit_code if view.execution else None}
    else:
        view = deployment_view(db, project_id, _plan_id(db, project_id, ref))
        roles = view.plan.value.normalized_spec.services
        if query.service and query.service not in roles:
            return denied
        checks = view.latest_readiness.checks if view.latest_readiness else ()
        data = {"state": view.status, "plan_id": view.plan.object_id, "services": [query.service] if query.service else list(roles),
                "steps": [step.model_dump(mode="json") for step in view.step_progress
                          if not query.check_id or step.step_id == query.check_id],
                "preflight": [item.model_dump(mode="json", exclude={"detail"}) for item in checks
                              if (not query.check_id or query.check_id == item.code)
                              and (not query.service or item.role in (None, query.service))]}
        if query.check_id and not (data["steps"] or data["preflight"]):
            return denied
    observed_refs.add(ref)
    return {"result_id": ref, **data}
