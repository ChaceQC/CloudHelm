"""全栈端到端验收多进程编排器：动态端口分配、隔离 PostgreSQL 与真实子进程管理。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx

from tests.fixtures.database import DatabaseFixture, database_fixture

ROOT = Path(__file__).resolve().parents[3]
FORBIDDEN_PORTS = frozenset({55433})


def pick_free_port(exclude: set[int] | None = None) -> int:
    """动态申请本机空闲 TCP 端口，始终避开 55433 和已排除端口。"""
    blocked = set(FORBIDDEN_PORTS) | (set(exclude) if exclude else set())
    for _ in range(64):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if port not in blocked:
            return port
    raise RuntimeError("unable_to_pick_free_port")


def write_private_file(path: Path, data: str | bytes) -> Path:
    """按 0600 权限写入私密配置文件或密钥文件，父目录保持 0700。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if path.exists():
            path.chmod(0o600)
    return path


def clean_process_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """清理外部 DBOS_ 环境变量后构造子进程环境。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBOS_")}
    if extra:
        env.update(extra)
    return env


def _parse_json_line(line: str) -> dict | None:
    text = line.strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


class ManagedProcess:
    """带异步输出捕获和可靠停止的子进程包装。"""

    def __init__(self, name: str, argv: list[str], *, env: dict[str, str], cwd: Path = ROOT) -> None:
        self.name = name
        self.proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        self._cond = threading.Condition()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._threads = [
            threading.Thread(target=self._pump, args=(self.proc.stdout, self.stdout_lines), daemon=True),
            threading.Thread(target=self._pump, args=(self.proc.stderr, self.stderr_lines), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump(self, pipe, sink: list[str]) -> None:
        if pipe is None:
            return
        try:
            for line in pipe:
                with self._cond:
                    sink.append(line.rstrip("\r\n"))
                    self._cond.notify_all()
        finally:
            try:
                pipe.close()
            except OSError:
                pass

    def poll(self) -> int | None:
        return self.proc.poll()

    def json_lines(self, *, include_stderr: bool = False) -> list[dict]:
        with self._cond:
            lines = list(self.stdout_lines) + (list(self.stderr_lines) if include_stderr else [])
        return [obj for line in lines if (obj := _parse_json_line(line)) is not None]

    def wait_json_line(
        self, predicate: Callable[[dict], bool], *, timeout: float = 30.0,
        include_stderr: bool = False, fail_on_exit: bool = True,
    ) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            for obj in self.json_lines(include_stderr=include_stderr):
                if predicate(obj):
                    return obj
            if fail_on_exit and self.proc.poll() is not None:
                raise RuntimeError(f"{self.name} 提前退出（rc={self.proc.returncode}）：{self.tail_summary()}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"等待 {self.name} 输出超时（>{timeout}s）：{self.tail_summary()}")
            with self._cond:
                self._cond.wait(timeout=min(0.2, remaining))

    def wait_exit(self, *, timeout: float = 20.0) -> int:
        rc = int(self.proc.wait(timeout=timeout))
        for thread in self._threads:
            thread.join(timeout=2.0)
        return rc

    def stop(self, *, grace: float = 10.0) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGTERM)
            except OSError:
                pass
            try:
                self.proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass
        for thread in self._threads:
            thread.join(timeout=2.0)

    def tail_summary(self) -> str:
        with self._cond:
            return f"stdout={self.stdout_lines[-6:]} stderr={self.stderr_lines[-6:]}"


class HubApiProcess:
    """真实 `services.hub-api --dev-loopback-port` 进程封装。"""

    def __init__(self, stack: "IsolatedStack", *, port: int | None = None, extra_env: dict[str, str] | None = None) -> None:
        self.port = port if port is not None else stack.allocate_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        argv = [sys.executable, "-B", "-m", "services.hub-api", "--dev-loopback-port", str(self.port)]
        self.process = stack.register_process(ManagedProcess(f"hub-api:{self.port}", argv, env=stack.role_env("api", extra=extra_env)))
        self._wait_live()

    def _wait_live(self, *, timeout: float = 25.0) -> None:
        deadline = time.monotonic() + timeout
        with httpx.Client(base_url=self.base_url, timeout=2.0, trust_env=False) as client:
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError(f"hub-api 启动失败（rc={self.process.poll()}）：{self.process.tail_summary()}")
                try:
                    if client.get("/health/live").status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
        raise TimeoutError(f"hub-api 等待 /health/live 超时：{self.process.tail_summary()}")

    def stop(self) -> None:
        self.process.stop()


class HubWorkerProcess:
    """真实 `services.hub-worker` 进程封装（含单实例锁拒绝验证）。"""

    def __init__(
        self, stack: "IsolatedStack", *, name: str = "hub-worker",
        extra_env: dict[str, str] | None = None, wait_ready: bool = True,
    ) -> None:
        argv = [sys.executable, "-B", "-m", "services.hub-worker", "--shutdown-grace-seconds", "5"]
        self.process = stack.register_process(ManagedProcess(name, argv, env=stack.role_env("worker", extra=extra_env)))
        self.ready_payload = self.wait_ready() if wait_ready else None

    def wait_ready(self, *, timeout: float = 30.0) -> dict:
        self.ready_payload = self.process.wait_json_line(lambda item: item.get("status") == "ready", timeout=timeout)
        return self.ready_payload

    def wait_rejected(self, *, timeout: float = 15.0) -> tuple[int, dict]:
        rc = self.process.wait_exit(timeout=timeout)
        rejected = next((item for item in self.process.json_lines(include_stderr=True) if item.get("status") == "rejected"), {})
        return rc, rejected

    def stop(self) -> None:
        self.process.stop()


class NodeChannelProcess:
    """承载 `/runner/v1` 与 `/remote/v1` 的独立通道进程（不拉起 DBOS Worker）。"""

    def __init__(self, stack: "IsolatedStack", *, port: int | None = None, extra_env: dict[str, str] | None = None) -> None:
        self.port = port if port is not None else stack.allocate_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        argv = [
            sys.executable, "-B", "-m", "uvicorn", "--factory", "modules.orchestration.l3_http:create_app",
            "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning",
        ]
        self.process = stack.register_process(ManagedProcess(f"node-channel:{self.port}", argv, env=stack.role_env("worker", extra=extra_env)))
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"node-channel 提前退出：{self.process.tail_summary()}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        raise TimeoutError(f"node-channel 启动超时：{self.process.tail_summary()}")

    def stop(self) -> None:
        self.process.stop()


class RunnerAgentProcess:
    """真实 `services.dev-runner.runner_agent` 独立进程封装。"""

    def __init__(self, stack: "IsolatedStack", config_path: Path, *, name: str = "runner-agent") -> None:
        env = clean_process_env({"CLOUDHELM_STATE_ROOT": str(stack.state_root)})
        argv = [sys.executable, "-B", "-m", "services.dev-runner.runner_agent", "--config", str(config_path)]
        self.process = stack.register_process(ManagedProcess(name, argv, env=env))

    def wait_step_output(self, *, timeout: float = 20.0) -> dict:
        return self.process.wait_json_line(lambda item: "status" in item, timeout=timeout, include_stderr=True)

    def stop(self) -> None:
        self.process.stop()


class RemoteAgentProcess:
    """真实 `services.remote-agent` 进程封装（空账本初始化与常驻心跳）。"""

    @staticmethod
    def initialize_ledger(stack: "IsolatedStack", config_path: Path) -> list[dict]:
        env = clean_process_env({"CLOUDHELM_STATE_ROOT": str(stack.state_root)})
        argv = [sys.executable, "-B", "-m", "services.remote-agent", "--config", str(config_path), "--initialize-ledger", "--once"]
        proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"remote-agent 初始化账本失败（rc={proc.returncode}）：{proc.stderr.strip()}")
        return [obj for line in proc.stdout.splitlines() if (obj := _parse_json_line(line)) is not None]

    def __init__(self, stack: "IsolatedStack", config_path: Path, *, name: str = "remote-agent") -> None:
        env = clean_process_env({"CLOUDHELM_STATE_ROOT": str(stack.state_root)})
        argv = [sys.executable, "-B", "-m", "services.remote-agent", "--config", str(config_path)]
        self.process = stack.register_process(ManagedProcess(name, argv, env=env))
        self.started_payload = self.process.wait_json_line(lambda item: item.get("kind") == "remote_executor_started", timeout=20.0)
        self.executor_instance = str(self.started_payload["executor_instance"])

    def wait_idle_heartbeat(self, *, timeout: float = 25.0) -> dict:
        return self.process.wait_json_line(lambda item: item.get("status") == "no_pending_plan", timeout=timeout)

    def stop(self) -> None:
        self.process.stop()


class IsolatedStack:
    """管理单个验收用例的临时 PostgreSQL、状态目录、密钥文件与全部子进程。"""

    def __init__(self, fixture: DatabaseFixture) -> None:
        self.fixture = fixture
        self.used_ports: set[int] = {fixture.port}
        self.state_root = fixture.runtime_dir / "state"
        self.state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.delivery_secret_key = write_private_file(fixture.runtime_dir / "delivery-secret.key", secrets.token_hex(32))
        self.model_secret_key = write_private_file(fixture.runtime_dir / "model-secret.key", secrets.token_bytes(32))
        self._processes: list[ManagedProcess] = []

    def allocate_port(self) -> int:
        port = pick_free_port(exclude=self.used_ports)
        self.used_ports.add(port)
        return port

    def role_env(self, role: str, *, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {
            **self.fixture.environment_for(role),
            "CLOUDHELM_STATE_ROOT": str(self.state_root),
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(self.delivery_secret_key),
            "CLOUDHELM_MODEL_SECRET_KEY_FILE": str(self.model_secret_key),
        }
        if extra:
            base.update(extra)
        return clean_process_env(base)

    def register_process(self, proc: ManagedProcess) -> ManagedProcess:
        self._processes.append(proc)
        return proc

    def run_database_initialize(self, *, operation_id: str | None = None) -> dict:
        argv = [sys.executable, "-B", "-m", "database.manage", "initialize"]
        if operation_id:
            argv.extend(["--operation-id", operation_id])
        proc = subprocess.run(argv, cwd=ROOT, env=self.role_env("migrator"), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"database.manage initialize 失败（rc={proc.returncode}）：{proc.stderr.strip()}")
        return json.loads(proc.stdout.strip())

    def stop_all(self) -> None:
        for proc in reversed(self._processes):
            try:
                proc.stop()
            except Exception:
                pass
        self._processes.clear()


@contextmanager
def isolated_stack(*, initialize: bool = True):
    """创建带动态空闲端口的隔离栈，并在退出时强制停止所有子进程和清理容器。"""
    with database_fixture(port=pick_free_port(), initialize=initialize) as fixture:
        stack = IsolatedStack(fixture)
        try:
            yield stack
        finally:
            stack.stop_all()
