"""故障修复应急预算单独申请和审批，适配同故障多条修复任务。请求预留和迟到的结算始终归原预算。"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.agent_runtime.billing_totals import fee_totals
from modules.agent_runtime.tables import agent_model_requests
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.delivery.deployment_application import delivery_context
from modules.identity.actors import AuthenticatedActor
from modules.identity.tables import role_bindings
from modules.operations.application import read_incident
from modules.operations.budget_tables import emergency_budgets
from modules.operations.repair_tables import incident_repairs
from modules.sync.events import append_event
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, canonical_decimal, request_digest
from packages.contracts.operations.controls import EmergencyBudget, EmergencyBudgetList


def _amount(value):
    return canonical_decimal(format(value, "f")) if value is not None else None


def _view(row, now, *, fees=None, active=True):
    fields = dict(row)
    fields["amount"] = _amount(row["amount"])
    if row["status"] != "rejected" and now >= row["expires_at"]:
        fields["status"] = "expired"
    used = fees.effective_budget_cost if fees else Decimal(0)
    balance = max(Decimal(0), row["amount"] - used) if active and fields["status"] == "approved" else Decimal(0)
    return EmergencyBudget(
        **fields,
        effective_budget_cost=_amount(used),
        remaining_budget=_amount(balance),
        unknown_request_count=fees.unknown_request_count if fees else 0,
        unknown_reserved_cost=_amount(fees.unknown_reserved_cost) if fees else "0",
        known_calculated_cost=_amount(fees.known_calculated_cost) if fees else None,
        known_billed_cost=_amount(fees.known_billed_cost) if fees else None,
    )


def change_budget(engine, actor, project_id, incident_id, key, body, *, budget_id=None):
    if budget_id and not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("emergency_budget_requires_human", status_code=403)
    action = "incident.approve" if budget_id else "incident.request"
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, action).authorization.envelope
        intent = CommandIntent(
            request_schema_revision="budget-r1",
            caller=actor.principal,
            scope=auth.scope,
            target=auth.target,
            action=action,
            expected_resource_revision=0,
        )
        request = DeliveryCommandBody(
            target_id=budget_id,
            request={"incident_id": incident_id, **body.model_dump(mode="json")},
        )
        command = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=key,
            request_digest=request_digest(intent, request),
        )
        if previous := lock_and_get(db, command):
            return EmergencyBudget.model_validate(previous.result)

        repair = incident_repairs.c
        fund = emergency_budgets.c
        if budget_id:
            target_task_id = db.scalar(
                select(fund.task_id).where(fund.budget_id == budget_id, fund.incident_id == incident_id)
            )
            if not target_task_id:
                raise TaskBoundaryError("emergency_budget_not_pending")
        else:
            target_task_id = body.task_id

        linked_task_id = db.scalar(
            select(repair.task_id).where(
                repair.project_id == project_id,
                repair.incident_id == incident_id,
                repair.task_id == target_task_id,
            )
        )
        if not linked_task_id:
            raise TaskBoundaryError("incident_repair_mismatch")

        task = read_task(db, linked_task_id, for_update=True)
        item = read_incident(db, project_id, incident_id)
        if item.status not in ("investigating", "observing") or task["ordinary_progress_closed"]:
            raise TaskBoundaryError("incident_repair_not_active")
        now = db.scalar(select(func.clock_timestamp()))
        if budget_id:
            row = (
                db.execute(
                    update(emergency_budgets)
                    .where(
                        fund.budget_id == budget_id,
                        fund.incident_id == incident_id,
                        fund.task_id == linked_task_id,
                        fund.status == "pending",
                        fund.expires_at > now,
                    )
                    .values(
                        status=body.decision,
                        decision_command_id=command.command_id,
                        decided_by=auth.caller.subject_id,
                        decided_at=now,
                    )
                    .returning(emergency_budgets)
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise TaskBoundaryError("emergency_budget_not_pending")
        else:
            if body.expires_at <= now:
                raise TaskBoundaryError("emergency_budget_expired", status_code=422)
            if body.currency != read_declaration(db, task).budget.currency:
                raise TaskBoundaryError("agent_budget_currency_unsupported", status_code=422)
            row = (
                db.execute(
                    insert(emergency_budgets)
                    .values(
                        budget_id="budget-" + uuid4().hex,
                        incident_id=incident_id,
                        task_id=linked_task_id,
                        amount=Decimal(body.amount),
                        currency=body.currency,
                        expires_at=body.expires_at,
                        reason=body.reason,
                        command_id=command.command_id,
                        requested_by=auth.caller.subject_id,
                        created_at=now,
                        status="pending",
                    )
                    .returning(emergency_budgets)
                )
                .mappings()
                .one()
            )
        value = _view(row, now)
        append_event(
            db,
            command_id=command.command_id,
            project_id=project_id,
            aggregate_kind="emergency_budget",
            aggregate_id=value.budget_id,
            aggregate_version=2 if budget_id else 1,
            event_type="emergency_budget." + value.status,
            schema_version="budget-event-r1",
            payload=value,
        )
        save_result(db, command, value, status_code=200 if budget_id else 201, authorization=auth)
        return value


def read_budgets(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        item = read_incident(db, project_id, incident_id)
        fund, request = emergency_budgets.c, agent_model_requests.c
        requests = (
            select(request.request_record_id, request.reserved_cost, fund.budget_id, fund.currency)
            .select_from(emergency_budgets.join(agent_model_requests))
            .where(fund.incident_id == incident_id)
            .subquery()
        )
        totals = fee_totals(requests, requests.c.currency).add_columns(requests.c.budget_id).group_by(requests.c.budget_id)
        fees = {row.budget_id: row for row in db.execute(totals)}
        rows = db.execute(
            select(emergency_budgets)
            .where(fund.incident_id == incident_id)
            .order_by(fund.created_at.desc())
        ).mappings()
        role = role_bindings.c
        grants = {
            action
            for actions in db.scalars(
                select(role.actions).where(
                    role.project_id == project_id,
                    role.user_id == actor.principal.subject_id,
                    role.revoked_at.is_(None),
                )
            )
            for action in actions
        }
        now = db.scalar(select(func.clock_timestamp()))
        active = item.status in ("investigating", "observing")
        return EmergencyBudgetList(
            items=tuple(_view(row, now, fees=fees.get(row["budget_id"]), active=active) for row in rows),
            can_request=auth.role == "project_owner" or "incident.request" in grants,
            can_approve=auth.role == "project_owner" or "incident.approve" in grants,
        )
