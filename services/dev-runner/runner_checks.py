"""独立 Runner 在单个开发资源组内完成通用候选验收或发布前验证。"""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
import logging
from time import sleep
from types import SimpleNamespace

from modules.artifacts.content_store import ArtifactStore
from packages.contracts.common.primitives import delivery_digest
from modules.integration.reference_acceptance import collect_candidate_phase
from modules.integration.verification import verification_phases, verification_spec
from modules.common.safe_paths import PrivateRoot, exists_at, read_regular
from packages.contracts.execution.protocol import engineering_group_id, engineering_reservation_id, match_runner
from packages.contracts.nodes.runner_channel import MAX_MESSAGE_BYTES
from packages.contracts.nodes.runner_checks import (
    NodeCheckJob,
    NodeCheckReport,
    NodeClosed,
    NodeFailure,
    NodePhase,
    NodeReady,
    NodeRuntime,
    NodeSetup,
)

from .candidate_verification import CandidateVerification
from .engineering_build_attempt import MAX_JOURNAL_BYTES, confirmed_stop, write_journal
from .resource_context import BoundGroup
from .resource_development import ENVELOPE
from .runner_host_channel import HostDispatcher
from modules.builds.toolchain import private_directory
from .runner_hub_channel import RunnerHubError
from .runner_sessions import RunnerHost, failure_code

_INTENT, _RESULT = "intent.json", "result.json"
_SAFE_REPORT_BYTES = MAX_MESSAGE_BYTES - 4096


def _trim_tail(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    if limit <= 16:
        return text[-limit:]
    marker = "[...截断]\n"
    return marker + text[-(limit - len(marker)):]


def _bounded_node_phase(step, outcome: NodePhase) -> NodePhase:
    """在通道消息上限内保留完整检查项与尽可能多的日志尾部。"""
    if len(NodeCheckReport(step=step, outcome=outcome).model_dump_json().encode("utf-8")) <= _SAFE_REPORT_BYTES:
        return outcome
    for limit in (1024, 256, 0):
        trimmed_checks = tuple(
            item.model_copy(update={
                "stdout_tail": _trim_tail(item.stdout_tail, limit) if limit else None,
                "stderr_tail": _trim_tail(item.stderr_tail, limit) if limit else None,
            })
            for item in outcome.checks
        )
        candidate = outcome.model_copy(update={
            "checks": trimmed_checks,
            "stdout_tail": _trim_tail(outcome.stdout_tail, limit) if limit else None,
            "stderr_tail": _trim_tail(outcome.stderr_tail, limit) if limit else None,
        })
        if len(NodeCheckReport(step=step, outcome=candidate).model_dump_json().encode("utf-8")) <= _SAFE_REPORT_BYTES:
            return candidate
    return outcome.model_copy(update={"checks": (), "stdout_tail": None, "stderr_tail": None})


def _node_ready_origin(runtime_info: dict, definition) -> str:
    targets = runtime_info.get("targets") or {}
    entry = definition.entry_service or (next(iter(targets)) if targets else None)
    port = None
    if entry and entry in targets and targets[entry].get("port"):
        port = int(targets[entry]["port"])
    else:
        for info in targets.values():
            if info.get("port"):
                port = int(info["port"])
                break
    resolved_port = port if port and 1 <= port <= 65535 else 80
    return f"http://127.0.0.1:{resolved_port}"


def _group(host, job):
    step, request, build = job.step, job.resources, job.build
    if (step.binding != host.binding() or step.action not in {"open", "runtime"}
            or request is None or build is None):
        raise ValueError("runner_check_inputs_invalid")
    if step.action == "open":
        if (job.candidate is None or job.candidate.candidate_id != step.candidate_id
                or job.candidate.build_operation_id != step.build_operation_id):
            raise ValueError("runner_check_candidate_mismatch")
        operation_id = CandidateVerification.operation_prefix + step.run_id
    else:
        if job.candidate is not None:
            raise ValueError("runner_check_inputs_invalid")
        operation_id = "release-validation-" + step.run_id
    resource = request.resources
    match_runner(host.process, resource, request.backend)
    expected = engineering_reservation_id(operation_id, host.process.storage)
    identity = resource.identity
    if (step.reservation_id != expected or identity.reservation_id != expected
            or identity.operation_id != operation_id or identity.resource_group_id != engineering_group_id(operation_id)
            or resource.request_vector != ENVELOPE or resource.accounted_vector != ENVELOPE
            or resource.hard_limits != ENVELOPE):
        raise ValueError("runner_check_resource_mismatch")
    record, content, execution = build.record, build.content, build.execution
    if (build.state != "succeeded" or not build.content_verified or not content or not content.applicable
            or not execution or not execution.applicable or record.operation_id != step.build_operation_id
            or record.build_input_digest != step.build_input_digest or content.operation_id != record.operation_id
            or content.build_input_digest != record.build_input_digest
            or content.archive_store_id is None or content.archive_store_id != host.process.archive_store_id):
        raise ValueError("runner_check_build_mismatch")
    observed = execution.observation
    if (observed.operation_id != record.operation_id or observed.request_digest != record.request_digest
            or observed.build_input_digest != record.build_input_digest
            or observed.executor_instance_id != identity.executor_instance_id
            or observed.executor_generation != identity.resource_generation
            or observed.closure != "ended_reconciled" or observed.exit_code != 0
            or not observed.matches_artifacts(content.artifacts)):
        raise ValueError("runner_check_execution_mismatch")
    dispatcher = HostDispatcher(host.process_channel, {expected: request}, host.report_receipt)
    return BoundGroup(request, host.process, dispatcher)


def _check_command(first, job):
    step = job.step
    if (step != first.step.model_copy(update={"action": step.action, "phase": step.phase})
            or job.resources is not None and job.resources != first.resources
            or job.build is not None and job.build != first.build
            or job.candidate is not None and job.candidate != first.candidate):
        raise ValueError("runner_check_command_mismatch")


class _Session:
    def __init__(self, host, job):
        self.host, self.step = host, job.step
        self.reservation = job.step.reservation_id
        self.spec = None

    def gate(self, *_):
        if self.host.hub.check_gate(self.host.binding(), self.reservation) is False:
            raise ValueError("runner_gate_closed")

    def _receipt(self, receipt):
        resource = self.group.request.resources
        if receipt is not None and (receipt.identity != resource.identity
                or receipt.request_digest != resource.request_digest
                or receipt.process_binding not in {None, self.group.binding}):
            raise ValueError("runner_check_receipt_mismatch")
        return receipt

    def _stop(self):
        dispatcher = self.group.dispatcher
        receipt = self._receipt(dispatcher.reconcile(self.reservation))
        if receipt is not None and receipt.state not in {"closed_unstarted", "stopped"}:
            dispatcher.stop(self.reservation)
            receipt = self._receipt(dispatcher.reconcile(self.reservation))
        if confirmed_stop(receipt) is None or (receipt.state == "stopped" and (
                receipt.disk_remaining_bytes != 0 or receipt.evidence.get("backing_owner_retained") is not True)):
            raise ValueError("runner_check_stop_unconfirmed")
        return receipt

    def _phase(self, instance, origin):
        step = self.step
        if step.action == "prepare":
            return NodeSetup(facts_digest=delivery_digest(instance.prepare_phase(step.phase)))
        self.gate()
        result = collect_candidate_phase(
            self.spec, phase=step.phase, base_url=origin, timeout_seconds=300, instance=instance,
        )
        raw = NodePhase(
            phase=result.phase,
            asset_bundle_digest=result.spec.bundle_digest,
            passed_check_ids=result.passed_check_ids,
            failed_check_ids=result.failed_check_ids,
            checks=result.checks,
            failure_detail=result.failure_detail,
            integrity_errors=result.integrity_errors,
            exit_code=result.exit_code,
            output_digest=result.output_digest or None,
            stdout_tail=result.stdout_tail,
            stderr_tail=result.stderr_tail,
            observed_at=result.observed_at,
        )
        return _bounded_node_phase(step, raw)

    def _serve(self, storage, *, interrupted):
        with self.group.context(), ArtifactStore(storage.archive_root / "artifacts") as store:
            instance = CandidateVerification(
                operation_id=CandidateVerification.operation_prefix + self.step.run_id,
                candidate=self.first.candidate, build=self.first.build, store=store,
                admission=storage.admission, start_gate=self.gate,
            )
            if interrupted:
                if instance.directory.exists():
                    instance.stop()
                return
            with instance.serve() as runtime_info:
                self._commands(instance, runtime_info)

    def _next(self, report):
        # 结果可能已经写入 Hub。断线后先查待办，只补报相同步骤，不再重复执行。
        self.step = None
        hub, binding = self.host.hub, self.host.binding()
        submit = True
        while datetime.now(UTC) < self.first.resources.expires_at_utc:
            try:
                if submit:
                    submit = False
                    hub.check_report(report)
                job = hub.next_check(binding)
                if job is None or job.step.run_id != report.step.run_id:
                    self.gate()
                else:
                    _check_command(self.first, job)
                    if job.step != report.step:
                        return job.step
                    submit = True
            except RunnerHubError as error:
                if error.action != "reconnect":
                    raise
            sleep(1)
        raise ValueError("runner_check_unconfirmed")

    def _commands(self, instance, runtime_info):
        definition = self.first.build.record.fixed_inputs.definition
        self.spec = verification_spec(definition)
        if self.spec.bundle_digest != self.step.asset_digest:
            raise ValueError("runner_check_assets_mismatch")
        commands = ((action, phase) for phase in verification_phases(self.spec) for action in ("prepare", "collect"))
        origin = _node_ready_origin(runtime_info, definition)
        report = NodeCheckReport(step=self.step, outcome=NodeReady(origin=origin))
        while True:
            self.step = self._next(report)
            if self.step.action == "close":
                return
            if (self.step.action, self.step.phase) != next(commands, None):
                raise ValueError("runner_check_phase_mismatch")
            report = NodeCheckReport(step=self.step, outcome=self._phase(instance, origin))

    def _execute(self, storage, previous):
        dispatcher = self.group.dispatcher
        receipt = self._receipt(dispatcher.reconcile(self.reservation))
        if receipt is None:
            receipt = self._receipt(dispatcher.deliver(self.reservation))
        if receipt is None:
            raise ValueError("runner_check_acceptance_unconfirmed")
        # 只有尚未启动的预留可以启动。丢失会话后只清理原实例，不重复执行步骤。
        if receipt.state != "accepted" or previous:
            if receipt.state == "running" and self.first.step.action == "open":
                self._serve(storage, interrupted=True)
            return NodeFailure(code="runner_check_unconfirmed")
        receipt = self._receipt(dispatcher.start(
            self.reservation, lambda: self.host.hub.gate(self.host.binding(), self.reservation),
        ))
        if receipt is None or receipt.state != "running":
            raise ValueError("runner_check_start_unconfirmed")
        self.gate()
        if self.step.action == "open":
            self._serve(storage, interrupted=False)
            return None
        executor = import_module("services.remote-agent.release_validation")
        resources = SimpleNamespace(application=SimpleNamespace(check_start=self.gate))
        facts = executor.run(
            resources, storage, self.group, self.step.run_id, self.first.build,
            self.step.configuration, self.gate,
        )
        return NodeRuntime(**facts)

    def run(self, storage, journal, job):
        previous = exists_at(journal, _INTENT)
        self.first = job
        if previous:
            self.first = NodeCheckJob.model_validate_json(read_regular(journal, _INTENT, MAX_JOURNAL_BYTES))
            _check_command(self.first, job)
        self.group = _group(self.host, self.first)
        if not previous:
            write_journal(journal, _INTENT, job.model_dump(mode="json"))
        if exists_at(journal, _RESULT):
            report = NodeCheckReport.model_validate_json(read_regular(journal, _RESULT, MAX_JOURNAL_BYTES))
            receipt = self._stop()
            if (report.step != self.step or receipt.state != "stopped"
                    or isinstance(report.outcome, NodeClosed) and report.outcome.stop_sequence != receipt.sequence):
                raise ValueError("runner_check_result_mismatch")
            return report
        try:
            outcome = self._execute(storage, previous)
        except Exception as error:
            logging.warning("节点验证未完成 run=%s code=%s", job.step.run_id, failure_code(error))
            unknown = failure_code(error).endswith(("_unconfirmed", "_unknown", "_reconciliation_required"))
            outcome = NodeFailure(code="runner_check_unconfirmed" if unknown else "runner_check_failed")
        finally:
            receipt = self._stop()
        if self.step is None:
            return  # 已回报的步骤不能改成失败。Hub 仍有待办时会按原预留核对。
        if receipt.state == "closed_unstarted":
            outcome = NodeFailure(code="runner_check_failed")
        if outcome is None:
            outcome = NodeClosed(stop_sequence=receipt.sequence)
        report = NodeCheckReport(step=self.step, outcome=outcome)
        if receipt.state == "stopped":
            write_journal(journal, _RESULT, report.model_dump(mode="json"))
        return report


def run_check(host: RunnerHost, job: NodeCheckJob) -> None:
    """独立线程入口。只上报约定的结果或错误码，断线后从本机记录补报。"""
    session = _Session(host, job)
    try:
        with host.registry.pin() as storage:
            directory = storage.archive_root / "runner-checks" / job.step.run_id
            private_directory(directory.parent)
            private_directory(directory)
            with closing(PrivateRoot(directory)) as root, root.exclusive() as journal:
                report = session.run(storage, journal, job)
    except Exception as error:
        # 本地记录或停止状态暂时查不到时保留待办，不把已落盘结果改报为失败。
        logging.warning("节点验证待核对 run=%s code=%s", job.step.run_id, failure_code(error))
        return
    if report is None:
        return
    try:
        host.hub.check_report(report)
    except OSError:
        pass  # Hub 未确认时会继续下发原命令，不据此重启本轮验证。
