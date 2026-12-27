"""运行态文件、.env 解析、私有凭据生成、统一 CA/TLS 证书与 Nginx 反代配置辅助。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from importlib import import_module
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import time
import urllib.error
import urllib.request

from sqlalchemy.engine import URL

from database.readiness import ROLE_NAMES
from modules.platform_paths import resource_control_socket, runtime_gid, runtime_uid, state_root
from packages.contracts.execution.storage import MAX_STORAGE_BYTES

ROOT = Path(__file__).resolve().parents[2]
HUB_NGINX_TEMPLATE = ROOT / "infra/runtime/nginx/cloudhelm-hub.conf.template"
MAX_STORAGE_GIB = MAX_STORAGE_BYTES // (1024**3)
_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
_UNSAFE_NGINX_VALUE_RE = re.compile(r"[\r\n;{}\s]")


def runner(name: str):
    return import_module("services.dev-runner." + name)


@dataclass(frozen=True, slots=True)
class StackConfig:
    instance_name: str
    profile: str
    state_dir: Path
    instance_dir: Path
    secrets_dir: Path
    tls_dir: Path
    run_dir: Path
    log_dir: Path
    artifact_dir: Path
    pg_bind_host: str
    pg_port: int
    api_port: int
    api_uds: str | None
    hub_https_enabled: bool
    hub_https_bind_host: str
    hub_https_port: int
    hub_tls_san_hosts: tuple[str, ...]
    hub_tls_cert_file: str | None
    hub_tls_key_file: str | None
    remote_bind_host: str
    remote_port: int
    remote_tls_san_hosts: tuple[str, ...]
    engineering_registry_file: str | None
    resource_host_config: str | None
    resource_control_socket: str
    dev_storage_gib: int
    resource_host_auto_manage: bool
    preview_proxy_cgroup: str | None
    enable_preview_slot: bool
    allow_private_model_endpoints: bool
    searxng_enabled: bool
    searxng_bind_host: str
    searxng_port: int
    searxng_base_url: str
    searxng_engines: str
    web_allow_fake_ip_dns: bool
    operations_env: dict[str, str]
    integration_env: dict[str, str]
    worker_shutdown_grace: int
    demo_user_id: str
    demo_user_name: str
    demo_project_id: str
    demo_project_name: str
    demo_session_lifetime: int
    demo_session_export_dir: str | None
    runtime_uid: int
    runtime_gid: int

    @property
    def compose_project(self) -> str:
        return f"cloudhelm-rt-{self.instance_name.lower().replace('_', '-')}"

    @property
    def instance_slug(self) -> str:
        return re.sub(r"[^a-z0-9_]", "_", self.instance_name.lower())

    @property
    def nginx_dir(self) -> Path:
        return self.instance_dir / "nginx"

    @property
    def api_base_url(self) -> str:
        if self.api_uds:
            return f"unix://{self.api_uds}"
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def api_upstream_target(self) -> str:
        if self.api_uds:
            return f"http://unix:{self.api_uds}:"
        return f"http://127.0.0.1:{self.api_port}"

    def suggested_hub_https_url(self, host_ip: str | None = None) -> str:
        host = self.hub_https_bind_host
        if host in {"0.0.0.0", "::", "[::]"}:
            host = host_ip or "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"https://{host}:{self.hub_https_port}"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        values[key] = val
    return values


def _is_windows_mount(path: Path) -> bool:
    text = str(path)
    return text == "/mnt" or text.startswith("/mnt/")


def ensure_private_dir(path: Path) -> Path:
    if _is_windows_mount(path):
        raise RuntimeError(f"运行目录必须位于 Linux 原生文件系统，不能放在 Windows 挂载路径下：{path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"私有目录权限或属主不符合 0700 要求：{path}")
    return path


def write_private_file(path: Path, content: str, *, overwrite: bool = False) -> bool:
    """原子创建或更新 0600 私有文件，实际写入时返回 True。"""
    if path.exists() and not overwrite:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError(f"私有文件属主不符合要求：{path}")
        if info.st_mode & 0o077:
            os.chmod(path, 0o600)
        return False
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return True


def detect_host_ipv4() -> str | None:
    """在不触发外网流量的前提下探测当前 Linux / WSL 主网卡 IPv4 地址。"""
    fallback: str | None = None
    try:
        res = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                match = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", line)
                if match:
                    ip = match.group(1)
                    if ip.startswith("127."):
                        continue
                    if ip == "10.255.255.254":
                        fallback = fallback or ip
                        continue
                    return ip
    except OSError:
        pass
    if fallback:
        return fallback
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


def _env_int(env: dict[str, str], key: str, default: int, *, low: int, high: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    if not raw.isdigit():
        raise RuntimeError(f"环境变量 {key} 必须为非负整数。")
    val = int(raw)
    if not low <= val <= high:
        raise RuntimeError(f"环境变量 {key} 超出允许范围（{low}..{high}）。")
    return val


def _env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = env.get(key, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"环境变量 {key} 只能设为 0 或 1。")


def _parse_san_hosts(raw: str) -> tuple[str, ...]:
    items: list[str] = []
    for part in raw.split(","):
        value = part.strip()
        if value and value not in items:
            items.append(value)
    return tuple(items)


def _try_resolve_l3_artifact_dir(eng_reg: str) -> Path | None:
    if not Path(eng_reg).is_file():
        return None
    from modules.execution import development_storage as storage_mod, engineering_registry as engineering

    try:
        registration = engineering.load_registration(eng_reg)
        if registration is None:
            return None
        data_dir = storage_mod.ROOT / registration.storage.storage_id / "data"
        if not data_dir.is_mount():
            return None
        registry = engineering.EngineeringRegistry(registration)
        with registry.admit(0) as storage:
            return storage.archive_root / "artifacts"
    except Exception:
        return None


def load_stack_config(
    *,
    env_file: Path | None = None,
    profile_override: str | None = None,
    instance_override: str | None = None,
    starting: bool = False,
) -> StackConfig:
    if env_file is not None and not env_file.is_file():
        raise RuntimeError(f"指定的环境文件不存在：{env_file}")
    merged = parse_env_file(env_file or (ROOT / ".env"))
    merged.update((key, val) for key, val in os.environ.items() if key.startswith("CLOUDHELM_"))

    # 先同步路径与 UID/GID 环境变量，再解析 state_root() 等底层路径
    for path_key in (
        "CLOUDHELM_STATE_ROOT",
        "CLOUDHELM_RUNTIME_UID",
        "CLOUDHELM_RUNTIME_GID",
        "CLOUDHELM_RESOURCE_CONTROL_SOCKET",
    ):
        if merged.get(path_key, "").strip():
            os.environ[path_key] = merged[path_key].strip()

    instance = (instance_override or merged.get("CLOUDHELM_INSTANCE_NAME") or "default").strip()
    if not _INSTANCE_RE.fullmatch(instance):
        raise RuntimeError("实例名称无效，只允许字母、数字、连字符和下划线，且须以字母或数字开头。")
    profile = (profile_override or merged.get("CLOUDHELM_PROFILE") or "L1").strip().upper()
    if profile not in {"L1", "L2", "L3"}:
        raise RuntimeError("启动档位无效，仅支持 L1、L2 或 L3。")

    s_root = state_root()
    if _is_windows_mount(s_root):
        raise RuntimeError(f"CLOUDHELM_STATE_ROOT 必须位于 Linux 原生文件系统：{s_root}")
    inst_dir = s_root / "instances" / instance

    remote_san_hosts = _parse_san_hosts(merged.get("CLOUDHELM_REMOTE_TLS_SAN_HOSTS", ""))
    hub_san_raw = merged.get("CLOUDHELM_HUB_TLS_SAN_HOSTS", "")
    hub_san_hosts = _parse_san_hosts(hub_san_raw) if hub_san_raw.strip() else remote_san_hosts

    hub_tls_cert = merged.get("CLOUDHELM_HUB_TLS_CERT_FILE", "").strip() or None
    hub_tls_key = merged.get("CLOUDHELM_HUB_TLS_KEY_FILE", "").strip() or None
    if bool(hub_tls_cert) != bool(hub_tls_key):
        raise RuntimeError("CLOUDHELM_HUB_TLS_CERT_FILE 与 CLOUDHELM_HUB_TLS_KEY_FILE 必须同时填写，或同时留空。")

    eng_raw = merged.get("CLOUDHELM_ENGINEERING_REGISTRY_FILE", "").strip()
    res_raw = merged.get("CLOUDHELM_RESOURCE_HOST_CONFIG", "").strip()
    if profile in {"L2", "L3"}:
        eng_reg = eng_raw or str(inst_dir / "engineering.json")
        res_cfg = res_raw or str(inst_dir / "host.json")
    else:
        eng_reg = eng_raw or None
        res_cfg = res_raw or None

    artifact_raw = merged.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT", "").strip()
    artifact_dir = Path(artifact_raw) if artifact_raw else inst_dir / "artifacts"
    if starting and profile == "L3" and eng_reg and not artifact_raw:
        resolved_artifacts = _try_resolve_l3_artifact_dir(eng_reg)
        if resolved_artifacts is not None:
            artifact_dir = resolved_artifacts

    api_uds = merged.get("CLOUDHELM_API_UDS", "").strip() or None
    export_dir = merged.get("CLOUDHELM_DEMO_SESSION_EXPORT_DIR", "").strip() or None
    preview_proxy_cgroup = merged.get("CLOUDHELM_PREVIEW_PROXY_CGROUP", "").strip() or None
    searxng_enabled = _env_bool(merged, "CLOUDHELM_SEARXNG_ENABLED", False)
    searxng_bind_host = merged.get("CLOUDHELM_SEARXNG_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1"
    searxng_port = _env_int(merged, "CLOUDHELM_SEARXNG_PORT", 18080, low=1024, high=65535)
    searxng_base_url = (
        merged.get("CLOUDHELM_SEARXNG_BASE_URL", "").strip()
        or f"http://127.0.0.1:{searxng_port}"
    )
    searxng_engines = (
        merged.get("CLOUDHELM_SEARXNG_ENGINES", "google,bing,duckduckgo").strip()
        or "google,bing,duckduckgo"
    )

    return StackConfig(
        instance_name=instance,
        profile=profile,
        state_dir=s_root,
        instance_dir=inst_dir,
        secrets_dir=inst_dir / "secrets",
        tls_dir=inst_dir / "tls",
        run_dir=inst_dir / "run",
        log_dir=inst_dir / "logs",
        artifact_dir=artifact_dir,
        pg_bind_host=merged.get("CLOUDHELM_PG_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1",
        pg_port=_env_int(merged, "CLOUDHELM_PG_PORT", 55432, low=1024, high=65535),
        api_port=_env_int(merged, "CLOUDHELM_API_PORT", 19080, low=1024, high=65535),
        api_uds=api_uds,
        hub_https_enabled=_env_bool(merged, "CLOUDHELM_HUB_HTTPS_ENABLED", False),
        hub_https_bind_host=merged.get("CLOUDHELM_HUB_HTTPS_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0",
        hub_https_port=_env_int(merged, "CLOUDHELM_HUB_HTTPS_PORT", 19444, low=1, high=65535),
        hub_tls_san_hosts=hub_san_hosts,
        hub_tls_cert_file=hub_tls_cert,
        hub_tls_key_file=hub_tls_key,
        remote_bind_host=merged.get("CLOUDHELM_REMOTE_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0",
        remote_port=_env_int(merged, "CLOUDHELM_REMOTE_PORT", 19443, low=1024, high=65535),
        remote_tls_san_hosts=remote_san_hosts,
        engineering_registry_file=eng_reg,
        resource_host_config=res_cfg,
        resource_control_socket=resource_control_socket(),
        dev_storage_gib=_env_int(merged, "CLOUDHELM_DEV_STORAGE_GIB", 12, low=6, high=MAX_STORAGE_GIB),
        resource_host_auto_manage=_env_bool(
            merged, "CLOUDHELM_RESOURCE_HOST_AUTO_MANAGE", profile in {"L2", "L3"},
        ),
        preview_proxy_cgroup=preview_proxy_cgroup,
        enable_preview_slot=_env_bool(merged, "CLOUDHELM_ENABLE_PREVIEW_SLOT", False),
        allow_private_model_endpoints=_env_bool(merged, "CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS", False),
        searxng_enabled=searxng_enabled,
        searxng_bind_host=searxng_bind_host,
        searxng_port=searxng_port,
        searxng_base_url=searxng_base_url,
        searxng_engines=searxng_engines,
        web_allow_fake_ip_dns=_env_bool(merged, "CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS", False),
        operations_env={
            name: merged[name].strip()
            for name in (
                "CLOUDHELM_HUB_MONITOR_CONFIGURED",
                "CLOUDHELM_GIT_PROXY",
                "CLOUDHELM_GIT_NO_PROXY",
                "CLOUDHELM_TARGET_BUILD_REQUIRED",
                "CLOUDHELM_BUILD_ARTIFACT_DESTINATION",
                "CLOUDHELM_ENGINE_BIN_DIR",
                "CLOUDHELM_BUILDKIT_APPARMOR_PROFILE",
                "CLOUDHELM_DOCKER_REGISTRY_MIRRORS",
                "CLOUDHELM_PREVIEW_DESCRIPTOR",
                "CLOUDHELM_PREVIEW_TEST_INPUTS_FILE",
            )
            if name in merged and merged[name].strip()
        },
        integration_env={
            name: merged[name].strip()
            for name in (
                "CLOUDHELM_ACTIONS_PROJECT_ID",
                "CLOUDHELM_ACTIONS_REPOSITORY",
                "CLOUDHELM_ACTIONS_WORKFLOW_ID",
                "CLOUDHELM_ACTIONS_COMMIT",
                "CLOUDHELM_ACTIONS_READ_TOKEN_FILE",
                "CLOUDHELM_ACTIONS_ALLOW_DISPATCH",
                "CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE",
            )
            if name in merged
        },
        worker_shutdown_grace=_env_int(merged, "CLOUDHELM_WORKER_SHUTDOWN_GRACE", 10, low=0, high=30),
        demo_user_id=merged.get("CLOUDHELM_DEMO_USER_ID", "demo-owner").strip() or "demo-owner",
        demo_user_name=merged.get("CLOUDHELM_DEMO_USER_NAME", "演示负责人").strip() or "演示负责人",
        demo_project_id=merged.get("CLOUDHELM_DEMO_PROJECT_ID", "demo-project").strip() or "demo-project",
        demo_project_name=merged.get("CLOUDHELM_DEMO_PROJECT_NAME", "CloudHelm 演示项目").strip() or "CloudHelm 演示项目",
        demo_session_lifetime=_env_int(merged, "CLOUDHELM_DEMO_SESSION_LIFETIME", 28800, low=60, high=2592000),
        demo_session_export_dir=export_dir,
        runtime_uid=runtime_uid(),
        runtime_gid=runtime_gid(),
    )


def materialize_secrets(cfg: StackConfig) -> dict[str, Path]:
    """幂等创建 Linux 0700 私有目录和 0600 凭据、加密主密钥及 compose.env。"""
    for directory in (
        cfg.state_dir,
        cfg.state_dir / "instances",
        cfg.instance_dir,
        cfg.secrets_dir,
        cfg.tls_dir,
        cfg.run_dir,
        cfg.log_dir,
        cfg.artifact_dir,
    ):
        ensure_private_dir(directory)

    bootstrap_path = cfg.secrets_dir / "bootstrap_password"
    write_private_file(bootstrap_path, secrets.token_urlsafe(32), overwrite=False)

    master_key_path = cfg.secrets_dir / "model_secret_key"
    write_private_file(master_key_path, secrets.token_urlsafe(48), overwrite=False)

    delivery_key_path = cfg.secrets_dir / "delivery_secret_key"
    write_private_file(delivery_key_path, secrets.token_urlsafe(48), overwrite=False)

    notification_key_path = cfg.secrets_dir / "notification_secret_key"
    write_private_file(notification_key_path, secrets.token_urlsafe(48), overwrite=False)

    searxng_secret_path = cfg.secrets_dir / "searxng_secret"
    write_private_file(searxng_secret_path, secrets.token_hex(32), overwrite=False)
    searxng_secret = searxng_secret_path.read_text(encoding="utf-8").strip()

    role_files: dict[str, Path] = {}
    for role, username in ROLE_NAMES.items():
        url_path = cfg.secrets_dir / f"{role}_database_url"
        if not url_path.exists():
            url = URL.create(
                "postgresql+psycopg", username=username, password=secrets.token_urlsafe(32),
                host="127.0.0.1", port=cfg.pg_port, database="cloudhelm",
            )
            write_private_file(url_path, url.render_as_string(hide_password=False), overwrite=False)
        else:
            from sqlalchemy.engine import make_url

            existing = make_url(url_path.read_text(encoding="utf-8").strip())
            if existing.port != cfg.pg_port:
                updated = existing.set(port=cfg.pg_port)
                write_private_file(url_path, updated.render_as_string(hide_password=False), overwrite=True)
        role_files[role] = url_path

    compose_env = cfg.instance_dir / "compose.env"
    write_private_file(
        compose_env,
        (
            f"CLOUDHELM_PG_BIND_HOST={cfg.pg_bind_host}\n"
            f"CLOUDHELM_PG_PORT={cfg.pg_port}\n"
            f"CLOUDHELM_RUNTIME_SECRETS_DIR={cfg.secrets_dir}\n"
            f"CLOUDHELM_SEARXNG_BIND_HOST={cfg.searxng_bind_host}\n"
            f"CLOUDHELM_SEARXNG_PORT={cfg.searxng_port}\n"
            f"CLOUDHELM_SEARXNG_SECRET={searxng_secret}\n"
        ),
        overwrite=True,
    )
    return {
        "bootstrap_password": bootstrap_path,
        "model_secret_key": master_key_path,
        "delivery_secret_key": delivery_key_path,
        "notification_secret_key": notification_key_path,
        "searxng_secret": searxng_secret_path,
        "compose_env": compose_env,
        **{f"{role}_url": path for role, path in role_files.items()},
    }


def _san_entries(hosts: tuple[str, ...], host_ip: str | None) -> tuple[str, ...]:
    items: list[str] = ["IP:127.0.0.1", "DNS:localhost"]
    candidates = [*([host_ip] if host_ip else []), *hosts]
    for raw in candidates:
        try:
            ipaddress.ip_address(raw)
            entry = f"IP:{raw}"
        except ValueError:
            entry = f"DNS:{raw}"
        if entry not in items:
            items.append(entry)
    return tuple(items)


def _require_openssl() -> str:
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("本机未找到 openssl，请先安装 openssl 后再生成 TLS 证书。")
    return openssl


def _ensure_instance_ca(cfg: StackConfig, openssl: str) -> tuple[Path, Path]:
    for directory in (cfg.state_dir, cfg.state_dir / "instances", cfg.instance_dir, cfg.tls_dir):
        ensure_private_dir(directory)
    ca_key = cfg.tls_dir / "hub-ca.key"
    ca_cert = cfg.tls_dir / "hub-ca.pem"
    if ca_key.is_file() != ca_cert.is_file():
        raise RuntimeError("本实例的 CA 证书和私钥不完整，请先找回原文件后再继续。")
    if not ca_cert.is_file():
        subprocess.run(
            [
                openssl, "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-nodes", "-days", "3650",
                "-subj", f"/CN=CloudHelm Hub CA ({cfg.instance_name})",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-keyout", str(ca_key), "-out", str(ca_cert),
            ],
            check=True, capture_output=True, text=True, timeout=20,
        )
        os.chmod(ca_key, 0o600)
        os.chmod(ca_cert, 0o644)
    return ca_cert, ca_key


def _ensure_signed_server_cert(
    cfg: StackConfig,
    *,
    openssl: str,
    ca_cert: Path,
    ca_key: Path,
    common_name: str,
    san_hosts: tuple[str, ...],
    cert_name: str,
    key_name: str,
    stamp_name: str,
) -> dict[str, object]:
    srv_key = cfg.tls_dir / key_name
    srv_cert = cfg.tls_dir / cert_name
    san_stamp = cfg.tls_dir / stamp_name

    host_ip = detect_host_ipv4()
    san_list = _san_entries(san_hosts, host_ip)
    san_value = ",".join(san_list)
    digest = hashlib.sha256(san_value.encode("utf-8")).hexdigest()

    current_stamp = san_stamp.read_text(encoding="utf-8").strip() if san_stamp.is_file() else ""
    if not (srv_key.is_file() and srv_cert.is_file()) or current_stamp != digest:
        csr = cfg.tls_dir / f"{cert_name}.csr"
        ext = cfg.tls_dir / f"{cert_name}.ext"
        ext.write_text(
            "basicConstraints=CA:FALSE\n"
            "keyUsage=digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName={san_value}\n",
            encoding="utf-8",
        )
        try:
            subprocess.run(
                [
                    openssl, "req", "-new", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-subj", f"/CN={common_name}",
                    "-keyout", str(srv_key), "-out", str(csr),
                ],
                check=True, capture_output=True, text=True, timeout=20,
            )
            subprocess.run(
                [
                    openssl, "x509", "-req", "-in", str(csr),
                    "-CA", str(ca_cert), "-CAkey", str(ca_key),
                    "-CAcreateserial", "-out", str(srv_cert),
                    "-days", "825", "-sha256", "-extfile", str(ext),
                ],
                check=True, capture_output=True, text=True, timeout=20,
            )
            os.chmod(srv_key, 0o600)
            os.chmod(srv_cert, 0o644)
            write_private_file(san_stamp, digest + "\n", overwrite=True)
        finally:
            csr.unlink(missing_ok=True)
            ext.unlink(missing_ok=True)

    return {
        "ca_cert": str(ca_cert),
        "server_cert": str(srv_cert),
        "server_key": str(srv_key),
        "san": list(san_list),
        "detected_host_ip": host_ip,
    }


def ensure_remote_tls(cfg: StackConfig) -> dict[str, object]:
    """使用实例统一 CA 签发或按 SAN 变化续签 L3 远端通道服务端证书。"""
    openssl = _require_openssl()
    ca_cert, ca_key = _ensure_instance_ca(cfg, openssl)
    return _ensure_signed_server_cert(
        cfg,
        openssl=openssl,
        ca_cert=ca_cert,
        ca_key=ca_key,
        common_name=f"cloudhelm-remote-{cfg.instance_name}",
        san_hosts=cfg.remote_tls_san_hosts,
        cert_name="remote-server.crt",
        key_name="remote-server.key",
        stamp_name="san.sha256",
    )


def ensure_hub_tls(cfg: StackConfig) -> dict[str, object]:
    """准备 Hub API HTTPS 反代证书：优先使用用户提供的正式证书，否则复用实例 CA 自动签发。"""
    if cfg.hub_tls_cert_file and cfg.hub_tls_key_file:
        cert_path = Path(cfg.hub_tls_cert_file)
        key_path = Path(cfg.hub_tls_key_file)
        if not cert_path.is_file():
            raise RuntimeError(f"指定的 Hub TLS 证书文件不存在：{cert_path}")
        if not key_path.is_file():
            raise RuntimeError(f"指定的 Hub TLS 私钥文件不存在：{key_path}")
        ca_cert = cfg.tls_dir / "hub-ca.pem"
        host_ip = detect_host_ipv4()
        return {
            "mode": "custom",
            "ca_cert": str(ca_cert) if ca_cert.is_file() else None,
            "server_cert": str(cert_path),
            "server_key": str(key_path),
            "san": list(_san_entries(cfg.hub_tls_san_hosts, host_ip)),
            "detected_host_ip": host_ip,
        }

    openssl = _require_openssl()
    ca_cert, ca_key = _ensure_instance_ca(cfg, openssl)
    issued = _ensure_signed_server_cert(
        cfg,
        openssl=openssl,
        ca_cert=ca_cert,
        ca_key=ca_key,
        common_name=f"cloudhelm-hub-{cfg.instance_name}",
        san_hosts=cfg.hub_tls_san_hosts,
        cert_name="hub-api-server.crt",
        key_name="hub-api-server.key",
        stamp_name="hub-san.sha256",
    )
    return {"mode": "instance_ca", **issued}


def _safe_nginx_value(value: str, label: str) -> str:
    if not value or _UNSAFE_NGINX_VALUE_RE.search(value):
        raise RuntimeError(f"Nginx 配置项 {label} 包含不允许的空白或控制字符。")
    return value


def render_hub_nginx_config(
    cfg: StackConfig,
    *,
    cert_path: str | Path,
    key_path: str | Path,
) -> str:
    """按模板渲染标准 Nginx HTTPS 反向代理 server 片段配置。"""
    if not HUB_NGINX_TEMPLATE.is_file():
        raise RuntimeError(f"找不到 Nginx 反向代理模板：{HUB_NGINX_TEMPLATE}")
    bind_host = _safe_nginx_value(cfg.hub_https_bind_host, "CLOUDHELM_HUB_HTTPS_BIND_HOST")
    if ":" in bind_host and not bind_host.startswith("["):
        listen_addr = f"[{bind_host}]:{cfg.hub_https_port}"
    else:
        listen_addr = f"{bind_host}:{cfg.hub_https_port}"

    replacements = {
        "{{INSTANCE_NAME}}": _safe_nginx_value(cfg.instance_name, "CLOUDHELM_INSTANCE_NAME"),
        "{{INSTANCE_SLUG}}": _safe_nginx_value(cfg.instance_slug, "instance_slug"),
        "{{LISTEN_ADDR}}": listen_addr,
        "{{TLS_CERT_PATH}}": _safe_nginx_value(str(cert_path), "TLS_CERT_PATH"),
        "{{TLS_KEY_PATH}}": _safe_nginx_value(str(key_path), "TLS_KEY_PATH"),
        "{{UPSTREAM_TARGET}}": _safe_nginx_value(cfg.api_upstream_target, "UPSTREAM_TARGET"),
    }
    rendered = HUB_NGINX_TEMPLATE.read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    if "{{" in rendered or "}}" in rendered:
        raise RuntimeError("Nginx 模板存在未替换的占位符，请检查模板定义。")
    return rendered


def render_hub_nginx_main_config(cfg: StackConfig, *, site_conf_path: Path) -> str:
    """渲染独立运行的实例级 Nginx 主配置，避免改动宿主机 /etc/nginx。"""
    pid_path = _safe_nginx_value(str(cfg.run_dir / "hub-nginx.pid"), "pid")
    error_log = _safe_nginx_value(str(cfg.log_dir / "hub-nginx-error.log"), "error_log")
    access_log = _safe_nginx_value(str(cfg.log_dir / "hub-nginx-access.log"), "access_log")
    tmp_root = _safe_nginx_value(str(cfg.nginx_dir / "tmp"), "tmp_root")
    site_path = _safe_nginx_value(str(site_conf_path), "site_conf_path")
    return (
        "# CloudHelm 实例独立 Nginx 主配置（自动生成，不修改系统 /etc/nginx）\n"
        "worker_processes auto;\n"
        "daemon on;\n"
        f"pid {pid_path};\n"
        f"error_log {error_log} warn;\n"
        "\n"
        "events {\n"
        "    worker_connections 1024;\n"
        "}\n"
        "\n"
        "http {\n"
        "    server_tokens off;\n"
        "    default_type application/octet-stream;\n"
        "    sendfile on;\n"
        "    keepalive_timeout 65;\n"
        f"    access_log {access_log};\n"
        f"    client_body_temp_path {tmp_root}/client_body;\n"
        f"    proxy_temp_path {tmp_root}/proxy;\n"
        f"    fastcgi_temp_path {tmp_root}/fastcgi;\n"
        f"    uwsgi_temp_path {tmp_root}/uwsgi;\n"
        f"    scgi_temp_path {tmp_root}/scgi;\n"
        "\n"
        f"    include {site_path};\n"
        "}\n"
    )


def write_hub_nginx_configs(
    cfg: StackConfig,
    *,
    cert_path: str | Path,
    key_path: str | Path,
    output_path: Path | None = None,
) -> tuple[Path, Path]:
    """将渲染后的反代片段与独立运行主配置写入实例私有目录（或指定路径）。"""
    for directory in (
        cfg.state_dir,
        cfg.state_dir / "instances",
        cfg.instance_dir,
        cfg.run_dir,
        cfg.log_dir,
        cfg.nginx_dir,
        cfg.nginx_dir / "tmp",
    ):
        ensure_private_dir(directory)
    for sub in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"):
        ensure_private_dir(cfg.nginx_dir / "tmp" / sub)

    site_content = render_hub_nginx_config(cfg, cert_path=cert_path, key_path=key_path)
    site_path = output_path or (cfg.nginx_dir / "cloudhelm-hub.conf")
    site_path.parent.mkdir(parents=True, exist_ok=True)
    write_private_file(site_path, site_content, overwrite=True)

    main_path = cfg.nginx_dir / "nginx.conf"
    main_content = render_hub_nginx_main_config(cfg, site_conf_path=site_path)
    write_private_file(main_path, main_content, overwrite=True)
    return site_path, main_path


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.is_file():
            content = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = content.rfind(")")
            if rparen != -1 and len(content) > rparen + 2 and content[rparen + 2] == "Z":
                return False
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def read_pid(path: Path) -> int | None:
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    return int(raw) if raw.isdigit() else None


def wait_http_health(
    url: str,
    *,
    timeout: float = 25.0,
    ca_file: str | None = None,
    expected_statuses: set[int] | None = None,
) -> bool:
    accepted = expected_statuses or {200}
    ctx = ssl.create_default_context(cafile=ca_file) if (url.startswith("https://") and ca_file) else None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=2, context=ctx) as resp:
                if resp.status in accepted:
                    return True
        except urllib.error.HTTPError as exc:
            if exc.code in accepted:
                return True
        except OSError:
            pass
        time.sleep(0.3)
    return False


def socket_reachable(path: str) -> bool:
    if not Path(path).is_socket():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1.0)
            probe.connect(path)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def tcp_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0
