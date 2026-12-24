"""Exactly one finite local progression; durable intent is never an automatic retry."""

from __future__ import annotations

import http.client
import json
import socket
from contextlib import closing
from time import monotonic
from typing import get_args
from uuid import uuid4

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.permit_contracts import PermitGate, accept_grant, check_start
from packages.contracts.p1.cancel_contracts import RemoteStopReceipt
from packages.contracts.p1.delivery_records import TargetObservation
from packages.contracts.p1.probe_records import ProbeJob, ProbeReport
from packages.contracts.p1.probes import ProbeResult, ProbeSettings
from packages.contracts.p1.remote_delivery import RemotePermitRequest, RemotePlan, RemoteStepReason, RemoteStepResult
from . import backups, restart
from .channel import RemoteChannelError
from .ledger import RemoteError
from .loopback import FrontendLoopback, container_ip, entry_endpoints


BINDING_WAIT_CODES = ("delivery_target_unavailable", "remote_executor_stale")
_MAX_PROBE_BYTES = 64 * 1024


def _resolve_json_path(data: object, dotted_path: str) -> tuple[bool, object]:
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdecimal():
            index = int(segment)
            if 0 <= index < len(current):
                current = current[index]
            else:
                return False, None
        else:
            return False, None
    return True, current


def _json_value_matches(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if expected is None:
        return actual is None
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return actual == expected
    return type(actual) is type(expected) and actual == expected


def _execute_http_probe(host: str, port: int, host_header: str, settings: ProbeSettings) -> ProbeResult:
    started = monotonic()
    deadline = started + settings.timeout_seconds
    status: int | None = None

    def make(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=status,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,
        )

    headers = {"Host": host_header, "Accept-Encoding": "identity", "Connection": "close"}
    headers.update(settings.headers)
    try:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return make("timeout")
        with closing(http.client.HTTPConnection(host, port, timeout=remaining)) as conn:
            conn.request(settings.method, settings.path or "/", headers=headers)
            remaining = deadline - monotonic()
            if remaining <= 0:
                return make("timeout")
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            response = conn.getresponse()
            if not (100 <= response.status <= 599):
                return make("invalid_response")
            status = response.status
            if status not in settings.expected_statuses:
                return make("http_status")
            content_length = response.getheader("Content-Length")
            if content_length is not None and content_length.strip().isdecimal():
                if int(content_length.strip()) > _MAX_PROBE_BYTES:
                    return make("too_large")
            body = bytearray()
            if settings.method != "HEAD":
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        return make("timeout")
                    if conn.sock is not None:
                        conn.sock.settimeout(remaining)
                    chunk = response.read(8192)
                    if not chunk:
                        break
                    if len(body) + len(chunk) > _MAX_PROBE_BYTES:
                        return make("too_large")
                    body.extend(chunk)
    except TimeoutError:
        return make("timeout")
    except http.client.HTTPException:
        return make("invalid_response")
    except OSError:
        return make("unreachable")

    if settings.body_contains is not None:
        text = body.decode("utf-8", errors="replace")
        if settings.body_contains not in text:
            return make("assertion_failed")

    if settings.json_assertions:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return make("invalid_response")
        for path, expected in settings.json_assertions.items():
            found, actual = _resolve_json_path(parsed, path)
            if not found or not _json_value_matches(actual, expected):
                return make("assertion_failed")

    return make("ok")


def _execute_tcp_probe(host: str, port: int, timeout_seconds: int) -> ProbeResult:
    started = monotonic()

    def make(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=None,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,
        )

    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return make("ok")
    except TimeoutError:
        return make("timeout")
    except ConnectionRefusedError:
        return make("tcp_refused")
    except OSError:
        return make("unreachable")


class Agent:
    def __init__(self, ledger, channel, clock, backend, registration):
        self.ledger, self.channel, self.clock = ledger, channel, clock
        self.backend, self.registration = backend, registration
        self.backend.loopback = FrontendLoopback()
        self._pending_result_operation_id: str | None = None
        self._unaccepted_grants: dict[tuple[str, str], set[str]] = {}

    def _current_binding_plan(self, binding_id: str):
        row = self.ledger.db.execute(
            "SELECT payload FROM operations WHERE binding=? AND status='succeeded' ORDER BY rowid DESC LIMIT 1",
            (binding_id,),
        ).fetchone()
        if row is None:
            return None
        try:
            return RemotePlan.model_validate_json(row["payload"]).plan
        except ValueError:
            return None

    def run_once(self) -> str:
        if self._pending_result_operation_id is not None:
            operation_id = self._pending_result_operation_id
            self._pending_result_operation_id = None
            return self.reconcile(operation_id)
        target = self.registration
        try:
            bindings = self.channel.bindings(target.executor_instance, target.generation)
        except RemoteChannelError as error:
            if error.code in BINDING_WAIT_CODES:
                self.backend.loopback.close()
                return error.code
            raise
        self.backend.sync_hub_time(bindings.hub_time)
        active_binding_ids = {binding.binding_id for binding in bindings.bindings}
        for stale_id in list(self.backend.loopback.active_binding_ids() - active_binding_ids):
            self.backend.loopback.close(stale_id)

        jobs_by_binding: dict[str, list[ProbeJob]] = {}
        for job in bindings.probes:
            jobs_by_binding.setdefault(job.binding_id, []).append(job)

        for binding in bindings.bindings:
            state = self.backend.observe_binding(binding)
            reports: list[ProbeReport] = []
            for job in jobs_by_binding.get(binding.binding_id, ()):
                outcome = self._probe(binding, job, state)
                reports.append(ProbeReport(job=job, observed_at=self.backend.utc_now(), result=outcome))
            observation = TargetObservation(
                observation_id="remote-observation-" + uuid4().hex,
                binding_id=binding.binding_id,
                target_id=target.target_id,
                installation_id=target.installation_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                reconciled=not bool(state.unregistered_resources),
                state=state,
                conflicting_loopback_ports=self.backend.loopback.conflicting_ports(
                    exclude_binding_id=binding.binding_id,
                ),
                active_loopback_ports=self.backend.loopback.active_ports(binding.binding_id),
                observed_at=reports[-1].observed_at if reports else self.backend.utc_now(),
            )
            evidence = self.backend.evidence.collect(self.backend.docker, observation)
            self.channel.observe(observation, probes=tuple(reports), evidence=evidence)

        result = self.channel.poll(target.executor_instance, target.generation)
        if result.restart is not None:
            return restart.run(self, result.restart)
        if result.backup is not None:
            plan = self._current_binding_plan(result.backup.binding.binding_id)
            outcome = backups.execute_backup(
                self.ledger, self.backend.docker, self.backend.resources, result.backup, plan=plan,
            )
            self.channel.report_backup(outcome)
            return outcome.status
        if result.restore is not None:
            plan = self._current_binding_plan(result.restore.binding.binding_id)
            outcome = backups.execute_restore(
                self.ledger, self.backend.docker, self.backend.resources, result.restore, plan=plan,
            )
            self.channel.report_restore(outcome)
            return outcome.status
        if result.deployment is None:
            return result.code
        if result.code == "stop_requested":
            return self.confirm_stop(result)
        if result.code == "reconcile_original":
            return self.reconcile(result.deployment.operation_id, expected=result.deployment)
        return self.advance(result.deployment, result.issued_grant_ids)

    def _probe(self, binding, job: ProbeJob, state) -> ProbeResult:
        settings = job.settings
        unavailable = ProbeResult(status_code=None, duration_ms=0, passed=False, reason="unreachable")
        deployment = self.backend.observed_deployment
        if deployment is None or deployment.plan.binding != binding:
            return unavailable
        if job.plan_id is not None and job.plan_id != deployment.plan.plan_id:
            return unavailable
        service = settings.service
        observed_service = state.services.get(service)
        if observed_service is None or observed_service.state != "running":
            return unavailable

        plan = deployment.plan
        if settings.source == "internal_http":
            if self.backend.loopback:
                for role, port in entry_endpoints(plan):
                    if role == service and port.target == settings.port:
                        return _execute_http_probe(
                            port.host_ip,
                            port.published,
                            f"{port.host_ip}:{port.published}",
                            settings,
                        )
            try:
                actual = self.backend.docker.inspect(plan.binding.namespace + "-" + service)
                ip = container_ip(self.backend.docker, plan, service, actual)
            except RemoteError:
                return unavailable
            return _execute_http_probe(ip, settings.port, f"{service}:{settings.port}", settings)

        if settings.source == "internal_tcp":
            try:
                actual = self.backend.docker.inspect(plan.binding.namespace + "-" + service)
                ip = container_ip(self.backend.docker, plan, service, actual)
            except RemoteError:
                return unavailable
            return _execute_tcp_probe(ip, settings.port, settings.timeout_seconds)

        return unavailable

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
                        if error.code == "deployment_cancel_requested" and not issued_grant_ids:
                            self.ledger.discard_unissued(deployment)
                            self._unaccepted_grants.pop((deployment.operation_id, step.step_id), None)
                        raise
                self._report_result(result)
                if result.status != "succeeded":
                    return "needs_reconciliation"
            self.ledger.complete(deployment, result.state)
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
            row = self.ledger.db.execute("SELECT payload FROM restart_operations WHERE id=?", (operation_id,)).fetchone()
            if row is None:
                raise RemoteError("remote_original_operation_missing")
            job = restart.RestartIntent.model_validate_json(row[0]).job
            if job.operation_id != operation_id or not job.grant_id:
                raise RemoteError("remote_original_operation_binding_invalid")
            return restart.run(self, job)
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
            # A completed operation may be replayed after a newer deployment on the same binding.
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
            return "succeeded"

    def _report_result(self, result):
        try:
            self.channel.report(result)
        except RemoteChannelError as error:
            if error.action == "reconnect":
                self._pending_result_operation_id = result.operation_id
            raise

    def _original(self, deployment, step, existing, *, reason=None):
        if existing["digest"] != step.input_digest:
            raise RemoteError("remote_step_digest_conflict")
        saved = None if existing["result"] is None else RemoteStepResult.model_validate_json(existing["result"])
        if saved is not None and saved.status != "unknown":
            return saved
        # A crash, lost receipt or ambiguous daemon response is queried, never re-executed.
        outcome = self.backend.query(deployment, step)
        result = self._result(deployment, step, existing["grant_id"], outcome, state=self.backend.last_state,
            reason=reason or (saved.reason_code if saved else None))
        if saved is not None and result.model_dump(exclude={"observed_at"}) == saved.model_dump(exclude={"observed_at"}):
            return saved
        self.ledger.finish(result)
        return result

    def _new_step(self, deployment, step, issued_grant_ids):
        self.ledger.close_unstarted(deployment.operation_id, step.step_id)
        observation = self.observe(deployment)
        self.channel.observe(observation)
        mapping = self.clock.sample(self.channel, self.registration.executor_instance, self.registration.generation)
        # 只关闭本进程请求过、Hub 确认已签发且尚未接受的许可。已写入启动意图的步骤不会进入此处。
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
        # Hub 按请求摘要生成许可 ID。即使旧响应迟到，也只接受当前请求对应的许可。
        expected_id = "grant-" + delivery_digest(request)[7:]
        unaccepted.add(expected_id)
        permission = self.channel.permit(request)
        grant = permission.grant
        if grant.grant_id != expected_id:
            raise RemoteError("remote_grant_binding_invalid")
        self._check_binding(deployment, step, grant, request)
        # The sample may predate issuance; a fresh sample moves the full lower bound beyond it.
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
            # Report the executor's durable start, not merely receipt of a permit.
            self.channel.report(self._result(deployment, step, grant.grant_id,
                {"status": "running", "intent": dict(intent)}, state=observation.state))
            # Neither fsync nor the report may extend the original start window.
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
