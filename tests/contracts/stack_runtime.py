"""运行栈配置加载、HTTPS 反向代理模板、共享 CA 证书与 ResourceHost 自动配置单元测试。"""

from __future__ import annotations

from contextlib import redirect_stderr
from dataclasses import replace
import hashlib
import inspect
import io
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from packages.contracts.common.references import EngineeringRef
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    STORAGE_BACKEND,
)
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.integration.candidates import CandidateEvidenceLink
from packages.contracts.releases.build_records import build_digest
from packages.contracts.workspaces.git import content_digest
from scripts.stack import cli as stack_cli
from scripts.stack import resource_host_setup
from scripts.stack.resource_host_setup import (
    HostMeasurements,
    SetupContext,
    build_host_and_engineering_config,
    context_from_stack,
)
from scripts.stack.runtime_io import (
    ROOT,
    ensure_hub_tls,
    ensure_remote_tls,
    load_stack_config,
    render_hub_nginx_config,
    render_hub_nginx_main_config,
    runner,
    write_hub_nginx_configs,
)


def _clean_env_dict(extra: dict[str, str]) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("CLOUDHELM_")}
    base.update(extra)
    return base


def _expect_error(checks: list[str], label: str, exc_type: type[Exception], fn) -> None:
    try:
        fn()
    except exc_type:
        checks.append(label)
        return
    raise AssertionError(f"{label}: 预期抛出 {exc_type.__name__}，但执行成功")


def _check_load_stack_config(root: Path, checks: list[str]) -> None:
    sig = inspect.signature(load_stack_config)
    forbidden_param = "_".join(("restore", "demo"))
    assert forbidden_param not in sig.parameters, "load_stack_config 不应保留旧恢复参数"

    state = root / "state-config"
    state.mkdir(mode=0o700)
    empty_env = root / "empty.env"
    empty_env.write_text("", encoding="utf-8")

    # L1 默认值校验
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg_l1 = load_stack_config(env_file=empty_env)
    assert cfg_l1.instance_name == "default"
    assert cfg_l1.profile == "L1"
    assert cfg_l1.api_port == 19080
    assert cfg_l1.hub_https_enabled is False
    assert cfg_l1.hub_https_bind_host == "0.0.0.0"
    assert cfg_l1.hub_https_port == 19444
    assert cfg_l1.hub_tls_san_hosts == ()
    assert cfg_l1.hub_tls_cert_file is None
    assert cfg_l1.hub_tls_key_file is None
    assert cfg_l1.dev_storage_gib == 12
    assert cfg_l1.resource_host_auto_manage is False
    assert cfg_l1.preview_proxy_cgroup is None
    assert cfg_l1.enable_preview_slot is False
    assert cfg_l1.engineering_registry_file is None
    assert cfg_l1.resource_host_config is None
    assert cfg_l1.demo_session_lifetime == 2592000
    assert not hasattr(cfg_l1, "demo_session_export_dir")
    checks.append("config-l1-defaults")

    # L2/L3 默认值、默认登记路径与 Hub SAN 回退复用 Remote SAN
    l2_env = root / "l2.env"
    l2_env.write_text(
        "CLOUDHELM_INSTANCE_NAME=lab-main\n"
        "CLOUDHELM_PROFILE=L2\n"
        "CLOUDHELM_REMOTE_TLS_SAN_HOSTS=10.8.0.88,hub.lab.internal\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg_l2 = load_stack_config(env_file=l2_env)
    assert cfg_l2.profile == "L2"
    assert cfg_l2.resource_host_auto_manage is True
    assert cfg_l2.hub_tls_san_hosts == ("10.8.0.88", "hub.lab.internal")
    assert cfg_l2.engineering_registry_file == str(cfg_l2.instance_dir / "engineering.json")
    assert cfg_l2.resource_host_config == str(cfg_l2.instance_dir / "host.json")
    checks.append("config-l2-defaults-and-san-fallback")

    # 全量参数覆盖校验
    custom_env = root / "custom.env"
    custom_env.write_text(
        "CLOUDHELM_INSTANCE_NAME=prod_01\n"
        "CLOUDHELM_PROFILE=L3\n"
        "CLOUDHELM_HUB_HTTPS_ENABLED=1\n"
        "CLOUDHELM_HUB_HTTPS_BIND_HOST=10.8.0.88\n"
        "CLOUDHELM_HUB_HTTPS_PORT=443\n"
        "CLOUDHELM_HUB_TLS_SAN_HOSTS=hub.example.internal,10.8.0.88\n"
        "CLOUDHELM_DEV_STORAGE_GIB=16\n"
        "CLOUDHELM_RESOURCE_HOST_AUTO_MANAGE=0\n"
        "CLOUDHELM_ENABLE_PREVIEW_SLOT=1\n"
        "CLOUDHELM_PREVIEW_PROXY_CGROUP=system.slice/cloudhelm-hub-api.service\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg_custom = load_stack_config(env_file=custom_env)
    assert cfg_custom.hub_https_enabled is True
    assert cfg_custom.hub_https_bind_host == "10.8.0.88"
    assert cfg_custom.hub_https_port == 443
    assert cfg_custom.hub_tls_san_hosts == ("hub.example.internal", "10.8.0.88")
    assert cfg_custom.dev_storage_gib == 16
    assert cfg_custom.resource_host_auto_manage is False
    assert cfg_custom.enable_preview_slot is True
    assert cfg_custom.preview_proxy_cgroup == "system.slice/cloudhelm-hub-api.service"
    checks.append("config-custom-overrides")

    # 越界与成对字段校验
    for label, overrides in (
        ("reject-https-port-zero", {"CLOUDHELM_HUB_HTTPS_PORT": "0"}),
        ("reject-https-port-high", {"CLOUDHELM_HUB_HTTPS_PORT": "70000"}),
        ("reject-storage-too-small", {"CLOUDHELM_DEV_STORAGE_GIB": "5"}),
        ("reject-storage-too-large", {"CLOUDHELM_DEV_STORAGE_GIB": "17"}),
        ("reject-cert-without-key", {"CLOUDHELM_HUB_TLS_CERT_FILE": "/tmp/only-cert.pem"}),
    ):
        env_map = _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state), **overrides})
        with patch.dict(os.environ, env_map, clear=True):
            _expect_error(checks, label, RuntimeError, lambda: load_stack_config(env_file=empty_env))

    assert context_from_stack(cfg_l2, storage_gib_override=16).dev_storage_gib == 16
    checks.append("context-storage-16gib-allowed")
    _expect_error(
        checks,
        "reject-context-storage-17gib",
        RuntimeError,
        lambda: context_from_stack(cfg_l2, storage_gib_override=17),
    )


def _check_nginx_rendering(root: Path, checks: list[str]) -> None:
    state = root / "state-nginx"
    state.mkdir(mode=0o700)
    empty_env = root / "nginx.env"
    empty_env.write_text("CLOUDHELM_INSTANCE_NAME=hub-edge\n", encoding="utf-8")

    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg_tcp = load_stack_config(env_file=empty_env)

    rendered_tcp = render_hub_nginx_config(
        cfg_tcp,
        cert_path=state / "hub-api-server.crt",
        key_path=state / "hub-api-server.key",
    )
    required_snippets = (
        "map $http_upgrade $cloudhelm_connection_upgrade",
        "listen 0.0.0.0:19444 ssl;",
        "server_tokens off;",
        "ssl_protocols TLSv1.2 TLSv1.3;",
        "client_max_body_size 64m;",
        "proxy_pass http://127.0.0.1:19080;",
        "proxy_http_version 1.1;",
        "proxy_set_header Host $http_host;",
        "proxy_set_header X-Forwarded-Proto https;",
        "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
        "proxy_set_header Upgrade $http_upgrade;",
        "proxy_set_header Connection $cloudhelm_connection_upgrade;",
        "proxy_set_header Authorization $http_authorization;",
        "proxy_set_header X-CloudHelm-Api-Schema $http_x_cloudhelm_api_schema;",
        "proxy_set_header Idempotency-Key $http_idempotency_key;",
        "proxy_set_header Last-Event-ID $http_last_event_id;",
        "proxy_redirect off;",
        "proxy_intercept_errors off;",
        "proxy_buffering off;",
        "proxy_cache off;",
        "chunked_transfer_encoding on;",
        "proxy_read_timeout 3600s;",
        "proxy_send_timeout 3600s;",
        "location /api/",
        "location /health/",
        "location /",
    )
    for snippet in required_snippets:
        assert snippet in rendered_tcp, f"TCP 反代配置缺少关键片段：{snippet}"
    assert "{{" not in rendered_tcp and "}}" not in rendered_tcp
    checks.append("nginx-render-tcp-upstream")

    uds_path = str(state / "hub-api.sock")
    cfg_uds = replace(cfg_tcp, api_uds=uds_path, hub_https_bind_host="::", hub_https_port=8443)
    rendered_uds = render_hub_nginx_config(
        cfg_uds,
        cert_path=state / "hub-api-server.crt",
        key_path=state / "hub-api-server.key",
    )
    assert f"proxy_pass http://unix:{uds_path}:;" in rendered_uds
    assert "listen [::]:8443 ssl;" in rendered_uds
    assert "{{" not in rendered_uds and "}}" not in rendered_uds
    checks.append("nginx-render-uds-upstream")

    site_path, main_path = write_hub_nginx_configs(
        cfg_tcp,
        cert_path=state / "hub-api-server.crt",
        key_path=state / "hub-api-server.key",
    )
    assert site_path.is_file() and main_path.is_file()
    main_text = render_hub_nginx_main_config(cfg_tcp, site_conf_path=site_path)
    assert f"include {site_path};" in main_text
    assert f"pid {cfg_tcp.run_dir / 'hub-nginx.pid'};" in main_text
    checks.append("nginx-write-standalone-configs")


def _openssl_verify(ca_cert: str, server_cert: str) -> None:
    res = subprocess.run(
        ["openssl", "verify", "-CAfile", ca_cert, server_cert],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert res.returncode == 0, f"证书链验证失败：{res.stderr or res.stdout}"


def _openssl_san(server_cert: str) -> str:
    res = subprocess.run(
        ["openssl", "x509", "-in", server_cert, "-noout", "-ext", "subjectAltName"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    return res.stdout


def _openssl_serial(server_cert: str) -> str:
    res = subprocess.run(
        ["openssl", "x509", "-in", server_cert, "-noout", "-serial"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    return res.stdout.strip()


def _check_shared_ca_and_tls(root: Path, checks: list[str]) -> None:
    state = root / "state-tls"
    state.mkdir(mode=0o700)
    tls_env = root / "tls.env"
    tls_env.write_text(
        "CLOUDHELM_INSTANCE_NAME=tls-unit\n"
        "CLOUDHELM_PROFILE=L3\n"
        "CLOUDHELM_REMOTE_TLS_SAN_HOSTS=10.8.0.88,remote.example.internal\n"
        "CLOUDHELM_HUB_TLS_SAN_HOSTS=10.8.0.88,hub.example.internal\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg = load_stack_config(env_file=tls_env)

    with patch("scripts.stack.runtime_io.detect_host_ipv4", return_value="10.8.0.88"):
        remote_info = ensure_remote_tls(cfg)
        ca_bytes_before = Path(str(remote_info["ca_cert"])).read_bytes()
        ca_digest_before = hashlib.sha256(ca_bytes_before).hexdigest()

        hub_info = ensure_hub_tls(cfg)
        ca_bytes_after = Path(str(hub_info["ca_cert"])).read_bytes()
        assert hashlib.sha256(ca_bytes_after).hexdigest() == ca_digest_before
        assert hub_info["ca_cert"] == remote_info["ca_cert"]
        assert hub_info["server_cert"] != remote_info["server_cert"]
        assert hub_info["server_key"] != remote_info["server_key"]
        assert hub_info["mode"] == "instance_ca"

        _openssl_verify(str(remote_info["ca_cert"]), str(remote_info["server_cert"]))
        _openssl_verify(str(hub_info["ca_cert"]), str(hub_info["server_cert"]))
        hub_san_v1 = _openssl_san(str(hub_info["server_cert"]))
        assert "IP Address:127.0.0.1" in hub_san_v1
        assert "DNS:localhost" in hub_san_v1
        assert "IP Address:10.8.0.88" in hub_san_v1
        assert "DNS:hub.example.internal" in hub_san_v1
        serial_v1 = _openssl_serial(str(hub_info["server_cert"]))
        assert serial_v1 != _openssl_serial(str(remote_info["server_cert"]))
        assert (cfg.tls_dir / "hub-san.sha256").is_file()
        stamp_v1 = (cfg.tls_dir / "hub-san.sha256").read_text(encoding="utf-8").strip()
        checks.append("tls-shared-ca-distinct-certs")

        # SAN 变化后自动续签服务端证书，CA 保持不变
        cfg_v2 = replace(cfg, hub_tls_san_hosts=("10.8.0.88", "hub-v2.example.internal"))
        hub_info_v2 = ensure_hub_tls(cfg_v2)
        assert hashlib.sha256(Path(str(hub_info_v2["ca_cert"])).read_bytes()).hexdigest() == ca_digest_before
        _openssl_verify(str(hub_info_v2["ca_cert"]), str(hub_info_v2["server_cert"]))
        hub_san_v2 = _openssl_san(str(hub_info_v2["server_cert"]))
        assert "DNS:hub-v2.example.internal" in hub_san_v2
        assert _openssl_serial(str(hub_info_v2["server_cert"])) != serial_v1
        assert (cfg.tls_dir / "hub-san.sha256").read_text(encoding="utf-8").strip() != stamp_v1
        checks.append("tls-san-change-renews-cert-keeps-ca")

        # 自定义正式证书模式
        custom_cert = root / "formal.crt"
        custom_key = root / "formal.key"
        custom_cert.write_text("cert-placeholder\n", encoding="utf-8")
        custom_key.write_text("key-placeholder\n", encoding="utf-8")
        cfg_custom = replace(cfg, hub_tls_cert_file=str(custom_cert), hub_tls_key_file=str(custom_key))
        custom_info = ensure_hub_tls(cfg_custom)
        assert custom_info["mode"] == "custom"
        assert custom_info["server_cert"] == str(custom_cert)
        assert custom_info["server_key"] == str(custom_key)
        checks.append("tls-custom-certificate-mode")

        # 端到端校验 cli.cmd_render_proxy 生成证书与配置文件且不改写系统目录
        proxy_args = stack_cli.build_parser().parse_args(["render-proxy"])
        proxy_out = stack_cli.cmd_render_proxy(cfg, proxy_args)
        assert proxy_out["status"] == "rendered"
        assert Path(proxy_out["config_path"]).is_file()
        assert Path(proxy_out["main_config_path"]).is_file()
        assert proxy_out["ca_cert"] == hub_info["ca_cert"]
        assert "10.8.0.88" in proxy_out["suggested_url"]
        checks.append("cli-cmd-render-proxy-end-to-end")


def _check_resource_host_builder(checks: list[str]) -> None:
    from modules.execution import engineering_registry as eng_mod

    host_mod = runner("resource_host")
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + "a" * 32,
        instance_revision="b" * 32,
        purpose="workspace",
    )
    measurements = HostMeasurements(
        physical_host_id="linux-host-" + "c" * 64,
        memory_available_mib=8192,
        cpu_millicores=4000,
        available_threads=16384,
        disk_free_bytes=40 * 1024**3,
        platform="linux/amd64",
    )
    storage_bytes = 12 * 1024**3

    # 关闭预览槽位
    host_cfg, eng_cfg = build_host_and_engineering_config(
        instance_name="prod_hub",
        hub_incarnation="install-unit-01",
        storage_ref=storage_ref,
        storage_bytes=storage_bytes,
        measurements=measurements,
        enable_preview_slot=False,
        preview_proxy_cgroup=None,
    )
    assert isinstance(host_cfg, host_mod.HostConfiguration)
    assert isinstance(eng_cfg, eng_mod.EngineeringRegistration)
    pool = host_cfg.registrations[0].pool
    storage_runner = host_cfg.registrations[0].runner
    builder_runner = host_cfg.registrations[1].runner
    assert pool.pool.host_resource_pool_id == "prod-hub-pool"
    assert pool.pool.executor_instance_ids == ("prod-hub-storage", "prod-hub-builder")
    assert pool.hub_incarnation == "install-unit-01"
    assert pool.pool.configured_budget.preview_slots == 0
    assert pool.pool.measured_allocatable_capacity.preview_slots == 0
    assert storage_runner.protocol_revision == LIFECYCLE_PROTOCOL
    assert storage_runner.backend == STORAGE_BACKEND
    assert storage_runner.maximum.disk_bytes == storage_bytes
    assert builder_runner.protocol_revision == LIFECYCLE_PROTOCOL
    assert builder_runner.backend == DEVELOPMENT_BACKEND
    assert builder_runner.storage_owner_reservation_id == "prod-hub-volume"
    assert builder_runner.maximum.preview_slots == 0
    assert host_cfg.preview_proxy_cgroup is None
    assert eng_cfg.schema_revision == "engineering-registration-r2"
    assert eng_cfg.resource_runner_id == "prod-hub-builder"
    assert eng_cfg.storage_runner_id == "prod-hub-storage"
    assert eng_cfg.storage_owner_reservation_id == "prod-hub-volume"
    for entry in host_cfg.registrations:
        host_mod.boundary_for(entry, None)
    checks.append("resource-host-builder-default")

    # 开启预览槽位且配置了合法 preview_proxy_cgroup
    cgroup = "system.slice/cloudhelm-hub-api.service"
    host_preview, eng_preview = build_host_and_engineering_config(
        instance_name="prod_hub",
        hub_incarnation="install-unit-01",
        storage_ref=storage_ref,
        storage_bytes=storage_bytes,
        measurements=measurements,
        enable_preview_slot=True,
        preview_proxy_cgroup=cgroup,
    )
    preview_pool = host_preview.registrations[0].pool
    preview_builder = host_preview.registrations[1].runner
    assert host_preview.preview_proxy_cgroup == cgroup
    assert preview_pool.pool.configured_budget.preview_slots == 1
    assert preview_pool.pool.measured_allocatable_capacity.preview_slots == 1
    assert preview_builder.maximum.preview_slots == 1
    assert eng_preview == eng_cfg
    for entry in host_preview.registrations:
        host_mod.boundary_for(entry, None)
    checks.append("resource-host-builder-preview-enabled")

    # 仅设置 enable_preview_slot=True 但未配置 cgroup 时不开启 preview_slots
    host_no_cgroup, _ = build_host_and_engineering_config(
        instance_name="prod_hub",
        hub_incarnation="install-unit-01",
        storage_ref=storage_ref,
        storage_bytes=storage_bytes,
        measurements=measurements,
        enable_preview_slot=True,
        preview_proxy_cgroup=None,
    )
    assert host_no_cgroup.registrations[0].pool.pool.configured_budget.preview_slots == 0
    assert host_no_cgroup.registrations[1].runner.maximum.preview_slots == 0
    checks.append("resource-host-builder-preview-requires-cgroup")

    # 宿主机内存不足时报错
    low_mem = replace(measurements, memory_available_mib=2048)
    _expect_error(
        checks,
        "resource-host-builder-insufficient-memory",
        ValueError,
        lambda: build_host_and_engineering_config(
            instance_name="prod_hub",
            hub_incarnation="install-unit-01",
            storage_ref=storage_ref,
            storage_bytes=storage_bytes,
            measurements=low_mem,
        ),
    )


def _check_resource_host_env_passthrough(root: Path, checks: list[str]) -> None:
    state = root / "state-rh-env"
    state.mkdir(mode=0o700)
    mirrors = "https://mirror-a.example.com,https://mirror-b.example.com"
    apparmor = "cloudhelm-buildkit-custom"
    engine_dir = "/opt/cloudhelm-engine/bin"
    rh_env = root / "rh-env.env"
    rh_env.write_text(
        "CLOUDHELM_INSTANCE_NAME=cn-node\n"
        "CLOUDHELM_PROFILE=L2\n"
        f"CLOUDHELM_ENGINE_BIN_DIR={engine_dir}\n"
        f"CLOUDHELM_DOCKER_REGISTRY_MIRRORS={mirrors}\n"
        f"CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={apparmor}\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg = load_stack_config(env_file=rh_env)
    ctx = context_from_stack(cfg)
    assert ctx.engine_bin_dir == engine_dir
    assert ctx.docker_registry_mirrors == mirrors
    assert ctx.buildkit_apparmor_profile == apparmor
    roundtrip = SetupContext.from_dict(ctx.to_dict())
    assert roundtrip == ctx
    checks.append("resource-host-context-env-roundtrip")

    with patch.dict(os.environ, _clean_env_dict({}), clear=True):
        resource_host_setup._apply_runtime_env(ctx)
        assert os.environ.get("CLOUDHELM_ENGINE_BIN_DIR") == engine_dir
        assert os.environ.get("CLOUDHELM_DOCKER_REGISTRY_MIRRORS") == mirrors
        assert os.environ.get("CLOUDHELM_BUILDKIT_APPARMOR_PROFILE") == apparmor
    checks.append("resource-host-apply-runtime-env")

    priv_cmd = resource_host_setup._privileged_command(
        ctx, "up", root / "setup.json", non_interactive=True,
    )
    assert f"CLOUDHELM_ENGINE_BIN_DIR={engine_dir}" in priv_cmd
    assert f"CLOUDHELM_DOCKER_REGISTRY_MIRRORS={mirrors}" in priv_cmd
    assert f"CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={apparmor}" in priv_cmd
    checks.append("resource-host-privileged-command-env")

    ctx.instance_dir.mkdir(parents=True, exist_ok=True)
    ctx.secrets_dir.mkdir(parents=True, exist_ok=True)
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    ctx.log_dir.mkdir(parents=True, exist_ok=True)
    ctx.resource_host_config.write_text("{}\n", encoding="utf-8")
    (ctx.secrets_dir / "worker_database_url").write_text("postgresql://worker@127.0.0.1/cloudhelm\n", encoding="utf-8")

    # systemd 路径下校验 child_env 透传
    captured_systemd_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        captured_systemd_cmds.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    with (
        patch.object(resource_host_setup, "socket_reachable", side_effect=[False, True]),
        patch.object(resource_host_setup, "_prepare_storage_ctx", return_value={"status": "mounted"}),
        patch.object(resource_host_setup, "_ensure_owned_private_dir", side_effect=lambda p, *_a: p),
        patch.object(resource_host_setup, "_write_owned_private_file"),
        patch.object(resource_host_setup, "_systemd_available", return_value=True),
        patch.object(resource_host_setup, "_systemd_unit_pid", return_value=43210),
        patch.object(resource_host_setup, "_systemd_unit_active", return_value=True),
        patch.object(resource_host_setup.subprocess, "run", side_effect=fake_run),
    ):
        start_systemd = resource_host_setup._start_as_root(ctx)
    assert start_systemd["mode"] == "systemd"
    systemd_run_cmd = next(cmd for cmd in captured_systemd_cmds if cmd and cmd[0] == "systemd-run")
    assert f"CLOUDHELM_ENGINE_BIN_DIR={engine_dir}" in systemd_run_cmd
    assert f"CLOUDHELM_DOCKER_REGISTRY_MIRRORS={mirrors}" in systemd_run_cmd
    assert f"CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={apparmor}" in systemd_run_cmd
    checks.append("resource-host-start-systemd-child-env")

    # 非 systemd 守护进程路径下校验 child_env 透传
    captured_popen_env: list[dict[str, str]] = []

    def fake_popen(_cmd, **kwargs):
        captured_popen_env.append(dict(kwargs["env"]))
        return SimpleNamespace(pid=43211)

    with (
        patch.object(resource_host_setup, "socket_reachable", side_effect=[False, True]),
        patch.object(resource_host_setup, "_prepare_storage_ctx", return_value={"status": "mounted"}),
        patch.object(resource_host_setup, "_ensure_owned_private_dir", side_effect=lambda p, *_a: p),
        patch.object(resource_host_setup, "_write_owned_private_file"),
        patch.object(resource_host_setup, "_systemd_available", return_value=False),
        patch.object(resource_host_setup, "pid_alive", return_value=True),
        patch.object(resource_host_setup.subprocess, "Popen", side_effect=fake_popen),
    ):
        start_daemon = resource_host_setup._start_as_root(ctx)
    assert start_daemon["mode"] == "daemon"
    assert len(captured_popen_env) == 1
    assert captured_popen_env[0].get("CLOUDHELM_ENGINE_BIN_DIR") == engine_dir
    assert captured_popen_env[0].get("CLOUDHELM_DOCKER_REGISTRY_MIRRORS") == mirrors
    assert captured_popen_env[0].get("CLOUDHELM_BUILDKIT_APPARMOR_PROFILE") == apparmor
    checks.append("resource-host-start-daemon-child-env")


def _check_cmd_up_rejects_root(root: Path, checks: list[str]) -> None:
    state = root / "state-root-guard"
    state.mkdir(mode=0o700)
    empty_env = root / "root-guard.env"
    empty_env.write_text("", encoding="utf-8")
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg = load_stack_config(env_file=empty_env)

    with (
        patch.object(stack_cli.sys, "platform", "linux"),
        patch.object(stack_cli.os, "geteuid", return_value=0, create=True),
        patch.object(stack_cli, "materialize_secrets") as mock_secrets,
    ):
        try:
            stack_cli.cmd_up(cfg)
        except RuntimeError as exc:
            message = str(exc)
            assert "root" in message and "su -" in message, f"root 拦截提示不够清晰：{message}"
            assert not mock_secrets.called, "拦截 root 执行 up 时不应提前落盘密钥"
            checks.append("cli-cmd-up-rejects-root")
        else:
            raise AssertionError("cmd_up 在 geteuid()==0 时应抛出 RuntimeError")

        # doctor 等只读命令不受拦截
        doctor_out = stack_cli.cmd_doctor(cfg)
        assert doctor_out["status"] == "ok"
        checks.append("cli-cmd-doctor-allows-root")


def _check_candidate_stack_authority(checks: list[str]) -> None:
    from modules.builds.toolchain import ProbeFailure

    candidate_stack = runner("candidate_stack")
    probe_failure = ProbeFailure

    class _Dumpable:
        def __init__(self, payload: dict, **attrs):
            self._payload = payload
            for key, value in attrs.items():
                setattr(self, key, value)

        def model_dump(self, mode: str = "json") -> dict:
            return dict(self._payload)

    source_ref = EngineeringRef(
        kind="input_set",
        object_id="input-set-01",
        revision="r1",
        authority="workspaces",
        digest=content_digest(b"source-input-set"),
        digest_algorithm="sha256",
    )
    artifact_ref = EngineeringRef(
        kind="artifact",
        object_id="artifact-app-01",
        revision="r1",
        authority="artifacts",
        digest=content_digest(b"artifact-app"),
        digest_algorithm="sha256",
    )
    artifact = SimpleNamespace(role="app", content_ref=artifact_ref)
    build_input_digest = content_digest(b"build-input")
    req_digest = content_digest(b"request-digest")

    record = _Dumpable(
        {"build_run_id": "build-001", "operation_id": "build-operation-001"},
        build_run_id="build-001",
        operation_id="build-operation-001",
        task_id="task-001",
        project_id="proj-001",
        request_digest=req_digest,
        build_input_digest=build_input_digest,
        fixed_inputs=SimpleNamespace(
            source_input_set_ref=source_ref,
            input_set=SimpleNamespace(references=(source_ref,)),
        ),
    )
    content = _Dumpable(
        {"kind": "artifact_content", "operation_id": "build-operation-001"},
        applicable=True,
        operation_id="build-operation-001",
        build_input_digest=build_input_digest,
        artifacts=(artifact,),
    )
    execution = _Dumpable(
        {"kind": "build_execution", "operation_id": "build-operation-001"},
        applicable=True,
        observation=SimpleNamespace(
            operation_id="build-operation-001",
            request_digest=req_digest,
            build_input_digest=build_input_digest,
            closure="ended_reconciled",
            exit_code=0,
            matches_artifacts=lambda items: tuple(items) == (artifact,),
        ),
    )
    build_view = SimpleNamespace(
        state="succeeded",
        content_verified=True,
        record=record,
        content=content,
        execution=execution,
    )

    def _make_candidate(authority: str):
        build_ref = EngineeringRef(
            kind="build",
            object_id="build-001",
            revision="r1",
            authority=authority,
            digest=build_digest(record),
            digest_algorithm="sha256",
        )
        exec_ev_ref = EngineeringRef(
            kind="evidence",
            object_id="ev-exec-001",
            revision="r1",
            authority="builds",
            digest=build_digest(execution),
            digest_algorithm="sha256",
        )
        content_ev_ref = EngineeringRef(
            kind="evidence",
            object_id="ev-content-001",
            revision="r1",
            authority="builds",
            digest=build_digest(content),
            digest_algorithm="sha256",
        )
        return SimpleNamespace(
            build_operation_id="build-operation-001",
            task_id="task-001",
            project_id="proj-001",
            source_input_set_ref=source_ref,
            input_set=SimpleNamespace(references=(source_ref, build_ref, artifact_ref)),
            evidence=(
                CandidateEvidenceLink(scope="build_execution", evidence_ref=exec_ev_ref, subject_ref=build_ref),
                CandidateEvidenceLink(scope="artifact_content", evidence_ref=content_ev_ref, subject_ref=build_ref),
            ),
        )

    valid_artifacts = candidate_stack._validate_build_and_candidate(_make_candidate("builds"), build_view)
    assert valid_artifacts == {"app": artifact}
    checks.append("candidate-stack-accepts-builds-authority")

    try:
        candidate_stack._validate_build_and_candidate(_make_candidate("delivery"), build_view)
    except probe_failure as exc:
        assert exc.category == "candidate_stack_fixed_inputs_unsupported"
        checks.append("candidate-stack-rejects-delivery-authority")
    else:
        raise AssertionError("candidate_stack 应拒绝 authority='delivery' 的旧构建引用")


def _check_cli_and_static_hygiene(checks: list[str]) -> None:
    deleted_script = ROOT / "scripts/stack" / ("res" + "tore.py")
    assert not deleted_script.exists(), "旧演示恢复脚本应已删除"

    parser = stack_cli.build_parser()
    connect_args = parser.parse_args([
        "connect-runner",
        "--project-id", "proj-1",
        "--target-id", "target-1",
        "--identity-file", "/tmp/id_ed25519",
        "--tools-dir", "/opt/cloudhelm-runner",
        "--state-root", "/var/lib/cloudhelm-runner",
        "--runtime-uid", "1050",
        "--runtime-gid", "1050",
        "--storage-gib", "12",
        "--runner-name", "node-a",
        "--hub-url", "https://10.8.0.88:19443",
        "--user-id", "ops-admin",
        "--with-browser",
    ])
    assert connect_args.storage_gib == 12
    assert connect_args.runtime_uid == 1050
    assert connect_args.runtime_gid == 1050
    assert connect_args.with_browser is True
    assert connect_args.runner_name == "node-a"
    assert connect_args.hub_url == "https://10.8.0.88:19443"
    assert connect_args.user_id == "ops-admin"

    connect_defaults = parser.parse_args([
        "connect-runner",
        "--project-id", "proj-1",
        "--target-id", "target-1",
        "--identity-file", "/tmp/id_ed25519",
        "--tools-dir", "/opt/cloudhelm-runner",
    ])
    assert connect_defaults.storage_gib == 9
    assert connect_defaults.with_browser is False
    assert connect_defaults.state_root is None
    assert connect_defaults.user_id is None
    with redirect_stderr(io.StringIO()):
        _expect_error(
            checks,
            "cli-connect-runner-rejects-session-file",
            SystemExit,
            lambda: parser.parse_args([
                "connect-runner",
                "--project-id", "proj-1",
                "--target-id", "target-1",
                "--identity-file", "/tmp/id_ed25519",
                "--tools-dir", "/opt/cloudhelm-runner",
                "--session-file", "/tmp/session.token",
            ]),
        )

    proxy_args = parser.parse_args(["render-proxy", "--output", "/tmp/hub.conf"])
    assert proxy_args.output == Path("/tmp/hub.conf")
    assert proxy_args.start is False and proxy_args.stop is False

    rh_args = parser.parse_args([
        "resource-host", "init", "--storage-gib", "10",
        "--enable-preview-slot", "--preview-proxy-cgroup", "system.slice/cloudhelm-hub-api.service",
    ])
    assert rh_args.action == "init" and rh_args.storage_gib == 10 and rh_args.enable_preview_slot is True

    down_args = parser.parse_args(["down", "--stop-db", "--keep-resource-host"])
    assert down_args.stop_db is True and down_args.keep_resource_host is True

    with redirect_stderr(io.StringIO()):
        _expect_error(checks, "cli-rejects-removed-command", SystemExit, lambda: parser.parse_args(["res" + "tore"]))
    checks.append("cli-parser-subcommands")

    # 核对 runtime_io 约定导出符号完整
    from scripts.stack import runtime_io as rio

    for symbol in (
        "ROOT", "StackConfig", "runner", "detect_host_ipv4", "ensure_remote_tls",
        "ensure_hub_tls", "render_hub_nginx_config", "load_stack_config",
        "materialize_secrets", "pid_alive", "read_pid", "socket_reachable",
        "tcp_port_in_use", "wait_http_health", "write_private_file",
        "ensure_private_dir", "parse_env_file",
    ):
        assert hasattr(rio, symbol), f"runtime_io 缺少约定导出符号：{symbol}"
    checks.append("runtime-io-exports-complete")

    # 动态拼接禁用标记，避免测试文件本身引入旧代号字面量
    forbidden_tokens = (
        "-".join(("demo", "full")),
        "190" + "82",
        "chp" + "4",
        "P" + "4_SFTP",
        "P" + "4_NODE_",
        "_".join(("restore", "demo")),
    )
    target_files = (
        ROOT / "scripts/stack/runtime_io.py",
        ROOT / "scripts/stack/cli.py",
        ROOT / "scripts/stack/resource_host_setup.py",
        ROOT / ".env.example",
        ROOT / "infra/runtime/nginx/cloudhelm-hub.conf.template",
    )
    for path in target_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"{path} 包含禁用硬编码标记：{token}"
    # 源码与模板中禁止硬编码 /mnt/c
    win_mount = "/mnt/" + "c"
    for path in (
        ROOT / "scripts/stack/runtime_io.py",
        ROOT / "scripts/stack/cli.py",
        ROOT / "scripts/stack/resource_host_setup.py",
        ROOT / "infra/runtime/nginx/cloudhelm-hub.conf.template",
    ):
        assert win_mount not in path.read_text(encoding="utf-8"), f"{path} 不得硬编码外部挂载路径"
    checks.append("static-hygiene-and-no-legacy-hardcode")


def _check_resource_host_restart_on_db_upgrade(root: Path, checks: list[str]) -> None:
    from database.tables import BUSINESS_REVISION
    from modules.workflow.version import APPLICATION_VERSION

    state = root / "state-rh-upgrade"
    state.mkdir(mode=0o700)
    l2_env = root / "l2-upgrade.env"
    l2_env.write_text(
        "CLOUDHELM_INSTANCE_NAME=upgrade-lab\n"
        "CLOUDHELM_PROFILE=L2\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg = load_stack_config(env_file=l2_env)

    # 1. cmd_up 在 db_action == "upgrade" 时传递 restart_if_running=True，普通 status 时为 False
    recorded_restart_flags: list[bool] = []

    def fake_prepare(inner_cfg, inst_id, *, restart_if_running: bool = False):
        recorded_restart_flags.append(restart_if_running)
        return inner_cfg, {"status": "ready", "restarted": restart_if_running}

    compose_ok = subprocess.CompletedProcess(args=["docker", "compose"], returncode=0, stdout="", stderr="")
    for action, expected_flag in (("upgrade", True), ("status", False)):
        with (
            patch.object(stack_cli.sys, "platform", "linux"),
            patch.object(stack_cli.os, "geteuid", return_value=1000, create=True),
            patch.object(stack_cli, "materialize_secrets", return_value={"migrator_url": root / "m"}),
            patch.object(stack_cli, "_compose", return_value=compose_ok),
            patch.object(stack_cli, "_bootstrap_postgres_roles"),
            patch.object(
                stack_cli,
                "_ensure_database_ready",
                return_value=(action, {"installation_id": "inst-01", "business_revision": BUSINESS_REVISION}),
            ),
            patch.object(stack_cli, "_prepare_l2_engineering", side_effect=fake_prepare),
            patch.object(stack_cli, "_start_hub", return_value={"status": "ready"}),
        ):
            stack_cli.cmd_up(cfg)
        assert recorded_restart_flags[-1] is expected_flag, f"db_action={action} 时 restart_if_running 不符"
    checks.append("cli-cmd-up-restarts-resource-host-only-on-upgrade")

    # 2. _prepare_l2_engineering 透传 restart_if_running 给 ensure_resource_host_ready；手动模式下给出重启提示
    with (
        patch.object(
            stack_cli,
            "ensure_resource_host_ready",
            return_value={
                "engineering_registry_file": str(cfg.engineering_registry_file),
                "resource_host_config": str(cfg.resource_host_config),
                "init": {"status": "already_initialized"},
                "service": {"status": "running", "restarted": True},
            },
        ) as mock_ensure,
        patch.object(stack_cli, "socket_reachable", return_value=True),
        patch.object(stack_cli, "_resolve_mounted_l3_artifact_dir", side_effect=lambda c: c),
    ):
        _, eng_info = stack_cli._prepare_l2_engineering(cfg, "inst-01", restart_if_running=True)
        assert mock_ensure.call_args.kwargs["restart_if_running"] is True
        assert eng_info["service"]["restarted"] is True

    manual_cfg = replace(cfg, resource_host_auto_manage=False)
    with patch.object(
        stack_cli,
        "resource_host_status",
        return_value={
            "reachable": True,
            "engineering_registry_file": str(manual_cfg.engineering_registry_file),
            "resource_host_config": str(manual_cfg.resource_host_config),
            "revision_stale": False,
        },
    ):
        _, manual_info = stack_cli._prepare_l2_engineering(manual_cfg, "inst-01", restart_if_running=True)
        assert manual_info["status"] == "restart_required"
        assert "手动重启" in (manual_info["hint"] or "")
    checks.append("cli-prepare-l2-engineering-restart-passthrough")

    # 3. _privileged_command 仅在 restart_if_running=True 且 action in {start, up} 时附加 --restart-if-running
    ctx = context_from_stack(cfg)
    cmd_no_restart = resource_host_setup._privileged_command(
        ctx, "up", root / "setup.json", non_interactive=True, restart_if_running=False,
    )
    cmd_restart = resource_host_setup._privileged_command(
        ctx, "up", root / "setup.json", non_interactive=True, restart_if_running=True,
    )
    assert "--restart-if-running" not in cmd_no_restart
    assert "--restart-if-running" in cmd_restart
    checks.append("resource-host-privileged-restart-flag")

    # 4. start_resource_host 在 root 下 restart_if_running=True 会先 stop_resource_host 再重新启动
    with (
        patch.object(resource_host_setup.os, "geteuid", return_value=0, create=True),
        patch.object(resource_host_setup, "socket_reachable", return_value=True),
        patch.object(resource_host_setup, "_systemd_unit_active", return_value=False),
        patch.object(resource_host_setup, "_systemd_unit_pid", return_value=None),
        patch.object(resource_host_setup, "read_pid", return_value=50001),
        patch.object(resource_host_setup, "stop_resource_host") as mock_stop,
    ):
        reused = resource_host_setup.start_resource_host(cfg, restart_if_running=False)
        assert reused["already_running"] is True and reused["restarted"] is False
        assert not mock_stop.called

    with (
        patch.object(resource_host_setup.os, "geteuid", return_value=0, create=True),
        patch.object(resource_host_setup, "_resource_host_running", return_value=True),
        patch.object(resource_host_setup, "stop_resource_host", return_value={"status": "stopped"}) as mock_stop,
        patch.object(resource_host_setup, "_wait_socket_closed", return_value=True),
        patch.object(
            resource_host_setup,
            "_start_as_root",
            return_value={"status": "running", "already_running": False, "restarted": False, "pid": 50002},
        ) as mock_start,
    ):
        restarted = resource_host_setup.start_resource_host(cfg, restart_if_running=True)
        assert mock_stop.call_count == 1
        assert mock_start.call_count == 1
        assert restarted["restarted"] is True
        assert restarted["previous_stop"] == {"status": "stopped"}
    checks.append("resource-host-start-root-restart-stops-old-first")

    # 5. 非 root 下 ensure_resource_host_ready(restart_if_running=True) 跳过零 sudo 复用并带重启标志提权
    with (
        patch.object(resource_host_setup.os, "geteuid", return_value=1000, create=True),
        patch.object(resource_host_setup, "_load_existing_pair", return_value=(object(), object())),
        patch.object(resource_host_setup, "socket_reachable", return_value=True),
        patch.object(
            resource_host_setup,
            "_run_privileged",
            return_value={"status": "running", "service": {"restarted": True}},
        ) as mock_priv,
    ):
        ensure_res = resource_host_setup.ensure_resource_host_ready(cfg, restart_if_running=True)
        assert mock_priv.call_count == 1
        assert mock_priv.call_args.args[1] == "up"
        assert mock_priv.call_args.kwargs["restart_if_running"] is True
        assert ensure_res["service"]["restarted"] is True
    checks.append("resource-host-ensure-ready-non-root-restart")

    # 6. _start_as_root(restart_if_running=True) 在运行中时调用 _stop_as_root 并写入最新 revision 标记
    ctx.instance_dir.mkdir(parents=True, exist_ok=True)
    ctx.secrets_dir.mkdir(parents=True, exist_ok=True)
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    ctx.log_dir.mkdir(parents=True, exist_ok=True)
    ctx.resource_host_config.write_text("{}\n", encoding="utf-8")
    (ctx.secrets_dir / "worker_database_url").write_text("postgresql://worker@127.0.0.1/cloudhelm\n", encoding="utf-8")

    with (
        patch.object(resource_host_setup, "_resource_host_running", return_value=True),
        patch.object(resource_host_setup, "_stop_as_root", return_value={"status": "stopped"}) as mock_stop_root,
        patch.object(resource_host_setup, "_wait_socket_closed", return_value=True),
        patch.object(resource_host_setup, "socket_reachable", return_value=True),
        patch.object(resource_host_setup, "_prepare_storage_ctx", return_value={"status": "mounted"}),
        patch.object(resource_host_setup, "_ensure_owned_private_dir", side_effect=lambda p, *_a: p),
        patch.object(resource_host_setup, "_systemd_available", return_value=False),
        patch.object(resource_host_setup, "pid_alive", return_value=True),
        patch.object(resource_host_setup.subprocess, "Popen", return_value=SimpleNamespace(pid=50009)),
    ):
        started_root = resource_host_setup._start_as_root(ctx, restart_if_running=True)
        assert mock_stop_root.call_count == 1
        assert started_root["restarted"] is True
        recorded = resource_host_setup._read_recorded_revision(ctx)
        assert recorded == {
            "business_revision": BUSINESS_REVISION,
            "application_version": APPLICATION_VERSION,
        }
        assert resource_host_setup._recorded_revision_stale(ctx) is False

    # 7. 记录旧 BUSINESS_REVISION 时自动识别为 stale 并触发重启；外部监听无法停止时拒绝假装成功
    ctx.revision_file.write_text('{"business_revision":"0001","application_version":"0.0.1"}\n', encoding="utf-8")
    assert resource_host_setup._recorded_revision_stale(ctx) is True
    with (
        patch.object(resource_host_setup.os, "geteuid", return_value=1000, create=True),
        patch.object(resource_host_setup, "socket_reachable", return_value=True),
        patch.object(resource_host_setup, "_run_privileged", return_value={"status": "running", "restarted": True}) as mock_priv,
    ):
        resource_host_setup.start_resource_host(cfg, restart_if_running=False)
        assert mock_priv.call_args.kwargs["restart_if_running"] is True

    with (
        patch.object(resource_host_setup.os, "geteuid", return_value=0, create=True),
        patch.object(resource_host_setup, "_resource_host_running", return_value=True),
        patch.object(resource_host_setup, "stop_resource_host", return_value={"status": "external_running"}),
    ):
        _expect_error(
            checks,
            "resource-host-restart-rejects-external-listener",
            RuntimeError,
            lambda: resource_host_setup.start_resource_host(cfg, restart_if_running=True),
        )
    checks.append("resource-host-revision-stale-triggers-restart")


def _check_bootstrap_demo_uses_pairing_code(root: Path, checks: list[str]) -> None:
    from contextlib import nullcontext
    from datetime import UTC, datetime, timedelta

    state = root / "state-bootstrap"
    state.mkdir(mode=0o700)
    empty_env = root / "bootstrap.env"
    empty_env.write_text("", encoding="utf-8")
    with patch.dict(os.environ, _clean_env_dict({"CLOUDHELM_STATE_ROOT": str(state)}), clear=True):
        cfg = load_stack_config(env_file=empty_env)

    issued_requests: list[object] = []
    logged_out_actors: list[object] = []
    granted_calls: list[object] = []
    fake_actor = SimpleNamespace(session_id="temp-sess-01")
    now = datetime.now(UTC)
    pair_expires = now + timedelta(minutes=10)

    class _FakeMaintenance:
        def __init__(self, _engine) -> None:
            pass

        def create_user(self, req):
            return SimpleNamespace(outcome="created", user_id=req.user_id)

        def create_project(self, req):
            return SimpleNamespace(outcome="created", project_id=req.project_id)

        def issue_pairing_code(self, req):
            issued_requests.append(req)
            if len(issued_requests) == 1:
                return SimpleNamespace(
                    pairing_id="pair-internal",
                    pairing_code="CH-ABCD-EFGH",
                    expires_at=pair_expires,
                )
            return SimpleNamespace(
                pairing_id="pair-login-01",
                pairing_code="CH-2345-6789",
                expires_at=pair_expires,
            )

        def revoke_session(self, _req):
            raise AssertionError("成功拿到 actor 后应调用 logout_current_session 而非 revoke_session")

    class _FakeEngine:
        def dispose(self) -> None:
            pass

    class _FakeProjectApp:
        def __init__(self, _engine) -> None:
            pass

        def grant_role(self, actor, project_id, req, *, idempotency_key):
            granted_calls.append((actor, project_id, req.role, idempotency_key))
            return SimpleNamespace(status_code=200)

    fake_login = SimpleNamespace(
        access_token="cha1_" + ("a" * 43),
        identity=SimpleNamespace(session_id="temp-sess-01"),
    )
    fake_uow = nullcontext(SimpleNamespace(connection=object()))

    with (
        patch.object(stack_cli, "materialize_secrets", return_value={"migrator_url": root / "m", "api_url": root / "a"}),
        patch.object(stack_cli, "load_database_settings", return_value=SimpleNamespace()),
        patch.object(stack_cli, "create_engine_from_settings", side_effect=[_FakeEngine(), _FakeEngine()]),
        patch.object(stack_cli, "IdentityMaintenance", _FakeMaintenance),
        patch.object(stack_cli, "exchange_pairing_code", return_value=fake_login),
        patch.object(stack_cli, "UnitOfWork", return_value=fake_uow),
        patch.object(stack_cli, "authenticate_current", return_value=fake_actor),
        patch.object(stack_cli, "get_project", return_value=SimpleNamespace(revision=1, permission_revision=1)),
        patch.object(stack_cli, "list_project_roles", return_value=SimpleNamespace(items=())),
        patch.object(stack_cli, "ProjectApplication", _FakeProjectApp),
        patch.object(stack_cli, "logout_current_session", side_effect=lambda _eng, act: logged_out_actors.append(act)),
    ):
        out = stack_cli.cmd_bootstrap_demo(cfg)

    assert out["status"] == "ready"
    assert out["pairing_id"] == "pair-login-01"
    assert out["pairing_code"] == "CH-2345-6789"
    assert out["pairing_expires_at"] == pair_expires.isoformat()
    assert "credential_file" not in out
    assert "exported_credential_file" not in out
    assert "session_id" not in out
    assert "set-password" in out["note"]
    assert len(issued_requests) == 2
    assert issued_requests[0].lifetime_seconds == 300
    assert issued_requests[1].lifetime_seconds == cfg.demo_session_lifetime
    assert logged_out_actors == [fake_actor]
    assert len(granted_calls) == 1 and granted_calls[0][2] == "developer"
    assert not list(cfg.secrets_dir.glob("session-*.token"))
    checks.append("cli-bootstrap-demo-pairing-code-and-cleanup")


def main() -> None:
    checks: list[str] = []
    with tempfile.TemporaryDirectory(prefix="cloudhelm-stack-runtime-") as temporary:
        root = Path(temporary)
        _check_load_stack_config(root, checks)
        _check_nginx_rendering(root, checks)
        _check_shared_ca_and_tls(root, checks)
        _check_resource_host_env_passthrough(root, checks)
        _check_cmd_up_rejects_root(root, checks)
        _check_resource_host_restart_on_db_upgrade(root, checks)
        _check_bootstrap_demo_uses_pairing_code(root, checks)
    _check_resource_host_builder(checks)
    _check_candidate_stack_authority(checks)
    _check_cli_and_static_hygiene(checks)
    print(f"stack runtime checks passed: {len(checks)} cases")


if __name__ == "__main__":
    main()
