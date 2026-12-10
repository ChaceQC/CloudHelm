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
import shutil
import subprocess
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import STEP_KINDS
from modules.delivery.deployment_tables import delivery_targets
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_packager import build_remote_agent_bundle
from modules.delivery.ssh_transport import SshSession, probe_host_key
from modules.delivery.target_facts import (
    ExecutorReconcileSelection, ExecutorStartup, begin_target_executor_reconciliation,
    collect_target_registration, complete_target_executor_reconciliation, register_target,
    replay_target_executor_reconciliation,
)
from modules.identity.actors import AuthenticatedActor
from modules.platform_paths import state_path
from packages.contracts.p1.delivery_records import TargetRegistration
from packages.contracts.p1.remote_bootstrap import (
    RemoteBootstrapRequest, RemoteBootstrapResult, RemoteBootstrapStepStatus,
    RemoteReconcileExecutorRequest, RemoteReconcileExecutorResult,
    SshProbeRequest, SshProbeResult, SshSystemProbe,
)

_PROBE_SCRIPT = r"""set -euo pipefail
os_name="$(. /etc/os-release 2>/dev/null && printf '%s' "${PRETTY_NAME:-Linux}" || uname -s)"
arch="$(uname -m)"
cgroup_v2=0
[ -f /sys/fs/cgroup/cgroup.controllers ] && cgroup_v2=1
systemd_ok=0
command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1 || true
[ -d /run/systemd/system ] && systemd_ok=1
dockerd_ok=0
command -v dockerd >/dev/null 2>&1 && dockerd_ok=1
iptables_ok=0
[ -x /usr/sbin/iptables ] && iptables_ok=1
py_ok=0
command -v python3 >/dev/null 2>&1 && py_ok=1
uv_ok=0
command -v uv >/dev/null 2>&1 && uv_ok=1
if [ "$(id -u)" = "0" ]; then
  priv="root"
elif sudo -n true 2>/dev/null; then
  priv="sudo_nopasswd"
else
  priv="unprivileged"
fi
free_bytes="$(df -PB1 /var/lib 2>/dev/null | awk 'NR==2{print $4}' || echo 0)"
python3 - "$os_name" "$arch" "$cgroup_v2" "$systemd_ok" "$dockerd_ok" "$iptables_ok" "$py_ok" "$uv_ok" "$priv" "$free_bytes" <<'PY' 2>/dev/null || printf '{"os_pretty_name":"%s","arch":"%s","cgroup_v2":%s,"systemd_active":%s,"dockerd_present":%s,"iptables_present":%s,"python3_present":%s,"uv_present":%s,"privilege_mode":"%s","free_disk_bytes":%s}\n' "$os_name" "$arch" "$([ $cgroup_v2 = 1 ] && echo true || echo false)" "$([ $systemd_ok = 1 ] && echo true || echo false)" "$([ $dockerd_ok = 1 ] && echo true || echo false)" "$([ $iptables_ok = 1 ] && echo true || echo false)" "$([ $py_ok = 1 ] && echo true || echo false)" "$([ $uv_ok = 1 ] && echo true || echo false)" "$priv" "${free_bytes:-0}"
import json, sys
print(json.dumps({
    "os_pretty_name": sys.argv[1][:160],
    "arch": sys.argv[2][:32],
    "cgroup_v2": sys.argv[3] == "1",
    "systemd_active": sys.argv[4] == "1",
    "dockerd_present": sys.argv[5] == "1",
    "iptables_present": sys.argv[6] == "1",
    "python3_present": sys.argv[7] == "1",
    "uv_present": sys.argv[8] == "1",
    "privilege_mode": sys.argv[9],
    "free_disk_bytes": int(sys.argv[10] or 0),
}))
PY
"""


def _target_slug(target_id: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", target_id.lower()).strip("-")[:24] or "target"
    suffix = hashlib.sha256(target_id.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}-{suffix}"


def _auto_detect_hub_ca_pem() -> str | None:
    env_ca = os.environ.get("CLOUDHELM_REMOTE_CA_FILE")
    if env_ca and Path(env_ca).is_file():
        return Path(env_ca).read_text(encoding="utf-8")
    inst_root = state_path("instances")
    if inst_root.is_dir():
        for candidate in sorted(inst_root.glob("*/tls/hub-ca.pem")):
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8")
    return None


def _ensure_tunnel_keypair(slug: str) -> tuple[Path, str]:
    tunnel_dir = state_path("remote-tunnels") / slug
    tunnel_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_path = tunnel_dir / "id_ed25519"
    pub_path = tunnel_dir / "id_ed25519.pub"
    if not (key_path.is_file() and pub_path.is_file()):
        keygen = shutil.which("ssh-keygen")
        if not keygen:
            raise TaskBoundaryError("ssh_binary_ssh_keygen_missing", status_code=503)
        subprocess.run(
            [keygen, "-t", "ed25519", "-N", "", "-C", f"cloudhelm-tunnel-{slug}", "-f", str(key_path)],
            check=True, capture_output=True, text=True, timeout=15,
        )
        os.chmod(key_path, 0o600)
    return key_path, pub_path.read_text(encoding="utf-8").strip()


def _start_reverse_tunnel(
    *, slug: str, host: str, port: int, username: str, known_hosts_line: str,
    tunnel_key: Path, remote_port: int, local_port: int,
) -> int:
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        raise TaskBoundaryError("ssh_binary_ssh_missing", status_code=503)
    tunnel_dir = tunnel_key.parent
    known_hosts = tunnel_dir / "known_hosts"
    known_hosts.write_text(known_hosts_line + "\n", encoding="utf-8")
    os.chmod(known_hosts, 0o600)
    pid_file = tunnel_dir / "tunnel.pid"
    if pid_file.is_file():
        old_pid = pid_file.read_text(encoding="utf-8").strip()
        if old_pid.isdigit():
            try:
                os.kill(int(old_pid), 15)
            except OSError:
                pass
    log_file = tunnel_dir / "tunnel.log"
    cmd = [
        ssh_bin, "-N",
        "-i", str(tunnel_key),
        "-p", str(port),
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}",
        f"{username}@{host}",
    ]
    with log_file.open("ab") as log_handle:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
    pid_file.write_text(f"{proc.pid}\n", encoding="utf-8")
    os.chmod(pid_file, 0o600)
    return proc.pid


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
python3 - <<'PYINSTALL'
import base64, json, os, pathlib, re, shutil, stat, subprocess, sys, tarfile, time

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
if min(cpu_millicores, mem_max, pids_max) <= 0:
    raise RuntimeError("remote_kernel_limits_must_be_positive")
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
    f"ExecStart=/usr/bin/dockerd --host=unix://{{docker_sock}} --pidfile={{docker_pid}} "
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
cgroup_path = pathlib.Path("/sys/fs/cgroup") / control_group.relative_to("/")
if not (cgroup_path / "cgroup.controllers").is_file():
    raise RuntimeError("remote_slice_cgroup_v2_unavailable")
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
if shutil.which("uv"):
    if not venv_py.exists():
        run_cmd(["uv", "venv", str(venv_dir)])
    run_cmd(["uv", "pip", "install", "--python", str(venv_py), "-r", str(req_file)])
else:
    if not venv_py.exists():
        run_cmd(["python3", "-m", "venv", str(venv_dir)])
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

secret_files_map = {{}}
secrets_root = etc_dir / "app-secrets"
secrets_root.mkdir(mode=0o700, parents=True, exist_ok=True)
for idx, (ref_name, val) in enumerate(cfg["application_secrets"].items()):
    sf = secrets_root / f"secret_{{idx}}.val"
    write_0600(sf, val)
    secret_files_map[ref_name] = str(sf)

registration_template = {{
    "target_id": cfg["target_id"],
    "installation_id": cfg["installation_id"],
    "executor_instance": "remote-bootstrap-placeholder",
    "generation": 1,
    "platform": "linux/amd64",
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
    "secret_files": secret_files_map,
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
    ssh_user_home = pathlib.Path(os.path.expanduser("~" + cfg["ssh_username"]))
    auth_dir = ssh_user_home / ".ssh"
    auth_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    auth_keys = auth_dir / "authorized_keys"
    marker = f"cloudhelm-tunnel-{{slug}}"
    existing_lines = auth_keys.read_text(encoding="utf-8").splitlines() if auth_keys.exists() else []
    filtered = [ln for ln in existing_lines if marker not in ln]
    rport = int(cfg["reverse_tunnel_remote_port"])
    entry = f'restrict,port-forwarding,permitlisten="127.0.0.1:{{rport}}" {{cfg["tunnel_authorized_key"]}}'
    filtered.append(entry)
    auth_keys.write_text("\\n".join(filtered) + "\\n", encoding="utf-8")
    os.chmod(auth_keys, 0o600)
    steps.append({{"step": "reverse_tunnel_auth", "status": "ok", "detail": f"port:{{rport}}"}})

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
for _ in range(30):
    logs = subprocess.check_output(
        ["journalctl", "-u", agent_unit, "-n", "30", "--no-pager", "-o", "cat"],
        text=True, errors="replace",
    )
    for line in reversed(logs.splitlines()):
        line = line.strip()
        if line.startswith("{{") and "executor_instance" in line:
            try:
                parsed = json.loads(line)
                if parsed.get("executor_instance"):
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

print(json.dumps({{
    "executor_instance": executor_instance,
    "docker_identity_kind": docker_identity_kind,
    "slice_unit": slice_unit,
    "docker_unit": docker_unit,
    "service_unit": agent_unit,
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


def _run_reconcile_script(session, sudo_password, slug, target_id, selection, apply_generation=None):
    payload = {"slug": slug, "target_id": target_id,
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
    def __init__(self, engine, control_engine) -> None:
        self.engine = engine
        self.control_engine = control_engine

    def probe(self, actor, project_id: str, request: SshProbeRequest) -> SshProbeResult:
        if not isinstance(actor, AuthenticatedActor):
            raise TaskBoundaryError("remote_bootstrap_requires_human", status_code=403)
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")

        host_info = probe_host_key(request.host.strip(), request.port)
        verified = False
        if request.expected_host_key_sha256 is not None:
            if request.expected_host_key_sha256 != host_info.sha256_fingerprint:
                raise TaskBoundaryError("ssh_host_key_mismatch", status_code=409)
            verified = True

        system_probe: SshSystemProbe | None = None
        has_creds = (
            request.username is not None
            and (
                (request.auth_mode == "private_key" and request.private_key is not None and request.private_key.get_secret_value().strip())
                or (request.auth_mode == "password" and request.password is not None and request.password.get_secret_value())
            )
        )
        if verified and has_creds:
            assert request.username is not None
            with SshSession(
                host=request.host.strip(), port=request.port, username=request.username,
                auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
                private_key=request.private_key, passphrase=request.passphrase, password=request.password,
            ) as session:
                proc = session.run_bash(_PROBE_SCRIPT, sudo=False, timeout=20)
                if proc.returncode != 0:
                    raise TaskBoundaryError("ssh_authentication_or_probe_failed", status_code=409)
                raw_lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
                if not raw_lines:
                    raise TaskBoundaryError("ssh_probe_output_invalid", status_code=409)
                parsed = json.loads(raw_lines[-1])
                if parsed.get("privilege_mode") == "unprivileged" and request.sudo_password is not None:
                    chk = session.run_bash("id -u", sudo=True, sudo_password=request.sudo_password, timeout=15)
                    if chk.returncode == 0 and chk.stdout.strip() == "0":
                        parsed["privilege_mode"] = "sudo_password"
                system_probe = SshSystemProbe.model_validate(parsed)

        return SshProbeResult(
            host=host_info.host,
            port=host_info.port,
            host_key_type=host_info.key_type,
            host_key_sha256=host_info.sha256_fingerprint,
            fingerprint_verified=verified,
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

        ca_pem = (request.hub_ca_pem or "").strip() or (_auto_detect_hub_ca_pem() or "")
        if not ca_pem or "BEGIN CERTIFICATE" not in ca_pem:
            raise TaskBoundaryError("hub_ca_certificate_required", status_code=422)

        slug = _target_slug(request.target_id)
        installation_id = "inst-" + uuid4().hex[:24]
        raw_token = "chra1_" + secrets.token_urlsafe(32)[:43]
        token_secret = SecretStr(raw_token)
        bundle = build_remote_agent_bundle()

        tunnel_pub: str | None = None
        tunnel_key_path: Path | None = None
        if request.connection_mode == "ssh_reverse_tunnel":
            tunnel_key_path, tunnel_pub = _ensure_tunnel_keypair(slug)
            hub_url = f"https://127.0.0.1:{request.reverse_tunnel_remote_port}"
        else:
            assert request.hub_remote_url is not None
            hub_url = request.hub_remote_url.rstrip("/")

        app_secrets: dict[str, str] = {
            k: v.get_secret_value() for k, v in request.application_secrets.items()
        }
        if not app_secrets:
            # Provision default high-entropy reference database secret refs directly on target (never in Hub DB)
            app_secrets = {
                "secret://reference/db-owner-password@v1": secrets.token_urlsafe(24),
                "secret://reference/db-app-password@v1": secrets.token_urlsafe(24),
            }

        remote_bundle_tmp = f"/tmp/cloudhelm-remote-bundle-{uuid4().hex[:10]}.tar.gz"
        with SshSession(
            host=request.host.strip(), port=request.port, username=request.username,
            auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
            private_key=request.private_key, passphrase=request.passphrase, password=request.password,
        ) as session:
            session.upload_file(bundle.archive_path, remote_bundle_tmp, timeout=120)
            payload = {
                "slug": slug,
                "target_id": request.target_id,
                "installation_id": installation_id,
                "hub_url": hub_url,
                "hub_ca_pem": ca_pem,
                "remote_token": raw_token,
                "remote_bundle_path": remote_bundle_tmp,
                "storage_mode": request.storage_mode,
                "existing_mount_root": request.existing_mount_root,
                "resources": request.resources.model_dump(mode="json"),
                "supported_steps": list(STEP_KINDS),
                "application_secrets": app_secrets,
                "ssh_username": request.username,
                "tunnel_authorized_key": tunnel_pub,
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

        tunnel_pid: int | None = None
        if request.connection_mode == "ssh_reverse_tunnel" and tunnel_key_path is not None:
            tunnel_pid = _start_reverse_tunnel(
                slug=slug, host=request.host.strip(), port=request.port, username=request.username,
                known_hosts_line=host_info.known_hosts_line, tunnel_key=tunnel_key_path,
                remote_port=request.reverse_tunnel_remote_port, local_port=request.reverse_tunnel_local_port,
            )

        registration = TargetRegistration(
            target_id=request.target_id,
            installation_id=installation_id,
            executor_instance=observed["executor_instance"],
            generation=1,
            platform="linux/amd64",
            docker_identity_kind=observed["docker_identity_kind"],
            supported_steps=tuple(STEP_KINDS),
            capacity=request.resources,
        )
        proof = collect_target_registration(_PhysicalSshTargetProducer(registration))
        expires_at = datetime.now(timezone.utc) + timedelta(days=request.credential_lifetime_days)
        credential_id = "remcred-" + uuid4().hex[:24]

        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            register_target(uow, project_id, proof, allow_api_bootstrap=True)
            enroll_remote(
                uow, credential_id=credential_id, project_id=project_id,
                target_id=request.target_id, installation_id=installation_id,
                token=token_secret, expires_at=expires_at,
                allow_api_bootstrap=True, revoke_previous=True,
            )

        steps = tuple(RemoteBootstrapStepStatus.model_validate(item) for item in observed.get("steps", ()))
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
            tunnel_pid=tunnel_pid,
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
            if result := replay_target_executor_reconciliation(uow.connection, project_id, target_id, selection):
                return result

        host_info = probe_host_key(request.host.strip(), request.port)
        if host_info.sha256_fingerprint != request.expected_host_key_sha256:
            raise TaskBoundaryError("ssh_host_key_mismatch", status_code=409)

        slug = _target_slug(target_id)
        with SshSession(
            host=request.host.strip(), port=request.port, username=request.username,
            auth_mode=request.auth_mode, known_hosts_line=host_info.known_hosts_line,
            private_key=request.private_key, passphrase=request.passphrase, password=request.password,
        ) as session:
            _run_reconcile_script(session, request.sudo_password, slug, target_id, selection)
            with UnitOfWork(self.engine) as uow:
                delivery_context(uow, actor, project_id, "project.manage")
                intent = begin_target_executor_reconciliation(uow.connection, project_id, target_id, selection)
                if isinstance(intent, RemoteReconcileExecutorResult):
                    return intent
            observed = _run_reconcile_script(session, request.sudo_password, slug, target_id, selection,
                                             intent.next_generation)

        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            return complete_target_executor_reconciliation(uow.connection, project_id, target_id, intent, observed)
