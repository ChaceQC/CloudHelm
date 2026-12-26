"""Filesystem, .env parsing, private credential materialization, TLS and health helpers."""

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

ROOT = Path(__file__).resolve().parents[2]
_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")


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
    remote_bind_host: str
    remote_port: int
    remote_tls_san_hosts: tuple[str, ...]
    engineering_registry_file: str | None
    resource_host_config: str | None
    resource_control_socket: str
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
    def api_base_url(self) -> str:
        if self.api_uds:
            return f"unix://{self.api_uds}"
        return f"http://127.0.0.1:{self.api_port}"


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
        raise RuntimeError(f"linux_native_path_required:{path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"private_directory_permissions_invalid:{path}")
    return path


def write_private_file(path: Path, content: str, *, overwrite: bool = False) -> bool:
    """Create or update a 0600 file atomically; returns True if written."""
    if path.exists() and not overwrite:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError(f"private_file_ownership_invalid:{path}")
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
    """Detect current primary Linux/WSL eth0 IPv4 address without external traffic."""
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
        raise RuntimeError(f"invalid_integer_env:{key}")
    val = int(raw)
    if not low <= val <= high:
        raise RuntimeError(f"out_of_range_env:{key}")
    return val


def load_stack_config(
    *, env_file: Path | None = None, profile_override: str | None = None, instance_override: str | None = None,
    restore_demo: bool = False, starting: bool = False,
) -> StackConfig:
    if restore_demo:
        if env_file or instance_override not in {None, "demo-full"} or profile_override == "L1":
            raise RuntimeError("恢复仅适用于原 demo-full 实例，支持 L2、L3，不能指定环境文件。")
        if os.getuid() == 0:
            raise RuntimeError("请使用原演示账户运行，挂载和启动资源服务时会单独调用 sudo。")
        root = Path.home() / ".local/state/cloudhelm"
        inst = root / "instances/demo-full"
        compose = parse_env_file(inst / "compose.env")
        if (compose.get("CLOUDHELM_RUNTIME_SECRETS_DIR") != str(inst / "secrets")
                or compose.get("CLOUDHELM_PG_BIND_HOST") != "127.0.0.1"
                or not compose.get("CLOUDHELM_PG_PORT", "").strip()):
            raise RuntimeError("找不到原 demo-full 的 compose.env，或其中的目录和监听地址与原实例不符。")
        # 创建演示时只有数据库端口写进了 compose.env。其余值沿用当时的启动参数。
        merged = {
            "CLOUDHELM_INSTANCE_NAME": "demo-full", "CLOUDHELM_PROFILE": "L2",
            "CLOUDHELM_STATE_ROOT": str(root), "CLOUDHELM_RUNTIME_UID": str(os.getuid()),
            "CLOUDHELM_RUNTIME_GID": str(os.getgid()), "CLOUDHELM_PG_PORT": compose["CLOUDHELM_PG_PORT"],
            "CLOUDHELM_API_PORT": "19082", "CLOUDHELM_REMOTE_PORT": "19443",
            "CLOUDHELM_ENGINEERING_REGISTRY_FILE": str(inst / "engineering.json"),
            "CLOUDHELM_RESOURCE_HOST_CONFIG": str(inst / "host.json"),
            "CLOUDHELM_RESOURCE_CONTROL_SOCKET": "/run/cloudhelm-demo-full-resource.sock",
            "CLOUDHELM_DEMO_PROJECT_NAME": "CloudHelm 完整流程演示",
        }
    else:
        if env_file is not None and not env_file.is_file():
            raise RuntimeError("指定的环境文件不存在。")
        merged = parse_env_file(env_file or (ROOT / ".env"))
        merged.update((key, val) for key, val in os.environ.items() if key.startswith("CLOUDHELM_"))

    # Propagate path/UID overrides before resolving state_root()
    for path_key in ("CLOUDHELM_STATE_ROOT", "CLOUDHELM_RUNTIME_UID", "CLOUDHELM_RUNTIME_GID",
                     "CLOUDHELM_RESOURCE_CONTROL_SOCKET"):
        if merged.get(path_key, "").strip():
            os.environ[path_key] = merged[path_key].strip()

    instance = (instance_override or merged.get("CLOUDHELM_INSTANCE_NAME") or "default").strip()
    if not _INSTANCE_RE.fullmatch(instance):
        raise RuntimeError("invalid_instance_name")
    profile = (profile_override or merged.get("CLOUDHELM_PROFILE") or "L1").strip().upper()
    if profile not in {"L1", "L2", "L3"}:
        raise RuntimeError("invalid_profile")

    s_root = state_root()
    if _is_windows_mount(s_root):
        raise RuntimeError("state_root_must_be_linux_native")
    inst_dir = s_root / "instances" / instance
    san_raw = merged.get("CLOUDHELM_REMOTE_TLS_SAN_HOSTS", "")
    san_hosts = tuple(item.strip() for item in san_raw.split(",") if item.strip())
    artifact_raw = merged.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT", "").strip()
    artifact_dir = Path(artifact_raw) if artifact_raw else inst_dir / "artifacts"
    api_uds = merged.get("CLOUDHELM_API_UDS", "").strip() or None
    eng_reg = merged.get("CLOUDHELM_ENGINEERING_REGISTRY_FILE", "").strip() or None
    if starting and profile == "L3" and eng_reg and not artifact_raw:
        engineering = runner("engineering_registry")
        registry = engineering.EngineeringRegistry(engineering.load_registration(eng_reg))
        with registry.admit(0) as storage:
            artifact_dir = storage.archive_root / "artifacts"
    res_cfg = merged.get("CLOUDHELM_RESOURCE_HOST_CONFIG", "").strip() or None
    export_dir = merged.get("CLOUDHELM_DEMO_SESSION_EXPORT_DIR", "").strip() or None
    integrations = os.environ if restore_demo else merged
    searxng_enabled = merged.get("CLOUDHELM_SEARXNG_ENABLED", "0").strip() == "1"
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
        remote_bind_host=merged.get("CLOUDHELM_REMOTE_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0",
        remote_port=_env_int(merged, "CLOUDHELM_REMOTE_PORT", 19443, low=1024, high=65535),
        remote_tls_san_hosts=san_hosts,
        engineering_registry_file=eng_reg,
        resource_host_config=res_cfg,
        resource_control_socket=resource_control_socket(),
        allow_private_model_endpoints=merged.get("CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS", "0").strip() == "1",
        searxng_enabled=searxng_enabled,
        searxng_bind_host=searxng_bind_host,
        searxng_port=searxng_port,
        searxng_base_url=searxng_base_url,
        searxng_engines=searxng_engines,
        web_allow_fake_ip_dns=merged.get("CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS", "0").strip() == "1",
        operations_env={name: merged[name].strip() for name in (
            "CLOUDHELM_HUB_MONITOR_CONFIGURED",
            "CLOUDHELM_GIT_PROXY",
            "CLOUDHELM_GIT_NO_PROXY",
            "CLOUDHELM_TARGET_BUILD_REQUIRED",
            "CLOUDHELM_BUILD_ARTIFACT_DESTINATION",
            "CLOUDHELM_ENGINE_BIN_DIR",
        ) if name in merged and merged[name].strip()},
        integration_env={name: integrations[name].strip() for name in (
            "CLOUDHELM_ACTIONS_PROJECT_ID", "CLOUDHELM_ACTIONS_REPOSITORY",
            "CLOUDHELM_ACTIONS_WORKFLOW_ID", "CLOUDHELM_ACTIONS_COMMIT", "CLOUDHELM_ACTIONS_READ_TOKEN_FILE",
            "CLOUDHELM_ACTIONS_ALLOW_DISPATCH", "CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE",
        ) if name in integrations},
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
    """Idempotently create Linux 0700 dirs and 0600 credential / key / compose.env files."""
    if cfg.compose_project == "cloudhelm-rt-demo-full":
        raise RuntimeError("请使用 restore 检查原 demo-full 实例，避免改写数据库连接和演示配置。")
    for directory in (cfg.state_dir, cfg.state_dir / "instances", cfg.instance_dir,
                      cfg.secrets_dir, cfg.tls_dir, cfg.run_dir, cfg.log_dir, cfg.artifact_dir):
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
            # Keep existing password intact; update port if .env changed port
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


def _san_entries(cfg: StackConfig, host_ip: str | None) -> tuple[str, ...]:
    items: list[str] = ["IP:127.0.0.1", "DNS:localhost"]
    candidates = [*( [host_ip] if host_ip else [] ), *cfg.remote_tls_san_hosts]
    for raw in candidates:
        try:
            ipaddress.ip_address(raw)
            entry = f"IP:{raw}"
        except ValueError:
            entry = f"DNS:{raw}"
        if entry not in items:
            items.append(entry)
    return tuple(items)


def ensure_remote_tls(cfg: StackConfig) -> dict[str, object]:
    """Generate/refresh self-signed CA + server cert with dynamic SANs (keeping CA stable)."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("openssl_binary_required_for_l3_tls")

    ca_key = cfg.tls_dir / "hub-ca.key"
    ca_cert = cfg.tls_dir / "hub-ca.pem"
    srv_key = cfg.tls_dir / "remote-server.key"
    srv_cert = cfg.tls_dir / "remote-server.crt"
    san_stamp = cfg.tls_dir / "san.sha256"

    host_ip = detect_host_ipv4()
    san_list = _san_entries(cfg, host_ip)
    san_value = ",".join(san_list)
    digest = hashlib.sha256(san_value.encode("utf-8")).hexdigest()

    if ca_key.is_file() != ca_cert.is_file():
        raise RuntimeError("本实例的 CA 文件不完整，请先找回原文件。")
    if not ca_cert.is_file():
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-nodes", "-days", "3650", "-subj", f"/CN=CloudHelm Hub CA ({cfg.instance_name})",
             "-keyout", str(ca_key), "-out", str(ca_cert)],
            check=True, capture_output=True, text=True, timeout=20,
        )
        os.chmod(ca_key, 0o600)
        os.chmod(ca_cert, 0o644)

    current_stamp = san_stamp.read_text(encoding="utf-8").strip() if san_stamp.is_file() else ""
    if not (srv_key.is_file() and srv_cert.is_file()) or current_stamp != digest:
        csr = cfg.tls_dir / "remote-server.csr"
        ext = cfg.tls_dir / "remote-server.ext"
        ext.write_text(
            "basicConstraints=CA:FALSE\n"
            "keyUsage=digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName={san_value}\n",
            encoding="utf-8",
        )
        try:
            subprocess.run(
                [openssl, "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                 "-nodes", "-subj", f"/CN=cloudhelm-remote-{cfg.instance_name}",
                 "-keyout", str(srv_key), "-out", str(csr)],
                check=True, capture_output=True, text=True, timeout=20,
            )
            subprocess.run(
                [openssl, "x509", "-req", "-in", str(csr), "-CA", str(ca_cert), "-CAkey", str(ca_key),
                 "-CAcreateserial", "-out", str(srv_cert), "-days", "825", "-sha256",
                 "-extfile", str(ext)],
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


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        # Exclude zombie processes on Linux
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.is_file():
            content = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = content.rfind(")")
            if rparen != -1 and len(content) > rparen + 2 and content[rparen + 2] == "Z":
                return False
        return True
    except OSError:
        return False


def read_pid(path: Path) -> int | None:
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    return int(raw) if raw.isdigit() else None


def wait_http_health(url: str, *, timeout: float = 25.0, ca_file: str | None = None,
                     expected_statuses: set[int] | None = None) -> bool:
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
    except OSError:
        return False


def tcp_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0
