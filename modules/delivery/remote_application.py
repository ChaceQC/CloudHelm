"""Hub 侧远端节点认证通道：仅负责鉴权、节点范围校验、消息收发与业务分派。"""

from contextlib import contextmanager
from itertools import count

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.registry_store import mark_artifact_location_corrupted_in_uow
from modules.artifacts.tables import artifact_contents, artifact_locations
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import accept_remote_stop, cancellation_status
from modules.delivery.closeout_application import (
    accept_remote_closeout,
    operation_closed,
    original_remote_operation,
    require_open_operation,
)
from modules.delivery.deployment_control import check_approval_current
from modules.delivery.deployment_remote import (
    poll_deployment_work,
    query_deployment_operation_status,
    record_deployment_step_result,
    validate_result,
)
from modules.delivery.deployment_store import (
    binding_installation_id,
    binding_target_id,
    lock_binding,
    read_object,
)
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_secrets import decrypt_plan_bundle_inputs
from modules.delivery.permit_clock import PermitClock
from modules.delivery.remote_auth import authenticate_remote
from modules.delivery.remote_permits import issue_permit
from modules.delivery.remote_store import approved_operation, package_plan, save_projection
from modules.delivery.remote_tables import remote_grants, remote_samples
from modules.delivery.target_facts import (
    collect_target_observation,
    lock_target_execution,
    read_target,
    register_observation,
    target_reconciliation_pending,
)
from modules.delivery.waking import WakeRequest, run_post_commit_wakes
from modules.maintenance.application import poll_maintenance_work, query_maintenance_operation_status
from modules.maintenance.backup_remote import (
    issue_backup_permit,
    issue_restore_permit,
    report_backup_result,
    report_restore_result,
)
from modules.maintenance.restart_remote import issue_restart, report_restart
from modules.operations.evidence_store import record_services
from modules.operations.sampling import (
    next_remote_probes,
    record_async_remote_evidence,
    record_async_remote_probes,
    record_remote_probes,
)
from modules.releases.validation_recipe import delivery_digest
from packages.contracts.deployments.permits import MAX_UNCERTAINTY_US
from packages.contracts.nodes.remote_channel import (
    RemoteBindings,
    RemoteOperationStatus,
    RemotePollResult,
    RemoteTimeSample,
)

__all__ = ["RemoteApplication", "validate_result"]


class _ChannelProducer:
    def __init__(self, observation):
        self.observation = observation

    def read_observation(self, binding):
        return self.observation


def _is_priority_poll_item(item: RemotePollResult) -> bool:
    if item.kind == "deployment" and item.code in {"stop_requested", "reconcile_original"}:
        return True
    return item.kind in {"restart", "backup", "restore"} and bool(item.issued_grant_ids)


def _resolve_bundle_scope(plan_value, runtime, step) -> tuple[bool, frozenset[str]]:
    if step.kind in {"runtime_input_check", "health_verify"}:
        raise TaskBoundaryError("remote_bundle_permit_invalid", status_code=403)
    if step.kind == "artifact_prepare":
        return True, frozenset()
    if step.kind == "database_prepare":
        prep = plan_value.step_inputs.get("database_prepare") or {}
        allowed: set[str] = set()
        if prep.get("database_service"):
            allowed.add(prep["database_service"])
        for slot_name in prep.get("rotated_secret_slots") or ():
            slot = runtime.secret_reference_contract.get(slot_name)
            if slot is not None:
                allowed.update(slot.services)
        return False, frozenset(allowed)
    if step.kind == "database_migrate":
        migrate = plan_value.step_inputs.get("database_migrate") or {}
        allowed = set()
        if migrate.get("service"):
            allowed.add(migrate["service"])
        db_role = migrate.get("database_service")
        if (
            "database_prepare" not in plan_value.step_inputs
            and db_role
            and db_role not in plan_value.expected_state.services
        ):
            allowed.add(db_role)
        return False, frozenset(allowed)
    if step.kind in {"service_update", "approved_compensation"}:
        downtime = (plan_value.step_inputs.get("service_update") or {}).get("downtime_services") or ()
        return False, frozenset(downtime)
    raise TaskBoundaryError("remote_bundle_permit_invalid", status_code=403)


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
        self._poll_turn = count()

    def _authenticate_target(self, uow, token, *, executor_instance: str, generation: int):
        credential = authenticate_remote(uow, token)
        target = read_target(
            uow.connection,
            credential["project_id"],
            credential["target_id"],
            credential["installation_id"],
        )
        if executor_instance != target.executor_instance or generation != target.generation:
            raise TaskBoundaryError("remote_executor_stale")
        return credential, target

    def bindings(self, token, request):
        from packages.contracts.deployments.records import EnvironmentBinding

        with UnitOfWork(self.engine) as uow:
            credential, target = self._authenticate_target(
                uow, token, executor_instance=request.executor_instance, generation=request.generation,
            )
            rows = uow.connection.execute(select(environment_bindings.c.value_json).where(
                environment_bindings.c.project_id == credential["project_id"],
                binding_target_id() == credential["target_id"],
                binding_installation_id() == credential["installation_id"],
            ).limit(17)).scalars().all()
            if len(rows) > 16:
                raise TaskBoundaryError("remote_bindings_scope_exceeded")
            bindings = tuple(EnvironmentBinding.model_validate(row) for row in rows)
            now = uow.connection.scalar(select(func.clock_timestamp()))
            probes, has_more_probes = next_remote_probes(
                uow.connection,
                credential["installation_id"],
                now,
                limit=64,
                project_id=credential["project_id"],
                target_id=credential["target_id"],
                executor_instance=target.executor_instance,
                generation=target.generation,
            )
            return RemoteBindings(
                bindings=bindings,
                probes=probes,
                has_more_probes=has_more_probes,
                hub_time=now,
            )

    def sample(self, token, hello):
        with UnitOfWork(self.engine) as uow:
            credential, _ = self._authenticate_target(
                uow, token, executor_instance=hello.executor_instance, generation=hello.generation,
            )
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
            credential, target = self._authenticate_target(
                uow, token, executor_instance=request.executor_instance, generation=request.generation,
            )
            if target_reconciliation_pending(uow.connection, target.installation_id):
                return RemotePollResult(
                    kind="waiting_authorization",
                    status="waiting_authorization",
                    code="target_executor_reconciliation_pending",
                )
            now = uow.connection.scalar(select(func.clock_timestamp()))
            dep_result = poll_deployment_work(
                uow, credential, target, now=now, turn=next(self._reconciliation_turn),
            )
            if (
                dep_result is not None
                and dep_result.kind == "waiting_authorization"
                and dep_result.code == "target_executor_reconciliation_pending"
            ):
                return dep_result
            maint_result = poll_maintenance_work(uow, credential, target, now=now)
            ready_items = [
                item for item in (dep_result, maint_result)
                if item is not None and item.status == "ready"
            ]
            if ready_items:
                ready_items.sort(key=lambda item: 0 if _is_priority_poll_item(item) else 1)
                if len(ready_items) == 1:
                    return ready_items[0]
                return ready_items[next(self._poll_turn) % len(ready_items)]
            if dep_result is not None:
                return dep_result
            return RemotePollResult(kind="idle", status="idle", code="no_pending_plan")

    def observe(self, token, request):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            value = request.observation
            if value.target_id != credential["target_id"] or value.installation_id != credential["installation_id"]:
                raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
            now = uow.connection.scalar(select(func.clock_timestamp()))
            # 校时后 Hub 的 UTC 仍可能在同一轮执行中回调。小幅超前按接收时间算，旧消息不能续期。
            if not -MAX_UNCERTAINTY_US / 1_000_000 <= (now - value.observed_at).total_seconds() < 60:
                raise TaskBoundaryError("remote_observation_stale")
            digest = register_observation(
                uow,
                credential["project_id"],
                collect_target_observation(_ChannelProducer(value), value),
                received_at=now,
                client=self.client,
                post_commit_wakes=wakes,
            )
            if request.evidence:
                record_services(uow.connection, value, request.evidence, now)
            if request.probes:
                record_remote_probes(uow.connection, value.binding_id, value, request.probes, client=self.client)
            response = {"digest": digest}
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    def report_probes(self, token, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            return record_async_remote_probes(uow, credential, request, client=self.client)

    def report_evidence(self, token, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            return record_async_remote_evidence(uow, credential, request, client=self.client)

    def permit(self, token, request):
        with UnitOfWork(self.engine) as uow:
            return issue_permit(uow, authenticate_remote(uow, token), request, self.clock)

    def bundle_inputs(self, token, operation_id, request):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            context, plan, approval = approved_operation(uow, credential, operation_id)
            lock_binding(uow.connection, context.project_id, plan.value.binding.binding_id)
            require_open_operation(uow.connection, operation_id, project_id=context.project_id)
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
            step = next((s for s in plan.value.steps if s.step_id == binding["step_id"]), None)
            if (
                step is None
                or stored_grant["grant_id"] != request.permit_id
                or binding["operation_id"] != operation_id
                or binding["plan_digest"] != plan.digest
                or binding["executor_instance"] != request.executor_instance
                or binding["generation"] != request.generation
                or binding["hub_incarnation"] != self.clock.incarnation
                or self.clock.now() >= stored_grant["expires_at"]
            ):
                raise TaskBoundaryError("remote_bundle_permit_invalid", status_code=403)
            release = read_object(uow.connection, context.project_id, "release", plan.value.release_id)
            include_registry, allowed_services = _resolve_bundle_scope(plan.value, release.value.runtime, step)
            if request.services is not None:
                requested_services = frozenset(request.services)
                if not requested_services <= allowed_services:
                    raise TaskBoundaryError("remote_bundle_scope_invalid", status_code=403)
                target_services = requested_services
            else:
                target_services = allowed_services
            return decrypt_plan_bundle_inputs(
                uow.connection,
                plan=plan.value,
                operation_id=operation_id,
                plan_digest=plan.digest,
                runtime=release.value.runtime,
                allowed_services=target_services,
                include_registry=include_registry,
            )

    def report(self, token, result):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            response = record_deployment_step_result(
                uow, credential, result, client=self.client, post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    def operation_status(self, token, operation_id, request):
        with UnitOfWork(self.engine) as uow:
            credential, _ = self._authenticate_target(
                uow, token, executor_instance=request.executor_instance, generation=request.generation,
            )
            now = uow.connection.scalar(select(func.clock_timestamp()))
            try:
                return query_deployment_operation_status(uow, credential, operation_id, request, now=now)
            except TaskBoundaryError as error:
                if error.code != "deployment_operation_not_found":
                    raise
            maintenance = query_maintenance_operation_status(
                uow, credential, operation_id, plan_digest=request.plan_digest, now=now,
            )
            if maintenance is not None:
                return maintenance
            issued = tuple(uow.connection.scalars(
                select(remote_grants.c.id)
                .where(
                    remote_grants.c.operation_id == operation_id,
                    remote_grants.c.credential_id == credential["credential_id"],
                )
                .order_by(remote_grants.c.id.asc())
            ))
            return RemoteOperationStatus(
                operation_id=operation_id,
                kind="unknown",
                status="unknown",
                plan_digest=request.plan_digest,
                issued_grant_ids=issued,
                ever_issued_permit=bool(issued),
                can_discard_unissued=False,
                code="remote_operation_not_found",
            )

    def restart_permit(self, token, request):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            permit = issue_restart(
                uow, authenticate_remote(uow, token), request, self.clock,
                client=self.client, post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return permit

    def restart_result(self, token, result):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            response = report_restart(
                uow, authenticate_remote(uow, token), result,
                client=self.client, post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    def backup_permit(self, token, request):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            permit = issue_backup_permit(
                uow, authenticate_remote(uow, token), request, self.clock,
                post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return permit

    def restore_permit(self, token, request):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            permit = issue_restore_permit(
                uow, authenticate_remote(uow, token), request, self.clock,
                post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return permit

    def backup_result(self, token, result):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            response = report_backup_result(
                uow, authenticate_remote(uow, token), result,
                post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    def restore_result(self, token, result):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            response = report_restore_result(
                uow, authenticate_remote(uow, token), result,
                post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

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
            if (
                row["active_operation_id"] != operation
                or operation_closed(connection, operation)
                or cancellation_status(connection, operation, project_id=credential["project_id"]) != "cancel_requested"
            ):
                return RemotePollResult(kind="idle", status="idle", code="no_pending_plan")
            grants = connection.execute(select(remote_grants.c.id, remote_grants.c.credential_id).where(
                remote_grants.c.operation_id == operation).order_by(remote_grants.c.id)).all()
            if not grants or any(g.credential_id != credential["credential_id"] for g in grants):
                raise TaskBoundaryError("remote_stop_binding_invalid")
            return RemotePollResult(
                kind="deployment",
                status="ready",
                code="stop_requested",
                deployment=package_plan(connection, plan, approval),
                control_revision=plan.value.expected_state.environment_revision + 2,
                issued_grant_ids=tuple(g.id for g in grants),
            )

    def stop(self, token, receipt):
        wakes: list[WakeRequest] = []
        with UnitOfWork(self.engine) as uow:
            response = accept_remote_stop(
                uow.connection, authenticate_remote(uow, token), receipt, post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    @contextmanager
    def _emergency(self, token):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            target = read_target(
                uow.connection, credential["project_id"], credential["target_id"], credential["installation_id"],
            )
            if not (target.emergency_enabled or self.emergency_drill):
                raise TaskBoundaryError("emergency_disabled", status_code=403)
            if (
                self.emergency_installations is not None
                and credential["installation_id"] not in self.emergency_installations
            ):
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

        wakes: list[WakeRequest] = []
        with self._emergency(token) as (connection, credential):
            response = receive_receipt(
                connection, credential, receipt, self.clock.incarnation, post_commit_wakes=wakes,
            )
        run_post_commit_wakes(self.engine, wakes, client=self.client)
        return response

    def open_artifact(self, token, operation, storage_id):
        with UnitOfWork(self.engine) as uow:
            credential = authenticate_remote(uow, token)
            context, plan, approval = approved_operation(uow, credential, operation)
            lock_binding(uow.connection, context.project_id, plan.value.binding.binding_id)
            require_open_operation(uow.connection, operation, project_id=context.project_id)
            check_approval_current(context, plan, approval, uow.connection.scalar(select(func.clock_timestamp())))
            deployment = package_plan(uow.connection, plan, approval)
            registry_roles = {item.role for item in deployment.plan.registry_sources}
            matched_artifacts = [
                item for item in deployment.manifest.artifacts
                if item.role not in registry_roles and item.storage_id == storage_id
            ]
            if not matched_artifacts:
                raise TaskBoundaryError("remote_artifact_not_in_plan", status_code=403)
            expected_digest = matched_artifacts[0].archive_digest
            expected_platform = deployment.plan.platform
            if (
                storage_id != "oci-" + expected_digest.removeprefix("sha256:")
                or any(
                    item.archive_digest != expected_digest or item.platform != expected_platform
                    for item in matched_artifacts
                )
            ):
                raise TaskBoundaryError("remote_artifact_not_in_plan", status_code=403)

            hub_location_id = self._resolve_hub_artifact_location(
                uow.connection,
                context.project_id,
                deployment,
                matched_artifacts,
                storage_id=storage_id,
                expected_digest=expected_digest,
                expected_platform=expected_platform,
            )
            project_id, binding_id = context.project_id, plan.value.binding.binding_id
        if self.artifact_store is None:
            raise TaskBoundaryError("remote_artifact_store_unavailable", status_code=503)
        return self._open_guarded_artifact(
            project_id,
            binding_id,
            operation,
            storage_id,
            expected_digest=expected_digest,
            expected_platform=expected_platform,
            hub_location_id=hub_location_id,
        )

    def _resolve_hub_artifact_location(
        self,
        connection,
        project_id,
        deployment,
        matched_artifacts,
        *,
        storage_id: str,
        expected_digest: str,
        expected_platform: str,
    ) -> str | None:
        planned_routes = deployment.plan.artifact_routes
        if planned_routes:
            matched_roles = {item.role for item in matched_artifacts}
            matched_routes = [route for route in planned_routes if route.role in matched_roles]
            if not matched_routes or any(
                route.storage_id != storage_id
                or route.archive_digest != expected_digest
                or route.platform != expected_platform
                for route in matched_routes
            ):
                raise TaskBoundaryError("remote_artifact_not_in_plan", status_code=403)
            hub_routes = [route for route in matched_routes if route.mode == "hub_pull"]
            if not hub_routes:
                raise TaskBoundaryError("remote_artifact_node_only", status_code=403)
            content_row = connection.execute(
                select(artifact_contents.c.storage_id, artifact_contents.c.platform).where(
                    artifact_contents.c.project_id == project_id,
                    artifact_contents.c.archive_digest == expected_digest,
                )
            ).mappings().one_or_none()
            if (
                content_row is None
                or content_row["storage_id"] != storage_id
                or content_row["platform"] != expected_platform
            ):
                raise TaskBoundaryError("remote_execution_gate_closed")
            route_location_ids = {route.location_id for route in hub_routes}
            hub_loc = connection.execute(
                select(artifact_locations.c.location_id).where(
                    artifact_locations.c.project_id == project_id,
                    artifact_locations.c.archive_digest == expected_digest,
                    artifact_locations.c.storage_id == storage_id,
                    artifact_locations.c.store_kind == "hub",
                    artifact_locations.c.status == "verified",
                    artifact_locations.c.location_id.in_(route_location_ids),
                )
            ).mappings().first()
            if hub_loc is None:
                raise TaskBoundaryError("remote_execution_gate_closed")
            return hub_loc["location_id"]

        locs = connection.execute(
            select(
                artifact_locations.c.location_id,
                artifact_locations.c.store_kind,
                artifact_locations.c.status,
            ).where(
                artifact_locations.c.project_id == project_id,
                artifact_locations.c.archive_digest == expected_digest,
                artifact_locations.c.storage_id == storage_id,
            )
        ).mappings().all()
        hub_locs = [item for item in locs if item["store_kind"] == "hub"]
        if not hub_locs:
            if any(item["store_kind"] == "node_archive_store" for item in locs):
                raise TaskBoundaryError("remote_artifact_node_only", status_code=403)
            return None
        verified_hub = next((item for item in hub_locs if item["status"] == "verified"), None)
        if verified_hub is None:
            raise TaskBoundaryError("remote_execution_gate_closed")
        return verified_hub["location_id"]

    @contextmanager
    def _open_guarded_artifact(
        self,
        project_id,
        binding_id,
        operation,
        storage_id,
        *,
        expected_digest=None,
        expected_platform=None,
        hub_location_id=None,
    ):
        # 在数据库短事务外校验归档文件完整性和平台，发现损坏立即标记并拒绝传输。
        if expected_digest is not None and storage_id != "oci-" + expected_digest.removeprefix("sha256:"):
            raise TaskBoundaryError("remote_artifact_not_in_plan", status_code=403)
        try:
            with self.artifact_store.open_archive(storage_id, expected_platform=expected_platform) as stream:
                with UnitOfWork(self.engine) as uow:
                    lock_binding(uow.connection, project_id, binding_id)
                    require_open_operation(uow.connection, operation, project_id=project_id)
                yield stream
        except ArtifactContentError as error:
            if hub_location_id is not None:
                try:
                    with UnitOfWork(self.engine) as uow:
                        mark_artifact_location_corrupted_in_uow(
                            uow, project_id, hub_location_id, error_code=error.code,
                        )
                except Exception:
                    pass
            raise TaskBoundaryError("remote_artifact_store_unavailable", status_code=503) from None
