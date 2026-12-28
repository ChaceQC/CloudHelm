"""在线恢复重启容器后的就绪等待、崩溃早退与遗留状态自愈回归测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib import import_module
import json
import os
from pathlib import Path
import socket
from socketserver import BaseRequestHandler, TCPServer
from tempfile import TemporaryDirectory
import threading
import time
from uuid import uuid4

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import PermitGate, StepPermit, TimeMapping
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentState, ObservedService, TargetRegistration
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.maintenance.backups import (
    BackupPermit,
    BackupPlan,
    MaintenanceServiceSource,
    RemoteBackupJob,
    RemoteRestoreJob,
    RemoteRestoreResult,
    RestorePermit,
    RestorePlan,
)

remote_backups = import_module("services.remote-agent.backups")
remote_ledger = import_module("services.remote-agent.ledger")

METHOD = "remote-restore-readiness-r1"
IMAGE_DIGEST = "sha256:" + ("a" * 64)
MANIFEST_DIGEST = "sha256:" + ("b" * 64)
CONFIG_DIGEST = "sha256:" + ("c" * 64)


class _SilentHandler(BaseRequestHandler):
    def handle(self) -> None:
        self.request.sendall(b"OK\n")


class _ReuseTCPServer(TCPServer):
    allow_reuse_address = True


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _is_port_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


class _DelayedServiceDocker:
    """模拟停机后重启容器，并按场景控制延迟监听、健康检查过渡或崩溃退出。"""

    def __init__(
        self,
        *,
        binding: EnvironmentBinding,
        volume_dir: Path,
        container_id: str,
        listen_port: int,
        start_delay_seconds: float = 0.0,
        health_delay_seconds: float = 0.0,
        crash_after_start: bool = False,
    ) -> None:
        self.binding = binding
        self.volume_dir = volume_dir
        self.container_id = container_id
        self.container_name = f"{binding.namespace}-web"
        self.listen_port = listen_port
        self.start_delay_seconds = start_delay_seconds
        self.health_delay_seconds = health_delay_seconds
        self.crash_after_start = crash_after_start

        self.running = True
        self.crashed = False
        self.started_monotonic: float | None = None
        self.health_ready_monotonic: float | None = None
        self._server: _ReuseTCPServer | None = None
        self._listener_thread: threading.Thread | None = None
        self._delay_timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._start_listener_now()

    def _start_listener_now(self) -> None:
        with self._lock:
            if self._server is not None or not self.running:
                return
            server = _ReuseTCPServer(("127.0.0.1", self.listen_port), _SilentHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self._server = server
            self._listener_thread = thread

    def _stop_listener_now(self) -> None:
        with self._lock:
            if self._delay_timer is not None:
                self._delay_timer.cancel()
                self._delay_timer = None
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
                self._server = None
                self._listener_thread = None

    def close(self) -> None:
        self._stop_listener_now()

    def inspect(self, target: str) -> dict:
        if target not in {self.container_id, self.container_name}:
            raise remote_ledger.RemoteError("container_not_found")
        state: dict[str, object] = {
            "Running": self.running,
            "Status": "running" if self.running else "exited",
            "OOMKilled": False,
        }
        if self.health_delay_seconds > 0 and self.started_monotonic is not None and self.running:
            ready = time.monotonic() >= (self.health_ready_monotonic or 0.0)
            state["Health"] = {"Status": "healthy" if ready else "starting"}
        return {
            "Id": self.container_id,
            "Image": IMAGE_DIGEST,
            "State": state,
            "Config": {
                "Labels": {
                    "cloudhelm.namespace": self.binding.namespace,
                    "cloudhelm.installation": self.binding.installation_id,
                    "cloudhelm.operation": "deploy-op-1",
                }
            },
        }

    def api(self, method: str, path: str, payload=None, expected=(200,)):
        if method == "GET" and path == f"/volumes/{self.binding.namespace}-appdata":
            return {
                "Name": f"{self.binding.namespace}-appdata",
                "Mountpoint": str(self.volume_dir),
                "Labels": {
                    "cloudhelm.namespace": self.binding.namespace,
                    "cloudhelm.installation": self.binding.installation_id,
                },
            }
        if method == "POST" and path.startswith(f"/containers/{self.container_id}/stop"):
            self.running = False
            self._stop_listener_now()
            return {}
        if method == "POST" and path == f"/containers/{self.container_id}/start":
            self.started_monotonic = time.monotonic()
            if self.crash_after_start:
                self.running = False
                self.crashed = True
                self._stop_listener_now()
                return {}
            self.running = True
            if self.health_delay_seconds > 0:
                self.health_ready_monotonic = self.started_monotonic + self.health_delay_seconds
            if self.start_delay_seconds > 0:
                timer = threading.Timer(self.start_delay_seconds, self._start_listener_now)
                timer.daemon = True
                self._delay_timer = timer
                timer.start()
            else:
                self._start_listener_now()
            return {}
        raise remote_ledger.RemoteError(f"unexpected_docker_api:{method}:{path}")


class _FakeBackend:
    def __init__(self, docker: _DelayedServiceDocker) -> None:
        self.docker = docker
        self.resources = None
        self.loopback = None
        self.observe_calls = 0
        self.entry_unreachable_count = 0

    def utc_now(self) -> datetime:
        return datetime.now(UTC)

    def observe_binding(self, binding: EnvironmentBinding) -> EnvironmentState:
        self.observe_calls += 1
        info = self.docker.inspect(self.docker.container_id)
        running = bool(info["State"]["Running"])
        unregistered: tuple[str, ...] = ()
        if running and not _is_port_listening(self.docker.listen_port):
            self.entry_unreachable_count += 1
            unregistered = ("entry-unreachable",)
        return EnvironmentState(
            environment_revision=1,
            release_id="rel-1",
            config_revision_id="cfg-1",
            services={
                "web": ObservedService(
                    loaded_image_id=IMAGE_DIGEST,
                    docker_identity_kind="oci_config",
                    state="running" if running else "stopped",
                    operation_id="deploy-op-1",
                    release_id="rel-1",
                    config_revision_id="cfg-1",
                    manifest_digest=MANIFEST_DIGEST,
                    config_digest=CONFIG_DIGEST,
                )
            },
            database_revision=None,
            unregistered_resources=unregistered,
        )


class _FakeClock:
    def sample(self, channel, executor_instance: str, generation: int) -> TimeMapping:
        return TimeMapping(
            time_epoch="epoch-drill-1",
            mapping_id="map-" + uuid4().hex[:12],
            mapping_epoch="map-epoch-1",
            clock_continuity_id="clk-drill-1",
            hub_incarnation="inc-drill-1",
            executor_instance=executor_instance,
            channel_binding_id="chan-drill-1",
            sample_nonce=uuid4().hex,
            sent_mono_us=1_000_000,
            received_mono_us=1_001_000,
            hub_sample_us=10_000_000,
            hub_sample_error_us=10,
            local_read_error_us=10,
            relative_rate_ppm=100,
        )


class _FakeChannel:
    def __init__(self) -> None:
        self.backup_plan: BackupPlan | None = None
        self.restore_plan: RestorePlan | None = None
        self.observations = []
        self.backup_results = []
        self.restore_results: list[RemoteRestoreResult] = []

    def observe(self, observation) -> None:
        self.observations.append(observation)

    def _issue_grant(self, binding, mapping: TimeMapping) -> StepPermit:
        return StepPermit(
            grant_id="grant-" + binding.input_digest[7:],
            binding=binding,
            time_epoch=mapping.time_epoch,
            mapping_epoch=mapping.mapping_epoch,
            clock_continuity_id=mapping.clock_continuity_id,
            channel_binding_id=mapping.channel_binding_id,
            issued_at=mapping.hub_sample_us - 1_000_000,
            expires_at=mapping.hub_sample_us + 25_000_000,
        )

    def backup_permit(self, request) -> BackupPermit:
        assert self.backup_plan is not None
        grant = self._issue_grant(request.binding(self.backup_plan), request.mapping)
        return BackupPermit(grant=grant, grant_id=grant.grant_id, plan_digest=request.plan_digest)

    def restore_permit(self, request) -> RestorePermit:
        assert self.restore_plan is not None
        grant = self._issue_grant(request.binding(self.restore_plan), request.mapping)
        return RestorePermit(grant=grant, grant_id=grant.grant_id, plan_digest=request.plan_digest)

    def report_backup(self, result) -> None:
        self.backup_results.append(result)

    def report_restore(self, result: RemoteRestoreResult) -> None:
        # 复刻 Hub report_restore_result 的关键拦截规则，防止未就绪结果被误报成成功。
        if result.status == "succeeded" and result.post_state is not None:
            if result.post_state.unregistered_resources:
                raise remote_ledger.RemoteError("remote_result_unreconciled_resources")
            assert self.restore_plan is not None
            for svc_name in self.restore_plan.downtime_services:
                observed = result.post_state.services.get(svc_name)
                if observed is not None and observed.state != "running":
                    raise remote_ledger.RemoteError("remote_result_binding_invalid")
        self.restore_results.append(result)


class _FakeAgent:
    def __init__(self, ledger, backend: _FakeBackend, channel: _FakeChannel, registration: TargetRegistration) -> None:
        self.ledger = ledger
        self.backend = backend
        self.channel = channel
        self.clock = _FakeClock()
        self.registration = registration

    def maintenance_gate(
        self,
        grant: StepPermit,
        mapping: TimeMapping,
        *,
        binding_id: str,
        generation: int,
        environment_revision: int,
        resources_vector=None,
    ) -> PermitGate:
        return PermitGate(
            binding=grant.binding,
            time_epoch=mapping.time_epoch,
            mapping_epoch=mapping.mapping_epoch,
            clock_continuity_id=mapping.clock_continuity_id,
            channel_binding_id=mapping.channel_binding_id,
            now_mono_us=mapping.received_mono_us + 1000,
            authenticated=True,
            obtained_online=True,
            authorized=True,
            prerequisites_met=True,
            resources_reserved=True,
            step_known_unstarted=True,
            other_grants_closed=True,
            maintenance_active=False,
        )


def _make_fixture(
    root: Path,
    *,
    start_delay_seconds: float = 0.0,
    health_delay_seconds: float = 0.0,
    crash_after_start: bool = False,
):
    state_dir = root / "state"
    volume_dir = root / "vol-appdata"
    volume_dir.mkdir(mode=0o700)
    (volume_dir / "payload.txt").write_text("original-v1\n", encoding="utf-8")

    registration = TargetRegistration(
        target_id="target-readiness-1",
        installation_id="inst-readiness-1",
        physical_host_id="host-readiness-1",
        executor_instance="remote-readiness-1",
        generation=1,
        docker_identity_kind="oci_config",
        supported_steps=("service_update",),
        capacity=ResourceVector(memory_mib=2048, cpu_millicores=2000, disk_bytes=10 * 1024**3, pids=256),
    )
    binding = EnvironmentBinding(
        binding_id="bind-readiness-1",
        project_id="proj-readiness",
        environment_id="prod",
        target_id=registration.target_id,
        installation_id=registration.installation_id,
        namespace="ch-" + ("1" * 32),
    )
    ledger = remote_ledger.Ledger(state_dir, registration.installation_id, initialize=True)
    port = _pick_free_port()
    docker = _DelayedServiceDocker(
        binding=binding,
        volume_dir=volume_dir,
        container_id="cid-web-001",
        listen_port=port,
        start_delay_seconds=start_delay_seconds,
        health_delay_seconds=health_delay_seconds,
        crash_after_start=crash_after_start,
    )
    backend = _FakeBackend(docker)
    channel = _FakeChannel()
    agent = _FakeAgent(ledger, backend, channel, registration)
    return agent, binding, volume_dir, docker


def _backup_then_corrupt(agent: _FakeAgent, binding: EnvironmentBinding, volume_dir: Path) -> tuple[str, str]:
    state = agent.backend.observe_binding(binding)
    now = datetime.now(UTC)
    backup_op = "backup-" + uuid4().hex
    backup_id = "backup-" + uuid4().hex[:16]
    plan = BackupPlan(
        operation_id=backup_op,
        project_id=binding.project_id,
        binding_id=binding.binding_id,
        target_id=binding.target_id,
        installation_id=binding.installation_id,
        executor_instance=agent.registration.executor_instance,
        generation=agent.registration.generation,
        environment_revision=1,
        release_id="rel-1",
        config_revision_id="cfg-1",
        volumes=("appdata",),
        service_sources={
            "web": MaintenanceServiceSource(
                service="web",
                operation_id="deploy-op-1",
                release_id="rel-1",
                config_revision_id="cfg-1",
                container_name=f"{binding.namespace}-web",
                loaded_image_id=IMAGE_DIGEST,
            )
        },
        start_before=now + timedelta(minutes=10),
        expected_state_digest=delivery_digest(state),
    )
    agent.channel.backup_plan = plan
    job = RemoteBackupJob(
        backup_id=backup_id,
        operation_id=backup_op,
        binding=binding,
        plan=plan,
        plan_digest=plan.digest(),
        include_database=False,
        include_volumes=True,
    )
    status = remote_backups.run_backup(agent, job)
    assert status == "succeeded", status
    sha256_digest = agent.channel.backup_results[-1].sha256_digest
    assert sha256_digest is not None
    (volume_dir / "payload.txt").write_text("tampered-after-backup\n", encoding="utf-8")
    return backup_id, sha256_digest


def _build_restore_job(agent: _FakeAgent, binding: EnvironmentBinding, backup_id: str, expected_sha256: str) -> RemoteRestoreJob:
    state = agent.backend.observe_binding(binding)
    now = datetime.now(UTC)
    restore_op = "restore-" + uuid4().hex
    restore_id = "restore-" + uuid4().hex[:16]
    plan = RestorePlan(
        operation_id=restore_op,
        project_id=binding.project_id,
        binding_id=binding.binding_id,
        target_id=binding.target_id,
        installation_id=binding.installation_id,
        executor_instance=agent.registration.executor_instance,
        generation=agent.registration.generation,
        environment_revision=1,
        backup_id=backup_id,
        source_release_id="rel-1",
        source_config_revision_id="cfg-1",
        expected_sha256=expected_sha256,
        overwrite_volumes=("appdata",),
        downtime_services=("web",),
        service_sources={
            "web": MaintenanceServiceSource(
                service="web",
                operation_id="deploy-op-1",
                release_id="rel-1",
                config_revision_id="cfg-1",
                container_name=f"{binding.namespace}-web",
                loaded_image_id=IMAGE_DIGEST,
            )
        },
        start_before=now + timedelta(minutes=10),
        expected_state_digest=delivery_digest(state),
    )
    agent.channel.restore_plan = plan
    return RemoteRestoreJob(
        restore_id=restore_id,
        backup_id=backup_id,
        operation_id=restore_op,
        binding=binding,
        plan=plan,
        plan_digest=plan.digest(),
    )


def test_delayed_port_listen_waits_for_ready() -> dict[str, object]:
    """重启后延迟 1.5 秒才监听端口的容器，在线恢复应等待就绪后再采集 post_state 并成功上报。"""
    with TemporaryDirectory(prefix="restore-delay-") as tmp:
        agent, binding, volume_dir, docker = _make_fixture(Path(tmp), start_delay_seconds=1.5)
        try:
            backup_id, sha = _backup_then_corrupt(agent, binding, volume_dir)
            job = _build_restore_job(agent, binding, backup_id, sha)
            started = time.monotonic()
            status = remote_backups.run_restore(agent, job)
            elapsed = round(time.monotonic() - started, 3)

            assert status == "succeeded", status
            assert (volume_dir / "payload.txt").read_text(encoding="utf-8") == "original-v1\n"
            assert agent.backend.entry_unreachable_count >= 1, "应真实经历过端口尚未监听的瞬态阶段"
            reported = agent.channel.restore_results[-1]
            assert reported.status == "succeeded", reported
            assert reported.post_state is not None
            assert reported.post_state.unregistered_resources == (), reported.post_state
            assert reported.post_state.services["web"].state == "running"

            # 复核 reconcile_local 补报也不会产生 entry-unreachable 误报。
            row = agent.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
            reconciled = remote_backups.reconcile_local(agent, row)
            assert reconciled.status == "succeeded"
            assert reconciled.post_state is not None and reconciled.post_state.unregistered_resources == ()
            return {
                "status": status,
                "elapsed_seconds": elapsed,
                "transient_unreachable_polls": agent.backend.entry_unreachable_count,
            }
        finally:
            docker.close()
            agent.ledger.close()


def test_healthcheck_starting_waits_until_healthy() -> dict[str, object]:
    """容器健康检查初始为 starting、延迟 1 秒转为 healthy 时，等待健康后再采集 post_state。"""
    with TemporaryDirectory(prefix="restore-health-") as tmp:
        agent, binding, volume_dir, docker = _make_fixture(
            Path(tmp), start_delay_seconds=0.5, health_delay_seconds=1.0,
        )
        try:
            backup_id, sha = _backup_then_corrupt(agent, binding, volume_dir)
            job = _build_restore_job(agent, binding, backup_id, sha)
            started = time.monotonic()
            status = remote_backups.run_restore(agent, job)
            elapsed = round(time.monotonic() - started, 3)

            assert status == "succeeded", status
            assert elapsed >= 0.9, f"未等待 healthcheck 变为 healthy 即返回：{elapsed}s"
            reported = agent.channel.restore_results[-1]
            assert reported.post_state is not None and reported.post_state.unregistered_resources == ()
            return {"status": status, "elapsed_seconds": elapsed}
        finally:
            docker.close()
            agent.ledger.close()


def test_crashed_container_fails_fast() -> dict[str, object]:
    """重启后立即崩溃退出的容器应尽快结束等待，且落盘 unknown 而非携带坏状态的 succeeded。"""
    with TemporaryDirectory(prefix="restore-crash-") as tmp:
        agent, binding, volume_dir, docker = _make_fixture(Path(tmp), crash_after_start=True)
        try:
            backup_id, sha = _backup_then_corrupt(agent, binding, volume_dir)
            job = _build_restore_job(agent, binding, backup_id, sha)
            started = time.monotonic()
            status = remote_backups.run_restore(agent, job)
            elapsed = round(time.monotonic() - started, 3)

            assert elapsed < 3.0, f"容器已崩溃退出仍空等过久：{elapsed}s"
            assert status == "unknown", status
            reported = agent.channel.restore_results[-1]
            assert reported.status == "unknown"
            assert reported.partial_overwrite is True
            assert reported.reason_code == "restore_service_not_running", reported.reason_code
            assert reported.post_state is not None
            assert reported.post_state.services["web"].state == "stopped"
            return {"status": status, "elapsed_seconds": elapsed, "reason_code": reported.reason_code}
        finally:
            docker.close()
            agent.ledger.close()


def test_reconcile_refreshes_stale_entry_unreachable() -> dict[str, object]:
    """若本地账本遗留了带瞬态 entry-unreachable 的 succeeded 结果，服务就绪后 reconcile_local 应刷新自愈。"""
    with TemporaryDirectory(prefix="restore-reconcile-") as tmp:
        agent, binding, volume_dir, docker = _make_fixture(Path(tmp))
        try:
            backup_id, sha = _backup_then_corrupt(agent, binding, volume_dir)
            job = _build_restore_job(agent, binding, backup_id, sha)
            live_ready = agent.backend.observe_binding(binding)
            stale_state = live_ready.model_copy(update={"unregistered_resources": ("entry-unreachable",)})
            stale_result = RemoteRestoreResult(
                restore_id=job.restore_id,
                backup_id=job.backup_id,
                operation_id=job.operation_id,
                plan_digest=job.plan_digest,
                grant_id="grant-" + ("1" * 64),
                executor_instance=agent.registration.executor_instance,
                generation=agent.registration.generation,
                status="succeeded",
                observed_at=datetime.now(UTC),
                verified_sha256=sha,
                partial_overwrite=False,
                touched_volumes=("appdata",),
                database_touched=False,
                post_database_revision=None,
                post_state=stale_state,
            )
            now_iso = datetime.now(UTC).isoformat()
            with agent.ledger.transaction():
                agent.ledger.db.execute(
                    "INSERT INTO backup_operations("
                    "id, kind, backup_id, binding, plan_digest, request_digest, grant_id, acceptance, "
                    "progress_json, status, sha256_digest, payload, result, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        job.operation_id,
                        "restore",
                        job.backup_id,
                        binding.binding_id,
                        job.plan_digest,
                        "sha256:" + ("2" * 64),
                        stale_result.grant_id,
                        "{}",
                        json.dumps({"touched_volumes": ["appdata"], "database_started": False, "database_finished": False}),
                        "succeeded",
                        sha,
                        job.model_copy(update={"grant_id": stale_result.grant_id}).model_dump_json(),
                        stale_result.model_dump_json(),
                        now_iso,
                        now_iso,
                    ),
                )
            row = agent.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
            refreshed = remote_backups.reconcile_local(agent, row)
            assert refreshed.status == "succeeded"
            assert refreshed.post_state is not None and refreshed.post_state.unregistered_resources == ()
            persisted = RemoteRestoreResult.model_validate_json(
                agent.ledger.db.execute(
                    "SELECT result FROM backup_operations WHERE id=?", (job.operation_id,),
                ).fetchone()["result"]
            )
            assert persisted.post_state is not None and persisted.post_state.unregistered_resources == ()
            return {"status": refreshed.status, "refreshed": True}
        finally:
            docker.close()
            agent.ledger.close()


def main() -> int:
    os.umask(0o077)
    results = {
        "delayed_port_listen": test_delayed_port_listen_waits_for_ready(),
        "healthcheck_starting": test_healthcheck_starting_waits_until_healthy(),
        "crashed_container": test_crashed_container_fails_fast(),
        "reconcile_stale_entry": test_reconcile_refreshes_stale_entry_unreachable(),
    }
    print(json.dumps({"status": "passed", "method": METHOD, "results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
