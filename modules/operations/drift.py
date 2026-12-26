"""对照交付记录核对现场。环境的期望版本和部署状态仍由交付模块维护。"""

from sqlalchemy import insert, select

from modules.delivery.cancel_application import stop_receipt
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets, deployment_closeouts, environment_bindings, environment_revisions, target_observations,
)
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import current_executor_observation
from modules.operations.tables import drift_records
from modules.sync.tables import event_log
from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.operations.drift import DriftDifference, DriftRecord


def latest_drift(connection, binding_id) -> DriftRecord | None:
    records = drift_records.c
    value = connection.scalar(select(records.value_json)
        .join(environment_bindings, environment_bindings.c.binding_id == records.binding_id)
        .join(target_observations, target_observations.c.observation_id == records.observation_id)
        .join(delivery_targets, current_executor_observation(environment_bindings.c.project_id))
        .where(records.binding_id == binding_id, delivery_targets.c.executor_reconciliation["pending"].astext.is_(None))
        .order_by(records.observed_at.desc(), records.observation_id.desc()).limit(1))
    return DriftRecord.model_validate(value) if value else None


def effective_plan_id(binding_id, revision):
    # 归档中断后环境修订号仍会增加，实际运行的服务继续沿用上一次部署。
    r, closed = environment_revisions.c, deployment_closeouts.c
    return (select(r.plan_id).outerjoin(deployment_closeouts, closed.operation_id == r.operation_id)
        .where(r.binding_id == binding_id, r.environment_revision <= revision, closed.operation_id.is_(None))
        .order_by(r.environment_revision.desc()).limit(1).scalar_subquery())


def _desired(connection, row, plan, identity):
    release = read_object(connection, row["project_id"], "release", row["release_id"] or plan.release_id).value
    downtime = plan.step_inputs["service_update"]["downtime_services"]
    services = {}
    for item in release.artifacts:
        # 保留的容器沿用原操作、发布和配置标签，镜像仍须匹配当前发布。
        retained = plan.expected_state.services.get(item.role) if item.role not in downtime else None
        image = item.manifest_digest if identity == "oci_manifest" else item.config_digest
        services[item.role] = ObservedService(loaded_image_id=image, docker_identity_kind=identity,
            manifest_digest=item.manifest_digest, config_digest=item.config_digest, state="running",
            operation_id=retained.operation_id if retained else None,
            release_id=retained.release_id if retained else release.release_id,
            config_revision_id=retained.config_revision_id if retained else row["config_revision_id"])
    migrations = release.definition.deployment_migrations()
    return EnvironmentState(environment_revision=row["environment_revision"], release_id=release.release_id,
        config_revision_id=row["config_revision_id"], services=services,
        database_revision=migrations[-1].revision if migrations else None)


def _differences(expected: EnvironmentState, actual: EnvironmentState, database=None) -> tuple[DriftDifference, ...]:
    changes = []

    def compare(role, field, wanted, found):
        if wanted != found:
            changes.append(DriftDifference(service=role, field=field, expected=wanted, actual=found))

    compare("environment", "environment_revision", str(expected.environment_revision), str(actual.environment_revision))
    # 有服务停机或处于混合版本时，节点会清空汇总字段。按各服务核对，避免把停机误报为版本变化。
    for field in ("release_id", "config_revision_id"):
        if getattr(actual, field) is not None:
            compare("environment", field, getattr(expected, field), getattr(actual, field))
    if "database-revision-unavailable" not in actual.unregistered_resources:
        compare(database or "environment", "database_revision", expected.database_revision, actual.database_revision)
    for role in sorted(expected.services.keys() | actual.services.keys()):
        before, live = expected.services.get(role), actual.services.get(role)
        if not before or not live:
            compare(role, "service", role if before else None, role if live else None)
            continue
        for field in ("loaded_image_id", "manifest_digest", "config_digest", "release_id", "config_revision_id"):
            compare(role, field, getattr(before, field), getattr(live, field))
        if before.operation_id is not None:
            compare(role, "operation_id", before.operation_id, live.operation_id)
    for resource in sorted(actual.unregistered_resources):
        if resource.startswith("unregistered-"):
            compare("environment", "unregistered_resource", None, resource)
    return tuple(changes)


def _deployment(connection, operation, plan, actual, changes, database):
    results = step_results(connection, operation)
    known = stop_receipt(connection, operation) or next(
        (result for result in results.values() if result.status == "failed_known"), None)
    if known and (extra := _differences(known.state, actual, database)):
        return "unexpected", extra

    # 一次更新可以同时出现旧服务和新服务，但同一服务的镜像、配置必须整组对应。
    def component(change):
        if change.service == "environment" or change.field == "database_revision":
            return change.service, change.field
        return change.service, "service"

    # 已确认的迁移和服务更新不能再按旧版本判断。只有更新步骤执行期间，才允许计划中的服务暂时缺失。
    before = plan.expected_state
    for step in ("database_migrate", "service_update"):
        if step in results and results[step].status == "succeeded":
            before = results[step].state
    initial = {component(change) for change in _differences(before, actual, database)}
    update = results.get("service_update")
    for change in changes:
        if (change.field == "service" and change.actual is None and update and update.status != "succeeded"
                and change.service in plan.step_inputs["service_update"]["downtime_services"]):
            continue
        if component(change) in initial:
            return "unexpected", changes
    return ("partial" if known else "planned"), changes


def _classify(connection, row, actual, identity):
    if row["release_id"] is None and row["config_revision_id"] is None:
        changes = _differences(EnvironmentState(environment_revision=row["environment_revision"]), actual)
        return ("unexpected" if changes else "matched"), changes
    plan_id = connection.scalar(select(effective_plan_id(row["binding_id"], row["environment_revision"])))
    plan = read_object(connection, row["project_id"], "plan", plan_id).value
    database = plan.step_inputs["health_verify"].get("database_service")
    changes = _differences(_desired(connection, row, plan, identity), actual, database)
    if row["release_id"] is None:
        # 本机应急交还后，已核实的混合版本记录在对应维护报告中。
        revisions, events = environment_revisions.c, event_log.c
        state = connection.execute(select(events.payload["report"]["state"]).select_from(environment_revisions)
            .join(event_log, events.payload["report"]["gate"]["recovery_operation_id"].astext == revisions.operation_id)
            .where(revisions.binding_id == row["binding_id"],
                revisions.environment_revision == row["environment_revision"],
                events.event_type == "maintenance.reported", events.project_id == row["project_id"])).scalar_one()
        confirmed = EnvironmentState.model_validate(state).model_copy(
            update={"environment_revision": row["environment_revision"]})
        if extra := _differences(confirmed, actual, database):
            return "unexpected", extra
        return "partial", changes
    if row["active_operation_id"]:
        return _deployment(connection, row["active_operation_id"], plan, actual, changes, database)
    return ("unexpected" if changes else "matched"), changes


def record_drift(connection, row, observation, target, *, client=None):
    from modules.operations.incidents import evaluate

    kind, differences = _classify(connection, row, observation.state, target.docker_identity_kind)
    if not observation.reconciled and not differences:
        return
    previous = latest_drift(connection, observation.binding_id)
    if previous and previous.kind == kind and previous.differences == differences:
        return
    record = DriftRecord(drift_id="drift-" + delivery_digest(observation.observation_id)[7:],
        binding_id=observation.binding_id, observation_id=observation.observation_id,
        observed_at=observation.observed_at, kind=kind, differences=differences)
    connection.execute(insert(drift_records).values(drift_id=record.drift_id, binding_id=record.binding_id,
        observation_id=record.observation_id, observed_at=record.observed_at,
        value_json=record.model_dump(mode="json")))
    evaluate(connection, record.binding_id, client=client)
