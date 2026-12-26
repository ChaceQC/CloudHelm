"""从每轮最后一条检查记录判断验收实例是否仍在运行或等待清理。"""

from sqlalchemy import and_, or_, select

from modules.collaboration.fact_reads import bounded_rows
from modules.execution.operation_index import engineering_operations
from modules.execution.tables import resource_reservations
from modules.sandboxes.cleanup import SandboxOperation, release_pending
from modules.sync.tables import event_log
from packages.contracts.common.references import EngineeringRef
from packages.contracts.integration.product_checks import ProductCheck
from packages.contracts.integration.verification import VERIFICATION_SCHEMA


def latest_final_checks(*filters):
    event = event_log.c
    return select(event.command_id, event.payload, event.created_at).where(
        event.aggregate_kind == "product_check",
        event.payload[("request", "attempt_id")].astext.is_not(None), *filters,
    ).distinct(event.command_id).order_by(event.command_id, event.aggregate_version.desc()).subquery()


def pending_verification_operations(connection, task_id):
    op = engineering_operations.c
    checks = latest_final_checks(event_log.c.command_id.in_(select(op.record_id).where(
        op.kind == "final_check", op.owner_kind == "task", op.owner_id == task_id,
    )))
    run = checks.c.payload
    resource = resource_reservations.c
    rows = select(run).select_from(checks.outerjoin(
        resource_reservations, resource.reservation_id == run["reservation_id"].astext,
    )).where(or_(
        run["state"].astext.in_(("queued", "running")),
        and_(run["state"].astext == "unknown", run["stage"].astext == "cleanup"),
        and_(resource.reservation_id.is_not(None), release_pending()),
    )).order_by(checks.c.command_id)
    pending = []
    for row in bounded_rows(connection, rows, "engineering_operation_scope_too_large"):
        check = ProductCheck.model_validate(row["payload"])
        cleaning = check.stage in {"cleaning", "cleanup"} or check.state not in {"queued", "running"}
        pending.append(SandboxOperation(
            operation_ref=EngineeringRef(kind="operation", object_id=check.operation_id,
                                         revision=VERIFICATION_SCHEMA, authority="integration"),
            owner_kind="task", owner_id=task_id, affects_completion=True,
            closure="stop_requested" if cleaning else "running",
            environment_id=check.command_id + "-environment" if check.reservation_id else None,
            reason_code=(check.reason_code or "verification_cleanup_unconfirmed") if cleaning else "verification_running",
        ))
    return tuple(pending)
