"""从合并队列、预览实例和资源预留读取工程操作的进度。"""

from sqlalchemy import select

from modules.execution.tables import resource_reservations
from modules.integration.merge_tables import merge_queue
from modules.queries.project_operation_support import operation_fields, to_utc
from modules.sandboxes.preview_access_tables import preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents
from packages.contracts.queries.project_operations import ProjectOperationDetailView, ProjectOperationSummary


def _views(db, project_id, records):
    kind = next(iter(records.values()))["kind"]
    if kind == "merge":
        q = merge_queue.c
        rows = db.execute(
            select(q.entry_id, q.state, q.target_branch, q.record_json["attempt_id"].astext).where(
                q.project_id == project_id,
                q.entry_id.in_(records),
            )
        )
        for entry, state, branch, attempt in rows:
            yield ProjectOperationDetailView(
                summary=ProjectOperationSummary(
                    **operation_fields(records[entry]),
                    state=state,
                    object_id=attempt,
                    summary=f"合入 {branch}",
                    created_at=to_utc(records[entry]["created_at"]),
                ),
                detail={"entry_id": entry, "attempt_id": attempt, "target_branch": branch},
            )
    elif kind in {"preview", "preview_stop"}:
        intent, env = preview_environment_intents.c, preview_environments.c
        rows = db.execute(
            select(
                intent.operation_id,
                intent.action,
                intent.reason,
                intent.updated_at,
                env.environment_id,
                env.state,
                env.record_json["purpose"].astext.label("purpose"),
                env.record_json["resource_reservation_id"].astext.label("reservation_id"),
            )
            .select_from(preview_environment_intents.join(preview_environments))
            .where(env.project_id == project_id, intent.operation_id.in_(records))
        )
        for row in rows:
            op = records[row.operation_id]
            yield ProjectOperationDetailView(
                summary=ProjectOperationSummary(
                    **operation_fields(op),
                    state=row.state,
                    action=row.action,
                    object_id=row.environment_id,
                    code=row.reason,
                    updated_at=to_utc(row.updated_at),
                    created_at=to_utc(op["created_at"]),
                ),
                detail={
                    "environment_id": row.environment_id,
                    "purpose": row.purpose,
                    "reservation_id": row.reservation_id,
                },
            )
    else:
        r = resource_reservations.c
        allocations = dict(db.execute(select(r.operation_id, r.allocation_json).where(r.operation_id.in_(records))).all())
        for key, op in records.items():
            allocation = allocations.get(key)
            yield ProjectOperationDetailView(
                summary=ProjectOperationSummary(
                    **operation_fields(op),
                    object_id=op["record_id"],
                    state=allocation["state"] if allocation else "accepted",
                    created_at=to_utc(op["created_at"]),
                ),
                detail={"allocation": allocation},
            )


def collect_execution(db, ctx, records):
    return [view.summary for view in _views(db, ctx.project_id, records)]


def detail_execution(db, operation):
    return next(_views(db, operation["project_id"], {operation["operation_id"]: operation}), None)
