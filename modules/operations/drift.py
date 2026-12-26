"""对照环境运行态和已确认交付记录核对现场漂移，不再自行推算生效计划。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import insert, select

from modules.delivery.cancel_application import stop_receipt
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets,
    environment_bindings,
    environment_revisions,
    target_observations,
)
from modules.delivery.environment_state import resolve_environment_runtime
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import current_executor_observation
from modules.operations.tables import drift_records
from modules.releases.validation_recipe import delivery_digest
from modules.sync.tables import event_log
from packages.contracts.deployments.records import DeploymentPlan, EnvironmentState, ObservedService
from packages.contracts.operations.drift import DriftDifference, DriftRecord


def latest_drift(connection, binding_id) -> DriftRecord | None:
    records = drift_records.c
    value = connection.scalar(
        select(records.value_json)
        .join(environment_bindings, environment_bindings.c.binding_id == records.binding_id)
        .join(target_observations, target_observations.c.observation_id == records.observation_id)
        .join(delivery_targets, current_executor_observation(environment_bindings.c.project_id))
        .where(records.binding_id == binding_id, delivery_targets.c.executor_reconciliation["pending"].astext.is_(None))
        .order_by(records.observed_at.desc(), records.observation_id.desc())
        .limit(1)
    )
    return DriftRecord.model_validate(value) if value else None


def _desired_for_plan(
    connection,
    project_id: str,
    plan: DeploymentPlan,
    environment_revision: int,
    identity: str,
) -> EnvironmentState:
    release = read_object(connection, project_id, "release", plan.release_id).value
    downtime = set((plan.step_inputs.get("service_update") or {}).get("downtime_services") or ())
    config_id = plan.configuration.configuration.config_revision_id
    services: dict[str, ObservedService] = {}
    for item in release.artifacts:
        # 保留的容器沿用原操作、发布和配置标签，镜像仍须匹配当前发布。
        retained = plan.expected_state.services.get(item.role) if item.role not in downtime else None
        image = item.manifest_digest if identity == "oci_manifest" else item.config_digest
        services[item.role] = ObservedService(
            loaded_image_id=image,
            docker_identity_kind=identity,
            manifest_digest=item.manifest_digest,
            config_digest=item.config_digest,
            state="running",
            operation_id=retained.operation_id if retained else None,
            release_id=retained.release_id if retained else release.release_id,
            config_revision_id=retained.config_revision_id if retained else config_id,
        )
    health_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    if health_db_rev is not None or plan.rollback_skip_migrations:
        expected_db_rev = health_db_rev
    else:
        migrations = release.definition.deployment_migrations()
        expected_db_rev = migrations[-1].revision if migrations else None
    return EnvironmentState(
        environment_revision=environment_revision,
        release_id=release.release_id,
        config_revision_id=config_id,
        services=services,
        database_revision=expected_db_rev,
    )


def _differences(expected: EnvironmentState, actual: EnvironmentState, database=None) -> tuple[DriftDifference, ...]:
    changes: list[DriftDifference] = []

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
        (result for result in results.values() if result.status == "failed_known"), None
    )
    if known and (extra := _differences(known.state, actual, database)):
        return "unexpected", extra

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
    update_res = results.get("service_update")
    for change in changes:
        if (
            change.field == "service"
            and change.actual is None
            and update_res
            and update_res.status != "succeeded"
            and change.service in plan.step_inputs["service_update"]["downtime_services"]
        ):
            continue
        if component(change) in initial:
            return "unexpected", changes
    return ("partial" if known else "planned"), changes


def _read_handback_state(connection, row) -> EnvironmentState | None:
    """与 environment_state 保持一致，优先按 confirmed_operation_id 查找应急交还快照。"""
    events = event_log.c
    confirmed_op = row.get("confirmed_operation_id")
    raw = None
    if confirmed_op:
        raw = connection.scalar(
            select(events.payload["report"]["state"])
            .where(
                events.project_id == row["project_id"],
                events.event_type == "maintenance.reported",
                events.payload["report"]["gate"]["recovery_operation_id"].astext == confirmed_op,
            )
            .order_by(events.created_at.desc())
            .limit(1)
        )
    if raw is None:
        revisions = environment_revisions.c
        raw = connection.scalar(
            select(events.payload["report"]["state"])
            .select_from(environment_revisions)
            .join(event_log, events.payload["report"]["gate"]["recovery_operation_id"].astext == revisions.operation_id)
            .where(
                revisions.binding_id == row["binding_id"],
                revisions.environment_revision == row["environment_revision"],
                events.event_type == "maintenance.reported",
                events.project_id == row["project_id"],
            )
            .order_by(events.created_at.desc())
            .limit(1)
        )
    if raw is None:
        return None
    return EnvironmentState.model_validate(raw).model_copy(
        update={"environment_revision": int(row["environment_revision"])}
    )


def _classify(connection, row, observation, identity):
    actual = observation.state
    runtime = resolve_environment_runtime(connection, row["project_id"], row, observation.observed_at)
    confirmed_plan_id = row["confirmed_plan_id"]
    confirmed_release_id = row["confirmed_release_id"]
    confirmed_source = row["confirmed_state_source"] or "none"
    active_op = row["active_operation_id"]

    if confirmed_plan_id is None and active_op is None and confirmed_source == "none":
        changes = _differences(EnvironmentState(environment_revision=row["environment_revision"]), actual)
        return ("unexpected" if changes else "matched"), changes

    if active_op is not None:
        target_plan_id = row["target_plan_id"] or connection.scalar(
            select(environment_revisions.c.plan_id).where(
                environment_revisions.c.binding_id == row["binding_id"],
                environment_revisions.c.operation_id == active_op,
            )
        )
        if not target_plan_id:
            return "unexpected", (
                DriftDifference(service="environment", field="active_operation", expected=active_op, actual=None),
            )
        plan = read_object(connection, row["project_id"], "plan", target_plan_id).value
        database = (plan.step_inputs.get("health_verify") or {}).get("database_service")
        # 替换容器前中断且已确认停止，现场所有服务与数据库完全属于原已确认版本时，视为与原线上一致。
        results = step_results(connection, active_op)
        known_stopped = stop_receipt(connection, active_op) or next(
            (result for result in results.values() if result.status == "failed_known"), None
        )
        if (
            known_stopped is not None
            and confirmed_plan_id is not None
            and runtime.version_status == "confirmed"
            and runtime.effective_release_id == confirmed_release_id
        ):
            return "matched", ()
        changes = _differences(
            _desired_for_plan(connection, row["project_id"], plan, row["environment_revision"], identity),
            actual,
            database,
        )
        return _deployment(connection, active_op, plan, actual, changes, database)

    if confirmed_plan_id is None:
        confirmed = _read_handback_state(connection, row) if confirmed_source == "emergency_handback" else None
        if confirmed is not None:
            extra = _differences(confirmed, actual)
            return ("unexpected" if extra else "partial"), extra
        changes = _differences(EnvironmentState(environment_revision=row["environment_revision"]), actual)
        return ("unexpected" if changes else "matched"), changes

    plan = read_object(connection, row["project_id"], "plan", confirmed_plan_id).value
    database = (plan.step_inputs.get("health_verify") or {}).get("database_service")
    changes = _differences(
        _desired_for_plan(connection, row["project_id"], plan, row["environment_revision"], identity),
        actual,
        database,
    )
    if confirmed_source == "emergency_handback" and confirmed_release_id is None:
        confirmed = _read_handback_state(connection, row)
        if confirmed is None:
            return "unexpected", changes
        if extra := _differences(confirmed, actual, database):
            return "unexpected", extra
        return "partial", changes

    if not changes and any(svc.status in {"unverified", "drifted"} for svc in runtime.services.values()):
        extra_diffs = tuple(
            DriftDifference(service=role, field="origin", expected=confirmed_release_id, actual=svc.origin_release_id)
            for role, svc in sorted(runtime.services.items())
            if svc.status in {"unverified", "drifted"}
        )
        return "unexpected", extra_diffs
    return ("unexpected" if changes else "matched"), changes


def record_drift(connection, row, observation, target, *, client=None, now: datetime | None = None):
    from modules.operations.incidents import evaluate

    kind, differences = _classify(connection, row, observation, target.docker_identity_kind)
    if not observation.reconciled and not differences:
        return
    previous = latest_drift(connection, observation.binding_id)
    if previous is None or previous.kind != kind or previous.differences != differences:
        record = DriftRecord(
            drift_id="drift-" + delivery_digest(observation.observation_id)[7:],
            binding_id=observation.binding_id,
            observation_id=observation.observation_id,
            observed_at=observation.observed_at,
            kind=kind,
            differences=differences,
        )
        connection.execute(
            insert(drift_records).values(
                drift_id=record.drift_id,
                binding_id=record.binding_id,
                observation_id=record.observation_id,
                observed_at=record.observed_at,
                value_json=record.model_dump(mode="json"),
            )
        )
    # 即使漂移分类未变化，容器状态或观测时间可能已更新，继续驱动故障与恢复评估。
    evaluate(connection, observation.binding_id, client=client, now=now)
