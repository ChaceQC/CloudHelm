"""项目用户的运维配置、多探针管理、可配置通知渠道与故障操作。写入前重新核对当前权限和幂等键。"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import delete, func, insert, or_, select, text, update

from database.commands import lock_and_get, save_result
from database.request_trace import record_affected, record_command_id
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_bindings
from modules.operations.http_probe import run_probe, validate_probe_target
from modules.operations.incident_store import persist_incident
from modules.operations.incidents import recovery_progress
from modules.operations.monitoring_activation import refresh_monitoring_gap_on_policy_change
from modules.operations.sampling import EXTERNAL_PROBE_SOURCES, POLICY_EVENT_SCHEMA, delete_probe_policy
from modules.operations.tables import (
    incidents,
    notification_channel_secret_payloads,
    notification_channels,
    notification_outbox,
    notification_policies,
    probe_policies,
    probe_trials,
)
from modules.operations.webhook import (
    NotificationMessage,
    channel_runtime_from_row,
    channel_view_from_row,
    decrypt_channel_secret,
    deliver_notification,
    encrypt_channel_secret,
    probe_smtp_connectivity,
    validate_channel_url,
    validate_smtp_target,
)
from modules.sync.events import append_event
from modules.common.url_safety import UrlSafetyError
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.operations.incidents import (
    CreateNotificationChannelRequest,
    Incident,
    IncidentAction,
    IncidentActionResult,
    NotificationChannelListView,
    NotificationChannelView,
    NotificationPolicyRevision,
    NotificationSettings,
    NotificationTestResult,
)
from packages.contracts.operations.probes import ProbePolicyRevision, ProbeSettings, ProbeTrial


class DeleteProbeRequest(Contract):
    probe_key: Identifier


class OperationsRequest(Contract):
    object_id: Identifier
    body: ProbeSettings | DeleteProbeRequest | NotificationSettings | IncidentAction


def _begin(uow, actor, project_id, object_id, body, key, operation):
    action = "incident.respond" if isinstance(body, IncidentAction) else "project.manage"
    auth = delivery_context(uow, actor, project_id, action).authorization.envelope
    intent = CommandIntent(
        request_schema_revision=f"{operation}-r1",
        caller=actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=action,
        expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=key,
        request_digest=request_digest(intent, OperationsRequest(object_id=object_id, body=body)),
    )
    return auth, envelope, lock_and_get(uow.connection, envelope)


def _ensure_binding_exists(connection, project_id: str, binding_id: str) -> dict:
    row = connection.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    return row


def save_policy(engine, actor, project_id, binding_id, body, key, *, trial=False):
    notify = isinstance(body, NotificationSettings)
    if not notify:
        validate_probe_target(body, allow_private=True, resolve_dns=False)
    model = NotificationPolicyRevision if notify else ProbeTrial if trial else ProbePolicyRevision
    operation = "notification-policy" if notify else "probe-trial" if trial else "probe-policy"
    is_external_probe = not notify and body.source in EXTERNAL_PROBE_SOURCES

    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, envelope, replay = _begin(uow, actor, project_id, binding_id, body, key, operation)
        if replay:
            if trial and is_external_probe:
                # 机外试跑在事务提交后执行，幂等重放时直接读取已写入的结果，不重复探测。
                result = db.scalar(
                    select(probe_trials.c.result_json).where(probe_trials.c.trial_id == replay.result["trial_id"])
                )
                return ProbeTrial.model_validate({**replay.result, "result": result})
            return model.model_validate(replay.result)

        lock_binding(db, project_id, binding_id)
        if notify and body.channel_ids:
            c = notification_channels.c
            found = set(
                db.scalars(
                    select(c.channel_id).where(
                        c.project_id == project_id,
                        c.channel_id.in_(body.channel_ids),
                        or_(c.binding_id == binding_id, c.binding_id.is_(None)),
                    )
                ).all()
            )
            if found != set(body.channel_ids):
                raise TaskBoundaryError("notification_channel_not_found", status_code=404)

        now = db.scalar(select(func.clock_timestamp()))
        fields = dict(
            binding_id=binding_id,
            command_id=envelope.command_id,
            settings_json=body.model_dump(mode="json"),
            created_at=now,
        )
        if not notify:
            fields["probe_key"] = body.probe_key
            fields["source"] = body.source

        if trial:
            trial_id = "trial-" + uuid4().hex
            db.execute(insert(probe_trials).values(trial_id=trial_id, **fields))
            value = ProbeTrial(
                command_id=envelope.command_id,
                trial_id=trial_id,
                probe_key=body.probe_key,
                settings=body,
                created_at=now,
            )
        else:
            table = notification_policies if notify else probe_policies
            query = select(func.max(table.c.revision)).where(table.c.binding_id == binding_id)
            if not notify:
                query = query.where(table.c.probe_key == body.probe_key)
            revision = (db.scalar(query) or 0) + 1
            policy_id = operation + "-" + uuid4().hex
            db.execute(insert(table).values(policy_id=policy_id, revision=revision, **fields))
            if notify:
                value = NotificationPolicyRevision(
                    command_id=envelope.command_id,
                    policy_id=policy_id,
                    revision=revision,
                    settings=body,
                    created_at=now,
                )
            else:
                from modules.operations.sampling import sync_probe_schedule

                sync_probe_schedule(
                    db,
                    policy_id=policy_id,
                    binding_id=binding_id,
                    probe_key=body.probe_key,
                    source=body.source,
                    settings=fields["settings_json"],
                    now=now,
                )
                value = ProbePolicyRevision(
                    command_id=envelope.command_id,
                    policy_id=policy_id,
                    probe_key=body.probe_key,
                    revision=revision,
                    settings=body,
                    created_at=now,
                )
                refresh_monitoring_gap_on_policy_change(db, project_id, binding_id)
            append_event(
                db,
                command_id=envelope.command_id,
                project_id=project_id,
                aggregate_kind=operation,
                aggregate_id=binding_id,
                aggregate_version=revision,
                event_type=operation + ".saved",
                schema_version=POLICY_EVENT_SCHEMA,
                payload=value,
            )
        save_result(db, envelope, value, status_code=202 if trial else 201, authorization=auth)

    # 机外试跑（HTTP/TCP）在事务外同步执行，避免网络探测期间持有数据库锁。
    if trial and is_external_probe:
        result = run_probe(body)
        with UnitOfWork(engine) as uow:
            uow.connection.execute(
                update(probe_trials)
                .where(probe_trials.c.trial_id == value.trial_id)
                .values(result_json=result.model_dump(mode="json"))
            )
        return value.model_copy(update={"result": result})
    return value


def remove_probe_policy(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    probe_key: str,
    key: str,
) -> ProbePolicyRevision:
    """按 probe_key 写入停用修订，安全删除指定探针策略。"""
    body = DeleteProbeRequest(probe_key=probe_key)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, envelope, replay = _begin(uow, actor, project_id, binding_id, body, key, "probe-policy-delete")
        if replay:
            return ProbePolicyRevision.model_validate(replay.result)
        lock_binding(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        value = delete_probe_policy(
            db,
            project_id=project_id,
            binding_id=binding_id,
            probe_key=probe_key,
            command_id=envelope.command_id,
            now=now,
        )
        refresh_monitoring_gap_on_policy_change(db, project_id, binding_id)
        save_result(db, envelope, value, status_code=200, authorization=auth)
        return value


def list_notification_channels(engine, actor, project_id: str, binding_id: str) -> NotificationChannelListView:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        _ensure_binding_exists(db, project_id, binding_id)
        c = notification_channels.c
        rows = db.execute(
            select(notification_channels)
            .where(
                c.project_id == project_id,
                or_(c.binding_id == binding_id, c.binding_id.is_(None)),
            )
            .order_by(c.created_at.desc(), c.channel_id.desc())
        ).mappings().all()
        return NotificationChannelListView(items=tuple(channel_view_from_row(row) for row in rows))


def create_notification_channel(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    body: CreateNotificationChannelRequest,
) -> NotificationChannelView:
    try:
        if body.channel_type == "email_smtp":
            validate_smtp_target(
                body.smtp_host or "",
                body.smtp_port or 0,
                allow_private_network=body.allow_private_network,
                resolve_dns=False,
            )
        else:
            validate_channel_url(
                body.target_url or "",
                allow_private_network=body.allow_private_network,
                resolve_dns=False,
            )
    except UrlSafetyError as error:
        raise TaskBoundaryError(error.code, status_code=422) from None

    channel_id = "nch-" + uuid4().hex[:24]
    ciphertext: bytes | None = None
    secret_sha256: str | None = None
    if body.secret is not None:
        ciphertext, secret_sha256 = encrypt_channel_secret(
            project_id,
            channel_id,
            body.channel_type,
            body.secret.get_secret_value(),
        )

    config_json: dict[str, object] = {
        "allow_private_network": body.allow_private_network,
        "timeout_seconds": body.timeout_seconds,
        "max_retries": body.max_retries,
    }
    if body.channel_type == "email_smtp":
        config_json.update(
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_username=body.smtp_username,
            smtp_from=body.smtp_from,
            smtp_to=list(body.smtp_to),
            smtp_use_tls=body.smtp_use_tls,
        )
    else:
        config_json.update(
            target_url=body.target_url,
            auth_header_name=body.auth_header_name,
            signing_mode=body.signing_mode,
        )

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        db = uow.connection
        lock_binding(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        db.execute(
            insert(notification_channels).values(
                channel_id=channel_id,
                project_id=project_id,
                binding_id=binding_id,
                name=body.name.strip(),
                channel_type=body.channel_type,
                config_json=config_json,
                secret_sha256=secret_sha256,
                enabled=body.enabled,
                created_by=actor.principal.subject_id,
                created_at=now,
                updated_at=now,
            )
        )
        if ciphertext is not None:
            db.execute(
                insert(notification_channel_secret_payloads).values(
                    channel_id=channel_id,
                    ciphertext=ciphertext,
                )
            )
        row = db.execute(
            select(notification_channels).where(notification_channels.c.channel_id == channel_id)
        ).mappings().one()
        record_affected(("deployments", "environments", "incidents"), (binding_id,))
        return channel_view_from_row(row)


def delete_notification_channel(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    channel_id: str,
) -> NotificationChannelView:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        db = uow.connection
        lock_binding(db, project_id, binding_id)
        c = notification_channels.c
        row = db.execute(
            select(notification_channels).where(
                c.channel_id == channel_id,
                c.project_id == project_id,
                or_(c.binding_id == binding_id, c.binding_id.is_(None)),
            )
        ).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("notification_channel_not_found", status_code=404)
        view = channel_view_from_row(row)
        db.execute(delete(notification_channels).where(c.channel_id == channel_id))
        record_command_id(view.channel_id)
        record_affected(("deployments", "environments", "incidents"), (binding_id,))
        return view.model_copy(update={"enabled": False})


def _can_read_channel_secrets(connection) -> bool:
    return bool(
        connection.scalar(
            text(
                "SELECT has_table_privilege(current_user, "
                "'cloudhelm.notification_channel_secret_payloads', 'SELECT')"
            )
        )
    )


def test_notification_channel(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    channel_id: str,
    *,
    worker_engine=None,
) -> NotificationTestResult:
    """测试指定通知渠道；无密钥渠道直接真发，带密钥渠道在具备解密权限时真发，纯 API 角色做安全与连通性校验。"""
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "project.manage")
        db = uow.connection
        _, binding = lock_binding(db, project_id, binding_id)
        c = notification_channels.c
        row = db.execute(
            select(notification_channels).where(
                c.channel_id == channel_id,
                c.project_id == project_id,
                or_(c.binding_id == binding_id, c.binding_id.is_(None)),
            )
        ).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("notification_channel_not_found", status_code=404)
        channel_row = dict(row)
        has_secret = channel_row["secret_sha256"] is not None

    secret_plaintext: str | None = None
    can_decrypt = not has_secret
    if has_secret:
        secret_engine = worker_engine if worker_engine is not None else engine
        with UnitOfWork(secret_engine) as uow:
            if _can_read_channel_secrets(uow.connection):
                ciphertext = uow.connection.scalar(
                    select(notification_channel_secret_payloads.c.ciphertext).where(
                        notification_channel_secret_payloads.c.channel_id == channel_id
                    )
                )
                if ciphertext is None:
                    return NotificationTestResult(
                        channel_id=channel_id,
                        channel_type=channel_row["channel_type"],
                        delivered=False,
                        status_code=None,
                        detail="未找到渠道密文记录，请重新配置该通知渠道",
                        tested_at=datetime.now(UTC),
                    )
                try:
                    secret_plaintext = decrypt_channel_secret(
                        project_id,
                        channel_id,
                        channel_row["channel_type"],
                        ciphertext,
                    )
                except TaskBoundaryError as error:
                    return NotificationTestResult(
                        channel_id=channel_id,
                        channel_type=channel_row["channel_type"],
                        delivered=False,
                        status_code=None,
                        detail=f"渠道密钥解密失败（{error.code}）",
                        tested_at=datetime.now(UTC),
                    )
                can_decrypt = True

    tested_at = datetime.now(UTC)
    if not can_decrypt:
        config = channel_row["config_json"] or {}
        if channel_row["channel_type"] == "email_smtp":
            ok, detail = probe_smtp_connectivity(
                str(config.get("smtp_host") or ""),
                int(config.get("smtp_port") or 0),
                allow_private_network=bool(config.get("allow_private_network", False)),
                timeout_seconds=int(config.get("timeout_seconds", 10)),
            )
            if ok:
                detail = (
                    "SMTP 服务器地址校验与端口连通性正常；因该渠道启用了加密凭据，"
                    "Hub API 角色按最小权限策略无权读取密钥，正式告警由 Hub Worker 解密后发送。"
                )
            return NotificationTestResult(
                channel_id=channel_id,
                channel_type=channel_row["channel_type"],
                delivered=False,
                status_code=None,
                detail=detail,
                tested_at=tested_at,
            )
        try:
            validate_channel_url(
                str(config.get("target_url") or ""),
                allow_private_network=bool(config.get("allow_private_network", False)),
                resolve_dns=True,
            )
        except UrlSafetyError as error:
            return NotificationTestResult(
                channel_id=channel_id,
                channel_type=channel_row["channel_type"],
                delivered=False,
                status_code=None,
                detail=f"目标地址校验未通过：{error.message}",
                tested_at=tested_at,
            )
        return NotificationTestResult(
            channel_id=channel_id,
            channel_type=channel_row["channel_type"],
            delivered=False,
            status_code=None,
            detail=(
                "渠道配置与目标地址（含 DNS 解析）校验通过；因该渠道包含加密密钥，"
                "Hub API 角色按最小权限策略无权读取密钥，正式告警将由 Hub Worker 解密后投递。"
            ),
            tested_at=tested_at,
        )

    runtime = channel_runtime_from_row(channel_row, secret=secret_plaintext)
    message = NotificationMessage(
        notification_id="test-" + uuid4().hex,
        project_id=project_id,
        binding_id=binding_id,
        environment_id=binding.environment_id,
        incident_id="incident-test",
        recipient_id=actor.principal.subject_id,
        severity="warning",
        change="opened",
        impact="这是一条来自 CloudHelm 的通知渠道连通性测试消息。",
        source="internal_http",
        reason="channel_test",
        affected_services=(),
        is_test=True,
    )
    outcome = deliver_notification(runtime, message)
    return NotificationTestResult(
        channel_id=channel_id,
        channel_type=channel_row["channel_type"],
        delivered=outcome.delivered,
        status_code=outcome.status_code,
        detail=outcome.detail,
        tested_at=outcome.delivered_at or datetime.now(UTC),
    )


def read_incident(connection, project_id, incident_id):
    value = connection.scalar(
        select(incidents.c.value_json).where(
            incidents.c.project_id == project_id,
            incidents.c.incident_id == incident_id,
        )
    )
    if not value:
        raise TaskBoundaryError("incident_not_found", status_code=404)
    return Incident.model_validate(value)


def ensure_claimed_and_acknowledged_in_uow(db, item: Incident, *, user_id: str, command_id: str, now) -> Incident:
    """在已锁住环境的同一事务里补齐认领和人工确认，只由人工接口操作触发，不改变业务健康状态。"""
    current = item
    if current.owner_id is None:
        current = current.model_copy(
            update={"revision": current.revision + 1, "updated_at": now, "owner_id": user_id}
        )
        persist_incident(db, current, "claimed", command_id=command_id, now=now)

    queue = notification_outbox.c
    has_unacked = bool(
        db.scalar(
            select(queue.notification_id)
            .where(
                queue.incident_id == current.incident_id,
                queue.change.in_(("opened", "escalated")),
                queue.acknowledged_at.is_(None),
            )
            .limit(1)
        )
    )
    if has_unacked:
        from modules.operations.notifications import acknowledge_incident_notifications

        acknowledge_incident_notifications(
            db,
            incident_id=current.incident_id,
            actor_id=user_id,
            now=now,
            notification_id=None,
        )
    if has_unacked or current.acknowledged_at is None:
        current = current.model_copy(
            update={
                "revision": current.revision + 1,
                "updated_at": now,
                "acknowledged_at": current.acknowledged_at or now,
                "acknowledged_by": current.acknowledged_by or user_id,
            }
        )
        persist_incident(db, current, "acknowledged", command_id=command_id, now=now)
    return current


def respond(engine, actor, project_id, incident_id, body: IncidentAction, key) -> IncidentActionResult:
    """执行故障人工操作：认领、人工确认通知、人工核对结果不明通知、关闭已恢复故障。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, envelope, replay = _begin(uow, actor, project_id, incident_id, body, key, "incident-action")
        if replay:
            return IncidentActionResult.model_validate(replay.result)
        item = read_incident(db, project_id, incident_id)
        lock_binding(db, project_id, item.binding_id)
        item = read_incident(db, project_id, incident_id)
        now = db.scalar(select(func.clock_timestamp()))
        user = actor.principal.subject_id
        fields = dict(revision=item.revision + 1, updated_at=now)

        if body.action == "claim":
            if item.status == "closed" or item.owner_id not in (None, user):
                raise TaskBoundaryError("incident_claim_conflict")
            if item.owner_id is None:
                persist_incident(
                    db,
                    item.model_copy(update={**fields, "owner_id": user}),
                    "claimed",
                    command_id=envelope.command_id,
                    now=now,
                )
        elif body.action == "acknowledge":
            from modules.operations.notifications import acknowledge_incident_notifications

            acknowledge_incident_notifications(
                db,
                incident_id=incident_id,
                actor_id=user,
                now=now,
                notification_id=body.notification_id,
            )
            # 人工确认只停止后续通知升级，不修改故障的 status 与业务健康状态。
            persist_incident(
                db,
                item.model_copy(
                    update={
                        **fields,
                        "acknowledged_at": item.acknowledged_at or now,
                        "acknowledged_by": item.acknowledged_by or user,
                    }
                ),
                "acknowledged",
                command_id=envelope.command_id,
                now=now,
            )
        elif body.action == "reconcile_notification":
            if body.notification_id is None or body.resolution is None:
                raise TaskBoundaryError("notification_reconciliation_fields_required", status_code=422)
            from modules.operations.notifications import reconcile_notification_action

            reconcile_notification_action(
                db,
                project_id=project_id,
                incident_id=incident_id,
                notification_id=body.notification_id,
                resolution=body.resolution,
                note=body.note,
                actor_id=user,
                now=now,
            )
        elif body.action == "close":
            if item.status != "resolved" or recovery_progress(db, item.binding_id, incident=item, now=now):
                raise TaskBoundaryError("incident_recovery_incomplete")
            persist_incident(
                db,
                item.model_copy(update={**fields, "status": "closed", "closed_at": now}),
                "closed",
                command_id=envelope.command_id,
                now=now,
            )
        else:
            raise TaskBoundaryError("incident_action_invalid", status_code=422)

        result = IncidentActionResult(command_id=envelope.command_id, incident_id=incident_id, action=body.action)
        save_result(db, envelope, result, status_code=200, authorization=auth)
        return result


incident_action = respond
