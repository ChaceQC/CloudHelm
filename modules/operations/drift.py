"""对照交付记录核对现场。环境的期望版本和部署状态仍由交付模块维护。"""

from sqlalchemy import insert, select

from modules.delivery.cancel_application import stop_receipt
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets, environment_bindings, environment_revisions, target_observations,
)
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import current_executor_observation
from modules.operations.tables import drift_records
from modules.sync.tables import event_log
from packages.contracts.p1.delivery_records import EnvironmentState, ObservedService
from packages.contracts.p1.drift import DriftDifference, DriftRecord


def latest_drift(connection, binding_id) -> DriftRecord | None:
    records = drift_records.c
    value = connection.scalar(select(records.value_json)
        .join(environment_bindings, environment_bindings.c.binding_id == records.binding_id)
        .join(target_observations, target_observations.c.observation_id == records.observation_id)
        .join(delivery_targets, current_executor_observation(environment_bindings.c.project_id))
        .where(records.binding_id == binding_id, delivery_targets.c.executor_reconciliation["pending"].astext.is_(None))
        .order_by(records.observed_at.desc(), records.observation_id.desc()).limit(1))
    return DriftRecord.model_validate(value) if value else None


def _desired(connection, row, release_id, identity):
    revision = row["environment_revision"]
    if release_id is None:
        return EnvironmentState(environment_revision=revision)
    release = read_object(connection, row["project_id"], "release", release_id).value
    services = {}
    for item in release.artifacts:
        image = item.manifest_digest if identity == "oci_manifest" else item.config_digest
        services[item.role] = ObservedService(loaded_image_id=image, docker_identity_kind=identity,
            manifest_digest=item.manifest_digest, config_digest=item.config_digest, state="running",
            release_id=release_id, config_revision_id=row["config_revision_id"])
    migrations = release.definition.deployment_migrations()
    return EnvironmentState(environment_revision=revision, release_id=release_id,
        config_revision_id=row["config_revision_id"], services=services,
        database_revision=migrations[-1].revision if migrations else None)


def _differences(expected: EnvironmentState, actual: EnvironmentState) -> tuple[DriftDifference, ...]:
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
        compare("postgres", "database_revision", expected.database_revision, actual.database_revision)
    for role in sorted(expected.services.keys() | actual.services.keys()):
        before, live = expected.services.get(role), actual.services.get(role)
        if not before or not live:
            compare(role, "service", role if before else None, role if live else None)
            continue
        for field in ("loaded_image_id", "manifest_digest", "config_digest"):
            compare(role, field, getattr(before, field), getattr(live, field))
        # 升级时复用的 PostgreSQL 容器保留原发布和配置标签。节点仍会报告实际配置被改动。
        if role != "postgres":
            compare(role, "release_id", before.release_id, live.release_id)
            compare(role, "config_revision_id", before.config_revision_id, live.config_revision_id)
        elif "configuration-drift-postgres" in actual.unregistered_resources:
            compare(role, "config_revision_id", before.config_revision_id, live.config_revision_id)
    for resource in sorted(actual.unregistered_resources):
        if resource.startswith("unregistered-"):
            compare("environment", "unregistered_resource", None, resource)
    return tuple(changes)


def _deployment(connection, row, actual, changes):
    operation = row["active_operation_id"]
    plan_id = connection.scalar(select(environment_revisions.c.plan_id).where(
        environment_revisions.c.operation_id == operation))
    plan = read_object(connection, row["project_id"], "plan", plan_id).value
    results = step_results(connection, operation)
    known = stop_receipt(connection, operation) or next(
        (result for result in results.values() if result.status == "failed_known"), None)
    if known and (extra := _differences(known.state, actual)):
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
    initial = {component(change) for change in _differences(before, actual)}
    update = results.get("service_update")
    for change in changes:
        if (change.field == "service" and change.actual is None and update and update.status != "succeeded"
                and change.service in plan.step_inputs["service_update"]["downtime_services"]):
            continue
        if component(change) in initial:
            return "unexpected", changes
    return ("partial" if known else "planned"), changes


def _classify(connection, row, actual, identity):
    release_id = row["release_id"]
    if release_id is None and row["config_revision_id"] is not None:
        # 本机应急交还后，已核实的混合版本记录在对应维护报告中。
        revisions, events = environment_revisions.c, event_log.c
        plan_id, state = connection.execute(select(revisions.plan_id, events.payload["report"]["state"])
            .join(event_log, events.payload["report"]["gate"]["recovery_operation_id"].astext == revisions.operation_id)
            .where(revisions.binding_id == row["binding_id"],
                revisions.environment_revision == row["environment_revision"],
                events.event_type == "maintenance.reported", events.project_id == row["project_id"])).one()
        confirmed = EnvironmentState.model_validate(state).model_copy(
            update={"environment_revision": row["environment_revision"]})
        if extra := _differences(confirmed, actual):
            return "unexpected", extra
        release_id = read_object(connection, row["project_id"], "plan", plan_id).value.release_id
        return "partial", _differences(_desired(connection, row, release_id, identity), actual)
    changes = _differences(_desired(connection, row, release_id, identity), actual)
    if row["active_operation_id"]:
        return _deployment(connection, row, actual, changes)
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
