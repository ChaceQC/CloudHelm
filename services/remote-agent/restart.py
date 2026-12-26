"""通用多服务重启执行器：写入独立 restart_operations 账本，按服务优雅停机时长重启并核对原操作。"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from packages.contracts.common.primitives import Contract, delivery_digest
from packages.contracts.deployments.permits import accept_grant, check_start
from packages.contracts.deployments.records import TargetObservation
from packages.contracts.maintenance.restart import RestartJob, RestartPermitRequest, RestartResult
from packages.contracts.nodes.remote_channel import RemotePlan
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


def _resolve_service_origins(backend, plan) -> tuple[RemotePlan, dict[str, RemotePlan]]:
    """按 service_sources 或 deployment_id 解析各目标服务的来源部署，兼容混合版本与无单一 deployment_id。"""
    origins: dict[str, RemotePlan] = {}
    anchor: RemotePlan | None = None

    if plan.deployment_id:
        dep, status = emergency_ledger.original(backend.ledger, plan.deployment_id)
        if status not in {"succeeded", "closed_retained"} or dep.plan.binding != plan.binding:
            raise RemoteError("remote_original_operation_binding_invalid")
        if plan.release_id is not None and dep.plan.release_id != plan.release_id:
            raise RemoteError("remote_original_operation_binding_invalid")
        if (
            plan.config_revision_id is not None
            and dep.plan.configuration.configuration.config_revision_id != plan.config_revision_id
        ):
            raise RemoteError("remote_original_operation_binding_invalid")
        anchor = dep

    if plan.service_sources:
        for service in plan.services:
            source = plan.service_sources.get(service)
            if source is None:
                raise RemoteError("remote_original_operation_binding_invalid")
            dep, status = emergency_ledger.original(backend.ledger, source.operation_id)
            if (
                status not in {"succeeded", "closed_retained"}
                or dep.plan.binding != plan.binding
                or service not in dep.plan.normalized_spec.services
            ):
                raise RemoteError("remote_original_operation_binding_invalid")
            if source.release_id is not None and dep.plan.release_id != source.release_id:
                raise RemoteError("remote_original_operation_binding_invalid")
            if (
                source.config_revision_id is not None
                and dep.plan.configuration.configuration.config_revision_id != source.config_revision_id
            ):
                raise RemoteError("remote_original_operation_binding_invalid")
            if source.loaded_image_id is not None and source.loaded_image_id != plan.loaded_image_ids[service]:
                raise RemoteError("remote_original_operation_binding_invalid")
            origins[service] = dep
            if anchor is None:
                anchor = dep
    elif anchor is not None:
        if not set(plan.services) <= set(anchor.plan.normalized_spec.services):
            raise RemoteError("remote_original_operation_binding_invalid")
        for service in plan.services:
            origins[service] = anchor
    else:
        raise RemoteError("remote_original_operation_binding_invalid")

    # 优先以该绑定最新一条操作作为环境观测锚点，覆盖应急交还后的混合运行状态。
    latest_row = backend.ledger.db.execute(
        "SELECT id, payload FROM operations WHERE binding=? ORDER BY rowid DESC LIMIT 1",
        (plan.binding.binding_id,),
    ).fetchone()
    if latest_row is not None:
        latest_dep = RemotePlan.model_validate_json(latest_row["payload"])
        if latest_dep.plan.binding == plan.binding:
            anchor = latest_dep

    return anchor, origins


def _inspect(backend, plan):
    anchor, origins = _resolve_service_origins(backend, plan)
    backend.current = anchor
    backend.resources.verify(anchor.plan.configuration.resources)
    for service, origin in origins.items():
        if not backend.has_managed_inputs(origin, services=(service,)):
            raise RemoteError("remote_secret_reference_unavailable")

    state = backend.observe_binding(plan.binding)
    init_roles = containers.init_services(anchor.plan)
    if (
        state.unregistered_resources
        or not set(plan.services) <= set(state.services)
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
        origin = origins[service]
        host = actual.get("HostConfig") or {}
        if (
            actual["Image"] != plan.loaded_image_ids[service]
            or observed.operation_id != origin.operation_id
            or actual["Config"]["Labels"].get("cloudhelm.operation") != origin.operation_id
            or actual["State"]["Status"] not in ("running", "exited")
            or host.get("CgroupParent") != backend.resources.parent
            or host.get("Privileged")
            or not observations.container_matches_spec(
                backend.docker,
                origin,
                service,
                actual,
                backend._environment(origin, service),
                mount_base_dir=backend.directory,
            )
        ):
            raise RemoteError("remote_actual_state_drift")
        actuals[service] = actual
    return anchor, origins, state, actuals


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
        _, origins, state, actuals = _inspect(agent.backend, job.plan)
    except RemoteError:
        return saved or _save(agent.ledger, _result(agent, job, "unknown"))

    after = _started_digest(job.plan.services, actuals)
    all_restarted = all(
        actuals[service]["State"]["Status"] == "running"
        and actuals[service]["State"]["StartedAt"] != intent.before_started_at.get(service)
        and actuals[service]["Image"] == job.plan.loaded_image_ids[service]
        and state.services[service].operation_id == origins[service].operation_id
        for service in job.plan.services
    )
    if (
        not all_restarted
        or _container_digest(job.plan.services, actuals) != request.container_digest
        or after == request.before_digest
        or (job.plan.release_id is not None and state.release_id != job.plan.release_id)
        or (job.plan.config_revision_id is not None and state.config_revision_id != job.plan.config_revision_id)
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
        anchor, origins, state, actuals = _inspect(agent.backend, plan)
        agent.backend.check_local_gate()
    except RemoteError:
        return _result(agent, job, "not_started")

    # 拿在线许可前同步上报实时现场观测，绝不使用后台缓存样本。
    target = agent.registration
    observation = TargetObservation(
        observation_id="remote-observation-" + uuid4().hex,
        binding_id=plan.binding.binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=not bool(state.unregistered_resources),
        state=state,
        conflicting_loopback_ports=agent.backend.loopback.conflicting_ports(
            exclude_binding_id=plan.binding.binding_id,
        ) if agent.backend.loopback else (),
        active_loopback_ports=agent.backend.loopback.active_ports(
            plan.binding.binding_id,
        ) if agent.backend.loopback else (),
        observed_at=agent.backend.utc_now(),
    )
    channel.observe(observation)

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
    gate = agent.maintenance_gate(
        grant,
        mapping,
        binding_id=plan.binding.binding_id,
        generation=plan.generation,
        environment_revision=plan.environment_revision,
        resources_vector=anchor.plan.configuration.resources,
    )
    acceptance = accept_grant(grant, mapping, gate)
    _, _, live_state, live_actuals = _inspect(agent.backend, plan)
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
        gate = agent.maintenance_gate(
            grant,
            mapping,
            binding_id=plan.binding.binding_id,
            generation=plan.generation,
            environment_revision=plan.environment_revision,
            resources_vector=anchor.plan.configuration.resources,
        )
        check_start(acceptance, mapping, gate)
    except (RemoteError, ValueError):
        return _save(ledger, _result(agent, job, "not_started"))

    for service in plan.services:
        spec = origins[service].plan.normalized_spec.services[service]
        stop_timeout = containers.parse_duration_seconds(spec.stop_grace_period, default=20)
        try:
            agent.backend.docker.api("POST", f"/containers/{live_actuals[service]['Id']}/restart?t={stop_timeout}")
        except RemoteError:
            # Docker 可能已经完成请求，不能根据传输错误推断执行失败。
            pass

    row = ledger.db.execute("SELECT * FROM restart_operations WHERE id=?", (job.operation_id,)).fetchone()
    return _query(agent, intent, row)


def reconcile_local(agent, row) -> RestartResult:
    """进程重启或重连后核对并补报本地未确认的重启操作，绝不重新触发重启。"""
    intent = RestartIntent.model_validate_json(row["payload"])
    with agent.ledger.locked(row["binding"]):
        fresh = agent.ledger.db.execute("SELECT * FROM restart_operations WHERE id=?", (row["id"],)).fetchone()
        if fresh is None:
            raise RemoteError("remote_original_operation_missing")
        result = _query(agent, intent, fresh)
        agent.channel.restart_result(result)
        return result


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
