"""离线还原只允许维护账号操作，DBOS 在整个核对期间保持停机。"""

import os
from uuid import uuid4

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.engine import Connection

from database.readiness import (
    DatabaseNotReady, RuntimeBaseline, assert_recovery_baseline, assert_schema_ready, require_maintenance_role,
)
from database.tables import runtime_baseline
from database.uow import require_transaction
from modules.delivery.remote_tables import remote_credentials
from modules.execution.tables import resource_pools, resource_runner_credentials, resource_runners
from modules.identity.tables import audit_records, delegations, device_sessions
from modules.sync.tables import streams
from modules.workflow.recovery_compare import compare_targets, compare_tasks, task_inventory
from modules.workflow.recovery_inventory import inspect_execution
from modules.workflow.tables import workflow_bindings
from packages.contracts.p1.resource_protocol import canonical_digest


def _audit(connection, recovery_id, action, installation_id, scope):
    connection.execute(insert(audit_records).values(
        decision_id=uuid4().hex, audit_session_id=recovery_id, action=action,
        authentication_source="maintenance", caller_kind="human", subject_id=f"linux-uid:{os.geteuid()}",
        scope_json=scope, target_json={"installation_id": installation_id},
        outcome="allowed", reason_code="maintenance_applied",
    ))


def _require_offline(connection):
    if connection.scalar(text(
        "SELECT EXISTS (SELECT FROM pg_stat_activity WHERE datname = current_database() "
        "AND usename IN ('cloudhelm_api', 'cloudhelm_worker'))"
    )):
        raise DatabaseNotReady("recovery_runtime_still_connected")


def isolate_restored_hub(connection: Connection, *, installation_id: str) -> str:
    """在开放运行账号连接前单独提交。即使版本核对失败，也不能撤销隔离。"""
    require_transaction(connection)
    require_maintenance_role(connection)
    _require_offline(connection)
    changed = connection.execute(update(runtime_baseline).where(
        runtime_baseline.c.installation_id == installation_id, runtime_baseline.c.mode == "ready",
    ).values(mode="recovery_required"))
    if changed.rowcount != 1:
        raise DatabaseNotReady("recovery_installation_or_mode_mismatch")
    revoked = {}
    for table in (device_sessions, delegations):
        revoked[table.name] = connection.execute(update(table).where(
            table.c.revoked_at.is_(None),
        ).values(revoked_at=func.now(), revision=table.c.revision + 1)).rowcount
    for table in (resource_runner_credentials, remote_credentials):
        revoked[table.name] = connection.execute(update(table).where(
            table.c.revoked.is_(False),
        ).values(revoked=True)).rowcount
    connection.execute(update(streams).values(stream_id=func.gen_random_uuid().cast(streams.c.stream_id.type),
                                              retained_from=streams.c.last_cursor))
    recovery_id = uuid4().hex
    _audit(connection, recovery_id, "maintenance.hub.isolate", installation_id, {"revoked": revoked})
    return recovery_id


def _current_recovery(connection):
    recovery_id = connection.scalar(select(audit_records.c.audit_session_id).where(
        audit_records.c.action == "maintenance.hub.isolate", audit_records.c.outcome == "allowed",
    ).order_by(audit_records.c.created_at.desc()).limit(1))
    if not recovery_id:
        raise DatabaseNotReady("recovery_isolation_missing")
    return recovery_id


def recovery_status(connection: Connection, client, recovery_id: str) -> dict:
    """只查询本次还原批准的工作流，运行中的新任务不属于本次恢复范围。"""
    require_maintenance_role(connection)
    if _current_recovery(connection) != recovery_id:
        raise DatabaseNotReady("recovery_identity_mismatch")
    audit = audit_records.c
    approval = connection.execute(select(audit.scope_json, audit.created_at).where(
        audit.audit_session_id == recovery_id, audit.action == "maintenance.hub.authorize",
        audit.outcome == "allowed",
    )).one_or_none()
    if approval is None:
        baseline = assert_recovery_baseline(connection)
        return {"status": "recovery_required", "recovery_id": recovery_id,
                "installation_id": baseline.installation_id, "workflows": []}

    baseline = assert_schema_ready(connection)
    scope = approval.scope_json
    ids = scope["workflows"]
    bindings = workflow_bindings.c
    business = {row.workflow_id: row for row in connection.execute(select(
        bindings.workflow_id, bindings.business_kind, bindings.business_id,
    ).where(bindings.workflow_id.in_(ids)))}
    # DBOS 把空筛选视为查询全部。查不到的工作流保留编号，不能算作成功。
    states = {item.workflow_id: item.status for item in client.list_workflows(
        workflow_ids=ids, load_input=False, load_output=False,
    )} if ids else {}
    return {
        "status": "authorized", "recovery_id": recovery_id, "installation_id": baseline.installation_id,
        "authorized_at": approval.created_at.isoformat(), "review_digest": scope["review_digest"],
        "remote_installations": scope["remote_installations"], "runner_pools": sorted(scope["retired_pools"]),
        "workflows": [{"workflow_id": key, "state": states.get(key),
                       "business_kind": business[key].business_kind if key in business else None,
                       "business_id": business[key].business_id if key in business else None} for key in ids],
    }


def confirm_restored_hub(connection: Connection, *, recovery_id: str, manifest_sha256: str) -> RuntimeBaseline:
    """还原工具须在同一事务内核对返回的版本、Git、制品和文件，失败时回滚本次登记。"""
    baseline = assert_recovery_baseline(connection)
    if _current_recovery(connection) != recovery_id:
        raise DatabaseNotReady("recovery_identity_mismatch")
    _audit(connection, recovery_id, "maintenance.hub.verified", baseline.installation_id,
           {"manifest_sha256": manifest_sha256})
    return baseline


def current_task_inventory(connection):
    """只查询原安装停写后的当前库。还原库处于 recovery_required，不能用作自身的对照。"""
    require_maintenance_role(connection)
    baseline = assert_schema_ready(connection)
    _require_offline(connection)
    return task_inventory(connection, baseline.installation_id)


def inspect_hub(connection, client, *, switching=False, current_tasks=None, target_inventories=(), frozen=None):
    if switching:
        require_maintenance_role(connection)
        baseline = assert_schema_ready(connection)
    else:
        baseline = assert_recovery_baseline(connection)
    _require_offline(connection)
    report = inspect_execution(connection, client, baseline.installation_id)
    if switching:
        if report["workflows"]:
            report["blockers"]["unfinished_workflows"] = [item["workflow_id"] for item in report["workflows"]]
        return report
    recovery_id = _current_recovery(connection)
    verified = connection.scalar(select(audit_records.c.scope_json).where(
        audit_records.c.audit_session_id == recovery_id, audit_records.c.action == "maintenance.hub.verified",
        audit_records.c.outcome == "allowed",
    ))
    if not verified:
        report["blockers"]["backup_verification_missing"] = True
    report.update(hub_incarnation=recovery_id, manifest_sha256=verified["manifest_sha256"] if verified else None)
    if frozen:
        current_tasks = frozen.inventory
        if frozen.manifest_sha256 != report["manifest_sha256"]:
            raise DatabaseNotReady("recovery_inventory_backup_mismatch")
        report["frozen_inventory"] = {"freeze_id": frozen.freeze_id, "captured_at": frozen.captured_at.isoformat(),
                                      "digest": canonical_digest(frozen.model_dump(mode="json"))}
        if frozen.handback_approvals:
            from modules.delivery.emergency_recovery import confirmed_handback

            confirmed = confirmed_handback(connection, recovery_id, report["frozen_inventory"]["digest"])
            if confirmed:
                report["confirmed_handback"] = confirmed
            report["handback_approvals"] = {key: {
                "project_id": item.project_id, "installation_id": item.report.gate.installation_id,
                "command_id": item.command.command_id, "event_id": item.event_id,
                "recovery_result_digest": item.decision.recovery_result_digest,
            } for key, item in frozen.handback_approvals.items()}
    compare_tasks(connection, report, current_tasks)
    compare_targets(connection, report, target_inventories)
    return {**report, "review_digest": canonical_digest(report)}


def _rebind_runners(connection, report, registrations):
    """与每个 Runner 宿主核对已换绑的完整登记，保留所有旧操作和预留。"""
    pools = {row["host_resource_pool_id"]: row for row in report["runner_pools"]}
    retired = {}
    for host in registrations:
        pool = host.registrations[0].pool
        pool_id = pool.pool.host_resource_pool_id
        if pool_id not in pools or pool_id in retired:
            raise DatabaseNotReady("recovery_pool_scope_mismatch")
        old = pools[pool_id]
        changes = {"hub_incarnation": report["hub_incarnation"],
                   "resource_generation": old["resource_generation"] + 1}
        stored = connection.scalar(select(resource_pools.c.registration_json).where(
            resource_pools.c.host_resource_pool_id == pool_id,
        ))
        expected = {row.executor_instance_id: row.registration_json | changes for row in connection.execute(
            select(resource_runners).where(resource_runners.c.host_resource_pool_id == pool_id))}
        if (pool.model_dump(mode="json") != stored | changes or len(expected) != len(host.registrations)
                or expected.keys() != set(pool.pool.executor_instance_ids)):
            raise DatabaseNotReady("recovery_pool_registration_mismatch")
        for entry in host.registrations:
            runner_id = entry.runner.executor_instance_id
            payload = entry.runner.model_dump(mode="json")
            if entry.pool != pool or expected.pop(runner_id, None) != payload:
                raise DatabaseNotReady("recovery_runner_registration_mismatch")
            connection.execute(update(resource_runners).where(
                resource_runners.c.executor_instance_id == runner_id,
            ).values(registration_json=payload))
        connection.execute(update(resource_pools).where(
            resource_pools.c.host_resource_pool_id == pool_id,
        ).values(registration_json=stored | changes))
        retired[pool_id] = old
    if pools.keys() != retired.keys():
        raise DatabaseNotReady("recovery_pool_registration_required")
    return retired


def reconcile_completion(uow, client, *, review_digest, task_id, git_root, frozen, target_inventories):
    """补记一条已查明的完成记录。仍然保持隔离，服务启动需要另行核对和授权。"""
    from modules.collaboration.recovery import restore_completion

    db = uow.connection
    review = inspect_hub(db, client, frozen=frozen, target_inventories=target_inventories)
    if review["review_digest"] != review_digest:
        raise DatabaseNotReady("recovery_review_changed")
    blockers = review["blockers"]
    record = frozen.completions.get(task_id)
    if (not record or set(blockers) != {"changed_tasks", "changed_operations"}
            or blockers["changed_operations"] != ["commands", "events"]
            or [item["task_id"] for item in blockers["changed_tasks"]] != [task_id]
            or record.report.task_id != task_id or review["workflows"]):
        raise DatabaseNotReady("recovery_completion_scope_mismatch")
    restore_completion(uow, record, git_root)
    again = inspect_hub(db, client, frozen=frozen, target_inventories=target_inventories)
    if again["blockers"]:
        raise DatabaseNotReady("recovery_unresolved")
    scope = {"review_digest": review_digest, "frozen_inventory": review["frozen_inventory"],
             "task_id": task_id, "report_id": record.report.report_id, "event_id": record.event_id,
             "command_id": record.report.completion_command.envelope.command_id,
             "commit": record.report.basis.integrated_source_ref.revision}
    _audit(db, review["hub_incarnation"], "maintenance.hub.restore_completion", review["installation_id"], scope)
    return {"status": "recovery_required", "recovery_id": review["hub_incarnation"], **scope}


def reconcile_handback(uow, client, *, review_digest, maintenance_id, frozen, target_inventories):
    """只补记原审批。目标机尚未签名交还，仍须保留维护锁和还原隔离。"""
    from modules.delivery.emergency_recovery import restore_handback_approval

    db = uow.connection
    review = inspect_hub(db, client, frozen=frozen, target_inventories=target_inventories)
    if review["review_digest"] != review_digest:
        raise DatabaseNotReady("recovery_review_changed")
    record = frozen.handback_approvals.get(maintenance_id)
    if not record or record.report.gate.maintenance_id != maintenance_id or review["workflows"]:
        raise DatabaseNotReady("recovery_handback_scope_mismatch")
    installation = record.report.gate.installation_id
    pending = {installation: {"maintenance": True, "operations": [], "unexpected_bindings": []}}
    if (review["blockers"] != {"changed_operations": ["commands", "events", "targets"], "target_unresolved": pending}
            or review.get("pending_maintenance") != {installation: {maintenance_id: record.decision.recovery_result_digest}}):
        raise DatabaseNotReady("recovery_handback_scope_mismatch")
    target = next(item for item in target_inventories if item.installation_id == installation)
    if target.states.get(record.report.plan.binding_id) != record.report.state:
        raise DatabaseNotReady("recovery_handback_state_mismatch")
    restore_handback_approval(uow, record)
    # 首次审批在 Hub 登记下一执行器版本，目标机须等本机管理员确认后才换版本。
    again = inspect_hub(db, client, frozen=frozen, target_inventories=target_inventories)
    if again["blockers"] != {"target_unresolved": pending, "target_inventory_mismatch": [installation]}:
        raise DatabaseNotReady("recovery_unresolved")
    scope = {"review_digest": review_digest, "frozen_inventory": review["frozen_inventory"],
             "maintenance_id": maintenance_id, **review["handback_approvals"][maintenance_id]}
    _audit(db, review["hub_incarnation"], "maintenance.hub.restore_handback_approval", review["installation_id"], scope)
    return {"status": "recovery_required", "recovery_id": review["hub_incarnation"], **scope}


def authorize_recovery(connection, client, *, review_digest, workflows, targets, registrations,
                       current_tasks=None, target_inventories=(), frozen=None):
    """仅当本次核对的全部在途工作都允许恢复时，才开放整个 Hub。"""
    report = inspect_hub(connection, client, current_tasks=current_tasks,
                         target_inventories=target_inventories, frozen=frozen)
    if review_digest != report["review_digest"]:
        raise DatabaseNotReady("recovery_review_changed")
    if report["blockers"]:
        raise DatabaseNotReady("recovery_unresolved")
    if sorted(workflows) != [item["workflow_id"] for item in report["workflows"]]:
        raise DatabaseNotReady("recovery_workflow_scope_mismatch")
    if sorted(targets) != sorted({item["installation_id"] for item in report["remote_targets"]}):
        raise DatabaseNotReady("recovery_remote_scope_mismatch")
    retired = _rebind_runners(connection, report, registrations)
    _audit(connection, report["hub_incarnation"], "maintenance.hub.authorize", report["installation_id"], {
        "review_digest": review_digest, "workflows": workflows, "remote_installations": targets,
        "task_inventory_digest": report.get("task_inventory_digest"),
        "frozen_inventory": report.get("frozen_inventory"),
        "target_inventory_digests": report["target_inventory_digests"],
        "confirmed_handback": report.get("confirmed_handback"),
        "retired_pools": retired,
    })
    result = connection.execute(update(runtime_baseline).where(
        runtime_baseline.c.mode == "recovery_required",
    ).values(mode="ready"))
    if result.rowcount != 1:
        raise DatabaseNotReady("recovery_not_isolated")
    database = connection.scalar(text("SELECT quote_ident(current_database())"))
    connection.exec_driver_sql(f"GRANT CONNECT ON DATABASE {database} TO cloudhelm_api, cloudhelm_worker")
    return {"status": "ready", "installation_id": report["installation_id"],
            "recovery_id": report["hub_incarnation"], "review_digest": review_digest}
