"""交还前核对原操作、服务来源和数据库，保留混合版本的实际状态。"""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import cancellation_status, stop_receipt
from modules.delivery.closeout_application import operation_closed, original_deployment
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.delivery.remote_store import step_results
from modules.delivery.remote_tables import remote_grants
from modules.sync.tables import event_log


def lock_original(connection, project_id, report):
    gate = report.gate
    original, plan, approval = original_deployment(connection, project_id, gate.original_operation_id)
    row, binding = lock_binding(connection, project_id, report.plan.binding_id)
    revision = connection.scalar(select(environment_revisions.c.environment_revision).where(
        environment_revisions.c.operation_id == gate.original_operation_id,
        environment_revisions.c.binding_id == binding.binding_id,
        environment_revisions.c.plan_id == plan.object_id))
    if row["active_operation_id"] == approval.operation_id:
        binding_matches = (
            row["target_plan_id"] in (None, plan.object_id)
            and row["target_release_id"] == plan.value.release_id
            and row["target_config_revision_id"] == approval.config_revision_id
        )
    elif row["active_operation_id"] is None:
        binding_matches = (
            row["confirmed_operation_id"] == approval.operation_id
            and row["confirmed_plan_id"] == plan.object_id
            and row["confirmed_release_id"] == plan.value.release_id
            and row["confirmed_config_revision_id"] == approval.config_revision_id
        )
    else:
        binding_matches = False
    if (plan.digest != report.original_plan_digest or plan.value.binding != binding
            or report.target_id != binding.target_id or gate.installation_id != binding.installation_id
            or gate.executor_instance != plan.value.executor_instance or report.generation != plan.value.generation
            or revision != row["environment_revision"] or not binding_matches
            or operation_closed(connection, approval.operation_id)):
        raise TaskBoundaryError("emergency_binding_invalid")
    return original, plan.value, revision


def reconcile_original(connection, plan, report):
    operation = report.gate.original_operation_id
    results = step_results(connection, operation)
    if (report.outcome != "succeeded" or report.state.unregistered_resources
            or any(result.status in {"unknown", "running"} for result in results.values())):
        raise TaskBoundaryError("emergency_reconciliation_required")
    complete = all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps)
    if complete != (report.original_status == "succeeded"):
        raise TaskBoundaryError("emergency_reconciliation_required")
    if not complete:
        if (
            not plan.recovery_of
            and "database_migrate" in plan.step_inputs
            and ("database_migrate" not in results or results["database_migrate"].status != "succeeded")
        ):
            raise TaskBoundaryError("deployment_recovery_migration_unconfirmed")
        if not stop_receipt(connection, operation):
            issued = set(connection.scalars(select(remote_grants.c.id).where(remote_grants.c.operation_id == operation)))
            started = {result.grant_id for result in results.values()}
            if (not started <= issued or set(report.closed_grant_ids) != issued - started
                    or len(report.closed_grant_ids) != len(issued - started)):
                raise TaskBoundaryError("emergency_reconciliation_required")
    bindings = environment_bindings.c
    conflict = select(bindings.binding_id).where(
        bindings.value_json["installation_id"].astext == report.gate.installation_id,
        bindings.active_operation_id != operation)
    recovery = select(environment_revisions.c.operation_id).where(
        environment_revisions.c.operation_id == report.gate.recovery_operation_id)
    if (cancellation_status(connection, operation) == "cancel_requested"
            or connection.scalar(select(conflict.exists() | recovery.exists()))):
        raise TaskBoundaryError("emergency_reconciliation_required")


def reconcile_services(connection, plan, report, revision):
    recovery, state = report.plan, report.state
    before, role = recovery.before, recovery.service
    health = plan.step_inputs["health_verify"]
    required_services = set(health.get("required_services", ()))
    init_services = set(health.get("init_services", ()))
    expected_services = required_services | init_services
    expected_db_rev = health.get("database_revision")
    if (
        before.environment_revision != revision
        or state.environment_revision != revision
        or state.database_revision != expected_db_rev
        or before.database_revision != state.database_revision
        or not (required_services <= set(state.services) <= expected_services)
        or before.services.keys() != state.services.keys()
        or role not in state.services
        or role in init_services
        or any(
            (service.state not in {"completed", "running"} if name in init_services else service.state != "running")
            for name, service in state.services.items()
        )
        or any(service != before.services[name] for name, service in state.services.items() if name != role)
    ):
        raise TaskBoundaryError("emergency_reconciliation_required")
    if recovery.action == "controlled_restart":
        if state.services[role] != before.services[role].model_copy(update={"state": "running"}):
            raise TaskBoundaryError("emergency_reconciliation_required")
    elif state.services[role].operation_id != recovery.source_operation_id:
        raise TaskBoundaryError("emergency_reconciliation_required")

    for name, service in state.services.items():
        if service.operation_id is None:
            raise TaskBoundaryError("emergency_reconciliation_required")
        _, source, approval = original_deployment(connection, plan.project_id, service.operation_id)
        origin = source.value
        if (origin.binding != plan.binding or origin.release_id != service.release_id
                or approval.config_revision_id != service.config_revision_id
                or service.docker_identity_kind != plan.docker_identity_kind
                or origin.step_inputs["service_update"]["expected_loaded_image_ids"].get(name) != service.loaded_image_id
                or origin.step_inputs["service_update"]["expected_config_digests"].get(name) != service.config_digest):
            raise TaskBoundaryError("emergency_reconciliation_required")
        manifest = read_object(connection, plan.project_id, "release", origin.release_id).value
        if not any(item.role == name and item.manifest_digest == service.manifest_digest for item in manifest.artifacts):
            raise TaskBoundaryError("emergency_reconciliation_required")
        if name == role and recovery.source_operation_id:
            current = read_object(connection, plan.project_id, "release", plan.release_id).value
            results = step_results(connection, recovery.source_operation_id)
            if (source.digest != recovery.source_plan_digest or origin.configuration != plan.configuration
                    or origin.expected_state.environment_revision >= plan.expected_state.environment_revision
                    or not all(s.step_id in results and results[s.step_id].status == "succeeded" for s in origin.steps)
                    or current.definition.deployment_migrations() != manifest.definition.deployment_migrations()
                    or before.services[role].config_revision_id != service.config_revision_id):
                raise TaskBoundaryError("deployment_recovery_incompatible")
    if state.release_id is not None or state.config_revision_id is not None:
        if (state.release_id != plan.release_id or state.config_revision_id != plan.configuration.configuration.config_revision_id
                or any(service.loaded_image_id != plan.step_inputs["service_update"]["expected_loaded_image_ids"][name]
                       for name, service in state.services.items())):
            raise TaskBoundaryError("emergency_reconciliation_required")


def mixed_release(connection, project_id, row, observation):
    """混合版本只允许从已交还的现场重编，按原数据库版本检查新迁移链。"""
    from modules.delivery.emergency_store import maintenance_record

    revisions = environment_revisions.c
    current = connection.execute(select(revisions.plan_id, event_log.c.aggregate_id)
        .join(event_log, event_log.c.payload["report"]["gate"]["recovery_operation_id"].astext == revisions.operation_id)
        .where(revisions.binding_id == row["binding_id"], revisions.environment_revision == row["environment_revision"],
            event_log.c.project_id == project_id, event_log.c.event_type == "maintenance.reported")).one_or_none()
    if current is None:
        raise TaskBoundaryError("replan_required")
    _, record = maintenance_record(connection, project_id, current.aggregate_id)
    if (record.receipt is None or record.receipt.environment_revision != row["environment_revision"]
            or record.report.plan.binding_id != row["binding_id"]
            or record.report.state.model_copy(update={"environment_revision": row["environment_revision"]}) != observation.state):
        raise TaskBoundaryError("replan_required")
    plan = read_object(connection, project_id, "plan", current.plan_id).value
    return read_object(connection, project_id, "release", plan.release_id).value
