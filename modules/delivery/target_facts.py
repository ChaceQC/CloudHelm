"""Trusted target collection; no HTTP route can register capabilities or observations."""

from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from typing import Protocol

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from database.json_access import json_text
from database.readiness import assert_schema_ready, require_maintenance_role
from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_store import binding_installation_id, binding_target_id
from modules.delivery.deployment_tables import deployment_plans, delivery_targets, environment_bindings, target_observations
from modules.delivery.emergency_store import maintenance_pending
from packages.contracts.common.primitives import delivery_digest
from modules.sync.tables import event_log
from modules.workflow.hooks import call_hook
from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.deployments.records import TargetObservation, TargetRegistration
from packages.contracts.nodes.remote_bootstrap import RemoteReconcileExecutorResult

_TARGET_PROOF = object()


class TargetFactProducer(Protocol):
    """Composition-root adapter must authenticate the target and query its actual ledger.

    The remote channel supplies these facts. Request bodies and caller-provided flags
    cannot implement this boundary. Unknown local ownership is reconciled=False.
    """

    def read_registration(self) -> TargetRegistration: ...
    def read_observation(self, binding) -> TargetObservation: ...


@dataclass(frozen=True, slots=True)
class _VerifiedTargetFact:
    value: TargetRegistration | TargetObservation
    _proof: object = field(repr=False, compare=False)


def collect_target_registration(producer: TargetFactProducer):
    value = producer.read_registration()
    if type(value) is not TargetRegistration:
        raise TaskBoundaryError("trusted_target_registration_required")
    return _VerifiedTargetFact(TargetRegistration.model_validate(value.model_dump(mode="python")), _TARGET_PROOF)


def collect_target_observation(producer: TargetFactProducer, binding):
    value = producer.read_observation(binding)
    if type(value) is not TargetObservation or value.binding_id != binding.binding_id:
        raise TaskBoundaryError("trusted_target_observation_required")
    return _VerifiedTargetFact(TargetObservation.model_validate(value.model_dump(mode="python")), _TARGET_PROOF)


def _verified(proof, schema):
    if type(proof) is not _VerifiedTargetFact or proof._proof is not _TARGET_PROOF or type(proof.value) is not schema:
        raise TaskBoundaryError("trusted_target_fact_required")
    return proof.value


def register_target(uow, project_id, proof, *, allow_api_bootstrap: bool = False):
    require_transaction(uow.connection)
    if not allow_api_bootstrap:
        require_maintenance_role(uow.connection)
    value = _verified(proof, TargetRegistration)
    lock_target_execution(uow.connection, value.installation_id)
    target = delivery_targets.c
    installation = uow.connection.scalar(select(target.registration_json).where(
        target.installation_id == value.installation_id,
    ).limit(1))
    if installation:
        if installation["physical_host_id"] != value.physical_host_id:
            raise TaskBoundaryError("target_physical_host_mismatch")
        if installation["capacity"] != value.capacity.model_dump() or installation["platform"] != value.platform:
            raise TaskBoundaryError("target_registration_conflict")
    digest = delivery_digest(value)
    uow.connection.execute(insert(delivery_targets).values(
        project_id=project_id, target_id=value.target_id, installation_id=value.installation_id,
        physical_host_id=value.physical_host_id,
        registration_json=value.model_dump(mode="json"), digest=digest,
    ).on_conflict_do_nothing())
    current = read_target(uow.connection, project_id, value.target_id, value.installation_id)
    if current != value:
        raise TaskBoundaryError("target_registration_conflict")
    return digest


class ExecutorReconcileSelection(Contract):
    installation_id: Identifier
    generation: Revision
    host_key_sha256: str
    restart_service_if_stopped: bool


class ExecutorReconcileIntent(Contract):
    selection: ExecutorReconcileSelection
    previous_executor_instance: Identifier
    next_generation: Revision


class ExecutorStartup(Contract):
    target_id: Identifier
    installation_id: Identifier
    physical_host_id: Identifier
    executor_instance: Identifier
    generation: Revision


class _CompletedReconciliation(Contract):
    intent: ExecutorReconcileIntent
    result: RemoteReconcileExecutorResult


class _ExecutorReconciliation(Contract):
    pending: ExecutorReconcileIntent | None = None
    completed: _CompletedReconciliation | None = None


def lock_target_execution(connection, installation_id):
    """Serialize fresh permit commits with fencing for this physical installation."""
    require_transaction(connection)
    key = int.from_bytes(sha256(("cloudhelm:delivery-executor:" + installation_id).encode("utf-8")).digest()[:8],
                         "big", signed=True)
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def target_reconciliation_pending(connection, installation_id):
    target = delivery_targets.c
    pending = select(target.target_id).where(target.installation_id == installation_id,
        json_text(target.executor_reconciliation, "pending").is_not(None))
    return connection.scalar(select(or_(pending.exists(), maintenance_pending(installation_id))))


def _completed_reconciliation(state, selection):
    if state.completed is not None and state.completed.intent.selection.generation == selection.generation:
        if state.completed.intent.selection != selection:
            raise TaskBoundaryError("target_executor_reconciliation_request_conflict")
        return state.completed.result
    return None


def replay_target_executor_reconciliation(connection, project_id, target_id, selection):
    row = _read_target_row(connection, project_id, target_id, selection.installation_id, status_code=404)
    state = _ExecutorReconciliation.model_validate(row["executor_reconciliation"] or {})
    if result := _completed_reconciliation(state, selection):
        return result
    if _target_registration(row).generation != selection.generation:
        raise TaskBoundaryError("target_executor_replacement_mismatch")
    if state.pending is not None and state.pending.selection != selection:
        raise TaskBoundaryError("target_executor_reconciliation_request_conflict")
    return stopped_binding_operations(connection, selection.installation_id)


def binding_stop_confirmed():
    # 只有 Hub 核对原凭据、许可和结果后才写入停止事件。取消申请本身不能用于换进程。
    bindings, events = environment_bindings.c, event_log.c
    return select(events.event_id).where(
        events.project_id == bindings.project_id,
        events.aggregate_kind == "deployment",
        events.aggregate_id == bindings.active_operation_id,
        events.event_type == "deployment.stopped",
        events.aggregate_version == bindings.environment_revision + 1,
    ).exists()


def stopped_binding_operations(connection, installation_id) -> tuple[str, ...]:
    bindings = environment_bindings.c
    active = select(bindings.active_operation_id, binding_stop_confirmed()).where(
        binding_installation_id() == installation_id,
        bindings.active_operation_id.is_not(None)).order_by(bindings.active_operation_id)
    stopped = []
    for operation, confirmed in connection.execute(active):
        if not confirmed:
            raise TaskBoundaryError("target_executor_replacement_active_operation_pending")
        stopped.append(operation)
    return tuple(stopped)


def begin_target_executor_reconciliation(connection, project_id, target_id, selection):
    """Fix the next generation and commit the fence before changing the target."""
    lock_target_execution(connection, selection.installation_id)
    row = _read_target_row(connection, project_id, target_id, selection.installation_id)
    current = _target_registration(row)
    state = _ExecutorReconciliation.model_validate(row["executor_reconciliation"] or {})
    if result := _completed_reconciliation(state, selection):
        return result
    if current.generation != selection.generation:
        raise TaskBoundaryError("target_executor_replacement_mismatch")
    stopped = stopped_binding_operations(connection, current.installation_id)
    if state.pending is not None:
        if state.pending.selection != selection:
            raise TaskBoundaryError("target_executor_reconciliation_request_conflict")
        return state.pending, stopped
    if target_reconciliation_pending(connection, current.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    if current.generation == 9007199254740991:
        raise TaskBoundaryError("target_executor_generation_exhausted")
    intent = ExecutorReconcileIntent(selection=selection, previous_executor_instance=current.executor_instance,
        next_generation=current.generation + 1)
    pending = state.model_copy(update={"pending": intent})
    connection.execute(update(delivery_targets).where(delivery_targets.c.project_id == project_id,
        delivery_targets.c.target_id == target_id).values(executor_reconciliation=pending.model_dump(mode="json")))
    return intent, stopped


def complete_target_executor_reconciliation(
    connection, project_id, target_id, intent, observed, *, post_commit_wakes=None,
):
    selection = intent.selection
    lock_target_execution(connection, selection.installation_id)
    row = _read_target_row(connection, project_id, target_id, selection.installation_id)
    current = _target_registration(row)
    state = _ExecutorReconciliation.model_validate(row["executor_reconciliation"] or {})
    if result := _completed_reconciliation(state, selection):
        return result
    if (state.pending != intent or current.generation != selection.generation
            or current.executor_instance != intent.previous_executor_instance
            or observed.physical_host_id != current.physical_host_id
            or (observed.target_id, observed.installation_id, observed.generation) != (
                current.target_id, current.installation_id, intent.next_generation)
            or observed.executor_instance == current.executor_instance):
        raise TaskBoundaryError("target_executor_replacement_mismatch")
    updated = current.model_copy(update={"executor_instance": observed.executor_instance, "generation": observed.generation})
    result = RemoteReconcileExecutorResult(target_id=target_id, installation_id=current.installation_id,
        previous_executor_instance=current.executor_instance, executor_instance=observed.executor_instance,
        generation=observed.generation, reconciled_at=connection.scalar(select(func.clock_timestamp())))
    completed = _ExecutorReconciliation(completed=_CompletedReconciliation(intent=intent, result=result))
    connection.execute(update(delivery_targets).where(delivery_targets.c.project_id == project_id,
        delivery_targets.c.target_id == target_id).values(registration_json=updated.model_dump(mode="json"),
            digest=delivery_digest(updated), executor_reconciliation=completed.model_dump(mode="json")))
    if post_commit_wakes is not None:
        from modules.workflow.waking import EnvironmentWakeRequest

        binding_ids = connection.scalars(
            select(environment_bindings.c.binding_id).where(
                environment_bindings.c.project_id == project_id,
                binding_target_id() == target_id,
                binding_installation_id() == current.installation_id,
            )
        ).all()
        reconcile_id = f"{target_id}-g{result.generation}"
        for binding_id in binding_ids:
            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=project_id,
                    binding_id=binding_id,
                    trigger_kind="executor_reconciled",
                    trigger_id=reconcile_id,
                )
            )
    return result


def replace_unplanned_target_executor(uow, project_id, previous_instance, proof):
    """Maintenance only: probe the new executor after confirming the old one stopped."""
    require_transaction(uow.connection)
    require_maintenance_role(uow.connection)
    value = _verified(proof, TargetRegistration)
    connection = uow.connection
    lock_target_execution(connection, value.installation_id)
    if target_reconciliation_pending(connection, value.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target = delivery_targets.c
    identity = (target.project_id == project_id, target.target_id == value.target_id,
                target.installation_id == value.installation_id)
    connection.execute(select(target.digest).where(*identity).with_for_update()).scalar_one_or_none()
    current = read_target(connection, project_id, value.target_id, value.installation_id)
    if current == value:
        return delivery_digest(current)
    if (current.executor_instance != previous_instance or value.executor_instance == previous_instance
            or current.model_copy(update={"executor_instance": value.executor_instance,
                                         "generation": current.generation + 1}) != value):
        raise TaskBoundaryError("target_executor_replacement_mismatch")
    bindings = environment_bindings.c
    already_used = select(bindings.binding_id).where(bindings.project_id == project_id,
        binding_target_id() == value.target_id,
        or_(bindings.environment_revision != 0, bindings.active_operation_id.is_not(None)))
    plans = deployment_plans.c
    planned = select(plans.plan_id).where(plans.project_id == project_id,
        json_text(plans.value_json, "binding", "target_id") == value.target_id)
    if any(connection.execute(select(already_used.exists(), planned.exists())).one()):
        raise TaskBoundaryError("target_executor_replacement_requires_reconciliation")
    digest = delivery_digest(value)
    connection.execute(update(delivery_targets).where(*identity).values(
        registration_json=value.model_dump(mode="json"), digest=digest))
    return digest


def _read_target_row(connection, project_id, target_id, installation_id, *, status_code=409):
    row = connection.execute(select(delivery_targets).where(
        delivery_targets.c.project_id == project_id, delivery_targets.c.target_id == target_id,
        delivery_targets.c.installation_id == installation_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_target_unavailable", status_code=status_code)
    return row


def _target_registration(row):
    value = TargetRegistration.model_validate(row["registration_json"])
    if (value.target_id != row["target_id"] or value.installation_id != row["installation_id"]
            or value.physical_host_id != row["physical_host_id"]
            or delivery_digest(value) != row["digest"]):
        raise TaskBoundaryError("delivery_target_invalid")
    return value


def read_target(connection, project_id, target_id, installation_id):
    return _target_registration(_read_target_row(connection, project_id, target_id, installation_id))


def register_observation(uow, project_id, proof, *, received_at=None, client=None, post_commit_wakes=None):
    from modules.delivery.deployment_store import lock_binding

    require_transaction(uow.connection)
    value = _verified(proof, TargetObservation)
    row, binding = lock_binding(uow.connection, project_id, value.binding_id)
    target = read_target(uow.connection, project_id, binding.target_id, binding.installation_id)
    _match_target(value, target)
    digest = delivery_digest(value)
    # 原文和摘要保留节点上报的时间。排序和时效检查使用 Hub 首次接收时校正的时间，重复上报不刷新。
    observed_at = min(value.observed_at, received_at) if received_at is not None else value.observed_at
    inserted = uow.connection.scalar(insert(target_observations).values(observation_id=value.observation_id,
        binding_id=value.binding_id, digest=digest, value_json=value.model_dump(mode="json"),
        observed_at=observed_at).on_conflict_do_nothing().returning(target_observations.c.observation_id))
    if inserted is None:
        existing = uow.connection.scalar(select(target_observations.c.digest).where(
            target_observations.c.observation_id == value.observation_id))
        if existing != digest:
            raise TaskBoundaryError("target_observation_identity_conflict")
    else:
        latest = latest_observation(uow.connection, binding, current_only=True)
        if latest and latest.observation_id == inserted:
            call_hook("operations.record_drift", uow.connection, row, latest, target, client=client)
            now = received_at if received_at is not None else uow.connection.scalar(select(func.clock_timestamp()))
            if (
                post_commit_wakes is not None
                and latest.reconciled
                and latest.observed_at <= now < latest.observed_at + timedelta(seconds=60)
                and not target_reconciliation_pending(uow.connection, binding.installation_id)
            ):
                from modules.workflow.waking import EnvironmentWakeRequest

                post_commit_wakes.append(
                    EnvironmentWakeRequest(
                        project_id=project_id,
                        binding_id=binding.binding_id,
                        trigger_kind="observation",
                        trigger_id=inserted,
                    )
                )
    return digest


def _match_target(value, target):
    if any(getattr(value, key) != getattr(target, key) for key in (
        "target_id", "installation_id", "executor_instance", "generation",
    )):
        raise TaskBoundaryError("target_observation_binding_mismatch")


def current_executor_observation(project_id):
    target, observed = delivery_targets.c, target_observations.c.value_json
    return and_(
        target.project_id == project_id,
        target.target_id == json_text(observed, "target_id"),
        target.installation_id == json_text(observed, "installation_id"),
        json_text(target.registration_json, "executor_instance") == json_text(observed, "executor_instance"),
        json_text(target.registration_json, "generation") == json_text(observed, "generation"),
    )


def latest_observation(connection, binding, *, current_only=False):
    observations = target_observations.c
    query = select(target_observations).where(observations.binding_id == binding.binding_id)
    if current_only:
        query = query.join(delivery_targets, current_executor_observation(binding.project_id)).where(
            json_text(delivery_targets.c.executor_reconciliation, "pending").is_(None))
    row = connection.execute(query.order_by(
        observations.observed_at.desc(), observations.observation_id.desc()).limit(1)).mappings().first()
    if row is None:
        return None
    value = TargetObservation.model_validate(row["value_json"])
    if delivery_digest(value) != row["digest"] or value.binding_id != binding.binding_id:
        raise TaskBoundaryError("target_observation_invalid")
    return value.model_copy(update={"observed_at": row["observed_at"]})


def latest_previous_executor_observation(
    connection,
    binding,
    *,
    current_executor: str,
    current_generation: int,
) -> TargetObservation | None:
    """查询旧执行器（实例名或代次与当前登记不同）留下的最后一次观测，仅用于追溯展示。"""
    observations = target_observations.c
    row = connection.execute(
        select(target_observations)
        .where(
            observations.binding_id == binding.binding_id,
            or_(
                json_text(observations.value_json, "executor_instance") != current_executor,
                json_text(observations.value_json, "generation") != str(current_generation),
            ),
        )
        .order_by(observations.observed_at.desc(), observations.observation_id.desc())
        .limit(1)
    ).mappings().first()
    if row is None:
        return None
    value = TargetObservation.model_validate(row["value_json"])
    if delivery_digest(value) != row["digest"] or value.binding_id != binding.binding_id:
        raise TaskBoundaryError("target_observation_invalid")
    return value.model_copy(update={"observed_at": row["observed_at"]})


def fresh_target(connection, binding):
    target = read_target(connection, binding.project_id, binding.target_id, binding.installation_id)
    value = latest_observation(connection, binding)
    if value is None:
        raise TaskBoundaryError("target_observation_missing")
    _match_target(value, target)
    now = connection.scalar(select(func.clock_timestamp()))
    if not value.reconciled:
        raise TaskBoundaryError("target_state_unknown")
    if not value.observed_at <= now < value.observed_at + timedelta(seconds=60):
        raise TaskBoundaryError("target_observation_stale")
    assert_schema_ready(connection)
    return target, value, now
