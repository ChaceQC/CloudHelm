"""人工和自动多轮只读调查按故障登记授权，每轮独立留档并共用首次调查确定的预算。"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import resolve_environment_runtime
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.responses import record_incident_response
from modules.operations.tables import incidents
from modules.sync.events import append_event
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import (
    InvestigationRunItem,
    InvestigationStarted,
    InvestigationView,
)
from packages.contracts.tasks.requests import TaskBudget

_MAX_INVESTIGATION_ITEMS = 64


def _investigation(db, project_id: str, incident_id: str, *, lock: bool):
    link, item = incident_investigations.c, incidents.c
    query = (
        select(
            incident_investigations,
            item.binding_id,
            item.status,
            item.value_json.label("incident_json"),
        )
        .select_from(incident_investigations.join(incidents))
        .where(
            link.incident_id == incident_id,
            link.project_id == project_id,
            item.project_id == project_id,
        )
    )
    row = db.execute(query.with_for_update() if lock else query).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("incident_not_found", status_code=404)
    binding_row = db.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == row["binding_id"],
        )
    ).mappings().one_or_none()
    if binding_row is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    return {
        **row,
        "binding_row": dict(binding_row),
        "binding_json": binding_row["value_json"],
        "current_release_id": binding_row["confirmed_release_id"],
    }


def _resolve_active_release(db, project_id: str, binding_row, incident: Incident, now):
    """通过统一环境运行态解析当前可用于调查的线上 Release。"""
    runtime = resolve_environment_runtime(db, project_id, binding_row, now)
    if runtime.version_status == "confirmed":
        return runtime.effective_release_id or runtime.confirmed_release_id, runtime
    if runtime.version_status == "mixed":
        selected = incident.affected_services or tuple(sorted(runtime.services))
        if not selected:
            return None, runtime
        matched: set[str] = set()
        for svc_name in selected:
            svc = runtime.services.get(svc_name)
            if (
                svc is None
                or svc.state == "missing"
                or svc.status in {"unverified", "drifted"}
                or not svc.origin_release_id
            ):
                return None, runtime
            matched.add(svc.origin_release_id)
        if len(matched) == 1:
            return next(iter(matched)), runtime
        return None, runtime
    # 兼容尚无节点观测或仅登记确认版本的场景：以环境绑定上的已确认版本为准。
    return binding_row.get("confirmed_release_id"), runtime


def _extract_handoff(run_detail, result_json):
    if run_detail.state != "succeeded" or run_detail.reason_code != "agent_diagnosis_ready":
        return None, None
    handoff = result_json.get("handoff") if isinstance(result_json, dict) else None
    if not isinstance(handoff, dict):
        return None, None
    summary = handoff["summary"] + "\n建议　" + handoff["next_action"]
    return summary, handoff.get("requested_action")


def authorize_investigation(uow, actor, incident_id):
    """入队和运行前按当前调查轮次检查操作者、故障状态和当前线上版本。"""
    db, project_id = uow.connection, actor.source_scope.project_id
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "incident.respond")
    authorize_current(uow, actor, resource, "resource.read")
    row = _investigation(db, project_id, incident_id, lock=True)
    if row["status"] not in {"investigating", "observing"}:
        raise TaskBoundaryError("incident_not_active")

    run_table = incident_investigation_runs.c
    run_row = db.execute(
        select(incident_investigation_runs).where(
            run_table.incident_id == incident_id,
            run_table.project_id == project_id,
            run_table.command_id == actor.command_id,
        )
    ).mappings().one_or_none()
    if run_row is not None:
        target_release_id = run_row["release_id"]
        budget_amount = run_row["budget_amount"]
        budget_currency = run_row["budget_currency"]
        command_id = run_row["command_id"]
        response_id = run_row["response_id"]
    else:
        if row["command_id"] != actor.command_id:
            raise TaskBoundaryError("agent_input_not_current")
        target_release_id = row["release_id"] or row["report_json"].get("release_id")
        budget_amount = row["budget_amount"]
        budget_currency = row["budget_currency"]
        command_id = row["command_id"]
        response_id = row["latest_response_id"]

    if not target_release_id:
        raise TaskBoundaryError("investigation_release_missing")
    incident = Incident.model_validate(row["incident_json"])
    now = db.scalar(select(func.clock_timestamp()))
    current_release_id, _ = _resolve_active_release(db, project_id, row["binding_row"], incident, now)
    if current_release_id != target_release_id:
        raise TaskBoundaryError("investigation_release_changed")
    release = read_object(db, project_id, "release", target_release_id).value
    return {
        **row,
        "command_id": command_id,
        "response_id": response_id,
        "release_id": target_release_id,
        "current_release_id": current_release_id,
        "budget_amount": budget_amount,
        "budget_currency": budget_currency,
        "release": release,
    }, decision


def investigation_view(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, resource, "resource.read")
        row = _investigation(db, project_id, incident_id, lock=False)
        report = row["report_json"]
        can_respond = True
        try:
            authorize_current(uow, actor, resource, "incident.respond")
        except IdentityError as error:
            if error.code != "permission_denied":
                raise
            can_respond = False

        incident = Incident.model_validate(row["incident_json"])
        now = db.scalar(select(func.clock_timestamp()))
        current_release_id, _ = _resolve_active_release(db, project_id, row["binding_row"], incident, now)

        run_table = incident_investigation_runs.c
        run_rows = db.execute(
            select(incident_investigation_runs)
            .where(run_table.project_id == project_id, run_table.incident_id == incident_id)
            .order_by(run_table.created_at.asc(), run_table.response_id.asc())
            .limit(_MAX_INVESTIGATION_ITEMS)
        ).mappings().all()

        result_by_run: dict[str, dict | None] = {}
        if run_rows:
            r = agent_runs.c
            for rid, rjson in db.execute(
                select(r.run_id, r.result_json).where(r.run_id.in_([item["run_id"] for item in run_rows]))
            ).tuples().all():
                result_by_run[rid] = rjson

        items: list[InvestigationRunItem] = []
        for item_row in run_rows:
            run_detail = None
            summary = requested_action = None
            try:
                run_detail = query_agent_run_in_uow(uow, None, item_row["run_id"], incident_id=incident_id)
                summary, requested_action = _extract_handoff(run_detail, result_by_run.get(item_row["run_id"]))
            except TaskBoundaryError:
                run_detail = None
            items.append(
                InvestigationRunItem(
                    response_id=item_row["response_id"],
                    command_id=item_row["command_id"],
                    origin=item_row["origin"],
                    run_id=item_row["run_id"],
                    session_id=item_row["session_id"] or (run_detail.session_id if run_detail else None),
                    release_id=item_row["release_id"],
                    observation_id=item_row["observation_id"],
                    budget=TaskBudget(amount=item_row["budget_amount"], currency=item_row["budget_currency"]),
                    created_by=item_row["created_by"],
                    created_at=item_row["created_at"],
                    run=run_detail,
                    run_state=run_detail.state if run_detail else None,
                    reason_code=run_detail.reason_code if run_detail else None,
                    agent_summary=summary,
                    agent_requested_action=requested_action,
                )
            )

        base_can_start = (
            can_respond
            and row["status"] in {"investigating", "observing"}
            and current_release_id is not None
        )

        if not items:
            if not row["command_id"]:
                return InvestigationView(
                    incident_id=incident_id,
                    report=report,
                    can_start=base_can_start,
                    latest_response_id=row["latest_response_id"],
                    items=(),
                )
            # 兼容升级前只写入 incident_investigations.command_id 的历史记录。
            r = agent_runs.c
            found = db.execute(
                select(r.run_id, r.result_json)
                .join(agent_sessions)
                .where(agent_sessions.c.incident_id == incident_id, r.source_command_id == row["command_id"])
            ).one_or_none()
            if found is None:
                return InvestigationView(
                    incident_id=incident_id,
                    report=report,
                    can_start=base_can_start,
                    latest_response_id=row["latest_response_id"],
                    items=(),
                )
            run_id, result_json = found
            run_detail = query_agent_run_in_uow(uow, None, run_id, incident_id=incident_id)
            summary, requested_action = _extract_handoff(run_detail, result_json)
            budget_limit = Decimal(row["budget_amount"])
            spent = Decimal(run_detail.budget.effective_budget_cost)
            budget_ok = spent <= budget_limit if budget_limit == 0 else spent < budget_limit
            can_start = (
                base_can_start
                and run_detail.state not in {"queued", "running"}
                and not run_detail.budget.unknown_request_count
                and budget_ok
            )
            return InvestigationView(
                incident_id=incident_id,
                report=report,
                can_start=can_start,
                budget=TaskBudget(amount=row["budget_amount"], currency=row["budget_currency"]),
                run=run_detail,
                run_id=run_id,
                run_state=run_detail.state,
                reason_code=run_detail.reason_code,
                agent_summary=summary,
                agent_requested_action=requested_action,
                latest_response_id=row["latest_response_id"],
                items=(),
            )

        latest = items[-1]
        has_active_run = any(item.run_state in {"queued", "running"} for item in items)
        budget_amount = row["budget_amount"] or latest.budget.amount
        budget_currency = row["budget_currency"] or latest.budget.currency
        budget_ok = True
        unknown_pending = False
        if latest.run is not None:
            unknown_pending = bool(latest.run.budget.unknown_request_count)
            budget_limit = Decimal(budget_amount)
            spent = Decimal(latest.run.budget.effective_budget_cost)
            budget_ok = spent <= budget_limit if budget_limit == 0 else spent < budget_limit
        can_start = base_can_start and not has_active_run and not unknown_pending and budget_ok
        return InvestigationView(
            incident_id=incident_id,
            report=report,
            can_start=can_start,
            budget=TaskBudget(amount=budget_amount, currency=budget_currency),
            run=latest.run,
            run_id=latest.run_id,
            run_state=latest.run_state,
            reason_code=latest.reason_code,
            agent_summary=latest.agent_summary,
            agent_requested_action=latest.agent_requested_action,
            latest_response_id=row["latest_response_id"] or latest.response_id,
            items=tuple(items),
        )


def start_investigation(agents, actor, project_id, incident_id, body, key):
    with UnitOfWork(agents.engine) as uow:
        return queue_investigation(uow, agents, actor, project_id, incident_id, body, key)


def queue_investigation(uow, agents, actor, project_id, incident_id, body, key, *, automatic=False):
    db = uow.connection
    assert_runtime_ready(db, role=agents.runtime_role)
    resource = AuthoritativeResource(project_id, "project", project_id)
    auth = authorize_current(uow, actor, resource, "incident.respond").envelope
    authorize_current(uow, actor, resource, "resource.read")
    row = _investigation(db, project_id, incident_id, lock=True)

    # 自动调查每起故障只自动触发一次，不影响后续人工或补充调查。
    if automatic:
        run_table = incident_investigation_runs.c
        already_auto = db.scalar(
            select(run_table.response_id)
            .where(
                run_table.project_id == project_id,
                run_table.incident_id == incident_id,
                run_table.origin == "automatic",
            )
            .limit(1)
        )
        if already_auto is not None:
            return None

    intent = CommandIntent(
        request_schema_revision="investigation-r2",
        caller=actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=auth.action,
        expected_resource_revision=0,
    )
    request = DeliveryCommandBody(target_id=incident_id, request=body.model_dump(mode="json"))
    command = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=key,
        request_digest=request_digest(intent, request),
    )
    if replay := lock_and_get(db, command):
        return InvestigationStarted.model_validate(replay.result)

    if row["budget_amount"] is not None and (row["budget_amount"], row["budget_currency"]) != (
        body.budget.amount,
        body.budget.currency,
    ):
        raise TaskBoundaryError("investigation_budget_mismatch")
    if row["status"] not in {"investigating", "observing"}:
        raise TaskBoundaryError("incident_not_active")

    incident = Incident.model_validate(row["incident_json"])
    now = db.scalar(select(func.clock_timestamp()))
    current_release_id, runtime = _resolve_active_release(db, project_id, row["binding_row"], incident, now)
    report_release_id = row["report_json"].get("release_id")
    if current_release_id is None:
        if report_release_id is not None:
            raise TaskBoundaryError("investigation_release_changed")
        raise TaskBoundaryError("investigation_release_missing")

    run_id = "agent-run-" + command.command_id
    session_id = "agent-session-" + command.command_id
    response_id = "resp-inv-" + command.command_id
    origin = "automatic" if automatic else "manual"
    actor_user_id = actor.principal.subject_id

    result = InvestigationStarted(
        incident_id=incident_id,
        run_id=run_id,
        response_id=response_id,
    )
    save_result(db, command, result, status_code=202, authorization=auth)

    record_incident_response(
        db,
        incident_id=incident_id,
        project_id=project_id,
        binding_id=row["binding_id"],
        kind="investigation",
        origin=origin,
        target_kind="agent_run",
        target_id=run_id,
        observation_id=runtime.observation_id,
        observed_at=runtime.observed_at,
        environment_revision=int(row["binding_row"]["environment_revision"]),
        release_id=current_release_id,
        created_by=actor_user_id,
        command_id=command.command_id,
        metadata={
            "session_id": session_id,
            "budget_amount": body.budget.amount,
            "budget_currency": body.budget.currency,
        },
        response_id=response_id,
        created_at=now,
    )
    db.execute(
        insert(incident_investigation_runs).values(
            response_id=response_id,
            incident_id=incident_id,
            project_id=project_id,
            release_id=current_release_id,
            observation_id=runtime.observation_id,
            command_id=command.command_id,
            session_id=session_id,
            run_id=run_id,
            origin=origin,
            budget_amount=body.budget.amount,
            budget_currency=body.budget.currency,
            created_by=actor_user_id,
            created_at=now,
        )
    )
    db.execute(
        update(incident_investigations)
        .where(incident_investigations.c.incident_id == incident_id)
        .values(
            latest_response_id=response_id,
            command_id=command.command_id,
            release_id=current_release_id,
            budget_amount=body.budget.amount,
            budget_currency=body.budget.currency,
        )
    )
    agents.queue_readonly_run_in_uow(uow, command.command_id, body, incident_id=incident_id)
    append_event(
        db,
        command_id=command.command_id,
        project_id=project_id,
        aggregate_kind="incident_investigation",
        aggregate_id=incident_id,
        aggregate_version=row["incident_json"]["revision"],
        event_type="incident.investigation_requested",
        schema_version="investigation-r2",
        payload=result,
    )
    return result
