"""本机应急维护账本与阻断触发器：复用部署账本、绑定锁并覆盖重启与备份操作。"""

from contextlib import ExitStack, contextmanager
from uuid import uuid4

from packages.contracts.maintenance.emergency import EmergencyReceipt, MaintenanceGate
from packages.contracts.nodes.remote_channel import RemotePlan, RemoteStepResult
from .ledger import Ledger, RemoteError


def install(ledger):
    """为主动启用本机应急的节点安装维护会话表与阻断触发器。"""
    if ledger.schema_version != 1:
        raise RemoteError("emergency_requires_current_ledger")
    with ledger.transaction():
        db = ledger.db
        db.execute("""CREATE TABLE IF NOT EXISTS emergency_profiles (
            id TEXT PRIMARY KEY, revision INTEGER NOT NULL, digest TEXT NOT NULL, revoked_at TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS emergency_sessions (
            id TEXT PRIMARY KEY, binding TEXT NOT NULL, original TEXT NOT NULL, gate TEXT NOT NULL,
            opened_at TEXT NOT NULL, opened_by TEXT NOT NULL, plan TEXT, approval TEXT, report TEXT,
            handback_approval TEXT, receipt TEXT)""")
        # 维护期间阻断部署、许可、步骤、重启与备份等全部普通写入。
        for table in ("operations", "grants", "steps", "restart_operations", "backup_operations"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS emergency_block_{table} BEFORE INSERT ON {table}
                WHEN EXISTS (SELECT 1 FROM emergency_sessions WHERE receipt IS NULL)
                BEGIN SELECT RAISE(ABORT, 'remote_maintenance_active'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS emergency_trust BEFORE INSERT ON grants
            WHEN EXISTS (SELECT 1 FROM (SELECT receipt FROM emergency_sessions ORDER BY rowid DESC LIMIT 1)
                WHERE receipt IS NOT NULL AND (
                    (json_extract(NEW.acceptance, '$.grant.binding.generation')
                        = json_extract(receipt, '$.handback.expected_generation') AND
                        json_extract(NEW.acceptance, '$.grant.binding.hub_incarnation')
                        IS NOT json_extract(receipt, '$.handback.current_hub_incarnation')) OR
                    json_extract(NEW.acceptance, '$.grant.binding.generation')
                        < json_extract(receipt, '$.handback.expected_generation')))
            BEGIN SELECT RAISE(ABORT, 'remote_control_identity_stale'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS emergency_trust_restart BEFORE INSERT ON restart_operations
            WHEN EXISTS (SELECT 1 FROM (SELECT receipt FROM emergency_sessions ORDER BY rowid DESC LIMIT 1)
                WHERE receipt IS NOT NULL AND (
                    (json_extract(NEW.acceptance, '$.grant.binding.generation')
                        = json_extract(receipt, '$.handback.expected_generation') AND
                        json_extract(NEW.acceptance, '$.grant.binding.hub_incarnation')
                        IS NOT json_extract(receipt, '$.handback.current_hub_incarnation')) OR
                    json_extract(NEW.acceptance, '$.grant.binding.generation')
                        < json_extract(receipt, '$.handback.expected_generation')))
            BEGIN SELECT RAISE(ABORT, 'remote_control_identity_stale'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS emergency_trust_backup BEFORE INSERT ON backup_operations
            WHEN EXISTS (SELECT 1 FROM (SELECT receipt FROM emergency_sessions ORDER BY rowid DESC LIMIT 1)
                WHERE receipt IS NOT NULL AND (
                    NEW.acceptance IS NULL OR
                    json_extract(NEW.acceptance, '$.grant.binding.generation') IS NULL OR
                    (json_extract(NEW.acceptance, '$.grant.binding.generation')
                        = json_extract(receipt, '$.handback.expected_generation') AND
                        json_extract(NEW.acceptance, '$.grant.binding.hub_incarnation')
                        IS NOT json_extract(receipt, '$.handback.current_hub_incarnation')) OR
                    json_extract(NEW.acceptance, '$.grant.binding.generation')
                        < json_extract(receipt, '$.handback.expected_generation')))
            BEGIN SELECT RAISE(ABORT, 'remote_control_identity_stale'); END""")


def _paired(ledger):
    return isinstance(ledger, Ledger) and ledger.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_sessions'").fetchone()


def check_normal_binding(ledger, binding_id: str, generation: int, environment_revision: int) -> None:
    """按绑定维度校验本机未处于应急维护期且控制面身份未过期，供重启与备份恢复复用。"""
    if not _paired(ledger):
        return
    row = ledger.db.execute("SELECT receipt FROM emergency_sessions ORDER BY rowid DESC LIMIT 1").fetchone()
    if row is None:
        return
    if row["receipt"] is None:
        raise RemoteError("remote_maintenance_active")
    receipt = EmergencyReceipt.model_validate_json(row["receipt"])
    if (
        generation < receipt.handback.expected_generation
        or (
            binding_id == receipt.handback.resource_scope[0]
            and environment_revision < receipt.environment_revision
        )
    ):
        raise RemoteError("remote_control_identity_stale")


def check_normal(ledger, deployment):
    if not _paired(ledger):
        return
    plan = deployment.plan
    check_normal_binding(
        ledger,
        plan.binding.binding_id,
        plan.generation,
        plan.expected_state.environment_revision,
    )


def is_recovered(ledger, operation_id):
    return bool(_paired(ledger) and ledger.db.execute(
        "SELECT 1 FROM emergency_sessions WHERE original=? AND receipt IS NOT NULL", (operation_id,)).fetchone())


def observed_revision(ledger, deployment, state):
    """交还增加环境版本，保留从实际服务、容器标签和数据库查出的内容。"""
    if not _paired(ledger):
        return state
    row = ledger.db.execute("SELECT receipt FROM emergency_sessions WHERE original=? AND receipt IS NOT NULL "
        "ORDER BY rowid DESC LIMIT 1", (deployment.operation_id,)).fetchone()
    if not row:
        return state
    receipt = EmergencyReceipt.model_validate_json(row["receipt"])
    return state.model_copy(update={"environment_revision": receipt.environment_revision})


def original(ledger, operation):
    row = ledger.db.execute("SELECT * FROM operations WHERE id=?", (operation,)).fetchone()
    if not row:
        raise RemoteError("remote_original_operation_missing")
    deployment = RemotePlan.model_validate_json(row["payload"])
    if (deployment.operation_id != operation or deployment.plan_digest != row["digest"]
            or deployment.plan.binding.binding_id != row["binding"]):
        raise RemoteError("remote_original_operation_binding_invalid")
    return deployment, row["status"]


def lock(ledger, registration, operation, authority):
    db = ledger.db
    with ledger.transaction():
        deployment, status = original(ledger, operation)
        plan, profile = deployment.plan, authority.profile
        binding = plan.binding
        scope = (binding.binding_id, binding.installation_id)
        now = authority.check()
        if (not set(scope) <= set(profile.resource_scope) or binding.installation_id != registration.installation_id
                or binding.target_id != registration.target_id or plan.executor_instance != registration.executor_instance
                or plan.generation != registration.generation or status == "closed_retained"):
            raise RemoteError("emergency_scope_invalid")
        latest = db.execute("SELECT id FROM operations WHERE binding=? ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,)).fetchone()
        if latest is None or latest[0] != operation:
            raise RemoteError("emergency_original_not_current")
        existing = db.execute("SELECT gate FROM emergency_sessions WHERE receipt IS NULL").fetchone()
        if existing:
            gate = MaintenanceGate.model_validate_json(existing[0])
            if (gate.original_operation_id, gate.profile_id, gate.profile_revision) != (
                    operation, profile.profile_id, profile.revision):
                raise RemoteError("remote_maintenance_active")
            return gate
        check_normal(ledger, deployment)
        gate = MaintenanceGate(maintenance_id="maintenance-" + uuid4().hex, installation_id=profile.installation_id,
            executor_instance=profile.executor_instance, profile_id=profile.profile_id, profile_revision=profile.revision,
            local_admin_identity=profile.local_admin_identity, resource_scope=scope, original_operation_id=operation)
        db.execute("INSERT INTO emergency_sessions(id,binding,original,gate,opened_at,opened_by) VALUES (?,?,?,?,?,?)",
            (gate.maintenance_id, binding.binding_id, operation, gate.model_dump_json(), now.isoformat(), authority.proof))
        db.execute("UPDATE grants SET closed=1 WHERE closed=0 AND id NOT IN (SELECT grant_id FROM steps)")
        return gate


@contextmanager
def stopped(ledger, gate):
    """先阻止新启动，再获取普通部署用的锁。已有进程持锁或步骤结果不明就保留维护锁。"""
    db, operation = ledger.db, gate.original_operation_id
    with ExitStack() as stack:
        for row in db.execute("SELECT DISTINCT binding FROM operations ORDER BY binding"):
            stack.enter_context(ledger.locked(row[0]))
        deployment, status = original(ledger, operation)
        if (db.execute("SELECT 1 FROM operations WHERE id!=? AND status NOT IN "
                "('succeeded','stopped','closed_retained')", (operation,)).fetchone()
                or db.execute("SELECT 1 FROM closeouts WHERE receipt IS NULL").fetchone()
                or db.execute("SELECT 1 FROM steps JOIN operations ON operation=id "
                    "WHERE operations.status!='closed_retained' AND (steps.status NOT IN ('succeeded','failed_known') "
                    "OR result IS NULL)").fetchone()
                or db.execute("SELECT 1 FROM restart_operations WHERE status='unknown'").fetchone()
                or db.execute("SELECT 1 FROM backup_operations WHERE status IN ('running', 'unknown')").fetchone()):
            raise RemoteError("emergency_execution_unresolved")
        results = {}
        steps = {item.step_id: item for item in deployment.plan.steps}
        for row in db.execute("SELECT * FROM steps WHERE operation=?", (operation,)):
            result = RemoteStepResult.model_validate_json(row["result"])
            if (result.operation_id != operation or result.plan_digest != deployment.plan_digest
                    or result.step_id != row["step"] or result.input_digest != row["digest"]
                    or result.step_id not in steps or result.input_digest != steps[result.step_id].input_digest
                    or result.executor_instance != deployment.plan.executor_instance
                    or result.generation != deployment.plan.generation
                    or result.grant_id != row["grant_id"] or result.status != row["status"]):
                raise RemoteError("remote_result_binding_invalid")
            results[result.step_id] = result.status
        if status not in ("active", "stopping", "succeeded", "stopped"):
            raise RemoteError("emergency_original_not_current")
        if "database_migrate" in steps and not deployment.plan.recovery_of and results.get("database_migrate") != "succeeded":
            raise RemoteError("deployment_recovery_migration_unconfirmed")
        complete = all(results.get(step) == "succeeded" for step in steps)
        if status == "succeeded" and not complete:
            raise RemoteError("emergency_execution_unresolved")
        yield deployment, "succeeded" if complete else "stopped"
