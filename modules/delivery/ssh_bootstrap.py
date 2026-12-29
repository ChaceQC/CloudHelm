"""Controlled one-shot SSH Remote Agent bootstrap and post-restart executor reconciliation."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select

from database.readiness import assert_schema_ready
from database.request_trace import record_affected
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_tables import delivery_targets
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_packager import build_remote_agent_bundle
from modules.delivery.ssh_probe import INSTALL_TOOLS, probe_installation, resolve_linux_platform
from modules.delivery.ssh_transport import SshSession, probe_host_key
from modules.delivery.ssh_tunnel import ReconnectTunnelRequest, RemoteTunnelView, TunnelLogin, inspect_tunnel
from modules.delivery.target_facts import (
    ExecutorReconcileSelection, ExecutorStartup, begin_target_executor_reconciliation,
    collect_target_registration, complete_target_executor_reconciliation, register_target,
    replay_target_executor_reconciliation,
)
from modules.execution.registry import register_pool_in_uow
from modules.identity.actors import AuthenticatedActor
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.execution.protocol import PoolRegistration
from packages.contracts.execution.resources import HostResourcePool, ResourceVector, vector_max
from packages.contracts.nodes.remote_bootstrap import (
    RemoteBootstrapRequest,
    RemoteBootstrapResult,
    RemoteBootstrapStepStatus,
    RemoteReconcileExecutorRequest,
    RemoteReconcileExecutorResult,
    SshProbeRequest,
    SshProbeResult,
)


def _clamp_pool_slots(vector: ResourceVector) -> ResourceVector:
    if vector.heavy_slots <= 1 and vector.preview_slots <= 1:
        return vector
    return vector.model_copy(update={
        "heavy_slots": min(vector.heavy_slots, 1),
        "preview_slots": min(vector.preview_slots, 1),
    })


def _resolve_host_capacity(observed: dict, agent_capacity: ResourceVector) -> tuple[ResourceVector, bool]:
    raw = observed.get("host_capacity")
    if not isinstance(raw, dict):
        return _clamp_pool_slots(agent_capacity), False
    parsed = ResourceVector.model_validate(raw)
    return _clamp_pool_slots(vector_max(parsed, agent_capacity)), True


def _target_slug(target_id: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", target_id.lower()).strip("-")[:24] or "target"
    suffix = hashlib.sha256(target_id.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}-{suffix}"


def _hub_ca_pem(request: SshProbeRequest | RemoteBootstrapRequest) -> str:
    pem = (request.hub_ca_pem or "").strip()
    if not pem and (path := os.environ.get("CLOUDHELM_REMOTE_CA_FILE")):
        try:
            pem = Path(path).read_text(encoding="utf-8")
        except OSError:
            return ""
    return pem if "BEGIN CERTIFICATE" in pem and "PRIVATE KEY" not in pem else ""


class _PhysicalSshTargetProducer:
    """Trusted composition-root producer fed exclusively from verified physical SSH facts."""

    def __init__(self, registration: TargetRegistration) -> None:
        self._registration = registration

    def read_registration(self) -> TargetRegistration:
        return self._registration

    def read_observation(self, binding):
        raise NotImplementedError


def _render_remote_install_script(payload_b64: str) -> str:
    # Self-contained idempotent root script that provisions bounded mount, systemd cgroup v2 slice,
    # dedicated dockerd, minimal venv, 0600 credentials, ledger init and systemd agent service.
    return f"""set -euo pipefail
{INSTALL_TOOLS}
"$py" -B -I - "$dockerd" <<'PYINSTALL'
import base64, json, os, pathlib, pwd, secrets, shutil, subprocess, sys, tarfile, time

cfg = json.loads(base64.b64decode("{payload_b64}").decode("utf-8"))
slug = cfg["slug"]
base_dir = pathlib.Path("/var/lib/cloudhelm-remote") / slug
opt_dir = pathlib.Path("/opt/cloudhelm-remote") / slug
etc_dir = pathlib.Path("/etc/cloudhelm-remote") / slug
run_dir = pathlib.Path("/run/cloudhelm-remote") / slug
for d in (base_dir, opt_dir, etc_dir, run_dir):
    d.mkdir(parents=True, exist_ok=True)
os.chmod(etc_dir, 0o700)

steps = []
def run_cmd(cmd, **kw):
    res = subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    if res.returncode != 0:
        raise RuntimeError(f"cmd_failed:{{cmd[0]}}:{{(res.stderr or res.stdout)[-240:]}}")
    return res

# 1. Bounded storage mount
disk_bytes = int(cfg["resources"]["disk_bytes"])
disk_img = None
created_loop_disk = False
if cfg["storage_mode"] == "loopback_ext4":
    mount_root = base_dir / "mnt"
    mount_root.mkdir(parents=True, exist_ok=True)
    disk_img = base_dir / "disk.img"
    if not disk_img.exists():
        # Allocate exact bounded ext4 image (<= disk_bytes)
        with disk_img.open("wb") as fh:
            fh.truncate(disk_bytes)
        os.chmod(disk_img, 0o600)
        run_cmd(["/usr/sbin/mkfs.ext4", "-q", "-F", "-m", "0", str(disk_img)])
        created_loop_disk = True
    escaped_mount = subprocess.check_output(["systemd-escape", "-p", "--suffix=mount", str(mount_root)], text=True).strip()
    mount_unit = pathlib.Path("/etc/systemd/system") / escaped_mount
    mount_unit.write_text(
        f"[Unit]\\nDescription=CloudHelm Remote Bounded Storage ({{slug}})\\n\\n"
        f"[Mount]\\nWhat={{disk_img}}\\nWhere={{mount_root}}\\nType=ext4\\nOptions=loop,nodev,nosuid\\n\\n"
        f"[Install]\\nWantedBy=multi-user.target\\n",
        encoding="utf-8",
    )
    run_cmd(["systemctl", "daemon-reload"])
    run_cmd(["systemctl", "enable", "--now", escaped_mount])
    steps.append({{"step": "bounded_storage", "status": "ok", "detail": f"mounted:{{mount_root}}"}})
else:
    mount_root = pathlib.Path(cfg["existing_mount_root"]).resolve(strict=True)
    if not mount_root.is_mount():
        raise RuntimeError("existing_mount_root_not_mounted")
    st = os.statvfs(mount_root)
    if st.f_blocks * st.f_frsize > disk_bytes:
        raise RuntimeError("existing_mount_exceeds_disk_budget")
    steps.append({{"step": "bounded_storage", "status": "ok", "detail": f"verified:{{mount_root}}"}})

docker_data_root = mount_root / "docker"
state_dir = mount_root / "state"
docker_data_root.mkdir(parents=True, exist_ok=True)
state_dir.mkdir(parents=True, exist_ok=True)
os.chmod(state_dir, 0o700)

# 2. Systemd cgroup v2 slice with strict non-max CPU / Memory / PIDs limits
slice_unit = f"cloudhelm-remote-{{slug}}.slice"
cpu_millicores = int(cfg["resources"]["cpu_millicores"])
mem_max = int(cfg["resources"]["memory_mib"]) * 1024 * 1024
pids_max = int(cfg["resources"]["pids"])
cpu_pct, cpu_tenths = divmod(cpu_millicores, 10)
(pathlib.Path("/etc/systemd/system") / slice_unit).write_text(
    f"[Unit]\\nDescription=CloudHelm Remote Resource Slice ({{slug}})\\n\\n"
    f"[Slice]\\nCPUAccounting=yes\\nCPUQuota={{cpu_pct}}.{{cpu_tenths}}%\\n"
    f"MemoryAccounting=yes\\nMemoryMax={{mem_max}}\\n"
    f"TasksAccounting=yes\\nTasksMax={{pids_max}}\\n",
    encoding="utf-8",
)

# 3. Dedicated dockerd running inside the same slice with data-root inside bounded mount
docker_unit = f"cloudhelm-remote-docker-{{slug}}.service"
docker_sock = run_dir / "docker.sock"
docker_pid = run_dir / "dockerd.pid"
docker_exec_root = run_dir / "docker-exec"
docker_exec_root.mkdir(parents=True, exist_ok=True)
(pathlib.Path("/etc/systemd/system") / docker_unit).write_text(
    f"[Unit]\\nDescription=CloudHelm Dedicated Docker Daemon ({{slug}})\\nAfter=network-online.target\\n"
    f"RequiresMountsFor={{mount_root}}\\nAssertPathIsMountPoint={{mount_root}}\\n\\n"
    f"[Service]\\nType=notify\\nSlice={{slice_unit}}\\nRuntimeDirectory=cloudhelm-remote/{{slug}}\\n"
    f"ExecStart={{sys.argv[1]}} --host=unix://{{docker_sock}} --pidfile={{docker_pid}} "
    f"--data-root={{docker_data_root}} --exec-root={{docker_exec_root}} "
    f"--exec-opt=native.cgroupdriver=systemd --cgroup-parent={{slice_unit}} --bridge=none\\n"
    f"Restart=always\\nRestartSec=3\\n\\n"
    f"[Install]\\nWantedBy=multi-user.target\\n",
    encoding="utf-8",
)
run_cmd(["systemctl", "daemon-reload"])
run_cmd(["systemctl", "start", slice_unit])
control_group = pathlib.PurePosixPath(run_cmd(
    ["systemctl", "show", "--property=ControlGroup", "--value", slice_unit],
).stdout.strip())
if control_group.root != "/" or control_group.name != slice_unit or ".." in control_group.parts:
    raise RuntimeError("remote_slice_control_group_invalid")
rel_group = control_group.relative_to("/")
cgroup_path = pathlib.Path("/sys/fs/cgroup") / rel_group
v2_ok = (cgroup_path / "cgroup.controllers").is_file()
v1_ok = all(
    (pathlib.Path("/sys/fs/cgroup") / ctrl / rel_group).is_dir()
    for ctrl in ("cpu", "memory", "pids")
)
if not (v2_ok or v1_ok):
    raise RuntimeError("remote_slice_cgroup_unavailable")
steps.append({{"step": "systemd_slice", "status": "ok", "detail": slice_unit}})

run_cmd(["systemctl", "enable", "--now", docker_unit])
for _ in range(40):
    if docker_sock.is_socket() and docker_pid.is_file():
        break
    time.sleep(0.5)
if not (docker_sock.is_socket() and docker_pid.is_file()):
    raise RuntimeError("dedicated_dockerd_not_ready")
info_out = subprocess.check_output(["docker", "--host", f"unix://{{docker_sock}}", "info", "--format", "{{{{json .}}}}"], text=True)
docker_info = json.loads(info_out)
docker_identity_kind = "oci_manifest" if "containerd" in str(docker_info.get("DriverStatus", "")).lower() else "oci_config"
steps.append({{"step": "dedicated_dockerd", "status": "ok", "detail": f"{{docker_unit}} ({{docker_identity_kind}})"}})

# 4. Unpack bundle and prepare isolated venv
bundle_src = pathlib.Path(cfg["remote_bundle_path"])
app_dir = opt_dir / "app"
if app_dir.exists():
    shutil.rmtree(app_dir)
app_dir.mkdir(parents=True, exist_ok=True)
with tarfile.open(bundle_src, "r:gz") as tar:
    tar.extractall(app_dir)
bundle_src.unlink(missing_ok=True)

venv_dir = opt_dir / "venv"
venv_py = venv_dir / "bin" / "python"
req_file = app_dir / "requirements-remote.txt"
if cfg["use_uv"]:
    if not venv_py.exists():
        run_cmd(["uv", "venv", "--python", sys.executable, str(venv_dir)])
    run_cmd(["uv", "pip", "install", "--python", str(venv_py), "-r", str(req_file)])
else:
    if not venv_py.exists():
        run_cmd([sys.executable, "-m", "venv", str(venv_dir)])
    run_cmd([str(venv_dir / "bin" / "pip"), "install", "--disable-pip-version-check", "-q", "-r", str(req_file)])
steps.append({{"step": "agent_runtime_env", "status": "ok", "detail": str(venv_py)}})

# 5. Write 0600 credentials, CA, secret files and remote.json
def write_0600(path, content):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\\n") as fh:
        fh.write(content)

ca_file = etc_dir / "hub-ca.pem"
write_0600(ca_file, cfg["hub_ca_pem"])
token_file = etc_dir / "remote-token"
write_0600(token_file, cfg["remote_token"])

sys.path.insert(0, str(app_dir))
from modules.platform_paths import observed_host_id
physical_host_id = observed_host_id()
registration_template = {{
    "target_id": cfg["target_id"],
    "installation_id": cfg["installation_id"],
    "physical_host_id": physical_host_id,
    "executor_instance": "remote-bootstrap-placeholder",
    "generation": 1,
    "platform": cfg["platform"],
    "docker_identity_kind": docker_identity_kind,
    "supported_steps": cfg["supported_steps"],
    "capacity": cfg["resources"],
}}
remote_cfg = {{
    "hub_url": cfg["hub_url"],
    "token_file": str(token_file),
    "ca_file": str(ca_file),
    "state_directory": str(state_dir),
    "docker_socket": str(docker_sock),
    "resources": {{
        "mount_root": str(mount_root),
        "cgroup_path": str(cgroup_path),
        "cgroup_parent": slice_unit,
        "daemon_pid_file": str(docker_pid),
        "closeout_docker_root": str(docker_data_root),
        "closeout_daemon_unit": docker_unit,
    }},
    "registration": registration_template,
}}
config_file = etc_dir / "remote.json"
write_0600(config_file, json.dumps(remote_cfg, indent=2) + "\\n")
steps.append({{"step": "credentials_and_config", "status": "ok", "detail": str(config_file)}})

# Optional: configure restricted authorized_keys entry for reverse tunnel
if cfg.get("tunnel_authorized_key"):
    ssh_user = pwd.getpwnam(cfg["ssh_username"])
    auth_dir = pathlib.Path(ssh_user.pw_dir) / ".ssh"
    if not auth_dir.exists():
        auth_dir.mkdir(mode=0o700)
        os.chown(auth_dir, ssh_user.pw_uid, ssh_user.pw_gid)
    auth_keys = auth_dir / "authorized_keys"
    first_key = not auth_keys.exists()
    marker = f"cloudhelm-tunnel-{{slug}}"
    existing_lines = [] if first_key else auth_keys.read_text(encoding="utf-8").splitlines()
    filtered = [ln for ln in existing_lines if marker not in ln]
    if cfg.get("tunnel_probe"):
        rport = int(cfg["reverse_tunnel_remote_port"])
        check = opt_dir / "check-tunnel.py"
        check.write_text(cfg["tunnel_probe"], encoding="utf-8")
        os.chmod(check, 0o644)
        entry = (f'restrict,port-forwarding,permitlisten="127.0.0.1:{{rport}}",permitopen="127.0.0.1:*",'
                 f'command="{{sys.executable}} -I -B {{check}}" {{cfg["tunnel_authorized_key"]}}')
        detail = f"port:{{rport}}"
    else:
        entry = (f'restrict,port-forwarding,permitopen="127.0.0.1:*",'
                 f'command="/bin/false" {{cfg["tunnel_authorized_key"]}}')
        detail = "app-forward-only"
    filtered.append(entry)
    auth_keys.write_text("\\n".join(filtered) + "\\n", encoding="utf-8")
    os.chmod(auth_keys, 0o600)
    if first_key:
        os.chown(auth_keys, ssh_user.pw_uid, ssh_user.pw_gid)
    steps.append({{"step": "reverse_tunnel_auth", "status": "ok", "detail": detail}})

# 6. Initialize ledger inside admitted slice
if not (state_dir / "ledger.sqlite3").exists():
    init_res = subprocess.run(
        ["systemd-run", "--wait", "--pipe", f"--property=Slice={{slice_unit}}",
         f"--setenv=PYTHONPATH={{app_dir}}", str(venv_py), "-B", "-m", "services.remote-agent",
         "--config", str(config_file), "--initialize-ledger", "--once"],
        capture_output=True, text=True, check=False, timeout=45,
    )
    if init_res.returncode != 0 and "waiting_enrollment" not in init_res.stdout:
        raise RuntimeError(f"ledger_init_failed:{{(init_res.stderr or init_res.stdout)[-240:]}}")
steps.append({{"step": "ledger_initialized", "status": "ok", "detail": str(state_dir / "ledger.sqlite3")}})

# 7. Install and start long-running systemd Remote Agent service inside the same slice
agent_unit = f"cloudhelm-remote-agent-{{slug}}.service"
(pathlib.Path("/etc/systemd/system") / agent_unit).write_text(
    f"[Unit]\\nDescription=CloudHelm Remote Agent ({{slug}})\\nAfter={{docker_unit}}\\nRequires={{docker_unit}}\\n\\n"
    f"[Service]\\nSlice={{slice_unit}}\\nWorkingDirectory={{app_dir}}\\nEnvironment=PYTHONPATH={{app_dir}}\\n"
    f"ExecStart={{venv_py}} -B -m services.remote-agent --config {{config_file}}\\n"
    f"Restart=always\\nRestartSec=5\\n\\n"
    f"[Install]\\nWantedBy=multi-user.target\\n",
    encoding="utf-8",
)
run_cmd(["systemctl", "daemon-reload"])
run_cmd(["systemctl", "restart", agent_unit])
run_cmd(["systemctl", "enable", agent_unit])

# 8. Capture actual physical executor_instance emitted by the running service
executor_instance = None
invocation = run_cmd(["systemctl", "show", "-p", "InvocationID", "--value", agent_unit]).stdout.strip()
for _ in range(30):
    logs = subprocess.check_output(
        ["journalctl", f"_SYSTEMD_INVOCATION_ID={{invocation}}", "-n", "30", "--no-pager", "-o", "cat"],
        text=True, errors="replace",
    )
    for line in reversed(logs.splitlines()):
        line = line.strip()
        if line.startswith("{{") and "executor_instance" in line:
            try:
                parsed = json.loads(line)
                if (parsed.get("kind") == "remote_executor_started" and parsed.get("executor_instance")
                        and all(parsed.get(k) == registration_template[k]
                                for k in ("physical_host_id", "target_id", "installation_id", "generation"))):
                    executor_instance = parsed["executor_instance"]
                    break
            except ValueError:
                pass
    if executor_instance:
        break
    time.sleep(0.5)
if not executor_instance:
    raise RuntimeError("remote_agent_executor_instance_not_observed")
steps.append({{"step": "agent_service_running", "status": "ok", "detail": f"{{agent_unit}} ({{executor_instance}})"}})

# 9. Collect physical host allocatable hardware capacity (stdlib only)
max_qty = 9007199254740991
def clamp_qty(value):
    return max(0, min(int(value), max_qty))

req_cpu = int(cfg["resources"]["cpu_millicores"])
req_mem = int(cfg["resources"]["memory_mib"])
req_disk = int(cfg["resources"]["disk_bytes"])
req_pids = int(cfg["resources"]["pids"])

host_cpu = max(req_cpu, (os.cpu_count() or 1) * 1000)

host_mem = req_mem
try:
    for line in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2:
                total_mib = int(parts[1]) // 1024
                mem_headroom = min(2048, total_mib // 8)
                host_mem = max(req_mem, total_mib - mem_headroom)
            break
except (OSError, ValueError):
    pass

host_disk = req_disk
try:
    st_parent = os.statvfs(mount_root.parent)
    avail_disk = int(st_parent.f_bavail) * int(st_parent.f_frsize)
    if created_loop_disk and disk_img is not None and disk_img.exists():
        try:
            st_img = disk_img.stat()
            avail_disk += max(0, int(getattr(st_img, "st_blocks", 0)) * 512)
        except OSError:
            pass
    disk_headroom = min(2 * 1024**3, avail_disk // 10)
    host_disk = max(req_disk, avail_disk - disk_headroom)
except OSError:
    pass

host_pids = max(req_pids, 4096)
try:
    pid_max = int(pathlib.Path("/proc/sys/kernel/pid_max").read_text(encoding="utf-8").strip())
    if pid_max > 0:
        host_pids = max(req_pids, min(pid_max // 2, 65536))
except (OSError, ValueError):
    pass

host_capacity = {{
    "cpu_millicores": clamp_qty(host_cpu),
    "memory_mib": clamp_qty(host_mem),
    "disk_bytes": clamp_qty(host_disk),
    "pids": clamp_qty(host_pids),
    "heavy_slots": 0,
    "preview_slots": 0,
}}

print(json.dumps({{
    "physical_host_id": physical_host_id,
    "executor_instance": executor_instance,
    "docker_identity_kind": docker_identity_kind,
    "slice_unit": slice_unit,
    "docker_unit": docker_unit,
    "service_unit": agent_unit,
    "host_capacity": host_capacity,
    "steps": steps,
}}))
PYINSTALL
"""


_RECONCILE_ERRORS = {
    "remote_agent_executor_instance_not_observed", "remote_agent_service_not_running",
    "remote_executor_reconcile_agent_upgrade_required", "remote_executor_reconcile_busy",
    "remote_executor_reconcile_generation_mismatch", "remote_executor_reconcile_ledger_busy",
    "remote_executor_reconcile_service_unavailable", "remote_executor_reconcile_stop_unconfirmed",
    "remote_ledger_missing", "remote_installation_lineage_mismatch",
}


def _run_reconcile_script(session, sudo_password, slug, target_id, selection, stopped_operation_ids,
                          apply_generation=None):
    payload = {"slug": slug, "target_id": target_id,
               "stopped_operation_ids": stopped_operation_ids,
               "selection": selection.model_dump(mode="json"), "apply_generation": apply_generation}
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    source = Path(__file__).with_name("ssh_executor_switch.py").read_text(encoding="utf-8")
    script = f"set -euo pipefail\npython3 - {encoded} <<'PYREC'\n{source}\nPYREC\n"
    proc = session.run_bash(script, sudo=session.username != "root", sudo_password=sudo_password, timeout=80)
    output = proc.stdout.rstrip().splitlines()
    try:
        reply = json.loads(output[-1]) if output else None
    except ValueError:
        reply = None
    if proc.returncode != 0:
        code = reply.get("code") if isinstance(reply, dict) else None
        raise TaskBoundaryError(code if isinstance(code, str) and code in _RECONCILE_ERRORS
                                else "remote_executor_reconcile_probe_failed")
    if apply_generation is not None:
        try:
            return ExecutorStartup.model_validate(reply)
        except ValueError:
            raise TaskBoundaryError("remote_executor_reconcile_output_invalid") from None
    if reply != {"status": "ready"}:
        raise TaskBoundaryError("remote_executor_reconcile_output_invalid")


class RemoteBootstrapApplication:
    def __init__(self, engine, control_engine, *, client=None) -> None:
        self.engine = engine
        self.control_engine = control_engine
        self.client = client

    def tunnel(self, actor, project_id: str, target_id: str,
               request: ReconnectTunnelRequest | None = None) -> RemoteTunnelView:
        if request and not isinstance(actor, AuthenticatedActor):
            raise TaskBoundaryError("remote_bootstrap_requires_human", status_code=403)
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage" if request else "resource.read")
            installation_id = uow.connection.scalar(select(delivery_targets.c.installation_id).where(
                delivery_targets.c.project_id == project_id, delivery_targets.c.target_id == target_id,
            ))
            if installation_id is None:
                raise TaskBoundaryError("delivery_target_not_found", status_code=404)
            if request and request.expected_installation_id != installation_id:
                raise TaskBoundaryError("remote_installation_lineage_mismatch", status_code=409)
        return inspect_tunnel(project_id, target_id, installation_id, request.operation_id if request else None)

    def probe(self, actor, project_id: str, request: SshProbeRequest) -> SshProbeResult:
        if not isinstance(actor, AuthenticatedActor):
            raise TaskBoundaryError("remote_bootstrap_requires_human", status_code=403)
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")

        host_info = probe_host_key(request.host.strip(), request.port)
        system_probe = None
        if request.expected_host_key_sha256:
            if request.expected_host_key_sha256 != host_info.sha256_fingerprint:
                raise TaskBoundaryError("ssh_host_key_mismatch", status_code=409)
            assert request.username is not None
            with SshSession(
                host=request.host.strip(), port=request.port, username=request.username,
                auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
                private_key=request.private_key, passphrase=request.passphrase, password=request.password,
            ) as session:
                system_probe = probe_installation(session, request, _hub_ca_pem(request))

        return SshProbeResult(
            host=host_info.host,
            port=host_info.port,
            host_key_type=host_info.key_type,
            host_key_sha256=host_info.sha256_fingerprint,
            fingerprint_verified=system_probe is not None,
            system_probe=system_probe,
        )

    def bootstrap(self, actor, project_id: str, request: RemoteBootstrapRequest) -> RemoteBootstrapResult:
        if not isinstance(actor, AuthenticatedActor):
            raise TaskBoundaryError("remote_bootstrap_requires_human", status_code=403)
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            existing = uow.connection.scalar(select(delivery_targets.c.target_id).where(
                delivery_targets.c.project_id == project_id,
                delivery_targets.c.target_id == request.target_id,
            ))
            if existing is not None:
                raise TaskBoundaryError("delivery_target_already_exists", status_code=409)

        host_info = probe_host_key(request.host.strip(), request.port)
        if host_info.sha256_fingerprint != request.expected_host_key_sha256:
            raise TaskBoundaryError("ssh_host_key_mismatch", status_code=409)

        ca_pem = _hub_ca_pem(request)
        if not ca_pem:
            raise TaskBoundaryError("hub_ca_certificate_required", status_code=422)

        slug = _target_slug(request.target_id)
        installation_id = "inst-" + uuid4().hex[:24]
        raw_token = "chra1_" + secrets.token_urlsafe(32)[:43]
        token_secret = SecretStr(raw_token)

        remote_bundle_tmp = f"/tmp/cloudhelm-remote-bundle-{uuid4().hex[:10]}.tar.gz"
        with SshSession(
            host=request.host.strip(), port=request.port, username=request.username,
            auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
            private_key=request.private_key, passphrase=request.passphrase, password=request.password,
        ) as session:
            probe = probe_installation(session, request, ca_pem)
            if not all(item.passed for item in probe.checks):
                raise TaskBoundaryError("ssh_install_checks_failed", status_code=409)
            detected_platform = resolve_linux_platform("Linux", probe.arch)
            if detected_platform is None:
                raise TaskBoundaryError("ssh_install_checks_failed", status_code=409)
            tunnel_pub = tunnel_probe = None
            if request.connection_mode == "ssh_reverse_tunnel":
                hub_url = f"https://127.0.0.1:{request.reverse_tunnel_remote_port}"
                login = TunnelLogin(host=request.host.strip(), port=request.port, username=request.username,
                    remote_port=request.reverse_tunnel_remote_port, local_port=request.reverse_tunnel_local_port,
                    ca_pem=ca_pem, reverse_tunnel_enabled=True)
                tunnel_pub = login.prepare(project_id, request.target_id, installation_id, slug, host_info.known_hosts_line)
                source = Path(__file__).with_name("ssh_https.py").read_text(encoding="utf-8")
                tunnel_probe = (source + f"\nimport sys\nif channel_available({hub_url!r}, sys.stdin.read()):\n"
                                "    print('cloudhelm-channel-ok')\n")
            else:
                assert request.hub_remote_url is not None
                hub_url = request.hub_remote_url.rstrip("/")
                login = TunnelLogin(host=request.host.strip(), port=request.port, username=request.username,
                    remote_port=0, local_port=0, ca_pem=ca_pem, reverse_tunnel_enabled=False)
                tunnel_pub = login.prepare(project_id, request.target_id, installation_id, slug, host_info.known_hosts_line)
            bundle = build_remote_agent_bundle()
            session.upload_file(bundle.archive_path, remote_bundle_tmp, timeout=120)
            payload = {
                "slug": slug,
                "target_id": request.target_id,
                "installation_id": installation_id,
                "platform": detected_platform,
                "hub_url": hub_url,
                "hub_ca_pem": ca_pem,
                "remote_token": raw_token,
                "remote_bundle_path": remote_bundle_tmp,
                "use_uv": probe.uv_present,
                "storage_mode": request.storage_mode,
                "existing_mount_root": request.existing_mount_root,
                "resources": request.resources.model_dump(mode="json"),
                "supported_steps": list(SUPPORTED_STEPS),
                "ssh_username": request.username,
                "tunnel_authorized_key": tunnel_pub,
                "tunnel_probe": tunnel_probe,
                "reverse_tunnel_remote_port": request.reverse_tunnel_remote_port,
            }
            payload_b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
            script = _render_remote_install_script(payload_b64)
            use_sudo = request.username != "root"
            proc = session.run_bash(script, sudo=use_sudo, sudo_password=request.sudo_password, timeout=240)
            if proc.returncode != 0:
                raise TaskBoundaryError("remote_ssh_bootstrap_failed", status_code=409)
            json_lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
            if not json_lines:
                raise TaskBoundaryError("remote_ssh_bootstrap_output_invalid", status_code=409)
            observed = json.loads(json_lines[-1])

        registration = TargetRegistration(
            target_id=request.target_id,
            installation_id=installation_id,
            physical_host_id=observed["physical_host_id"],
            executor_instance=observed["executor_instance"],
            generation=1,
            platform=detected_platform,
            docker_identity_kind=observed["docker_identity_kind"],
            supported_steps=SUPPORTED_STEPS,
            capacity=request.resources,
            hard_limits=request.resources,
        )
        host_capacity, measured_host_capacity = _resolve_host_capacity(observed, registration.capacity)
        proof = collect_target_registration(_PhysicalSshTargetProducer(registration))
        expires_at = datetime.now(timezone.utc) + timedelta(days=request.credential_lifetime_days)
        credential_id = "remcred-" + uuid4().hex[:24]

        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            hub_incarnation = assert_schema_ready(uow.connection).installation_id
            pool = HostResourcePool(
                host_resource_pool_id=f"pool-{registration.physical_host_id}",
                physical_host_id=registration.physical_host_id,
                executor_instance_ids=(registration.executor_instance,),
                capacity_revision=1,
                configured_budget=host_capacity,
                measured_allocatable_capacity=host_capacity,
                unknown_occupancy_upper_bound=ResourceVector(),
                host_identity_evidence_ref=f"ssh-host-{registration.installation_id}",
                capacity_evidence_ref=f"ssh-capacity-{registration.installation_id}",
                group_limits_evidence_ref=f"ssh-limits-{registration.installation_id}",
            )
            register_pool_in_uow(
                uow,
                PoolRegistration(pool=pool, hub_incarnation=hub_incarnation, resource_generation=1),
                allow_api_bootstrap=True,
                ignore_existing_host=True,
                expand_existing_ssh_pool=True,
                agent_capacity=registration.capacity,
                has_measured_host_capacity=measured_host_capacity,
            )
            register_target(uow, project_id, proof, allow_api_bootstrap=True)
            enroll_remote(
                uow, credential_id=credential_id, project_id=project_id,
                target_id=request.target_id, installation_id=installation_id,
                token=token_secret, expires_at=expires_at,
                allow_api_bootstrap=True, revoke_previous=True,
            )
            record_affected(("deployments", "environments"), ())

        steps = tuple(RemoteBootstrapStepStatus.model_validate(item) for item in observed.get("steps", ()))
        if tunnel_probe:
            channel = inspect_tunnel(project_id, request.target_id, installation_id, uuid4())
            steps += (RemoteBootstrapStepStatus(
                step="reverse_tunnel_check", status="ok" if channel.status == "connected" else "failed",
                detail=channel.reason or "目标机已通过 SSH 反向隧道访问 Hub 并核对 HTTPS 证书。",
            ),)
        return RemoteBootstrapResult(
            target_id=request.target_id,
            installation_id=installation_id,
            executor_instance=registration.executor_instance,
            generation=registration.generation,
            connection_mode=request.connection_mode,
            hub_url_configured=hub_url,
            service_unit=observed["service_unit"],
            docker_unit=observed["docker_unit"],
            slice_unit=observed["slice_unit"],
            steps=steps,
            registration=registration,
        )

    def reconcile_executor(
        self, actor, project_id: str, target_id: str, request: RemoteReconcileExecutorRequest
    ) -> RemoteReconcileExecutorResult:
        if not isinstance(actor, AuthenticatedActor):
            raise TaskBoundaryError("remote_reconcile_requires_human", status_code=403)
        selection = ExecutorReconcileSelection(installation_id=request.expected_installation_id,
            generation=request.expected_generation, host_key_sha256=request.expected_host_key_sha256,
            restart_service_if_stopped=request.restart_service_if_stopped)
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            stopped = replay_target_executor_reconciliation(uow.connection, project_id, target_id, selection)
            if isinstance(stopped, RemoteReconcileExecutorResult):
                return stopped

        host_info = probe_host_key(request.host.strip(), request.port)
        if host_info.sha256_fingerprint != request.expected_host_key_sha256:
            raise TaskBoundaryError("ssh_host_key_mismatch", status_code=409)

        slug = _target_slug(target_id)
        with SshSession(
            host=request.host.strip(), port=request.port, username=request.username,
            auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
            private_key=request.private_key, passphrase=request.passphrase, password=request.password,
        ) as session:
            _run_reconcile_script(session, request.sudo_password, slug, target_id, selection, stopped)
            with UnitOfWork(self.engine) as uow:
                delivery_context(uow, actor, project_id, "project.manage")
                started = begin_target_executor_reconciliation(uow.connection, project_id, target_id, selection)
                if isinstance(started, RemoteReconcileExecutorResult):
                    return started
                intent, stopped = started
            observed = _run_reconcile_script(session, request.sudo_password, slug, target_id, selection, stopped,
                                             apply_generation=intent.next_generation)

        post_commit_wakes = []
        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            result = complete_target_executor_reconciliation(
                uow.connection, project_id, target_id, intent, observed, post_commit_wakes=post_commit_wakes,
            )
            record_affected(("deployments", "environments"), ())
        if post_commit_wakes and self.client is not None:
            from modules.workflow.waking import run_post_commit_wakes

            run_post_commit_wakes(self.engine, post_commit_wakes, client=self.client)
        return result
