"""为通用正式验收启动隔离容器栈，支持容器内命令执行与临时测试容器。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from time import monotonic
from uuid import uuid4

from modules.artifacts.content_store import ArtifactStore
from modules.builds.toolchain import DOCKER, ProbeFailure, private_directory
from modules.execution.development_storage import StorageAdmission
from modules.execution.docker_endpoint import socket_path
from modules.execution.resource_envelopes import ENVELOPE
from modules.integration.verification import verification_spec
from modules.platform_paths import state_path
from modules.compose.validation_recipe import build_runtime
from modules.workflow.hooks import register_hook
from packages.contracts.integration.candidates import FixedCandidateRecord
from packages.contracts.releases.build_records import BuildView
from packages.contracts.workspaces.git import workspace_path

from .artifact_environment_docker import ENVIRONMENT, METHOD, engine, metadata
from .candidate_preview_docker import CandidatePreviewDocker
from . import candidate_stack
from .candidate_stack import CandidateStackLifecycle

_EPHEMERAL_MEMORY = 1024 * 1024**2
_EPHEMERAL_CPU_QUOTA = 100000
_EPHEMERAL_PIDS_LIMIT = 256
_MAX_EXEC_CAPTURE_BYTES = 2 * 1024 * 1024
_ENV_KEY_RE = re.compile(r"[^A-Z0-9]+")


def _docker_public_dir() -> Path:
    directory = state_path("artifact-public-docker")
    private_directory(directory)
    if (directory / "config.json").exists():
        raise ProbeFailure("artifact_environment_public_docker_config_not_empty")
    return directory


def _is_playwright_command(command: Sequence[str]) -> bool:
    return any("playwright" in part.lower() or "chromium" in part.lower() for part in command)


def _find_local_playwright_image() -> str | None:
    try:
        images = engine("GET", "/images/json")
    except ProbeFailure:
        return None
    if not isinstance(images, list):
        return None
    for item in images:
        for tag in item.get("RepoTags") or ():
            if isinstance(tag, str) and "playwright" in tag.lower() and tag != "<none>:<none>":
                return tag
    return None


def _run_docker_capture(args: list[str], *, timeout_seconds: int) -> dict:
    started = monotonic()
    try:
        proc = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=ENVIRONMENT, timeout=max(1, int(timeout_seconds)), check=False,
        )
        duration_ms = max(0, int((monotonic() - started) * 1000))
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout[:_MAX_EXEC_CAPTURE_BYTES],
            "stderr": proc.stderr[:_MAX_EXEC_CAPTURE_BYTES],
            "timed_out": False,
            "duration_ms": duration_ms,
        }
    except subprocess.TimeoutExpired as error:
        duration_ms = max(0, int((monotonic() - started) * 1000))
        stdout = error.stdout if isinstance(error.stdout, bytes) else (error.stdout or "").encode("utf-8", errors="replace")
        stderr = error.stderr if isinstance(error.stderr, bytes) else (error.stderr or "").encode("utf-8", errors="replace")
        return {
            "returncode": None,
            "stdout": stdout[:_MAX_EXEC_CAPTURE_BYTES],
            "stderr": stderr[:_MAX_EXEC_CAPTURE_BYTES],
            "timed_out": True,
            "duration_ms": duration_ms,
        }
    except OSError as error:
        duration_ms = max(0, int((monotonic() - started) * 1000))
        return {
            "returncode": None,
            "stdout": b"",
            "stderr": str(error).encode("utf-8", errors="replace"),
            "timed_out": False,
            "duration_ms": duration_ms,
            "error": "docker_exec_unavailable",
        }


class CandidateVerification:
    """组合 CandidateStackLifecycle 与 CandidatePreviewDocker 执行通用候选验收。"""

    profile = "generic-candidate-verification-r1"
    operation_prefix = "candidate-verification-"
    envelope = ENVELOPE

    def __init__(
        self,
        *,
        operation_id: str,
        candidate: FixedCandidateRecord,
        build: BuildView,
        store: ArtifactStore,
        admission: StorageAdmission,
        start_gate=None,
        candidate_files: Mapping[str, bytes] | None = None,
    ):
        definition = build.record.fixed_inputs.definition
        preview_entries = definition.preview.all_entries()

        def _runtime_factory(*args, **kwargs):
            if len(args) == 1 and not kwargs and hasattr(args[0], "binding_digest"):
                stack = args[0]
                op_id = stack.operation_id
                b_digest = stack.binding_digest
                grp = stack.group
                directory = stack.directory
                artifacts = stack.artifacts
                services = getattr(stack, "services", None)
            elif args:
                op_id, b_digest, grp, directory, artifacts = args[:5]
                services = args[5] if len(args) > 5 else kwargs.get("services")
            else:
                op_id = kwargs["operation_id"]
                b_digest = kwargs["binding_digest"]
                grp = kwargs["group"]
                directory = kwargs["directory"]
                artifacts = kwargs["artifacts"]
                services = kwargs.get("services")
            if services is None:
                services = build_runtime(definition, build.content.artifacts).services
            return CandidatePreviewDocker(
                op_id,
                b_digest,
                grp,
                directory,
                artifacts,
                services=services,
                output_roles=definition.output_roles,
                preview_entries=preview_entries,
                migration_config=definition.migration_config,
                network_mode="verification",
            )

        self.operation_id = operation_id
        self.candidate = candidate
        self.build = build
        self.candidate_files = candidate_files
        self.ready: dict | None = None
        self.stack = CandidateStackLifecycle(
            operation_id=operation_id,
            operation_prefix=self.operation_prefix,
            profile=self.profile,
            envelope=self.envelope,
            candidate=candidate,
            build=build,
            store=store,
            admission=admission,
            start_gate=start_gate,
            runtime_factory=_runtime_factory,
        )

    @property
    def directory(self) -> Path:
        return self.stack.directory

    @property
    def runtime(self):
        return self.stack.runtime

    @property
    def group(self):
        return self.stack.group

    @property
    def artifacts(self):
        return self.stack.artifacts

    def _gate(self) -> None:
        gate = getattr(self.stack, "_gate", None) or getattr(self.stack, "gate", None)
        if callable(gate):
            gate()

    def prepare(self) -> dict:
        return self.stack.prepare()

    def observe(self) -> dict:
        return self.stack.observe()

    def stop(self) -> dict:
        return self.stack.stop()

    @contextmanager
    def serve(self):
        if self.directory.exists():
            raise ProbeFailure("verification_round_reconciliation_required")
        try:
            self.ready = self.prepare()
            if self.ready.get("host_ports_published"):
                raise ProbeFailure("verification_container_port_published")
            yield {
                "network_id": self.ready["network_id"],
                "host_ports_published": self.ready["host_ports_published"],
                "containers": self.ready["containers"],
                "targets": self.ready["targets"],
            }
        finally:
            if self.directory.exists():
                try:
                    self.stop()
                except (OSError, ValueError, ProbeFailure):
                    raise ProbeFailure("verification_cleanup_unconfirmed") from None

    def prepare_phase(self, phase: str) -> dict:
        self._gate()
        spec = verification_spec(self.build.record.fixed_inputs.definition)
        if phase not in spec.phases:
            raise ProbeFailure("verification_phase_invalid")
        if self.ready is None:
            raise ProbeFailure("verification_healthy_instance_unconfirmed")
        current = self.observe()
        if current.get("state") != "ready" or current.get("network_id") != self.ready["network_id"]:
            raise ProbeFailure("verification_healthy_instance_unconfirmed")
        return {
            "phase": phase,
            "network_id": current["network_id"],
            "containers": current["containers"],
            "targets": current["targets"],
        }

    def exec_in_service(
        self,
        service: str,
        command: Sequence[str],
        working_dir: str = ".",
        timeout_seconds: int = 60,
    ) -> dict:
        self._gate()
        if self.ready is None or service not in self.ready.get("containers", {}):
            raise ProbeFailure("verification_service_not_found")
        container_id = self.ready["containers"][service]["container_id"]
        docker_dir = _docker_public_dir()
        args = [DOCKER, "--config", str(docker_dir), "--host", "unix://" + socket_path(), "exec"]
        if working_dir and working_dir != ".":
            base_dir = metadata(container_id, self.operation_id)["Config"].get("WorkingDir") or "/"
            resolved = str(PurePosixPath(base_dir) / workspace_path(working_dir))
            args.extend(["-w", resolved])
        args.append(container_id)
        args.extend(command)
        return _run_docker_capture(args, timeout_seconds=timeout_seconds)

    def _ephemeral_image(self, command: Sequence[str]) -> str:
        if _is_playwright_command(command):
            configured = os.environ.get("CLOUDHELM_ACCEPTANCE_PLAYWRIGHT_IMAGE", "").strip()
            if configured:
                return configured
            found = _find_local_playwright_image()
            if found:
                return found
        configured_test = os.environ.get("CLOUDHELM_ACCEPTANCE_TEST_IMAGE", "").strip()
        if configured_test:
            return configured_test
        definition = self.build.record.fixed_inputs.definition
        entry = definition.entry_service or definition.output_roles[0]
        if entry in self.artifacts:
            return self.artifacts[entry].manifest_digest
        first_role = next(iter(self.artifacts))
        return self.artifacts[first_role].manifest_digest

    def _ephemeral_env(self) -> list[str]:
        env = ["CI=1", "LANG=C.UTF-8", "LC_ALL=C.UTF-8"]
        targets = (self.ready or {}).get("targets") or {}
        definition = self.build.record.fixed_inputs.definition
        entry = definition.entry_service or (next(iter(targets)) if targets else None)
        if entry and entry in targets and targets[entry].get("port"):
            env.append(f"CLOUDHELM_BASE_URL=http://{entry}:{targets[entry]['port']}")
        for role, info in sorted(targets.items()):
            port = info.get("port")
            if port:
                key = _ENV_KEY_RE.sub("_", role.upper()).strip("_")
                env.append(f"CLOUDHELM_SERVICE_{key}_URL=http://{role}:{port}")
        return env

    def _materialize_ephemeral_source(self, target_dir: Path, files: Mapping[str, bytes]) -> None:
        # target_dir 位于仅当前 Runner 属主可进入的 0700 目录内；
        # 显式赋予 rwxrwxrwx / rw-rw-rw- 确保标准测试镜像在 CapDrop=ALL 下不论 UID 为 0 或非 root 均可读写 /workspace。
        target_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(target_dir, 0o777)
        for rel_path, content in files.items():
            clean = workspace_path(rel_path)
            dest = target_dir / clean
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            cur = dest.parent
            while cur != target_dir and target_dir in cur.parents:
                os.chmod(cur, 0o777)
                cur = cur.parent
            dest.write_bytes(content)
            is_exec = clean.endswith(".sh") or content.startswith(b"#!")
            os.chmod(dest, 0o777 if is_exec else 0o666)

    def run_ephemeral_command(
        self,
        command: Sequence[str],
        working_dir: str = ".",
        timeout_seconds: int = 60,
        *,
        candidate_files: Mapping[str, bytes] | None = None,
    ) -> dict:
        self._gate()
        if self.ready is None or not self.ready.get("network_id"):
            raise ProbeFailure("verification_healthy_instance_unconfirmed")
        files = candidate_files if candidate_files is not None else self.candidate_files
        image = self._ephemeral_image(command)
        run_tag = uuid4().hex[:12]
        src_dir: Path | None = None
        container_id: str | None = None
        mounts: list[dict] = []
        work_dir = "/"
        try:
            if files is not None:
                src_dir = self.directory / f"ephemeral-{run_tag}"
                self._materialize_ephemeral_source(src_dir, files)
                mounts.append({
                    "Type": "bind",
                    "Source": str(src_dir),
                    "Target": "/workspace",
                    "ReadOnly": False,
                })
                work_dir = "/workspace" if not working_dir or working_dir == "." else str(
                    PurePosixPath("/workspace") / workspace_path(working_dir)
                )
            elif working_dir and working_dir != ".":
                work_dir = str(PurePosixPath("/") / workspace_path(working_dir))

            host_config: dict = {
                "NetworkMode": self.ready["network_id"],
                "CgroupParent": self.group.unit,
                "Memory": _EPHEMERAL_MEMORY,
                "MemorySwap": _EPHEMERAL_MEMORY,
                "CpuPeriod": 100000,
                "CpuQuota": _EPHEMERAL_CPU_QUOTA,
                "PidsLimit": _EPHEMERAL_PIDS_LIMIT,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=128m"},
                "IpcMode": "private",
                "RestartPolicy": {"Name": "no"},
            }
            if mounts:
                host_config["Mounts"] = mounts

            payload = {
                "Image": image,
                "Cmd": list(command),
                "WorkingDir": work_dir,
                "Env": self._ephemeral_env(),
                "Labels": {
                    "cloudhelm.method": METHOD,
                    "cloudhelm.operation_id": self.operation_id,
                    "cloudhelm.role": f"ephemeral-{run_tag}",
                },
                "HostConfig": host_config,
            }
            created = engine("POST", f"/containers/create?name=ch-verify-{run_tag}", payload)
            container_id = created["Id"]
            docker_dir = _docker_public_dir()
            return _run_docker_capture(
                [DOCKER, "--config", str(docker_dir), "--host", "unix://" + socket_path(),
                 "start", "-a", container_id],
                timeout_seconds=timeout_seconds,
            )
        finally:
            if container_id is not None:
                try:
                    engine("POST", f"/containers/{container_id}/stop?t=5", expected=(204, 304, 404))
                except ProbeFailure:
                    pass
                try:
                    engine("DELETE", f"/containers/{container_id}?force=1&v=1", expected=(204, 404))
                except ProbeFailure:
                    pass
            if src_dir is not None and src_dir.exists():
                shutil.rmtree(src_dir, ignore_errors=True)


def _create_candidate_verifier(**kwargs) -> CandidateVerification:
    return CandidateVerification(**kwargs)


def _reclaim_stopped_candidate_data(
    admission: StorageAdmission,
    operation_id: str,
    resource_binding: str,
) -> None:
    candidate_stack.reclaim_stopped_data(
        admission,
        CandidateVerification.operation_prefix,
        operation_id,
        resource_binding,
    )


register_hook("verification.create_candidate_verifier", _create_candidate_verifier)
register_hook("verification.reclaim_stopped_candidate_data", _reclaim_stopped_candidate_data)
