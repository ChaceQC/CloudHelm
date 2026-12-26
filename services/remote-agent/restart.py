"""通用多服务重启执行器：写入独立 restart_operations 账本，按服务优雅停机时长重启并核对原操作。"""

from __future__ import annotations

from datetime import UTC, datetime

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.primitives import Contract
from packages.contracts.deployments.permits import accept_grant, check_start
from packages.contracts.maintenance.restart import RestartJob, RestartPermitRequest, RestartResult
from . import containers, emergency_ledger, observations
from .ledger import RemoteError

STEP_ID = "restart_service"


class RestartIntent(Contract):
    job: RestartJob
    request: RestartPermitRequest
    before_started_at: dict[str, str]


def _container_digest(services: tuple[str, ...], actuals: dict[str, dict]) -> str:
    return delivery_digest({service: actuals[service]["Id"] for service in services})


def _started_digest(services: tuple[str, ...], actuals: dict[str, dict]) -> str:
    return delivery_digest({service: actuals[service]["State"]["StartedAt"] for service in services})


def _result(agent, job: RestartJob, status: str, **proof) -> RestartResult:
    return RestartResult(
        operation_id=job.operation_id,
        plan_digest=job.plan_digest,
        grant_id=job.grant_id,
        executor_instance=job.plan.executor_instance,
        generation=job.plan.generation,
        status=status,
        observed_at=agent.backend.utc_now(),
        **proof,
    )


def _save(ledger, result: RestartResult) -> RestartResult:
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
        ledger.db.execute(
            "UPDATE restart_operations SET status=?, result=?, updated_at=? WHERE id=?",
            (result.status, result.model_dump_json(), now, result.operation_id),
        )
    return result


def _inspect(backend, plan):
    deployment, status = emergency_ledger.original(backend.ledger, plan.deployment_id)
    if (
        status != "succeeded"
        or deployment.plan.binding != plan.binding
        or deployment.plan.release_id != plan.release_id
        or deployment.plan.configuration.configuration.config_revision_id != plan.config_revision_id
        or not set(plan.services) <= set(deployment.plan.normalized_spec.services)
    ):
        raise RemoteError("remote_original_operation_binding_invalid")
    backend.current = deployment
    backend.resources.verify(deployment.plan.configuration.resources)
    if not backend.has_managed_inputs(deployment):
        raise RemoteError("remote_secret_reference_unavailable")
    state = backend.observe(deployment)
    init_roles = containers.init_services(deployment.plan)
    expected_services = set(deployment.plan.normalized_spec.services)
    if (
        state.unregistered_resources
        or set(state.services) != expected_services
        or state.environment_revision != plan.environment_revision
        or (plan.database_revision is not None and state.database_revision != plan.database_revision)
        or any(
            item.state != ("completed" if role in init_roles else "running")
            for role, item in state.services.items()
            if role not in plan.services
        )
    ):
        raise RemoteError("remote_actual_state_drift")

    actuals: dict[str, dict] = {}
    namespace = plan.binding.namespace
    for service in plan.services:
        actual = backend.docker.inspect(namespace + "-" + service)
        observed = state.services[service]
        origin = deployment
        if observed.operation_id and observed.operation_id != deployment.operation_id:
            origin, _ = emergency_ledger.original(backend.ledger, observed.operation_id)
        host = actual.get("HostConfig") or {}
        if (
            actual["Image"] != plan.loaded_image_ids[service]
            or observed.operation_id is None
            or actual["Config"]["Labels"].get("cloudhelm.operation") != observed.operation_id
            or actual["State"]["Status"] not in ("running", "exited")
            or host.get("CgroupParent") != backend.resources.parent
            or host.get("Privileged")
            or not observations.container_matches_spec(
                backend.docker, origin, service, actual, backend._environment(origin, service),
            )
        ):
            raise RemoteError("remote_actual_state_drift")
        actuals[service] = actual
    return deployment, state, actuals


def _query(agent, intent: RestartIntent, row) -> RestartResult:
    job, request = intent.job, intent.request
    if (
        row["step"] != STEP_ID
        or row["request_digest"] != delivery_digest(request)
        or row["grant_id"] != job.grant_id
        or request.operation_id != job.operation_id
        or request.plan_digest != job.plan_digest
    ):
        raise RemoteError("remote_original_operation_binding_invalid")
    saved = RestartResult.model_validate_json(row["result"]) if row["result"] else None
    if saved and saved.status != "unknown":
        return saved
    try:
        _, state, actuals = _inspect(agent.backend, job.plan)
    except RemoteError:
        return saved or _save(agent.ledger, _result(agent, job, "unknown"))

    after = _started_digest(job.plan.services, actuals)
    all_restarted = all(
        actuals[service]["State"]["Status"] == "running"
        and actuals[service]["State"]["StartedAt"] != intent.before_started_at.get(service)
        and actuals[service]["Image"] == job.plan.loaded_image_ids[service]
        for service in job.plan.services
    )
    if (
        not all_restarted
        or _container_digest(job.plan.services, actuals) != request.container_digest
        or after == request.before_digest
        or state.release_id != job.plan.release_id
        or state.config_revision_id != job.plan.config_revision_id
    ):
        return saved or _save(agent.ledger, _result(agent, job, "unknown"))
    return _save(
        agent.ledger,
        _result(
            agent,
            job,
            "succeeded",
            container_digest=request.container_digest,
            before_digest=request.before_digest,
            after_digest=after,
            loaded_image_ids={service: actuals[service]["Image"] for service in job.plan.services},
        ),
    )


def _start(agent, job: RestartJob):
    plan, channel, ledger = job.plan, agent.channel, agent.ledger
    if (
        plan.executor_instance != agent.registration.executor_instance
        or plan.generation != agent.registration.generation
        or agent.backend.utc_now() >= plan.expires_at
    ):
        return _result(agent, job, "not_started")
    if ledger.db.execute(
        "SELECT 1 FROM operations WHERE binding=? AND status NOT IN ('succeeded', 'closed_retained')",
        (plan.binding.binding_id,),
    ).fetchone():
        return _result(agent, job, "not_started")
    try:
        deployment, state, actuals = _inspect(agent.backend, plan)
        agent.backend.check_local_gate()
    except RemoteError:
        return _result(agent, job, "not_started")
    if delivery_digest(state) != plan.state_digest:
        return _result(agent, job, "not_started")

    mapping = agent.clock.sample(channel, plan.executor_instance, plan.generation)
    container_digest = _container_digest(plan.services, actuals)
    before_digest = _started_digest(plan.services, actuals)
    before_started_at = {service: actuals[service]["State"]["StartedAt"] for service in plan.services}
    request = RestartPermitRequest(
        operation_id=job.operation_id,
        plan_digest=job.plan_digest,
        mapping=mapping,
        actual_state_digest=plan.state_digest,
        container_digest=container_digest,
        before_digest=before_digest,
    )
    grant = channel.restart_permit(request).grant
    if grant is None:
        return None
    binding = request.binding(plan)
    if (
        binding.step_id != STEP_ID
        or grant.grant_id != "grant-" + binding.input_digest[7:]
        or grant.binding != binding
    ):
        raise RemoteError("remote_grant_binding_invalid")

    job = job.model_copy(update={"grant_id": grant.grant_id})
    mapping = agent.clock.sample(channel, plan.executor_instance, plan.generation)
    acceptance = accept_grant(grant, mapping, agent._gate(grant, mapping))
    _, live_state, live_actuals = _inspect(agent.backend, plan)
    if (
        live_state != state
        or _container_digest(plan.services, live_actuals) != container_digest
        or _started_digest(plan.services, live_actuals) != before_digest
    ):
        return _result(agent, job, "not_started")

    intent = RestartIntent(job=job, request=request, before_started_at=before_started_at)
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
        ledger.db.execute(
            "INSERT INTO restart_operations("
            "id, binding, digest, step, request_digest, grant_id, acceptance, payload, status, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                job.operation_id,
                plan.binding.binding_id,
                job.plan_digest,
                STEP_ID,
                delivery_digest(request),
                grant.grant_id,
                acceptance.model_dump_json(),
                intent.model_dump_json(),
                "unknown",
                now,
                now,
            ),
        )
    try:
        check_start(acceptance, mapping, agent._gate(grant, mapping))
    except (RemoteError, ValueError):
        return _save(ledger, _result(agent, job, "not_started"))

    for service in plan.services:
        spec = deployment.plan.normalized_spec.services[service]
        stop_timeout = containers.parse_duration_seconds(spec.stop_grace_period, default=20)
        try:
            agent.backend.docker.api("POST", f"/containers/{live_actuals[service]['Id']}/restart?t={stop_timeout}")
        except RemoteError:
            # Docker 可能已经完成请求，不能根据传输错误推断执行失败。
            pass

    row = ledger.db.execute("SELECT * FROM restart_operations WHERE id=?", (job.operation_id,)).fetchone()
    return _query(agent, intent, row)


def run(agent, job: RestartJob) -> str:
    target, binding = agent.registration, job.plan.binding
    if binding.installation_id != target.installation_id or binding.target_id != target.target_id:
        raise RemoteError("remote_original_target_mismatch")
    with agent.ledger.locked(binding.binding_id):
        row = agent.ledger.db.execute("SELECT * FROM restart_operations WHERE id=?", (job.operation_id,)).fetchone()
        if row:
            intent = RestartIntent.model_validate_json(row["payload"])
            if intent.job != job or row["binding"] != binding.binding_id or row["digest"] != job.plan_digest:
                raise RemoteError("remote_original_operation_binding_invalid")
            result = _query(agent, intent, row)
        elif job.grant_id:
            # 已签发但没有启动记录，关闭这次机会。即使许可响应丢失也不会补发。
            result = _result(agent, job, "not_started")
        else:
            result = _start(agent, job)
        if result is None:
            return "invalidated"
        agent.channel.restart_result(result)
        return result.status
