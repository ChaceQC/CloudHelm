"""非 HTTP Worker 在途消息排空、停机交接与队列健康等待。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import json
import time
from typing import Any
from urllib.parse import quote

from modules.artifacts.content_files import regular_at
from modules.common.errors import ArtifactContentError
from packages.contracts.common.primitives import delivery_digest
from . import containers
from .archive_receipts import operation_directory
from .ledger import RemoteError


def workload_spec(plan, role: str) -> dict[str, Any] | None:
    """从步骤输入或规范化部署规格读取指定服务的工作负载声明。"""
    update = plan.step_inputs.get("service_update") or {}
    raw_map = update.get("workloads")
    if isinstance(raw_map, Mapping) and role in raw_map:
        entry = raw_map[role]
        return dict(entry) if isinstance(entry, Mapping) else entry.model_dump(mode="json")
    workloads = getattr(plan.normalized_spec, "workloads", None) or {}
    model = workloads.get(role)
    if model is not None:
        return model.model_dump(mode="json")
    return None


def is_worker(plan, role: str) -> bool:
    spec = workload_spec(plan, role)
    return spec is not None and spec.get("kind") == "worker"


def is_queue(plan, role: str) -> bool:
    spec = workload_spec(plan, role)
    return spec is not None and spec.get("kind") == "queue"


def associated_queues(plan, role: str) -> list[str]:
    """返回指定 Worker 显式依赖或隐式关联的持久队列服务列表。"""
    update = plan.step_inputs.get("service_update") or {}
    order = list(update.get("order") or plan.normalized_spec.services)
    queues = [item for item in order if is_queue(plan, item)]
    if not queues:
        return []
    deps = set((plan.normalized_spec.services[role].depends_on or {}).keys())
    explicit = [item for item in queues if item in deps]
    return explicit if explicit else queues


def wait_queues_healthy(docker, plan, role: str, *, timeout_seconds: int = 120) -> None:
    """启动 Worker 前确保所有依赖或关联的持久队列已达到 service_healthy。"""
    namespace = plan.binding.namespace
    for queue_role in associated_queues(plan, role):
        containers.wait_ready(
            docker,
            f"{namespace}-{queue_role}",
            condition="service_healthy",
            deadline=time.monotonic() + timeout_seconds,
        )


def _disable_restart_policy(docker, container_name: str, inspected: dict[str, Any]) -> None:
    restart_name = ((inspected.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name") or "no"
    if restart_name != "no":
        docker.api(
            "POST",
            f"/containers/{quote(container_name, safe='')}/update",
            {"RestartPolicy": {"Name": "no"}},
            expected=(200,),
        )


def _wait_container_stopped(docker, container_name: str, deadline: float) -> dict[str, Any]:
    while True:
        current = docker.inspect(container_name)
        state = current.get("State") or {}
        if not state.get("Running"):
            return state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return state
        time.sleep(min(0.2, max(0.05, remaining)))


def stop_and_drain(
    docker,
    container_name: str,
    role: str,
    workload: Mapping[str, Any],
    *,
    stop_signal: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """按 stop_before_start 策略排空旧 Worker 容器、核验真实退出并移除容器。"""
    before = docker.inspect(container_name)
    before_state = before.get("State") or {}
    drain_timeout = int(workload.get("drain_timeout_seconds", 30))
    drain_command = workload.get("drain_command")
    handover_mode = str(workload.get("handover_mode") or "stop_before_start")
    fail_on_timeout = bool(workload.get("fail_on_drain_timeout", False))
    effective_signal = stop_signal or (before.get("Config") or {}).get("StopSignal") or "SIGTERM"

    started_at = datetime.now(UTC).isoformat()
    t0 = time.monotonic()

    if not before_state.get("Running"):
        docker.api("DELETE", f"/containers/{quote(container_name, safe='')}", expected=(200, 204, 404))
        record = {
            "service": role,
            "handover_mode": handover_mode,
            "stop_signal": effective_signal,
            "drain_timeout_seconds": drain_timeout,
            "drain_command_executed": False,
            "drain_command_ok": True,
            "drain_timed_out": False,
            "forced_kill": False,
            "exit_code": before_state.get("ExitCode"),
            "started_at": started_at,
            "finished_at": before_state.get("FinishedAt"),
            "removed_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "fail_on_drain_timeout": fail_on_timeout,
        }
        return record, False

    _disable_restart_policy(docker, container_name, before)

    drain_command_executed = False
    drain_command_ok = True
    if drain_command:
        drain_command_executed = True
        cmd_timeout = max(1, min(drain_timeout, 30))
        try:
            docker.command("exec", container_name, *drain_command, timeout=cmd_timeout)
        except RemoteError:
            drain_command_ok = False

    current = docker.inspect(container_name)
    state = current.get("State") or {}
    if state.get("Running"):
        docker.api(
            "POST",
            f"/containers/{quote(container_name, safe='')}/kill?signal={quote(effective_signal, safe='')}",
            expected=(204, 409),
        )
        state = _wait_container_stopped(docker, container_name, t0 + drain_timeout)

    drain_timed_out = False
    forced_kill = False
    if state.get("Running"):
        drain_timed_out = True
        forced_kill = True
        docker.api(
            "POST",
            f"/containers/{quote(container_name, safe='')}/kill?signal=SIGKILL",
            expected=(204, 409),
        )
        state = _wait_container_stopped(docker, container_name, time.monotonic() + 10)
        if state.get("Running"):
            raise RemoteError("remote_docker_request_unresolved")

    docker.api("DELETE", f"/containers/{quote(container_name, safe='')}", expected=(200, 204, 404))
    record = {
        "service": role,
        "handover_mode": handover_mode,
        "stop_signal": effective_signal,
        "drain_timeout_seconds": drain_timeout,
        "drain_command_executed": drain_command_executed,
        "drain_command_ok": drain_command_ok,
        "drain_timed_out": drain_timed_out,
        "forced_kill": forced_kill,
        "exit_code": state.get("ExitCode"),
        "started_at": started_at,
        "finished_at": state.get("FinishedAt"),
        "removed_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": round(time.monotonic() - t0, 3),
        "fail_on_drain_timeout": fail_on_timeout,
    }
    should_fail = fail_on_timeout and (drain_timed_out or (drain_command_executed and not drain_command_ok))
    return record, should_fail


def query_service_update_receipt(directory, deployment, step, grant_id: str) -> dict | None:
    """核对包含 worker_drain_results 或 remote_worker_drain_timeout 的 service_update 完工记录。"""
    try:
        with operation_directory(deployment.operation_id, directory) as descriptor:
            with regular_at(descriptor, step.kind + "-completed.json", 65_536, readonly=True) as stream:
                receipt = json.load(stream)
        outcome = receipt["outcome"]
        expected = {
            "operation_id": deployment.operation_id,
            "plan_digest": deployment.plan_digest,
            "step_id": step.step_id,
            "input_digest": step.input_digest,
            "grant_id": grant_id,
            "outcome": outcome,
            "evidence_digest": delivery_digest(outcome),
        }
        if receipt != expected or not isinstance(outcome, dict):
            return None
        status = outcome.get("status")
        if status == "succeeded" and isinstance(outcome.get("worker_drain_results"), dict):
            return outcome
        if status == "failed_known" and outcome.get("reason_code") == "remote_worker_drain_timeout":
            return outcome
        return None
    except (OSError, ArtifactContentError, RemoteError, ValueError, KeyError, TypeError):
        return None
