"""本机应急配对与管理员身份验证：支持单次启动与跨重启授权、可配置时钟漂移容忍度。"""

from __future__ import annotations

import hashlib
import secrets
import socket
import struct
import subprocess
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryFile
from typing import Literal

from pydantic import Field, model_validator

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p0.emergency_contracts import EmergencyAccessProfile
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from .channel import read_private
from .ledger import RemoteError

ApprovalScope = Literal["single_boot", "cross_reboot"]
DEFAULT_CLOCK_SKEW_TOLERANCE_SECONDS = 60


class EmergencyApproval(Contract):
    purpose: Literal["local-emergency"] = "local-emergency"
    approval_scope: ApprovalScope = "single_boot"
    profile: EmergencyAccessProfile
    administrator_key_digest: Digest
    boot_id: Identifier | None = None
    boottime_us: int | None = Field(default=None, strict=True, ge=0)
    attested_at: UtcTimestamp

    @model_validator(mode="after")
    def check_scope_fields(self):
        if self.approval_scope == "single_boot" and (self.boot_id is None or self.boottime_us is None):
            raise ValueError("emergency_single_boot_attestation_required")
        return self


class SignedApproval(Contract):
    approval: EmergencyApproval
    signature: str = Field(pattern=r"^[0-9a-f]{128}$")


def _ed25519(key: bytes, message: bytes, signature: bytes | None = None) -> bytes:
    """通过匿名文件调用系统 OpenSSL。私钥和签名不放入命令行或错误输出。"""
    with ExitStack() as stack:
        descriptors: list[int] = []

        def input_file(data: bytes) -> str:
            stream = stack.enter_context(TemporaryFile())
            stream.write(data)
            stream.seek(0)
            descriptors.append(stream.fileno())
            return f"/proc/self/fd/{stream.fileno()}"

        args = ["/usr/bin/openssl", "pkeyutl", "-rawin", "-in", input_file(message), "-inkey", input_file(key)]
        if signature is None:
            args += ["-sign"]
        else:
            # RFC 8410 的 Ed25519 SubjectPublicKeyInfo，限定算法和 32 字节公钥。
            if len(key) != 44 or not key.startswith(bytes.fromhex("302a300506032b6570032100")) or len(signature) != 64:
                raise RemoteError("emergency_signature_invalid")
            args += ["-verify", "-pubin", "-keyform", "DER", "-sigfile", input_file(signature)]
        result = subprocess.run(args, pass_fds=descriptors, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        if result.returncode:
            raise RemoteError("emergency_signature_invalid")
        return result.stdout


def _boot() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def issue_approval(
    profile: EmergencyAccessProfile,
    administrator_key: bytes,
    owner_key: bytes,
    *,
    approval_scope: ApprovalScope = "single_boot",
) -> SignedApproval:
    """由部署所有者签发本机应急授权，支持单次启动绑定或跨重启有效期授权。"""
    boot_id = _boot() if approval_scope == "single_boot" else None
    boottime_us = (time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1000) if approval_scope == "single_boot" else None
    approval = EmergencyApproval(
        purpose="local-emergency",
        approval_scope=approval_scope,
        profile=profile,
        administrator_key_digest="sha256:" + hashlib.sha256(administrator_key).hexdigest(),
        boot_id=boot_id,
        boottime_us=boottime_us,
        attested_at=datetime.now(UTC),
    )
    signature = _ed25519(owner_key, delivery_digest(approval).encode("ascii"))
    return SignedApproval(approval=approval, signature=signature.hex())


def _challenge(nonce: bytes, digest: str, request) -> bytes:
    return b"cloudhelm-local-emergency-v1:" + nonce + digest.encode("ascii") + delivery_digest(request).encode("ascii")


def send_request(path, signing_key, request, approval_digest: str) -> str:
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
        client.connect(str(path))
        client.sendall(request.model_dump_json().encode("utf-8"))
        hello = client.recv(104)
        if len(hello) != 103 or hello[32:] != approval_digest.encode("ascii"):
            raise RemoteError("emergency_challenge_unavailable")
        message = _challenge(hello[:32], approval_digest, request)
        client.sendall(_ed25519(read_private(signing_key), message))
        return client.recv(131072).decode("utf-8")


class Authority:
    def __init__(self, ledger, registration, pairing: dict):
        self.db = ledger.db
        tolerance = pairing.get("clock_skew_tolerance_seconds", DEFAULT_CLOCK_SKEW_TOLERANCE_SECONDS)
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0 or tolerance > 3600:
            raise RemoteError("emergency_profile_invalid")
        self.clock_skew_tolerance_seconds = float(tolerance)

        signed = SignedApproval.model_validate_json(read_private(pairing["approval_file"]))
        self.approval = signed.approval
        self.profile = profile = signed.approval.profile
        self.digest = delivery_digest(self.approval)
        self.public_key = read_private(pairing["administrator_public_key_file"])
        owner = read_private(pairing["owner_public_key_file"])
        _ed25519(owner, self.digest.encode("ascii"), bytes.fromhex(signed.signature))
        if (
            owner == self.public_key
            or profile.owner_user_id != pairing["owner_user_id"]
            or self.approval.administrator_key_digest != "sha256:" + hashlib.sha256(self.public_key).hexdigest()
            or profile.installation_id != registration.installation_id
            or profile.executor_instance != registration.executor_instance
        ):
            raise RemoteError("emergency_profile_invalid")
        with ledger.transaction():
            self.db.execute(
                "INSERT INTO emergency_profiles(id,revision,digest) VALUES (?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,digest=excluded.digest,revoked_at=NULL "
                "WHERE excluded.revision>revision",
                (profile.profile_id, profile.revision, self.digest),
            )

    def revoke(self) -> None:
        updated = self.db.execute(
            "UPDATE emergency_profiles SET revoked_at=coalesce(revoked_at,?) WHERE id=? AND digest=?",
            (datetime.now(UTC).isoformat(), self.profile.profile_id, self.digest),
        )
        if not updated.rowcount:
            raise RemoteError("emergency_profile_stale")

    def authenticate(self, peer, request) -> None:
        self.peer = peer
        self.check()
        nonce = secrets.token_bytes(32)
        peer.sendall(nonce + self.digest.encode("ascii"))
        message = _challenge(nonce, self.digest, request)
        signature = peer.recv(65)
        _ed25519(self.public_key, message, signature)
        self.proof = "sha256:" + hashlib.sha256(message + signature).hexdigest()
        self.check()

    def check(self) -> datetime:
        _, uid, _ = struct.unpack("iII", self.peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != self.profile.local_admin_uid:
            raise RemoteError("emergency_administrator_invalid")
        if not self.db.execute(
            "SELECT 1 FROM emergency_profiles WHERE id=? AND digest=? AND revoked_at IS NULL",
            (self.profile.profile_id, self.digest),
        ).fetchone():
            raise RemoteError("emergency_profile_revoked_or_stale")

        now = datetime.now(UTC)
        if self.approval.approval_scope == "cross_reboot":
            # 跨重启授权在主机重启后继续生效，严格按签名签发时间与有效期核对。
            skew = timedelta(seconds=self.clock_skew_tolerance_seconds)
            if now + skew < self.approval.attested_at:
                raise RemoteError("emergency_clock_untrusted")
            if now < self.profile.valid_from or now >= self.profile.valid_until:
                raise RemoteError("emergency_profile_expired")
            return now

        elapsed = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1000 - self.approval.boottime_us
        projected = self.approval.attested_at + timedelta(microseconds=elapsed)
        if (
            elapsed < 0
            or self.approval.boot_id != _boot()
            or abs((now - projected).total_seconds()) > self.clock_skew_tolerance_seconds
        ):
            raise RemoteError("emergency_clock_untrusted")
        if min(now, projected) < self.profile.valid_from or max(now, projected) >= self.profile.valid_until:
            raise RemoteError("emergency_profile_expired")
        return max(now, projected)
