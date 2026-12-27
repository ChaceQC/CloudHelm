"""节点端控制循环：优先补报原操作与核对占坑，快路径领控制命令，后台异步探测与采证。"""

from __future__ import annotations

from typing import get_args
from uuid import uuid4

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.cancellation import RemoteStopReceipt
from packages.contracts.deployments.permits import PermitGate, accept_grant, check_start
from packages.contracts.deployments.records import TargetObservation
from packages.contracts.nodes.remote_channel import (
    RemoteOperationStatusRequest,
    RemotePermitRequest,
    RemotePlan,
    RemoteStepReason,
    RemoteStepResult,
)
from packages.contracts.operations.probes import ProbeJob
from . import backups, emergency_ledger, probes, restart
from .channel import RemoteChannelError
from .ledger import RemoteError
from .loopback import FrontendLoopback

BINDING_WAIT_CODES = (
    "delivery_target_unavailable",
    "remote_executor_stale",
    "remote_authentication_failed",
)
_MAX_PROBE_BATCHES = 8


class Agent:
    def __init__(self, ledger, channel, clock, backend, registration, *, probe_channel=None):
        self.ledger, self.channel, self.clock = ledger, channel, clock
        self.backend, self.registration = backend, registration
        self.backend.loopback = FrontendLoopback()
        self._pending_result_operation_id: str | None = None
        self._unaccepted_grants: dict[tuple[str, str], set[str]] = {}
        self._confirmed_maintenance: set[tuple[str, str, str]] = set()
        self._reported_step_digests: set[tuple[str, str, str]] = set()
        self._probe_worker = probes.AsyncProbeWorker(
            docker=backend.docker,
            registration=registration,
            utc_now=backend.utc_now,
            channel_factory=lambda: self._build_probe_channel(probe_channel),
        )

    def _build_probe_channel(self, explicit_channel):
        if explicit_channel is not None:
            return explicit_channel, False
        if hasattr(self.channel, "clone"):
            return self.channel.clone(), True
        return self.channel, False

    def close(self) -> None:
        self._probe_worker.close()
        if self.backend.loopback is not None:
            self.backend.loopback.close()

    def _clear_unaccepted_for_operation(self, operation_id: str) -> None:
        for key in [k for k in self._unaccepted_grants if k[0] == operation_id]:
            self._unaccepted_grants.pop(key, None)

    def _query_operation_status(self, operation_id: str, *, plan_digest: str | None = None):
        if not hasattr(self.channel, "operation_status"):
            return None
        target = self.registration
        return self.channel.operation_status(
            operation_id,
            RemoteOperationStatusRequest(
                executor_instance=target.executor_instance,
                generation=target.generation,
                plan_digest=plan_digest,
            ),
        )

    def _reconcile_pending_results(self) -> str | None:
        """重启或重连后优先补报本地未确认的部署、重启和备份/恢复结果，绝不重复启动旧步骤。"""
        if self._pending_result_operation_id is not None:
            operation_id = self._pending_result_operation_id
            self._pending_result_operation_id = None
            return self.reconcile(operation_id)

        if not hasattr(self.ledger, "unconfirmed_maintenance_operations"):
            return None
        pending = self.ledger.unconfirmed_maintenance_operations()

        for row in pending.get("restart", ()):
            op_id = row["id"]
            saved_digest = delivery_digest(row["result"]) if row["result"] else ""
            marker = ("restart", op_id, saved_digest)
            if saved_digest and marker in self._confirmed_maintenance:
                continue
            if row["result"] is None:
                result = restart.reconcile_local(self, row)
                self._confirmed_maintenance.add(("restart", op_id, delivery_digest(result.model_dump_json())))
                return result.status
            status = self._query_operation_status(op_id, plan_digest=row["digest"])
            if status is not None and status.status in {"active", "unknown"}:
                result = restart.reconcile_local(self, row)
                self._confirmed_maintenance.add(("restart", op_id, delivery_digest(result.model_dump_json())))
                return result.status
            self._confirmed_maintenance.add(marker)

        for row in pending.get("backup", ()):
            op_id = row["id"]
            kind = row["kind"]
            saved_digest = delivery_digest(row["result"]) if row["result"] else ""
            marker = (kind, op_id, saved_digest)
            if saved_digest and marker in self._confirmed_maintenance:
                continue
            if row["result"] is None:
                result = backups.reconcile_local(self, row)
                self._confirmed_maintenance.add((kind, op_id, delivery_digest(result.model_dump_json())))
                return result.status
            status = self._query_operation_status(op_id, plan_digest=row["plan_digest"])
            if status is not None and status.status in {"active", "unknown"}:
                result = backups.reconcile_local(self, row)
                self._confirmed_maintenance.add((kind, op_id, delivery_digest(result.model_dump_json())))
                return result.status
            self._confirmed_maintenance.add(marker)

        return None

    def _has_unreported_steps(self, operation_id: str) -> bool:
        rows = self.ledger.db.execute(
            "SELECT step, status, result FROM steps WHERE operation=? ORDER BY rowid",
            (operation_id,),
        ).fetchall()
        for row in rows:
            if row["result"] is None:
                return True
            marker = (operation_id, row["step"], delivery_digest(row["result"]))
            if marker not in self._reported_step_digests:
                return True
        return False

    def _reconcile_local_active_operations(self) -> str | None:
        """在 poll 和 observe_binding 之前核对本地 active/stopping 操作，清理首次许可前断线占坑。"""
        if not hasattr(self.ledger, "active_operations"):
            return None
        target = self.registration
        db = self.ledger.db
        for row in self.ledger.active_operations():
            try:
                deployment = RemotePlan.model_validate_json(row["payload"])
            except ValueError:
                continue
            plan = deployment.plan
            if plan.executor_instance != target.executor_instance or plan.generation != target.generation:
                continue
            op_id = deployment.operation_id
            need_step_reconcile = False
            with self.ledger.locked(plan.binding.binding_id):
                fresh = db.execute("SELECT * FROM operations WHERE id=?", (op_id,)).fetchone()
                if fresh is None or fresh["status"] not in ("active", "stopping"):
                    continue
                has_grants = bool(db.execute("SELECT 1 FROM grants WHERE operation=? LIMIT 1", (op_id,)).fetchone())
                has_steps = bool(db.execute("SELECT 1 FROM steps WHERE operation=? LIMIT 1", (op_id,)).fetchone())
                has_closeouts = bool(db.execute("SELECT 1 FROM closeouts WHERE operation=? LIMIT 1", (op_id,)).fetchone())
                status = self._query_operation_status(op_id, plan_digest=deployment.plan_digest)
                if status is None:
                    continue

                # 分支 A：Hub 确认从未签发许可且允许丢弃，且本地全无许可/步骤/清理记录时安全退坑。
                if (
                    status.can_discard_unissued
                    and not status.ever_issued_permit
                    and not status.issued_grant_ids
                    and not has_grants
                    and not has_steps
                    and not has_closeouts
                    and fresh["status"] == "active"
                ):
                    if self.ledger.discard_unissued(deployment):
                        self._clear_unaccepted_for_operation(op_id)
                    continue

                # 分支 B：Hub 已签发许可但本地尚未落盘（许可响应丢失），绝不删除，记录未受理许可。
                if status.issued_grant_ids and not has_grants and not has_steps:
                    first_step = plan.steps[0].step_id
                    self._unaccepted_grants.setdefault((op_id, first_step), set()).update(status.issued_grant_ids)
                    continue

                # 分支 C：仅当存在尚未向 Hub 确认送达的步骤结果时，沿原 operation_id 优先补报。
                if has_steps and self._has_unreported_steps(op_id):
                    need_step_reconcile = True

            if need_step_reconcile:
                return self.reconcile(op_id, expected=deployment)
        return None

    def _observe_and_dispatch_probes(self) -> None:
        """快速上报容器状态，并将未过期的到期探针与采证只读快照投递给后台线程，绝不阻塞控制通道。"""
        target = self.registration
        seen_probe_keys: set[tuple[str, str, str | None, str | None, int]] = set()
        reported_bindings: set[str] = set()

        for batch_index in range(_MAX_PROBE_BATCHES):
            bindings = self.channel.bindings(target.executor_instance, target.generation)
            self.backend.sync_hub_time(bindings.hub_time)
            current_hub_time = self.backend.utc_now()

            if batch_index == 0:
                active_binding_ids = {binding.binding_id for binding in bindings.bindings}
                for stale_id in list(self.backend.loopback.active_binding_ids() - active_binding_ids):
                    self.backend.loopback.close(stale_id)

            jobs_by_binding: dict[str, list[ProbeJob]] = {}
            for job in bindings.probes:
                if probes.is_probe_job_expired(job, current_hub_time):
                    continue
                dedup_key = (job.binding_id, job.probe_key, job.policy_id, job.trial_id, job.sequence)
                if dedup_key in seen_probe_keys:
                    continue
                seen_probe_keys.add(dedup_key)
                jobs_by_binding.setdefault(job.binding_id, []).append(job)

            for binding in bindings.bindings:
                binding_id = binding.binding_id
                due_jobs = tuple(jobs_by_binding.get(binding_id, ()))
                first_pass = binding_id not in reported_bindings
                if not first_pass and not due_jobs:
                    continue
                state = self.backend.observe_binding(binding)
                now = self.backend.utc_now()
                if first_pass:
                    observation = TargetObservation(
                        observation_id="remote-observation-" + uuid4().hex,
                        binding_id=binding_id,
                        target_id=target.target_id,
                        installation_id=target.installation_id,
                        executor_instance=target.executor_instance,
                        generation=target.generation,
                        reconciled=not bool(state.unregistered_resources),
                        state=state,
                        conflicting_loopback_ports=self.backend.loopback.conflicting_ports(
                            exclude_binding_id=binding_id,
                        ),
                        active_loopback_ports=self.backend.loopback.active_ports(binding_id),
                        observed_at=now,
                    )
                    # 主控制通道仅上报轻量状态观测，慢探针与日志采证交给后台独立通道异步上报。
                    self.channel.observe(observation)
                    reported_bindings.add(binding_id)

                observed_dep = self.backend.observed_deployment
                snapshot = probes.ProbeEvidenceSnapshot(
                    binding=binding,
                    plan=observed_dep.plan if observed_dep is not None else None,
                    service_states={name: svc.state for name, svc in state.services.items()},
                    containers_map=dict(self.backend.evidence.containers),
                    secret_values=self.backend.evidence.secrets.get(binding_id, ()),
                    has_loopback=bool(self.backend.loopback),
                    observed_at=now,
                    jobs=due_jobs,
                    collect_evidence=first_pass,
                )
                self._probe_worker.submit(snapshot)

            if not getattr(bindings, "has_more_probes", False):
                break

    def run_once(self) -> str:
        # 1. 重启/重连优先补报本地未确认原操作（部署/重启/备份/恢复）。
        try:
            reconciled = self._reconcile_pending_results()
            if reconciled is not None:
                return reconciled
            # 2. 在 poll 和 observe_binding 之前核对本地活跃操作，清理首次许可前断线占坑。
            active_reconciled = self._reconcile_local_active_operations()
            if active_reconciled is not None:
                return active_reconciled
            # 3. 快路径领取控制命令，绝不被慢探针或慢日志阻塞。
            target = self.registration
            result = self.channel.poll(target.executor_instance, target.generation)
        except RemoteChannelError as error:
            if error.code in BINDING_WAIT_CODES:
                self.backend.loopback.close()
                return error.code
            raise

        if result.kind == "restart":
            return restart.run(self, result.restart)
        if result.kind == "backup":
            return backups.run_backup(self, result.backup)
        if result.kind == "restore":
            return backups.run_restore(self, result.restore)
        if result.kind == "deployment":
            if result.code == "stop_requested":
                return self.confirm_stop(result)
            if result.code == "reconcile_original":
                return self.reconcile(result.deployment.operation_id, expected=result.deployment)
            return self.advance(result.deployment, result.issued_grant_ids)

        # 4. 控制通道无待执行命令（idle / waiting_authorization）时同步上报绑定状态并投递异步探针。
        try:
            self._observe_and_dispatch_probes()
        except RemoteChannelError as error:
            if error.code in BINDING_WAIT_CODES:
                self.backend.loopback.close()
                return error.code
            raise
        return result.code

    def observe(self, deployment):
        plan, target = deployment.plan, self.registration
        state = self.backend.observe(deployment)
        return TargetObservation(
            observation_id="remote-observation-" + uuid4().hex,
            binding_id=plan.binding.binding_id,
            target_id=target.target_id,
            installation_id=target.installation_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            reconciled=not bool(state.unregistered_resources),
            state=state,
            conflicting_loopback_ports=self.backend.loopback.conflicting_ports(
                exclude_binding_id=plan.binding.binding_id,
            ),
            active_loopback_ports=self.backend.loopback.active_ports(plan.binding.binding_id),
            observed_at=self.backend.utc_now(),
        )

    def _try_discard_after_terminal_error(self, deployment, step_id: str) -> None:
        """捕获终止错误时先通过 operation_status 核对 Hub 真实状态，再决定是否清理本地占坑。"""
        op_id = deployment.operation_id
        db = self.ledger.db
        has_grants = bool(db.execute("SELECT 1 FROM grants WHERE operation=? LIMIT 1", (op_id,)).fetchone())
        has_steps = bool(db.execute("SELECT 1 FROM steps WHERE operation=? LIMIT 1", (op_id,)).fetchone())
        has_closeouts = bool(db.execute("SELECT 1 FROM closeouts WHERE operation=? LIMIT 1", (op_id,)).fetchone())
        if has_grants or has_steps or has_closeouts:
            return
        try:
            status = self._query_operation_status(op_id, plan_digest=deployment.plan_digest)
        except RemoteChannelError:
            return
        if status is None:
            return
        if status.can_discard_unissued and not status.ever_issued_permit and not status.issued_grant_ids:
            if self.ledger.discard_unissued(deployment):
                self._clear_unaccepted_for_operation(op_id)
        elif status.issued_grant_ids:
            self._unaccepted_grants.setdefault((op_id, step_id), set()).update(status.issued_grant_ids)

    def advance(self, deployment, issued_grant_ids):
        self.ledger.require_open(deployment.operation_id)
        plan = deployment.plan
        if (plan.executor_instance != self.registration.executor_instance or plan.generation != self.registration.generation
                or plan.binding.installation_id != self.registration.installation_id
                or plan.binding.target_id != self.registration.target_id):
            raise RemoteError("remote_plan_executor_mismatch")
        self.backend.validate(deployment)
        with self.ledger.locked(plan.binding.binding_id):
            self.ledger.receive(deployment)
            for step in plan.steps:
                if existing := self.ledger.step(deployment.operation_id, step.step_id):
                    result = self._original(deployment, step, existing)
                else:
                    try:
                        result = self._new_step(deployment, step, issued_grant_ids)
                    except RemoteChannelError as error:
                        if error.action == "reconcile_original":
                            self._try_discard_after_terminal_error(deployment, step.step_id)
                        raise
                self._report_result(result)
                if result.status != "succeeded":
                    return "needs_reconciliation"
            self.ledger.complete(deployment, result.state)
            self.backend.cleanup_unused_config_copies()
            return "succeeded"

    def confirm_stop(self, request, *, maintenance=False):
        deployment = request.deployment
        operation, plan = deployment.operation_id, deployment.plan
        if (request.control_revision != plan.expected_state.environment_revision + 2
                or (not maintenance and plan.executor_instance != self.registration.executor_instance)
                or plan.generation != self.registration.generation
                or plan.binding.installation_id != self.registration.installation_id
                or plan.binding.target_id != self.registration.target_id):
            raise RemoteError("remote_stop_binding_invalid")
        with self.ledger.locked(plan.binding.binding_id):
            db = self.ledger.db
            row = db.execute("SELECT * FROM operations WHERE id=?", (operation,)).fetchone()
            if (row is None or row["digest"] != deployment.plan_digest or row["binding"] != plan.binding.binding_id
                    or RemotePlan.model_validate_json(row["payload"]) != deployment):
                raise RemoteError("remote_original_operation_missing")
            self.ledger.require_open(operation)
            self.backend.current, self.backend.last_state = deployment, None
            with self.ledger.transaction():
                db.execute("UPDATE grants SET closed=1 WHERE operation=? AND id NOT IN "
                    "(SELECT grant_id FROM steps WHERE operation=?)", (operation, operation))
                db.execute("UPDATE operations SET status='stopping' WHERE id=? AND status='active'", (operation,))
            results = {}
            unused = set(request.issued_grant_ids)
            for step in plan.steps:
                intent = self.ledger.step(operation, step.step_id)
                if intent is None:
                    self._unaccepted_grants.pop((operation, step.step_id), None)
                    continue
                result = self._original(deployment, step, intent)
                self._report_result(result)
                if result.status not in ("succeeded", "failed_known") or result.grant_id not in unused:
                    return "needs_reconciliation"
                unused.remove(result.grant_id)
                results[step.step_id] = delivery_digest(result)
            state = self.backend.observe(deployment)
            if state.unregistered_resources:
                return "needs_reconciliation"
            if len(results) == len(plan.steps) and all(item["status"] == "succeeded" for item in self.ledger.results(operation)):
                self.ledger.complete(deployment, state)
            else:
                db.execute("UPDATE operations SET status='stopped' WHERE id=?", (operation,))
            receipt = RemoteStopReceipt(operation_id=operation, plan_digest=deployment.plan_digest,
                control_revision=request.control_revision, executor_instance=plan.executor_instance,
                generation=plan.generation, closed_grant_ids=tuple(sorted(unused)), result_digests=results,
                state=state, observed_at=self.backend.utc_now())
            self.channel.stop(receipt)
            return "stopped"

    def reconcile(self, operation_id, *, expected=None, maintenance=False):
        if operation_id.startswith("restart-"):
            row = self.ledger.db.execute("SELECT * FROM restart_operations WHERE id=?", (operation_id,)).fetchone()
            if row is None:
                raise RemoteError("remote_original_operation_missing")
            job = restart.RestartIntent.model_validate_json(row["payload"]).job
            if job.operation_id != operation_id or not job.grant_id:
                raise RemoteError("remote_original_operation_binding_invalid")
            return restart.run(self, job)
        if operation_id.startswith(("backup-", "restore-")):
            row = self.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (operation_id,)).fetchone()
            if row is None:
                raise RemoteError("remote_original_operation_missing")
            return backups.reconcile_local(self, row).status
        row = self.ledger.db.execute("SELECT payload FROM operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise RemoteError("remote_original_operation_missing")
        deployment = RemotePlan.model_validate_json(row[0])
        if expected is not None and deployment != expected:
            raise RemoteError("remote_original_operation_binding_invalid")
        if maintenance:
            request = self.channel.stop_request(operation_id, deployment.plan_digest)
            if request is not None:
                return self.confirm_stop(request, maintenance=True)
        with self.ledger.locked(deployment.plan.binding.binding_id):
            self.ledger.require_open(operation_id)
            current = self.ledger.db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
            lineage = self.ledger.db.execute("SELECT installation FROM lineage").fetchall()
            binding, target = deployment.plan.binding, self.registration
            if (current is None or current["payload"] != row[0] or deployment.operation_id != operation_id
                    or current["binding"] != binding.binding_id or current["digest"] != deployment.plan_digest):
                raise RemoteError("remote_original_operation_binding_invalid")
            if (len(lineage) != 1 or lineage[0][0] != binding.installation_id
                    or target.installation_id != binding.installation_id or target.target_id != binding.target_id):
                raise RemoteError("remote_original_target_mismatch")
            if current["status"] == "succeeded":
                return "succeeded"
            self.backend.current = deployment
            self.backend.last_state = None
            for step in deployment.plan.steps:
                existing = self.ledger.step(operation_id, step.step_id)
                if existing is None:
                    return "original_facts_reported_no_new_step"
                try:
                    result = self._original(deployment, step, existing)
                    stored = self.ledger.step(operation_id, step.step_id)
                    if (result.operation_id != operation_id or result.plan_digest != deployment.plan_digest
                            or result.step_id != step.step_id or result.input_digest != step.input_digest
                            or result.grant_id != existing["grant_id"] or stored["status"] != result.status
                            or result.executor_instance != deployment.plan.executor_instance
                            or result.generation != deployment.plan.generation):
                        raise RemoteError("remote_result_binding_invalid")
                    self._report_result(result)
                except RemoteChannelError:
                    raise
                except Exception:
                    return "needs_reconciliation"
                if result.status != "succeeded":
                    return "needs_reconciliation"
            self.ledger.complete(deployment, result.state)
            self.backend.cleanup_unused_config_copies()
            return "succeeded"

    def _report_result(self, result):
        try:
            self.channel.report(result)
        except RemoteChannelError as error:
            if error.action == "reconnect":
                self._pending_result_operation_id = result.operation_id
            raise
        if result.status != "running":
            self._reported_step_digests.add(
                (result.operation_id, result.step_id, delivery_digest(result.model_dump_json()))
            )

    def _original(self, deployment, step, existing, *, reason=None):
        if existing["digest"] != step.input_digest:
            raise RemoteError("remote_step_digest_conflict")
        saved = None if existing["result"] is None else RemoteStepResult.model_validate_json(existing["result"])
        if saved is not None and saved.status != "unknown":
            return saved
        outcome = self.backend.query(deployment, step)
        result = self._result(deployment, step, existing["grant_id"], outcome, state=self.backend.last_state,
            reason=reason or (saved.reason_code if saved else None))
        if saved is not None and result.model_dump(exclude={"observed_at"}) == saved.model_dump(exclude={"observed_at"}):
            return saved
        self.ledger.finish(result)
        return result

    def _new_step(self, deployment, step, issued_grant_ids):
        self.ledger.close_unstarted(deployment.operation_id, step.step_id)
        # 步前同步核对保底：始终实时采集并上报观测，绝不使用后台缓存样本申请许可。
        observation = self.observe(deployment)
        self.channel.observe(observation)
        mapping = self.clock.sample(self.channel, self.registration.executor_instance, self.registration.generation)
        key = (deployment.operation_id, step.step_id)
        unaccepted = self._unaccepted_grants.setdefault(key, set())
        unaccepted.intersection_update(issued_grant_ids)
        closed = unaccepted.union(row[0] for row in self.ledger.db.execute(
            "SELECT id FROM grants WHERE operation=? AND step=? AND closed=1",
            key))
        request = RemotePermitRequest(operation_id=deployment.operation_id, plan_digest=deployment.plan_digest,
            step_id=step.step_id, mapping=mapping, actual_state_digest=delivery_digest(observation.state),
            predecessor_results_digest=delivery_digest(self.ledger.results(deployment.operation_id)),
            closed_unstarted_grants=tuple(sorted(closed)))
        expected_id = "grant-" + delivery_digest(request)[7:]
        unaccepted.add(expected_id)
        permission = self.channel.permit(request)
        grant = permission.grant
        if grant.grant_id != expected_id:
            raise RemoteError("remote_grant_binding_invalid")
        self._check_binding(deployment, step, grant, request)
        mapping = self.clock.sample(self.channel, self.registration.executor_instance, self.registration.generation)
        gate = self._gate(grant, mapping)
        acceptance = accept_grant(grant, mapping, gate)
        self.ledger.accept(deployment.operation_id, step.step_id, acceptance)
        unaccepted.remove(expected_id)
        self.backend.check_current(deployment)
        check_start(acceptance, mapping, self._gate(grant, mapping))
        self.ledger.intent(deployment.operation_id, step.step_id, step.input_digest, grant.grant_id)
        del self._unaccepted_grants[key]
        intent = self.ledger.step(deployment.operation_id, step.step_id)
        try:
            self.channel.report(self._result(deployment, step, grant.grant_id,
                {"status": "running", "intent": dict(intent)}, state=observation.state))
            check_start(acceptance, mapping, self._gate(grant, mapping))
            outcome = self.backend.execute(deployment, step, permission.environment_revision, grant_id=grant.grant_id)
        except Exception as error:
            reason = "remote_step_execution_error"
            if isinstance(error, RemoteError) and error.args and error.args[0] in get_args(RemoteStepReason):
                reason = error.args[0]
            elif isinstance(error, ValueError) and error.args in (("GRANT_TIME_WINDOW",), ("FIRST_ACCEPTANCE_WINDOW",)):
                reason = "remote_step_start_check_failed"
            result = self._original(deployment, step, intent, reason=reason)
            if not isinstance(error, RemoteChannelError):
                return result
            try:
                self._report_result(result)
            except RemoteChannelError as report_error:
                if error.action == "reconnect" and report_error.action != "reconnect":
                    raise
            raise
        result = self._result(deployment, step, grant.grant_id, outcome, state=self.backend.last_state)
        self.ledger.finish(result)
        return result

    def _check_binding(self, deployment, step, grant, request):
        binding = grant.binding
        if (binding.operation_id != deployment.operation_id or binding.plan_digest != deployment.plan_digest
                or binding.step_id != step.step_id or binding.input_digest != step.input_digest
                or binding.executor_instance != self.registration.executor_instance
                or binding.generation != self.registration.generation
                or binding.environment_execution_id != deployment.operation_id
                or binding.environment_config_revision_id != deployment.plan.configuration.configuration.config_revision_id
                or binding.actual_state_digest != request.actual_state_digest
                or binding.predecessor_results_digest != request.predecessor_results_digest):
            raise RemoteError("remote_grant_binding_invalid")

    def maintenance_gate(
        self,
        grant,
        mapping,
        *,
        binding_id: str,
        generation: int,
        environment_revision: int,
        resources_vector=None,
    ) -> PermitGate:
        """为重启、备份与恢复等维护操作构造本地许可校验门禁。"""
        emergency_ledger.check_normal_binding(self.ledger, binding_id, generation, environment_revision)
        if resources_vector is not None:
            self.backend.resources.verify(resources_vector)
        return PermitGate(
            binding=grant.binding,
            time_epoch=mapping.time_epoch,
            mapping_epoch=mapping.mapping_epoch,
            clock_continuity_id=self.clock.continuity,
            channel_binding_id=mapping.channel_binding_id,
            now_mono_us=self.clock.now(),
            authenticated=True,
            obtained_online=True,
            authorized=True,
            prerequisites_met=True,
            resources_reserved=True,
            step_known_unstarted=True,
            other_grants_closed=True,
            maintenance_active=False,
        )

    def _gate(self, grant, mapping):
        self.backend.check_local_gate()
        return PermitGate(binding=grant.binding, time_epoch=mapping.time_epoch, mapping_epoch=mapping.mapping_epoch,
            clock_continuity_id=self.clock.continuity, channel_binding_id=mapping.channel_binding_id,
            now_mono_us=self.clock.now(), authenticated=True, obtained_online=True, authorized=True,
            prerequisites_met=True, resources_reserved=True, step_known_unstarted=True, other_grants_closed=True,
            maintenance_active=False)

    def _result(self, deployment, step, grant_id, outcome, *, state=None, reason=None):
        status = outcome.get("status", "unknown")
        if status == "failed_known":
            reason = outcome.get("reason_code") or reason
        if status == "unknown" and reason is None:
            reason = "remote_step_result_unconfirmed"
        allowed = {"database_operation_id", "database_input_digest", "database_postchecks",
                   "health_started_at", "health_finished_at", "health_samples"}
        return RemoteStepResult(operation_id=deployment.operation_id, plan_digest=deployment.plan_digest,
            step_id=step.step_id, input_digest=step.input_digest, grant_id=grant_id,
            executor_instance=deployment.plan.executor_instance, generation=deployment.plan.generation,
            status=status, reason_code=reason if status in {"unknown", "failed_known"} else None,
            state=state if state is not None else self.backend.observe(deployment), evidence_digest=delivery_digest(outcome),
            observed_at=self.backend.utc_now(), **{key: value for key, value in outcome.items() if key in allowed})
