"""获批后重启原后端容器。按启动时间和容器身份核对原操作，绝不重放 Docker 请求。"""

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.decision_common import Contract
from packages.contracts.p0.permit_contracts import accept_grant, check_start
from packages.contracts.p1.restart import RestartJob, RestartPermitRequest, RestartResult
from . import emergency_ledger, recovery
from .ledger import RemoteError


class RestartIntent(Contract):
    job: RestartJob
    request: RestartPermitRequest


def _result(agent, job, status, **proof):
    return RestartResult(operation_id=job.operation_id, plan_digest=job.plan_digest, grant_id=job.grant_id,
        executor_instance=job.plan.executor_instance, generation=job.plan.generation,
        status=status, observed_at=agent.backend.utc_now(), **proof)


def _save(ledger, result):
    with ledger.transaction():
        ledger.db.execute("UPDATE steps SET status=?,result=? WHERE operation=? AND step='restart_backend'",
            ("failed_known" if result.status == "not_started" else result.status,
             result.model_dump_json(), result.operation_id))
        if result.status != "unknown":
            status = "succeeded" if result.status == "succeeded" else "closed_retained"
            ledger.db.execute("UPDATE operations SET status=? WHERE id=?", (status, result.operation_id))
    return result


def _inspect(backend, plan):
    deployment, status = emergency_ledger.original(backend.ledger, plan.deployment_id)
    if (status != "succeeded" or deployment.plan.binding != plan.binding
            or deployment.plan.release_id != plan.release_id
            or deployment.plan.configuration.configuration.config_revision_id != plan.config_revision_id):
        raise RemoteError("remote_original_operation_binding_invalid")
    backend.current = deployment
    state, actual = recovery._live(backend, deployment, plan.service)
    if (actual["Image"] != plan.loaded_image_id or state.services[plan.service].operation_id != plan.deployment_id
            or state.database_revision != plan.database_revision or state.environment_revision != plan.environment_revision):
        raise RemoteError("remote_actual_state_drift")
    return state, actual


def _query(agent, intent):
    job, request = intent.job, intent.request
    step = agent.ledger.step(job.operation_id, "restart_backend")
    if (step is None or step["digest"] != delivery_digest(request) or step["grant_id"] != job.grant_id
            or request.operation_id != job.operation_id or request.plan_digest != job.plan_digest):
        raise RemoteError("remote_original_operation_binding_invalid")
    saved = RestartResult.model_validate_json(step["result"]) if step["result"] else None
    if saved and saved.status != "unknown":
        return saved
    try:
        state, actual = _inspect(agent.backend, job.plan)
    except RemoteError:
        return saved or _save(agent.ledger, _result(agent, job, "unknown"))
    after = delivery_digest(actual["State"]["StartedAt"])
    if (actual["State"]["Status"] != "running" or delivery_digest(actual["Id"]) != request.container_digest
            or after == request.before_digest or state.release_id != job.plan.release_id
            or state.config_revision_id != job.plan.config_revision_id):
        return saved or _save(agent.ledger, _result(agent, job, "unknown"))
    return _save(agent.ledger, _result(agent, job, "succeeded", container_digest=request.container_digest,
        before_digest=request.before_digest, after_digest=after, loaded_image_id=actual["Image"]))


def _start(agent, job):
    plan, channel, ledger = job.plan, agent.channel, agent.ledger
    if (plan.executor_instance != agent.registration.executor_instance or plan.generation != agent.registration.generation
            or agent.backend.utc_now() >= plan.expires_at):
        return _result(agent, job, "not_started")
    try:
        state, actual = _inspect(agent.backend, plan)
        agent.backend.check_local_gate()
    except RemoteError:
        return _result(agent, job, "not_started")
    if delivery_digest(state) != plan.state_digest:
        return _result(agent, job, "not_started")
    mapping = agent.clock.sample(channel, plan.executor_instance, plan.generation)
    request = RestartPermitRequest(operation_id=job.operation_id, plan_digest=job.plan_digest, mapping=mapping,
        actual_state_digest=plan.state_digest, container_digest=delivery_digest(actual["Id"]),
        before_digest=delivery_digest(actual["State"]["StartedAt"]))
    grant = channel.restart_permit(request).grant
    if grant is None:
        return None
    binding = request.binding(plan)
    if grant.grant_id != "grant-" + binding.input_digest[7:] or grant.binding != binding:
        raise RemoteError("remote_grant_binding_invalid")
    job = job.model_copy(update={"grant_id": grant.grant_id})
    mapping = agent.clock.sample(channel, plan.executor_instance, plan.generation)
    acceptance = accept_grant(grant, mapping, agent._gate(grant, mapping))
    live, container = _inspect(agent.backend, plan)
    if (live != state or container["Id"] != actual["Id"]
            or container["State"]["StartedAt"] != actual["State"]["StartedAt"]):
        return _result(agent, job, "not_started")
    intent = RestartIntent(job=job, request=request)
    # 与部署共用同一把环境锁、唯一占用索引及维护触发器。持久化后只允许查证。
    with ledger.transaction():
        ledger.db.execute("INSERT INTO operations(id,binding,digest,payload) VALUES (?,?,?,?)",
            (job.operation_id, plan.binding.binding_id, job.plan_digest, intent.model_dump_json()))
        ledger.db.execute("INSERT INTO grants(id,operation,step,acceptance) VALUES (?,?,?,?)",
            (grant.grant_id, job.operation_id, binding.step_id, acceptance.model_dump_json()))
        ledger.db.execute("INSERT INTO steps(operation,step,digest,grant_id,status) VALUES (?,?,?,?,'unknown')",
            (job.operation_id, binding.step_id, binding.input_digest, grant.grant_id))
    try:
        check_start(acceptance, mapping, agent._gate(grant, mapping))
    except (RemoteError, ValueError):
        return _save(ledger, _result(agent, job, "not_started"))
    try:
        agent.backend.docker.api("POST", "/containers/" + actual["Id"] + "/restart?t=20")
    except RemoteError:
        # Docker 可能已经完成请求，不能根据传输错误推断执行失败。
        pass
    return _query(agent, intent)


def run(agent, job):
    target, binding = agent.registration, job.plan.binding
    if binding.installation_id != target.installation_id or binding.target_id != target.target_id:
        raise RemoteError("remote_original_target_mismatch")
    with agent.ledger.locked(binding.binding_id):
        row = agent.ledger.db.execute("SELECT * FROM operations WHERE id=?", (job.operation_id,)).fetchone()
        if row:
            intent = RestartIntent.model_validate_json(row["payload"])
            if (intent.job != job or row["binding"] != binding.binding_id or row["digest"] != job.plan_digest):
                raise RemoteError("remote_original_operation_binding_invalid")
            result = _query(agent, intent)
        elif job.grant_id:
            # 已签发但没有启动记录，关闭这次机会。即使许可响应丢失也不会补发。
            result = _result(agent, job, "not_started")
        else:
            result = _start(agent, job)
        if result is None:
            return "invalidated"
        agent.channel.restart_result(result)
        return result.status
