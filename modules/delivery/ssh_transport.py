"""Hardened OpenSSH/SCP transport using ephemeral 0600 material with strict host-key pinning.

Credentials never enter command-line arguments, database rows, or logs. All temporary key/askpass
files are overwritten with zeros and deleted in __exit__.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from pydantic import SecretStr

from modules.collaboration.errors import TaskBoundaryError

_FINGERPRINT_RE = re.compile(r"(SHA256:[A-Za-z0-9+/=]{43,44})")


@dataclass(frozen=True, slots=True)
class HostKeyInfo:
    host: str
    port: int
    key_type: str
    sha256_fingerprint: str
    known_hosts_line: str


def _require_binary(name: str) -> str:
    binary = shutil.which(name)
    if not binary:
        raise TaskBoundaryError(f"ssh_binary_{name.replace('-', '_')}_missing", status_code=503)
    return binary


def probe_host_key(host: str, port: int = 22, *, timeout: int = 10) -> HostKeyInfo:
    """Fetch remote SSH host public key and compute its SHA-256 fingerprint."""
    keyscan = _require_binary("ssh-keyscan")
    keygen = _require_binary("ssh-keygen")
    try:
        scan = subprocess.run(
            [keyscan, "-T", str(min(timeout, 15)), "-p", str(port), "-t", "ed25519,ecdsa,rsa", host],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout + 5, check=False,
        )
    except subprocess.TimeoutExpired:
        raise TaskBoundaryError("ssh_host_probe_timeout", status_code=409) from None
    lines = [line.strip() for line in scan.stdout.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        raise TaskBoundaryError("ssh_host_unreachable", status_code=409)
    # Prefer ed25519 -> ecdsa -> rsa
    chosen = lines[0]
    for pref in ("ssh-ed25519", "ecdsa-sha2-", "ssh-rsa"):
        match = next((item for item in lines if f" {pref}" in item), None)
        if match:
            chosen = match
            break
    fp_proc = subprocess.run(
        [keygen, "-lf", "-"], input=chosen + "\n",
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
    )
    if fp_proc.returncode != 0:
        raise TaskBoundaryError("ssh_host_key_fingerprint_failed", status_code=409)
    match = _FINGERPRINT_RE.search(fp_proc.stdout)
    if not match:
        raise TaskBoundaryError("ssh_host_key_fingerprint_failed", status_code=409)
    parts = chosen.split()
    key_type = parts[1] if len(parts) >= 2 else "unknown"
    return HostKeyInfo(
        host=host,
        port=port,
        key_type=key_type,
        sha256_fingerprint=match.group(1),
        known_hosts_line=chosen,
    )


def _wipe_and_remove(directory: Path) -> None:
    if not directory.exists():
        return
    for item in directory.rglob("*"):
        if item.is_file():
            try:
                size = item.stat().st_size
                with item.open("r+b") as handle:
                    handle.write(b"\x00" * max(size, 64))
                    handle.flush()
            except OSError:
                pass
    shutil.rmtree(directory, ignore_errors=True)


def _write_ephemeral(path: Path, text: str, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()


class SshSession:
    """Scoped SSH/SCP executor bound to one verified host-key fingerprint."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        auth_mode: str,
        known_hosts_line: str,
        private_key: SecretStr | None = None,
        passphrase: SecretStr | None = None,
        password: SecretStr | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.auth_mode = auth_mode
        self._known_hosts_line = known_hosts_line
        self._private_key = private_key
        self._passphrase = passphrase
        self._password = password
        self._dir: Path | None = None
        self._known_hosts: Path | None = None
        self._key_file: Path | None = None
        self._askpass: Path | None = None

    def __enter__(self) -> "SshSession":
        self._dir = Path(tempfile.mkdtemp(prefix="ch-ssh-"))
        os.chmod(self._dir, 0o700)
        self._known_hosts = self._dir / "known_hosts"
        _write_ephemeral(self._known_hosts, self._known_hosts_line + "\n", 0o600)

        secret_for_askpass: str | None = None
        if self.auth_mode == "private_key":
            if self._private_key is None:
                raise TaskBoundaryError("ssh_private_key_required", status_code=422)
            raw_key = self._private_key.get_secret_value().replace("\r\n", "\n")
            if not raw_key.endswith("\n"):
                raw_key += "\n"
            self._key_file = self._dir / "id_ephemeral"
            _write_ephemeral(self._key_file, raw_key, 0o600)
            if self._passphrase is not None and self._passphrase.get_secret_value():
                secret_for_askpass = self._passphrase.get_secret_value()
        else:
            if self._password is None:
                raise TaskBoundaryError("ssh_password_required", status_code=422)
            secret_for_askpass = self._password.get_secret_value()

        if secret_for_askpass is not None:
            secret_file = self._dir / "askpass.secret"
            _write_ephemeral(secret_file, secret_for_askpass, 0o600)
            self._askpass = self._dir / "askpass.sh"
            _write_ephemeral(
                self._askpass,
                f"#!/bin/sh\ncat '{secret_file}'\n",
                0o700,
            )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._dir is not None:
            _wipe_and_remove(self._dir)
            self._dir = None

    def _base_options(self) -> list[str]:
        assert self._known_hosts is not None
        opts = [
            "-F", "/dev/null",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", f"UserKnownHostsFile={self._known_hosts}",
            "-o", "ConnectTimeout=12",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "IdentitiesOnly=yes",
            "-o", "NumberOfPasswordPrompts=1",
        ]
        if self.auth_mode == "private_key":
            assert self._key_file is not None
            opts += ["-i", str(self._key_file), "-o", "PasswordAuthentication=no"]
            if self._askpass is None:
                opts += ["-o", "BatchMode=yes"]
        else:
            opts += ["-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password,keyboard-interactive"]
        return opts

    def _subproc_env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        if self._askpass is not None:
            env["SSH_ASKPASS"] = str(self._askpass)
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = "cloudhelm-askpass:0"
        return env

    def run_bash(
        self,
        script: str,
        *,
        sudo: bool = False,
        sudo_password: SecretStr | None = None,
        timeout: int = 180,
    ) -> subprocess.CompletedProcess[str]:
        ssh_bin = _require_binary("ssh")
        password = sudo_password.get_secret_value() if sudo and sudo_password is not None else None
        remote_cmd = "sudo -n bash -s" if sudo else "bash -s"
        stdin_payload = script
        if password:
            if any(char in password for char in "\r\n\0"):
                raise TaskBoundaryError("ssh_sudo_password_invalid", status_code=422)
            # sudo passes its prompt as the askpass argument. Here it names a
            # password-only pipe held by the wrapper, with script stdin left for Bash.
            # -k ignores cached grants for this command, even if a timestamp exists.
            remote_cmd = "bash -c " + shlex.quote(
                "IFS= read -r _ch_password || exit 1\n"
                "exec 3< <(printf '%s\\n' \"$_ch_password\") || exit 1\n"
                "unset _ch_password\n"
                'SUDO_ASKPASS=/bin/cat sudo -k -A -p "/proc/$$/fd/3" bash -s 3<&-\n'
                "exit $?"
            )
            stdin_payload = password + "\n" + script

        cmd = [ssh_bin, "-T", "-p", str(self.port), *self._base_options(), f"{self.username}@{self.host}", remote_cmd]
        try:
            return subprocess.run(
                cmd,
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._subproc_env(),
                timeout=timeout,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TaskBoundaryError("ssh_command_timeout", status_code=409) from None

    def upload_file(self, local_path: Path, remote_path: str, *, timeout: int = 120) -> None:
        scp_bin = _require_binary("scp")
        cmd = [
            scp_bin, "-P", str(self.port), *self._base_options(),
            str(local_path), f"{self.username}@{self.host}:{remote_path}",
        ]
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._subproc_env(),
                timeout=timeout,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TaskBoundaryError("ssh_upload_timeout", status_code=409) from None
        if res.returncode != 0:
            raise TaskBoundaryError("ssh_bundle_upload_failed", status_code=409)
