"""回归测试：独立资源宿主钩子装配与保留服务容器停机观测判定。"""

from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace

from modules.common.hooks import clear_hooks_for_test, get_hook, require_hook
from packages.contracts.deployments.records import EnvironmentState, ObservedService

METHOD = "retained-service-and-host-hooks-r1"
REPO_ROOT = Path(__file__).resolve().parents[3]

IMAGE_ID = "sha256:" + ("1" * 64)
MANIFEST_DIGEST = "sha256:" + ("2" * 64)
CONFIG_DIGEST = "sha256:" + ("3" * 64)
SVC_CFG_DIGEST = "sha256:" + ("4" * 64)
ALT_SVC_CFG_DIGEST = "sha256:" + ("5" * 64)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_independent_host_entries_register_hooks() -> None:
    """确认 resource_host / resource_cli / build_recovery 均显式装配业务域钩子。"""
    for rel in (
        "services/dev-runner/resource_host.py",
        "services/dev-runner/resource_cli.py",
        "services/hub-worker/build_recovery.py",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        _require("register_all_hooks" in text, f"{rel} 缺少 register_all_hooks 装配调用")

    resource_host = import_module("services.dev-runner.resource_host")
    clear_hooks_for_test()
    _require(get_hook("projects.read_project_for_auth") is None, "清理后钩子应为空")

    @contextmanager
    def _noop_lock():
        yield

    orig_lock = resource_host._host_lock
    orig_runners = resource_host.local_runners
    orig_reconcile = resource_host.reconcile_host
    orig_serve_dispatchers = resource_host._serve_dispatchers
    served = []
    try:
        resource_host._host_lock = _noop_lock
        resource_host.local_runners = lambda cfg: {}
        resource_host.reconcile_host = lambda runners, app: None
        resource_host._serve_dispatchers = lambda dispatchers, cgroup=None: served.append((dispatchers, cgroup))
        resource_host.serve(SimpleNamespace(preview_proxy_cgroup=None), object())
    finally:
        resource_host._host_lock = orig_lock
        resource_host.local_runners = orig_runners
        resource_host.reconcile_host = orig_reconcile
        resource_host._serve_dispatchers = orig_serve_dispatchers

    _require(len(served) == 1, "serve 应正常进入分发循环")
    _require(callable(require_hook("projects.read_project_for_auth")), "serve 启动后应已注册鉴权钩子")


class _StubDocker:
    def __init__(self, container_name: str, inspect_payload: dict) -> None:
        self._name = container_name
        self._payload = inspect_payload

    def api(self, method: str, path: str):
        if method == "GET" and path.startswith("/containers/json"):
            return [{"Id": "c" * 64, "Names": ["/" + self._name]}]
        if method == "GET" and path.startswith("/images/"):
            return {"Config": {"User": "1000", "WorkingDir": "/app", "StopSignal": "SIGTERM", "StopTimeout": 10}}
        raise AssertionError(f"未预期 Docker API 调用: {method} {path}")

    def inspect(self, name: str) -> dict:
        _require(name == self._name, f"未预期 inspect 目标: {name}")
        return self._payload


class _StubLedger:
    def step(self, operation_id: str, step_name: str):
        if step_name == "service_update":
            return {"operation_id": operation_id, "step": step_name}
        return None


def _build_retained_deployment(*, expected_service_digest: str):
    containers = import_module("services.remote-agent.containers")
    namespace = "ch-" + ("a" * 32)
    binding = SimpleNamespace(
        binding_id="binding-retained-test",
        project_id="project-retained-test",
        environment_id="env-prod",
        target_id="target-1",
        installation_id="inst-1",
        namespace=namespace,
    )
    service_spec = SimpleNamespace(
        ports=(),
        volumes=(),
        restart="unless-stopped",
        entrypoint=None,
        command=["python", "-m", "http.server"],
        user="1000",
        working_dir="/app",
        read_only=False,
        tmpfs=(),
        mem_limit_bytes=256 * 1024 * 1024,
        cpus_millicores=500,
        pids_limit=128,
        shm_size_bytes=None,
        stop_signal="SIGTERM",
        stop_grace_period=None,
        dns_opt=(),
        extra_hosts=(),
        init=False,
        ulimits={},
        logging=None,
        healthcheck=None,
        labels={},
        networks=("app",),
        environment={"APP_ENV": "prod"},
        depends_on={},
        role="web",
        configs=(),
        secret_files=(),
        config_files=(),
        workload=None,
    )
    expected_service = ObservedService(
        manifest_digest=MANIFEST_DIGEST,
        config_digest=CONFIG_DIGEST,
        loaded_image_id=IMAGE_ID,
        docker_identity_kind="oci_config",
        state="running",
        release_id="release-1",
        config_revision_id="cfg-r1",
        operation_id="deploy-op-1",
        service_config_digest=expected_service_digest,
    )
    expected_state = EnvironmentState(
        environment_revision=2,
        release_id="release-1",
        config_revision_id="cfg-r1",
        services={"web": expected_service},
        database_revision=None,
        unregistered_resources=(),
    )
    resources = SimpleNamespace(memory_mib=512, cpu_millicores=1000, pids=256)
    configuration = SimpleNamespace(
        configuration=SimpleNamespace(config_revision_id="cfg-r1", parameters={}),
        resources=resources,
        secret_digests={},
    )
    normalized_spec = SimpleNamespace(
        services={"web": service_spec},
        networks={"app": SimpleNamespace(driver="bridge", internal=True)},
        volumes={},
        configs={},
        config_file_mounts={},
        secret_file_mounts={},
        workloads={},
    )
    plan = SimpleNamespace(
        binding=binding,
        release_id="release-1",
        docker_identity_kind="oci_config",
        expected_state=expected_state,
        normalized_spec=normalized_spec,
        configuration=configuration,
        step_inputs={
            "service_update": {
                "downtime_services": [],
                "expected_loaded_image_ids": {"web": IMAGE_ID},
                "service_config_digests": {"web": expected_service_digest},
            },
            "health_verify": {},
            "database_migrate": {},
            "database_prepare": {},
        },
    )
    manifest = SimpleNamespace(
        artifacts=(SimpleNamespace(role="web", manifest_digest=MANIFEST_DIGEST, config_digest=CONFIG_DIGEST),)
    )
    deployment = SimpleNamespace(
        operation_id="deploy-op-1",
        plan_digest="sha256:" + ("6" * 64),
        plan=plan,
        manifest=manifest,
    )
    labels = containers.labels(deployment, expected_state.environment_revision + 1)
    labels["cloudhelm.service_config_digest"] = SVC_CFG_DIGEST
    _, mount_digest = containers.expected_readonly_mounts(plan, "web")
    labels["cloudhelm.mounted_config_digest"] = mount_digest
    return deployment, namespace, labels


def _make_container_inspect(namespace: str, labels: dict[str, str], *, running: bool) -> dict:
    return {
        "Id": "c" * 64,
        "Image": IMAGE_ID,
        "State": {"Running": running, "Status": "running" if running else "exited", "ExitCode": 0},
        "Config": {
            "Env": ["APP_ENV=prod"],
            "Labels": dict(labels),
            "Entrypoint": None,
            "Cmd": ["python", "-m", "http.server"],
            "User": "1000",
            "WorkingDir": "/app",
            "StopSignal": "SIGTERM",
            "StopTimeout": 10,
        },
        "HostConfig": {
            "PortBindings": {},
            "RestartPolicy": {"Name": "unless-stopped"},
            "Privileged": False,
            "ReadonlyRootfs": False,
            "Tmpfs": {},
            "Memory": 256 * 1024 * 1024,
            "NanoCpus": 500 * 1_000_000,
            "PidsLimit": 128,
            "DnsOptions": [],
            "ExtraHosts": [],
            "Init": False,
            "Ulimits": [],
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}},
        },
        "Mounts": [],
        "NetworkSettings": {
            "Ports": {},
            "Networks": {f"{namespace}-app": {}},
        },
    }


def test_retained_service_stopped_is_not_misclassified_as_drift() -> None:
    """保留服务容器停止只记为 stopped，不写入 retained-service-drift；真实配置漂移仍须拦截。"""
    observations = import_module("services.remote-agent.observations")
    ledger = _StubLedger()

    # 1) 保留服务正常运行：无漂移，状态 running
    env_provider = lambda dep, role: {"APP_ENV": "prod"}
    deployment, namespace, labels = _build_retained_deployment(expected_service_digest=SVC_CFG_DIGEST)
    running_state = observations.observe(
        _StubDocker(f"{namespace}-web", _make_container_inspect(namespace, labels, running=True)),
        ledger,
        deployment,
        env_provider,
        {},
        set(),
    )
    _require(running_state.services["web"].state == "running", f"预期 running，实得 {running_state.services['web'].state}")
    _require(running_state.unregistered_resources == (), f"运行中不应报漂移: {running_state.unregistered_resources}")

    # 2) 保留服务容器意外停止：状态 stopped，不误报 retained-service-drift-web
    stopped_state = observations.observe(
        _StubDocker(f"{namespace}-web", _make_container_inspect(namespace, labels, running=False)),
        ledger,
        deployment,
        env_provider,
        {},
        set(),
    )
    _require(stopped_state.services["web"].state == "stopped", f"预期 stopped，实得 {stopped_state.services['web'].state}")
    _require(
        stopped_state.unregistered_resources == (),
        f"保留服务停机不应误判为未登记资源漂移: {stopped_state.unregistered_resources}",
    )
    _require(stopped_state.release_id is None, "容器停止后不应判定为当前 Release 完整运行")

    # 3) 保留服务配置摘要真实漂移：即使容器仍在运行，也必须严格拦截
    drifted_deployment, drifted_ns, drifted_labels = _build_retained_deployment(
        expected_service_digest=ALT_SVC_CFG_DIGEST,
    )
    drifted_state = observations.observe(
        _StubDocker(f"{drifted_ns}-web", _make_container_inspect(drifted_ns, drifted_labels, running=True)),
        ledger,
        drifted_deployment,
        env_provider,
        {},
        set(),
    )
    _require(
        "retained-service-drift-web" in drifted_state.unregistered_resources,
        f"真实配置漂移应记录 retained-service-drift-web，实得: {drifted_state.unregistered_resources}",
    )


def test_source_revision_build_locks_after_authorization() -> None:
    """确认直接源码构建在鉴权之后再锁 projects 行，避免与并发读产生 AB-BA 死锁。"""
    for rel, marker in (
        ("modules/builds/commands.py", "def resolve_build_operation_in_uow"),
        ("modules/builds/receipts.py", "def _archive_access"),
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        fn_pos = text.index(marker)
        snippet = text[fn_pos : fn_pos + 1200]
        auth_pos = snippet.index("authorize_current(")
        lock_pos = snippet.index(".with_for_update()")
        _require(
            auth_pos < lock_pos,
            f"{rel} 中 {marker} 必须先调用 authorize_current 再对 projects 加行锁",
        )


def main() -> int:
    test_independent_host_entries_register_hooks()
    test_retained_service_stopped_is_not_misclassified_as_drift()
    test_source_revision_build_locks_after_authorization()
    print(json.dumps({"method": METHOD, "status": "passed", "checks": 3}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
