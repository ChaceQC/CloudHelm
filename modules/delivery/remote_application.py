"""Hub-side authenticated exchange; the Remote Agent alone chooses the next step."""

from contextlib import contextmanager
from itertools import count

from sqlalchemy import func, select, update

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import accept_remote_stop, cancellation_status, request_stop
from modules.delivery.closeout_application import (
    accept_remote_closeout, operation_closed, original_remote_operation, require_open_operation,
)
from modules.delivery.deployment_control import approved_preflight, check_approval_current
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_secrets import decrypt_plan_bundle_inputs
from modules.delivery.permit_clock import PermitClock
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_auth import authenticate_remote
from modules.delivery.remote_permits import issue_permit
from modules.delivery.remote_store import (
    approval_context, approved_operation, package_plan, pending_operations, save_projection, step_results,
)
from modules.delivery.remote_tables import remote_grants, remote_results, remote_samples
from modules.delivery.target_facts import (
    collect_target_observation, lock_target_execution, read_target, register_observation, target_reconciliation_pending,
)
from modules.operations.backups import poll_backup_or_restore, record_backup_result, record_restore_result
from modules.operations.restart_remote import issue_restart, pending_restarts, report_restart
from modules.operations.evidence_store import record_services
from modules.operations.sampling import next_remote_probes, record_remote_probes
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.permits import MAX_UNCERTAINTY_US
from packages.contracts.nodes.remote_channel import RemoteBindings, RemotePollResult, RemoteTimeSample


class _ChannelProducer:
    def __init__(self, observation):
        self.observation = observation

    def read_observation(self, binding):
        return self.observation


class RemoteApplication:
    def __init__(self, engine, *, clock=None, artifact_store=None, emergency_drill=False,
                 emergency_installations=None, client=None):
        self.engine = engine
        self.clock = clock if clock is not None else PermitClock()
        self.artifact_store = artifact_store
        self.emergency_drill = emergency_drill
        self.emergency_installations = (
            frozenset(emergency_installations) if emergency_installations is not None else None
        )
        self.client = client
        self._reconciliation_turn = count()

    def bindings(self, token, request):
        from packages.contracts.deployments.records import EnvironmentBinding

        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"])
            if request.executor_instance != target.executor_instance or request.generation != target.generation:
                raise TaskBoundaryError("remote_executor_stale")
            rows = uow.connection.execute(select(environment_bindings.c.value_json).where(
                environment_bindings.c.project_id == credential["project_id"],
                environment_bindings.c.value_json["target_id"].astext == credential["target_id"],
                environment_bindings.c.value_json["installation_id"].astext == credential["installation_id"],
            ).limit(17)).scalars().all()
            if len(rows) > 16:
                raise TaskBoundaryError("remote_bindings_scope_exceeded")
            bindings = tuple(EnvironmentBinding.model_validate(row) for row in rows)
            probes = next_remote_probes(
                uow.connection, bindings, executor_instance=target.executor_instance, generation=target.generation,
            )
            return RemoteBindings(bindings=bindings, probes=probes,
                hub_time=uow.connection.scalar(select(func.clock_timestamp())))

    def sample(self, token, hello):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"])
            if hello.executor_instance != target.executor_instance or hello.generation != target.generation:
                raise TaskBoundaryError("remote_executor_stale")
            key = "sample-" + delivery_digest({"credential": credential["credential_id"], "nonce": hello.sample_nonce})[7:]
            previous = uow.connection.scalar(select(remote_samples.c.value_json).where(remote_samples.c.id == key))
            if previous is not None:
                value = RemoteTimeSample.model_validate(previous)
                if value.hello != hello:
                    raise TaskBoundaryError("remote_sample_nonce_rebound")
                return value
            value = self.clock.sample(hello, "channel-" + credential["credential_id"])
            save_projection(uow.connection, remote_samples, credential, key, value)
            return value

    def poll(self, token, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"])
            if request.executor_instance != target.executor_instance or request.generation != target.generation:
                raise TaskBoundaryError("remote_executor_stale")
            if target_reconciliation_pending(uow.connection, target.installation_id):
                return RemotePollResult(status="waiting_authorization", code="target_executor_reconciliation_pending")
            blocked, pending, stopping = None, [], []
            for operation, requested in pending_operations(uow.connection, credential["project_id"], target):
                try:
                    original, plan, approval = original_remote_operation(uow.connection, credential, operation)
                    denied = None
                    if not requested:
                        try:
                            context = approval_context(uow, original)
                            now = uow.connection.scalar(select(func.clock_timestamp()))
                            check_approval_current(context, plan, approval, now)
                        except TaskBoundaryError as error:
                            denied = error.code
                    row, _ = lock_binding(uow.connection, credential["project_id"], approval.binding_id)
                    if operation_closed(uow.connection, operation):
                        continue
                    active = row["active_operation_id"] == operation
                    cancellation = cancellation_status(uow.connection, operation)
                    expired = approval.preauthorization_revision is not None and denied in {
                        "deployment_approval_expired", "deployment_plan_expired_or_changed",
                    }
                    if active and not cancellation and (expired or denied in {
                            "deployment_approval_credential_not_current", "deployment_policy_changed"}):
                        cancellation = request_stop(uow.connection, plan, operation, original["command_id"],
                            denied, active=True).status
                    if cancellation:
                        if active and cancellation == "cancel_requested":
                            stopping.append(("stop_requested", plan, approval))
                        continue
                    results = step_results(uow.connection, operation)
                    if any(value.status == "failed_known" for value in results.values()):
                        blocked = "remote_original_execution_needs_reconciliation"
                        continue
                    if any(value.status in {"unknown", "running"} for value in results.values()):
                        if active:
                            pending.append(("reconcile_original", plan, approval))
                        continue
                    if all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps):
                        continue
                    if denied:
                        blocked = denied
                        continue
                    if not active:
                        approved_preflight(context, plan.object_id, plan.digest)
                    pending = [("original_operation", plan, approval)]
                    break
                except TaskBoundaryError as error:
                    if error.code != "remote_target_scope_mismatch" and not operation_closed(uow.connection, operation):
                        blocked = error.code
            # 停止核对可能持续多轮，给其他环境的部署、重启、备份和还原也保留轮询机会。
            choices = stopping + pending
            restarts = pending_restarts(uow.connection, credential)
            binding_ids = tuple(uow.connection.scalars(select(environment_bindings.c.binding_id).where(
                environment_bindings.c.project_id == credential["project_id"],
                environment_bindings.c.value_json["target_id"].astext == credential["target_id"],
                environment_bindings.c.value_json["installation_id"].astext == credential["installation_id"],
            )))
            backup_job, restore_job = poll_backup_or_restore(uow.connection, binding_ids, target)
            work_items: list[tuple[str, object]] = [("deployment", item) for item in choices]
            work_items.extend(("restart", job) for job in restarts)
            if restore_job is not None:
                work_items.append(("restore", restore_job))
            if backup_job is not None:
                work_items.append(("backup", backup_job))
            if work_items:
                kind, payload = work_items[next(self._reconciliation_turn) % len(work_items)]
                if kind == "restart":
                    return RemotePollResult(status="ready", code="restart_service", restart=payload)
                if kind == "backup":
                    return RemotePollResult(status="ready", code="backup_environment", backup=payload)
                if kind == "restore":
                    return RemotePollResult(status="ready", code="restore_environment", restore=payload)
                lock_target_execution(uow.connection, target.installation_id)
                if target_reconciliation_pending(uow.connection, target.installation_id):
                    return RemotePollResult(status="waiting_authorization", code="target_executor_reconciliation_pending")
                code, plan, approval = payload
                issued = ()
                if code in {"original_operation", "stop_requested"}:
                    issued = tuple(uow.connection.scalars(select(remote_grants.c.id).where(
                        remote_grants.c.operation_id == approval.operation_id).order_by(remote_grants.c.id)))
                return RemotePollResult(status="ready", code=code, issued_grant_ids=issued,
                    control_revision=plan.value.expected_state.environment_revision + 2 if code == "stop_requested" else None,
                    deployment=package_plan(uow.connection, plan, approval))
            if blocked is not None:
                return RemotePollResult(status="waiting_authorization", code=blocked)
            return RemotePollResult(status="idle", code="no_pending_plan")

    def observe(self, token, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            value = request.observation
            if value.target_id != credential["target_id"] or value.installation_id != credential["installation_id"]:
                raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
            now = uow.connection.scalar(select(func.clock_timestamp()))
            # 校时后 Hub 的 UTC 仍可能在同一轮执行中回调。小幅超前按接收时间算，旧消息不能续期。
            if not -MAX_UNCERTAINTY_US / 1_000_000 <= (now - value.observed_at).total_seconds() < 60:
                raise TaskBoundaryError("remote_observation_stale")
            digest = register_observation(uow, credential["project_id"],
                collect_target_observation(_ChannelProducer(value), value), received_at=now, client=self.client)
            if request.evidence:
                record_services(uow.connection, value, request.evidence, now)
            if request.probes:
                record_remote_probes(uow.connection, value.binding_id, value, request.probes, client=self.client)
            return {"digest": digest}

    def permit(self, token, request):
        with UnitOfWork(self.engine) as uow:
            return issue_permit(uow, authenticate_remote(uow, token), request, self.clock)

    def bundle_inputs(self, token, operation_id, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            context, plan, approval = approved_operation(uow, credential, operation_id)
            lock_binding(uow.connection, context.project_id, plan.value.binding.binding_id)
            require_open_operation(uow.connection, operation_id)
            now = uow.connection.scalar(select(func.clock_timestamp()))
            check_approval_current(context, plan, approval, now)
            if (
                request.executor_instance != plan.value.executor_instance
                or request.generation != plan.value.generation
            ):
                raise TaskBoundaryError("remote_executor_stale")
            grant_row = uow.connection.execute(select(remote_grants).where(
                remote_grants.c.id == request.permit_id,
                remote_grants.c.credential_id == credential["credential_id"],
                remote_grants.c.operation_id == operation_id,
            )).mappings().one_or_none()
            if grant_row is None or grant_row["digest"] != delivery_digest(grant_row["value_json"]):
                raise TaskBoundaryError("remote_bundle_permit_invalid", status_code=403)
            stored_grant = grant_row["value_json"]["permit"]["grant"]
            binding = stored_grant["binding"]
            if (
                stored_grant["grant_id"] != request.permit_id
                or binding["operation_id"] != operation_id
                or binding["plan_digest"] != plan.digest
                or binding["executor_instance"] != request.executor_instance
                or binding["generation"] != request.generation
                or binding["step_id"] not in {"artifact_prepare", "runtime_input_check", "database_migrate", "service_update"}
                or binding["hub_incarnation"] != self.clock.incarnation
                or self.clock.now() >= stored_grant["expires_at"]
            ):
                raise TaskBoundaryError("remote_bundle_permit_invalid", status_code=403)
            return decrypt_plan_bundle_inputs(
                uow.connection,
                plan=plan.value,
                operation_id=operation_id,
                plan_digest=plan.digest,
            )

    def restart_permit(self, token, request):
        with UnitOfWork(self.engine) as uow:
            return issue_restart(uow, authenticate_remote(uow, token), request, self.clock)

    def restart_result(self, token, result):
        with UnitOfWork(self.engine) as uow:
            return report_restart(uow.connection, authenticate_remote(uow, token), result)

    def backup_result(self, token, result):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(
                uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"],
            )
            return record_backup_result(uow.connection, target, result)

    def restore_result(self, token, result):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(
                uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"],
            )
            return record_restore_result(uow.connection, target, result)

    def closeout(self, token, receipt):
        with UnitOfWork(self.engine) as uow:
            return accept_remote_closeout(uow, authenticate_remote(uow, token), receipt)

    def stop_request(self, token, request):
        """维护进程只能查指定操作的停止请求，不能代替原进程领取部署。"""
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            connection, operation = uow.connection, request.operation_id
            _, plan, approval = original_remote_operation(connection, credential, operation)
            if plan.digest != request.plan_digest:
                raise TaskBoundaryError("remote_plan_digest_mismatch")
            row, _ = lock_binding(connection, credential["project_id"], approval.binding_id)
            if (row["active_operation_id"] != operation or operation_closed(connection, operation)
                    or cancellation_status(connection, operation) != "cancel_requested"):
                return RemotePollResult(status="idle", code="no_pending_plan")
            grants = connection.execute(select(remote_grants.c.id, remote_grants.c.credential_id).where(
                remote_grants.c.operation_id == operation).order_by(remote_grants.c.id)).all()
            if not grants or any(g.credential_id != credential["credential_id"] for g in grants):
                raise TaskBoundaryError("remote_stop_binding_invalid")
            return RemotePollResult(status="ready", code="stop_requested",
                deployment=package_plan(connection, plan, approval),
                control_revision=plan.value.expected_state.environment_revision + 2,
                issued_grant_ids=tuple(g.id for g in grants))

    def stop(self, token, receipt):
        with UnitOfWork(self.engine) as uow:
            return accept_remote_stop(uow.connection, authenticate_remote(uow, token), receipt)

    @contextmanager
    def _emergency(self, token):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(
                uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"],
            )
            if not (target.emergency_enabled or self.emergency_drill):
                raise TaskBoundaryError("emergency_disabled", status_code=403)
            if (self.emergency_installations is not None
                    and credential["installation_id"] not in self.emergency_installations):
                raise TaskBoundaryError("emergency_disabled", status_code=403)
            lock_target_execution(uow.connection, credential["installation_id"])
            yield uow.connection, credential

    def emergency_report(self, token, report):
        from modules.delivery.emergency_application import receive_report

        with self._emergency(token) as (connection, credential):
            return receive_report(connection, credential, report, self.clock.incarnation)

    def emergency_decision(self, token, maintenance_id):
        from modules.delivery.emergency_application import query_decision

        with self._emergency(token) as (connection, credential):
            return query_decision(connection, credential, maintenance_id, self.clock.incarnation)

    def emergency_receipt(self, token, receipt):
        from modules.delivery.emergency_application import receive_receipt

        with self._emergency(token) as (connection, credential):
            return receive_receipt(connection, credential, receipt, self.clock.incarnation)

    def report(self, token, result):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            original, plan, _ = original_remote_operation(uow.connection, credential, result.operation_id)
            command_id, project_id = original["command_id"], credential["project_id"]
            row, binding = lock_binding(uow.connection, project_id, plan.value.binding.binding_id)
            cancellation = cancellation_status(uow.connection, result.operation_id)
            closed = cancellation == "stopped" or operation_closed(uow.connection, result.operation_id)
            grant = uow.connection.execute(select(remote_grants).where(
                remote_grants.c.id == result.grant_id, remote_grants.c.credential_id == credential["credential_id"],
                remote_grants.c.operation_id == result.operation_id, remote_grants.c.step_id == result.step_id,
            )).mappings().one_or_none()
            if grant is None:
                raise TaskBoundaryError("remote_result_unbound")
            if grant["digest"] != delivery_digest(grant["value_json"]):
                raise TaskBoundaryError("remote_result_binding_invalid")
            original_grant = grant["value_json"]["permit"]["grant"]
            grant_binding = original_grant["binding"]
            if (original_grant["grant_id"] != result.grant_id
                    or grant_binding["operation_id"] != result.operation_id
                    or grant_binding["step_id"] != result.step_id
                    or grant_binding["executor_instance"] != result.executor_instance
                    or grant_binding["generation"] != result.generation):
                raise TaskBoundaryError("remote_result_binding_invalid")
            validate_result(plan, result, original_grant)
            digest = delivery_digest(result)
            key = "result-" + digest[7:]
            previous = uow.connection.execute(select(remote_results).where(
                remote_results.c.id == key)).mappings().one_or_none()
            if previous is not None:
                if (previous["digest"] != digest or previous["credential_id"] != credential["credential_id"]
                        or previous["operation_id"] != result.operation_id or previous["step_id"] != result.step_id
                        or previous["value_json"] != result.model_dump(mode="json")):
                    raise TaskBoundaryError("remote_message_identity_conflict")
                return {"digest": digest, "status": result.status}
            if result.status == "running" and (closed or row["active_operation_id"] != result.operation_id):
                raise TaskBoundaryError("remote_result_unbound")
            if not closed and row["active_operation_id"] not in (None, result.operation_id):
                raise TaskBoundaryError("remote_result_unbound")
            save_projection(uow.connection, remote_results, credential, key, result, result.operation_id, result.step_id)
            if uow.connection.scalar(select(event_log.c.event_id).where(event_log.c.event_id == key)) is None:
                append_event(uow.connection, command_id=command_id, project_id=project_id,
                    aggregate_kind="deployment", aggregate_id=result.operation_id,
                    aggregate_version=next(index + 1 for index, step in enumerate(plan.value.steps) if step.step_id == result.step_id),
                    event_type="deployment.step_observed", schema_version="p1-remote-step-r1", payload=result, event_id=key)
            results = step_results(uow.connection, result.operation_id)
            if not closed and not cancellation and all(
                    step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps):
                uow.connection.execute(update(environment_bindings).where(
                    environment_bindings.c.binding_id == binding.binding_id,
                    environment_bindings.c.active_operation_id == result.operation_id,
                ).values(active_operation_id=None))
            elif not closed and not cancellation and result.status == "failed_known" and self.client is not None:
                from modules.delivery.autopilot import enqueue_autopilot

                enqueue_autopilot(
                    uow, self.client, "release.deployment_rework",
                    plan.value.release_id, command_id, f"auto-deploy-failed-{plan.object_id}",
                )
            return {"digest": digest, "status": result.status}

    def open_artifact(self, token, operation, storage_id):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            context, plan, approval = approved_operation(uow, credential, operation)
            lock_binding(uow.connection, context.project_id, plan.value.binding.binding_id)
            require_open_operation(uow.connection, operation)
            check_approval_current(context, plan, approval, uow.connection.scalar(select(func.clock_timestamp())))
            deployment = package_plan(uow.connection, plan, approval)
            if deployment.manifest.node_runner_id is not None:
                raise TaskBoundaryError("remote_artifact_node_only", status_code=403)
            registry_roles = {item.role for item in deployment.plan.registry_sources}
            if storage_id not in {
                item.storage_id for item in deployment.manifest.artifacts
                if item.role not in registry_roles
            }:
                raise TaskBoundaryError("remote_artifact_not_in_plan", status_code=403)
            project_id, binding_id = context.project_id, plan.value.binding.binding_id
        if self.artifact_store is None:
            raise TaskBoundaryError("remote_artifact_store_unavailable", status_code=503)
        return self._open_guarded_artifact(project_id, binding_id, operation, storage_id)

    @contextmanager
    def _open_guarded_artifact(self, project_id, binding_id, operation, storage_id):
        # Validate potentially large archives outside the short database transaction;
        # check the fence before transferring bytes, retaining the verified inode lock.
        with self.artifact_store.open_archive(storage_id) as stream:
            with UnitOfWork(self.engine) as uow:
                lock_binding(uow.connection, project_id, binding_id)
                require_open_operation(uow.connection, operation)
            yield stream


def validate_result(plan, result, grant):
    step = next((s for s in plan.value.steps if s.step_id == result.step_id), None)
    if (step is None or result.plan_digest != plan.digest or result.input_digest != step.input_digest
            or result.executor_instance != plan.value.executor_instance or result.generation != plan.value.generation
            or grant["binding"]["plan_digest"] != result.plan_digest
            or grant["binding"]["input_digest"] != result.input_digest):
        raise TaskBoundaryError("remote_result_binding_invalid")
    if result.status != "succeeded":
        return
    if result.state.unregistered_resources:
        raise TaskBoundaryError("remote_result_unreconciled_resources")
    health = plan.value.step_inputs["health_verify"]
    expected_db_revision = health.get("database_revision")
    has_migrate_step = "database_migrate" in plan.value.step_inputs
    no_migration_plan = (
        not has_migrate_step
        and expected_db_revision is None
        and plan.value.expected_state.database_revision is None
    )
    if no_migration_plan and (
        result.state.database_revision is not None
        or result.database_operation_id
        or result.database_input_digest
        or result.database_postchecks
    ):
        raise TaskBoundaryError("remote_database_evidence_incomplete")
    if step.kind == "database_migrate":
        if (
            result.database_operation_id != result.operation_id
            or result.database_input_digest != step.input_digest
            or any(not isinstance(item, str) or not item.strip() for item in result.database_postchecks)
            or (expected_db_revision is not None and result.state.database_revision != expected_db_revision)
        ):
            raise TaskBoundaryError("remote_database_evidence_incomplete")
    if step.kind == "health_verify":
        required_services = set(health.get("required_services", ()))
        init_services = set(health.get("init_services", ()))
        expected_services = required_services | init_services
        observed_roles = set(result.state.services)
        db_revision_ok = (
            result.state.database_revision == expected_db_revision
            if expected_db_revision is not None
            else (result.state.database_revision is None if no_migration_plan else True)
        )
        services_state_ok = (
            required_services <= observed_roles <= expected_services
            and all(
                (service.state in {"completed", "running"} if role in init_services else service.state == "running")
                for role, service in result.state.services.items()
            )
        )
        if (
            result.health_started_at is None
            or result.health_finished_at is None
            or result.health_samples < 2
            or (result.health_finished_at - result.health_started_at).total_seconds() < plan.value.health_window_seconds
            or result.observed_at < result.health_finished_at
            or result.state.environment_revision != plan.value.expected_state.environment_revision + 1
            or result.state.release_id != plan.value.release_id
            or result.state.config_revision_id != plan.value.configuration.configuration.config_revision_id
            or not db_revision_ok
            or not services_state_ok
        ):
            raise TaskBoundaryError("remote_health_window_incomplete")
        inputs = plan.value.step_inputs["service_update"]
        for role, service in result.state.services.items():
            if (
                service.loaded_image_id != inputs["expected_loaded_image_ids"][role]
                or service.config_digest != inputs["expected_config_digests"][role]
                or service.manifest_digest != plan.value.normalized_spec.services[role].image.partition("@")[2]
                or (
                    role in inputs["downtime_services"]
                    and (
                        service.operation_id != result.operation_id
                        or service.release_id != result.state.release_id
                        or service.config_revision_id != result.state.config_revision_id
                    )
                )
                or (
                    role not in inputs["downtime_services"]
                    and role in plan.value.expected_state.services
                    and service != plan.value.expected_state.services[role]
                )
                or service.docker_identity_kind != plan.value.docker_identity_kind
            ):
                raise TaskBoundaryError("remote_service_identity_mismatch")
