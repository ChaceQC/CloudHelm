"""Controlled SSH bootstrap, target listing, and post-restart executor reconciliation contracts.

SSH credentials use SecretStr and are accepted exclusively on dedicated secret routes;
they are never returned in responses, persisted to command caches, or written to logs.
"""

from __future__ import annotations

from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.delivery_records import SecretVersionReference, TargetRegistration

SshAuthMode = Literal["private_key", "password"]
RemoteConnectionMode = Literal["direct_https", "ssh_reverse_tunnel"]
RemoteStorageMode = Literal["loopback_ext4", "existing_mount"]
TargetHeartbeatStatus = Literal["online", "stale", "never_observed"]


class TargetListItemView(Contract):
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision
    platform: Literal["linux/amd64"]
    docker_identity_kind: Literal["oci_config", "oci_manifest"]
    supported_steps: tuple[str, ...] = Field(min_length=1, max_length=16)
    capacity: ResourceVector
    binding_count: int = Field(ge=0, strict=True)
    active_operation_count: int = Field(ge=0, strict=True)
    heartbeat_status: TargetHeartbeatStatus
    last_observed_at: UtcTimestamp | None = None


class TargetListView(Contract):
    items: tuple[TargetListItemView, ...] = Field(default=(), max_length=128)


REFERENCE_DATABASE_REFS = {
    "POSTGRES_PASSWORD": "secret://reference/db-owner-password@v1",
    "DATABASE_URL": "secret://reference/db-app-url@v1",
}


class SshAccess(Contract):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, strict=True, ge=1, le=65535)
    username: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.][A-Za-z0-9_.-]*$")
    auth_mode: SshAuthMode = "private_key"
    private_key: SecretStr | None = None
    passphrase: SecretStr | None = None
    password: SecretStr | None = None
    sudo_password: SecretStr | None = None

    @model_validator(mode="after")
    def check_host(self):
        host = self.host.strip()
        if not host or any(c.isspace() or c in ";|&$`'\"\\" for c in host) or host.startswith("-"):
            raise ValueError("ssh_host_invalid")
        return self

    def require_credentials(self):
        if not self.username:
            raise ValueError("ssh_username_required")
        if self.auth_mode == "private_key":
            if self.private_key is None or not self.private_key.get_secret_value().strip():
                raise ValueError("ssh_private_key_required")
        else:
            if self.password is None or not self.password.get_secret_value():
                raise ValueError("ssh_password_required")
        return self


class SshConnectionSecretInput(SshAccess):
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.][A-Za-z0-9_.-]*$")

    @model_validator(mode="after")
    def check_credentials(self):
        return self.require_credentials()


class SshInstallOptions(Contract):
    connection_mode: RemoteConnectionMode = "ssh_reverse_tunnel"
    hub_remote_url: str | None = Field(default=None, max_length=512)
    hub_ca_pem: str | None = Field(default=None, max_length=16384)
    reverse_tunnel_remote_port: int = Field(default=19443, strict=True, ge=1024, le=65535)
    reverse_tunnel_local_port: int = Field(default=19443, strict=True, ge=1024, le=65535)
    storage_mode: RemoteStorageMode = "loopback_ext4"
    existing_mount_root: str | None = Field(default=None, max_length=512)
    resources: ResourceVector | None = None

    @model_validator(mode="after")
    def check_install_options(self):
        if self.connection_mode == "direct_https":
            url = urlsplit(self.hub_remote_url or "")
            if (url.scheme != "https" or not url.hostname or url.username is not None or url.port == 0
                    or url.path not in ("", "/") or url.query or url.fragment):
                raise ValueError("direct_https_hub_url_required")
            host = url.hostname.rstrip(".")
            try:
                address = ip_address(host)
            except ValueError:
                if host == "localhost" or host.endswith(".localhost"):
                    raise ValueError("direct_https_hub_url_unreachable") from None
            else:
                if address.is_loopback or address.is_unspecified:
                    raise ValueError("direct_https_hub_url_unreachable")
        if self.storage_mode == "existing_mount":
            if not self.existing_mount_root or not self.existing_mount_root.startswith("/"):
                raise ValueError("existing_mount_root_required")
        if self.resources is not None:
            if self.resources.disk_bytes < 128 * 1024**2:
                raise ValueError("remote_disk_bytes_too_small")
            if min(self.resources.cpu_millicores, self.resources.memory_mib, self.resources.pids) <= 0:
                raise ValueError("remote_kernel_limits_must_be_positive")
        return self


class SshProbeRequest(SshAccess, SshInstallOptions):
    expected_host_key_sha256: str | None = Field(default=None, pattern=r"^SHA256:[A-Za-z0-9+/=]{43,44}$")

    @model_validator(mode="after")
    def check_probe(self):
        if self.expected_host_key_sha256:
            return self.require_credentials()
        return self


class SshInstallCheck(Contract):
    key: Identifier
    passed: bool
    detail: str = Field(max_length=240)


class SshSystemProbe(Contract):
    os_pretty_name: str = Field(max_length=160)
    arch: str = Field(max_length=32)
    cgroup_v2: bool
    systemd_active: bool
    dockerd_present: bool
    iptables_present: bool
    python3_present: bool
    uv_present: bool
    privilege_mode: Literal["root", "sudo_nopasswd", "sudo_password", "unprivileged"]
    free_disk_bytes: int = Field(ge=0, strict=True)
    checks: tuple[SshInstallCheck, ...] = Field(min_length=1, max_length=24)


class SshProbeResult(Contract):
    host: str
    port: int
    host_key_type: str
    host_key_sha256: str
    fingerprint_verified: bool
    system_probe: SshSystemProbe | None = None


class RemoteBootstrapRequest(SshConnectionSecretInput, SshInstallOptions):
    site_port: int | None = Field(default=None, strict=True, ge=1, le=65535)
    target_id: Identifier
    expected_host_key_sha256: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/=]{43,44}$")
    connection_mode: RemoteConnectionMode = "direct_https"
    resources: ResourceVector
    credential_lifetime_days: int = Field(default=90, strict=True, ge=1, le=365)
    application_secrets: dict[SecretVersionReference, SecretStr] = Field(default_factory=dict, max_length=32)


class RemoteBootstrapStepStatus(Contract):
    step: Identifier
    status: Literal["ok", "skipped", "failed"]
    detail: str = Field(max_length=240)


class RemoteBootstrapResult(Contract):
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision
    connection_mode: RemoteConnectionMode
    hub_url_configured: str
    service_unit: str
    docker_unit: str
    slice_unit: str
    tunnel_pid: int | None = None
    secret_refs: dict[str, SecretVersionReference] = Field(max_length=32)
    steps: tuple[RemoteBootstrapStepStatus, ...] = Field(max_length=32)
    registration: TargetRegistration


class RemoteReconcileExecutorRequest(SshConnectionSecretInput):
    expected_installation_id: Identifier
    expected_generation: Revision = Field(ge=1)
    expected_host_key_sha256: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/=]{43,44}$")
    restart_service_if_stopped: bool = True


class RemoteReconcileExecutorResult(Contract):
    target_id: Identifier
    installation_id: Identifier
    previous_executor_instance: Identifier
    executor_instance: Identifier
    generation: Revision
    reconciled_at: UtcTimestamp
