"""任务关闭前核对预览访问、独立实例和磁盘回收。"""

from sqlalchemy import and_, or_, select

from modules.collaboration.fact_reads import bounded_rows
from modules.execution.tables import resource_reservations
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents
from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.task_control_contracts import OperationClosureFact


class SandboxOperation(OperationClosureFact):
    environment_id: Identifier | None
    reason_code: Identifier


def release_pending():
    resource = resource_reservations.c
    return or_(
        resource.allocation_json["state"].astext.is_distinct_from("released"),
        resource.receipt_json["state"].astext.not_in(("stopped", "closed_unstarted")),
        resource.receipt_json["disk_reclaimed"].astext.is_distinct_from("true"),
    )


def pending_preview_operations(connection, task_id):
    env, stop = preview_environments.c, preview_environment_intents.c
    grant, resource = preview_authorizations.c, resource_reservations.c
    active = env.state.in_(("preparing", "ready"))
    revoking = select(1).where(
        grant.environment_id == env.environment_id,
        or_(grant.state == "revoking", and_(~active, grant.state == "active")),
    ).exists()
    # 开发预览借用开发环境。停止预览只需等访问撤销，开发资源由它自己的操作核对。
    reservation = env.record_json["resource_reservation_id"].astext
    cleanup = and_(env.record_json["purpose"].astext != "development",
                   reservation.is_not(None), release_pending())
    rows = select(env.environment_id, env.state, stop.operation_id, stop.reason,
                  revoking.label("access_open")).select_from(
        preview_environments.outerjoin(preview_environment_intents, and_(
            stop.environment_id == env.environment_id, stop.action == "stop",
        )).outerjoin(resource_reservations, and_(
            resource.task_id == env.task_id, resource.reservation_id == reservation,
        ))
    ).where(env.task_id == task_id, or_(
        env.state.in_(("preparing", "ready", "stopping")), revoking, cleanup,
    )).order_by(env.environment_id)
    pending = []
    for row in bounded_rows(connection, rows, "engineering_operation_scope_too_large"):
        if row["access_open"]:
            reason = "preview_proxy_revocation_pending"
        elif row["state"] in {"preparing", "ready"}:
            reason = "preview_still_active"
        elif row["state"] == "stopping":
            reason = row["reason"] or "preview_stop_unconfirmed"
        else:
            reason = "preview_resource_stop_unconfirmed"
        pending.append(SandboxOperation(
            operation_ref=EngineeringRef(kind="operation", object_id=row["operation_id"] or row["environment_id"],
                                         revision="p2-preview-r1", authority="sandboxes"),
            owner_kind="task", owner_id=task_id, affects_completion=True,
            closure="stop_requested" if row["state"] == "stopping" else "unknown",
            environment_id=row["environment_id"], reason_code=reason,
        ))
    return tuple(pending)
