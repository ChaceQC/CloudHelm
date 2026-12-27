"""通用多服务/单容器开发环境物理运行时。"""

from __future__ import annotations

import os
import re
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import rfc8785

from modules.workspaces.candidate_writers import process_start_ticks
from modules.common.safe_paths import PrivateRoot, directory_at
from modules.common.errors import WorkspaceFileError
from packages.contracts.sandboxes.development import (
    DisposeWorkspaceDevelopmentEnvironment,
    PrepareWorkspaceDevelopmentEnvironment,
    ResetWorkspaceDevelopmentData,
    ResumeWorkspaceDevelopmentEnvironment,
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentEnvironmentSpec,
    WorkspaceDevelopmentProbeFact,
    WorkspaceDevelopmentRunnerIdentity,
    WorkspaceDevelopmentRuntimeFact,
    WorkspaceDevelopmentStopFact,
    workspace_development_operation_digest,
)
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import WorkspaceBinding, content_digest

from modules.builds.toolchain import DockerClient, ProbeFailure, private_directory
from modules.execution.development_storage import DevelopmentStorage
from modules.execution.engineering_registry import EngineeringStorage
from .artifact_environment_docker import EnvironmentGroup
from .workspace_development_bootstrap import idle_dev_command
from .workspace_development_dependencies import (
    WorkspaceDependencyCacheReceipt,
    prepare_workspace_dependency_cache,
    run_setup_commands,
)
from .workspace_development_docker import WorkspaceDevelopmentDocker
from .workspace_development_inputs import (
    ResolvedDevService,
    WorkspaceDevelopmentPlan,
    resolve_workspace_development_plan,
    workspace_storage_id,
)
from .workspace_development_journal import RUNTIME_FINGERPRINT_SCHEMA, diff_runtime_fingerprints
from .workspace_development_probe import container_process_id, probe_service_health
from .workspace_development_recipe import SUPPORTED_PROFILES, cache_config_for_ecosystem
from .workspace_development_source import RUNTIME_DIRECTORY, WorkspaceSourceObservation, observe_workspace_source

_MAX_DOCKERFILE_BYTES = 256 * 1024
_ASPECT_LABELS = {
    "fingerprint_missing": "缺少环境指纹记录",
    "topology": "服务拓扑已变更",
    "lockfile": "依赖锁文件已变更",
    "cache_mounts": "依赖缓存挂载已变更",
    "setup_commands": "初始化命令已变更",
    "dockerfile": "Dockerfile 已变更",
    "service_config": "服务配置已变更",
    "migration": "数据库迁移版本已变更",
    "unmounted_build_service": "存在未挂载工作区的构建型服务",
    "network_missing": "隔离网络不存在",
    "missing_container": "部分服务容器不存在",
    "container_stopped": "部分服务容器已停止",
}


def _is_custom_resident_service(service: ResolvedDevService) -> bool:
    """挂载工作区且声明了非空闲常驻启动命令的服务在源码改动后需要重启以重新加载代码。"""
    return bool(service.mount_workspace and service.command and list(service.command) != idle_dev_command())


def _planned_cache_mounts(storage: EngineeringStorage, plan: WorkspaceDevelopmentPlan) -> tuple[tuple[str, str], ...]:
    base_root = Path(storage.cache_root) / "dev-deps"
    hash_suffix = (
        plan.dependency_cache_key.removeprefix("sha256:")[:32]
        if plan.dependency_cache_key
        else "default"
    )
    mounts: list[tuple[str, str]] = []
    seen_targets: set[str] = set()
    for ecosystem in plan.cache_ecosystems or ("generic",):
        dir_name, container_path, _ = cache_config_for_ecosystem(ecosystem)
        if container_path in seen_targets:
            continue
        seen_targets.add(container_path)
        mounts.append((str(base_root / dir_name / hash_suffix), container_path))
    return tuple(mounts)


def _service_signature(service: ResolvedDevService) -> str:
    payload = {
        "name": service.name,
        "image": service.image,
        "dockerfile": service.dockerfile,
        "build_context": service.build_context,
        "command": list(service.command),
        "working_dir": service.working_dir,
        "environment": [list(item) for item in service.environment],
        "ports": list(service.ports),
        "mount_workspace": service.mount_workspace,
        "depends_on": list(service.depends_on),
        "healthcheck_kind": service.healthcheck_kind,
        "healthcheck_path": service.healthcheck_path,
        "healthcheck_port": service.healthcheck_port,
        "healthcheck_status_min": service.healthcheck_status_min,
        "healthcheck_status_max": service.healthcheck_status_max,
        "healthcheck_command": list(service.healthcheck_command),
    }
    return content_digest(rfc8785.dumps(payload))


def _dockerfile_digest(workspace_source: str, rel_path: str) -> str:
    source_root = Path(workspace_source).resolve()
    target = source_root / rel_path
    if target.is_symlink() or not target.is_file():
        return "missing"
    resolved = target.resolve()
    if not resolved.is_relative_to(source_root):
        return "missing"
    raw = resolved.read_bytes()
    if len(raw) > _MAX_DOCKERFILE_BYTES:
        raise ProbeFailure("workspace_development_dockerfile_too_large")
    return content_digest(raw)


def compute_runtime_fingerprint(
    storage: EngineeringStorage,
    workspace_source: str,
    plan: WorkspaceDevelopmentPlan,
    *,
    cache_mounts: tuple[tuple[str, str], ...] | None = None,
) -> dict:
    """计算轻量开发环境指纹，用于区分纯源码改动与需要重建/重装依赖的结构变化。"""
    resolved_mounts = cache_mounts if cache_mounts is not None else _planned_cache_mounts(storage, plan)
    dockerfile_digests = {
        svc.name: _dockerfile_digest(workspace_source, svc.dockerfile)
        for svc in plan.services
        if svc.dockerfile
    }
    service_signatures = {svc.name: _service_signature(svc) for svc in plan.services}
    return {
        "schema_revision": RUNTIME_FINGERPRINT_SCHEMA,
        "profile_revision": plan.profile_revision,
        "primary_service": plan.primary_service,
        "service_order": [svc.name for svc in plan.services],
        "dockerfile_digests": dockerfile_digests,
        "original_lock_digest": plan.original_lock_digest,
        "service_signatures": service_signatures,
        "setup_commands": [list(cmd) for cmd in plan.setup_commands],
        "cache_mounts": [list(pair) for pair in resolved_mounts],
    }


def _invoke_gate(gate, operation_id: str) -> None:
    if gate is not None:
        gate(operation_id)


def _safe_id(value: str, pattern: str, category: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ProbeFailure(category)


def _private_child(parent_fd: int, name: str, device: int, *, create: bool) -> int:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", name) or name in {".", ".."}:
        raise ProbeFailure("workspace_development_directory_name_invalid")
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            raise ProbeFailure("workspace_development_runtime_already_exists") from None
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
        state = os.fstat(descriptor)
        if state.st_dev != device or state.st_uid != os.geteuid() or state.st_mode & 0o077:
            os.close(descriptor)
            raise ProbeFailure("workspace_development_private_directory_mismatch")
        if create:
            os.fchmod(descriptor, 0o700)
        return descriptor
    except ProbeFailure:
        raise
    except OSError:
        raise ProbeFailure("workspace_development_private_directory_unavailable") from None


class WorkspaceDevelopmentRuntime:
    """管理单个工作区通用开发环境的容器生命周期、依赖缓存与观测事实。"""

    def __init__(self, spec: WorkspaceDevelopmentEnvironmentSpec, *, runner_id: str | None = None):
        if type(spec) is not WorkspaceDevelopmentEnvironmentSpec:
            raise ProbeFailure("workspace_development_spec_required")
        self.spec = spec
        self.binding = spec.binding
        self.runner_id = runner_id or "controlled-dev-runner-" + spec.storage_ref.storage_id[-16:]
        self.runner_generation = 0
        self.pin_context = None
        self.pin = None
        self.pinned_storage: EngineeringStorage | None = None
        self.group = EnvironmentGroup(spec.storage_ref.storage_id)
        self.client: DockerClient | None = None
        self.docker: WorkspaceDevelopmentDocker | None = None
        self.plan: WorkspaceDevelopmentPlan | None = None
        self.cache_receipt: WorkspaceDependencyCacheReceipt | None = None
        self.prepare_operation_id: str | None = None
        self.latest_operation_id: str | None = None
        self.latest_request_digest: str | None = None
        self.runtime_directory: Path | None = None
        self.data_directory: Path | None = None
        self._runtime_fd = -1
        self._workspace_root: PrivateRoot | None = None
        self._workspace_files_fd = -1
        self.workspace_source: str | None = None
        self.state = "preparing"
        self.data_generation = spec.data_generation
        self.last_source_digest: str | None = None
        self.last_process_id: str | None = None
        self.runtime_fingerprint: dict | None = None

    def acquire_storage_pin(self) -> None:
        if self.pin is not None:
            self.pin.observe()
            return
        try:
            self.pin_context = DevelopmentStorage(self.spec.storage_ref.storage_id).pin_ref(
                self.spec.storage_ref, requested_bytes=0,
            )
            self.pin = self.pin_context.__enter__()
            data_root = self.pin.directory.parent
            self.pinned_storage = EngineeringStorage(
                admission=self.pin,
                git_root=data_root / "git",
                workspace_root=data_root / "workspace",
                cache_root=data_root / "cache",
                archive_root=data_root / "archive",
            )
            self.pin.observe()
            self.runner_generation = process_start_ticks(os.getpid())
        except Exception as error:
            if self.pin_context is not None:
                try:
                    self.pin_context.__exit__(type(error), error, error.__traceback__)
                except Exception:
                    pass
            self.pin_context = self.pin = None
            raise ProbeFailure("workspace_development_storage_pin_unavailable") from None

    def _hold_pin(self, storage: EngineeringStorage) -> None:
        if self.pin is not None:
            self.pin.observe()
            return
        try:
            owner = DevelopmentStorage(self.spec.storage_ref.storage_id)
            self.pin_context = owner.pin_admission(storage.admission)
            self.pin = self.pin_context.__enter__()
            data_root = self.pin.directory.parent
            self.pinned_storage = EngineeringStorage(
                admission=self.pin,
                git_root=data_root / "git",
                workspace_root=data_root / "workspace",
                cache_root=data_root / "cache",
                archive_root=data_root / "archive",
            )
            self.runner_generation = process_start_ticks(os.getpid())
        except Exception:
            if self.pin_context is not None:
                try:
                    self.pin_context.__exit__(None, None, None)
                except Exception:
                    pass
            self.pin_context = self.pin = None
            raise ProbeFailure("workspace_development_storage_pin_unavailable") from None

    def _validate_storage(self, storage: EngineeringStorage) -> None:
        try:
            storage.observe()
            snapshot = storage.admission.snapshot
            registration = snapshot.registration
            if (
                registration.storage_id != self.spec.storage_ref.storage_id
                or registration.instance_revision != self.spec.storage_ref.instance_revision
                or snapshot.purpose != "workspace"
                or storage.workspace_root != self.pinned_storage.workspace_root
                or storage.cache_root != self.pinned_storage.cache_root
            ):
                raise ProbeFailure("workspace_development_storage_reference_mismatch")
            if self.pin is not None:
                self.pin.observe()
        except ProbeFailure:
            raise
        except Exception:
            raise ProbeFailure("workspace_development_storage_admission_required") from None

    def _validate_spec(self, spec: WorkspaceDevelopmentEnvironmentSpec) -> None:
        if (
            type(spec) is not WorkspaceDevelopmentEnvironmentSpec
            or spec.environment_id != self.spec.environment_id
            or spec.storage_ref != self.spec.storage_ref
            or spec.profile_revision not in SUPPORTED_PROFILES
            or spec.source_mount != "workspace_read_only_dynamic"
            or spec.file_mutation_authority != "controlled_workspace_service"
        ):
            raise ProbeFailure("workspace_development_spec_invalid")

    def _open_runtime_directories(self, storage: EngineeringStorage, *, create: bool) -> None:
        if self._runtime_fd >= 0:
            return
        root = PrivateRoot(storage.workspace_root)
        envs_fd = runtime_fd = -1
        try:
            with root.exclusive() as root_fd:
                try:
                    envs_fd = os.open(
                        RUNTIME_DIRECTORY,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                        dir_fd=root_fd,
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(RUNTIME_DIRECTORY, 0o700, dir_fd=root_fd)
                    envs_fd = os.open(
                        RUNTIME_DIRECTORY,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                        dir_fd=root_fd,
                    )
                envs_info = os.fstat(envs_fd)
                if envs_info.st_dev != os.fstat(root_fd).st_dev or envs_info.st_uid != os.geteuid() or envs_info.st_mode & 0o077:
                    raise ProbeFailure("workspace_development_runtime_root_invalid")
                if create:
                    os.fchmod(envs_fd, 0o700)
                runtime_fd = _private_child(envs_fd, self.spec.environment_id, envs_info.st_dev, create=create)
                runtime_path = Path(os.readlink(f"/proc/self/fd/{runtime_fd}"))
                expected = Path(storage.workspace_root) / RUNTIME_DIRECTORY / self.spec.environment_id
                if runtime_path != expected:
                    raise ProbeFailure("workspace_development_runtime_path_mismatch")
                self._runtime_fd = runtime_fd
                runtime_fd = -1
                self.runtime_directory = runtime_path
                self.data_directory = runtime_path / "data"
                if create:
                    private_directory(self.data_directory)
        except ProbeFailure:
            raise
        except (OSError, ValueError, WorkspaceFileError):
            raise ProbeFailure("workspace_development_runtime_directory_unavailable") from None
        finally:
            root.close()
            for descriptor in (envs_fd, runtime_fd):
                if descriptor >= 0:
                    os.close(descriptor)

    def _open_workspace_files(self, storage: EngineeringStorage, binding: WorkspaceBinding) -> WorkspaceSourceObservation:
        self._validate_storage(storage)
        observed = observe_workspace_source(storage, binding, resolve_migration=True)
        if self._workspace_files_fd >= 0:
            if observed.source_path != self.workspace_source:
                raise ProbeFailure("workspace_development_source_path_changed")
            return observed
        root = PrivateRoot(storage.workspace_root)
        files_fd = -1
        try:
            with root.exclusive() as root_fd:
                workspace_id = workspace_storage_id(binding)
                with directory_at(root_fd, workspace_id) as ws_fd, directory_at(ws_fd, "files") as source_fd:
                    files_fd = os.dup(source_fd)
                    source = os.readlink(f"/proc/self/fd/{files_fd}")
            if source != observed.source_path:
                raise ProbeFailure("workspace_development_source_path_mismatch")
            self._workspace_root, self._workspace_files_fd, self.workspace_source = root, files_fd, source
            return observed
        except ProbeFailure:
            if files_fd >= 0:
                os.close(files_fd)
            root.close()
            raise
        except (OSError, ValueError, WorkspaceFileError):
            if files_fd >= 0:
                os.close(files_fd)
            root.close()
            raise ProbeFailure("workspace_development_source_view_unavailable") from None

    def _make_client(self, *, create: bool = True) -> DockerClient:
        if self.runtime_directory is None:
            raise ProbeFailure("workspace_development_runtime_directory_required")
        root = self.runtime_directory / "docker-client"
        if create:
            private_directory(root)
        elif not root.is_dir():
            raise ProbeFailure("workspace_development_docker_config_unavailable")
        config = root / "docker-public"
        try:
            if not config.exists():
                if not create:
                    raise ProbeFailure("workspace_development_docker_config_unavailable")
                os.mkdir(config, 0o700)
            state = config.lstat()
            if not stat.S_ISDIR(state.st_mode) or state.st_uid != os.geteuid() or state.st_mode & 0o077:
                raise ProbeFailure("workspace_development_docker_config_unavailable")
        except ProbeFailure:
            raise
        except OSError:
            raise ProbeFailure("workspace_development_docker_config_unavailable") from None
        self.client = DockerClient(config)
        return self.client

    def _make_docker(self, plan: WorkspaceDevelopmentPlan, receipt: WorkspaceDependencyCacheReceipt | None = None) -> WorkspaceDevelopmentDocker:
        if self.client is None or self.runtime_directory is None or self.workspace_source is None or self.prepare_operation_id is None:
            raise ProbeFailure("workspace_development_docker_composition_incomplete")
        self.docker = WorkspaceDevelopmentDocker(
            client=self.client,
            environment_id=self.spec.environment_id,
            scope_id=workspace_runtime_scope_id(self.binding),
            operation_id=self.prepare_operation_id,
            cgroup_parent=self.group.unit,
            cgroup_path=self.group.path,
            runtime_directory=self.runtime_directory,
            workspace_source=self.workspace_source,
            services=plan.services,
            profile_revision=plan.profile_revision,
            primary_service=plan.primary_service,
            cache_mounts=() if receipt is None else receipt.cache_mounts,
            cache_env=() if receipt is None else receipt.cache_env,
        )
        return self.docker

    def dependency_evidence(self) -> dict:
        receipt = self.cache_receipt
        if receipt is None:
            raise ProbeFailure("workspace_development_dependency_evidence_unavailable")
        return {
            "reused": receipt.reused,
            "lock_digest": receipt.lock_digest,
            "dependency_cache_key": receipt.cache_key,
            "cache_mounts": [target for _, target in receipt.cache_mounts],
        }

    def _runner(self, operation_id: str, binding: WorkspaceBinding, source_digest: str, evidence: dict) -> WorkspaceDevelopmentRunnerIdentity:
        observation_id = uuid4().hex
        digest = content_digest(rfc8785.dumps({
            "observation_id": observation_id,
            "operation_id": operation_id,
            "environment_id": self.spec.environment_id,
            "runner_id": self.runner_id,
            "runner_generation": self.runner_generation,
            "binding": binding.model_dump(mode="json"),
            "source_manifest_digest": source_digest,
            "evidence": evidence,
        }))
        return WorkspaceDevelopmentRunnerIdentity(
            runner_id=self.runner_id,
            runner_generation=self.runner_generation,
            observation_id=observation_id,
            observation_digest=digest,
            observed_at=datetime.now(UTC),
        )

    def _wait_ready(
        self,
        storage: EngineeringStorage,
        spec: WorkspaceDevelopmentEnvironmentSpec,
        plan: WorkspaceDevelopmentPlan,
        expected_source_digest: str,
    ) -> tuple[WorkspaceSourceObservation, str, dict | None]:
        if self.docker is None or self.client is None:
            raise ProbeFailure("workspace_development_runtime_not_started")
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            storage.observe()
            if self.pin is not None:
                self.pin.observe()
            before = observe_workspace_source(storage, spec.binding)
            if before.source_path != self.workspace_source or before.manifest_digest != expected_source_digest:
                raise ProbeFailure("workspace_development_source_spec_stale")
            try:
                probe_report = None
                for service in plan.services:
                    self.docker.verify_container(service.name, require_running=True)
                    ip = self.docker.container_ip(service.name)
                    report = probe_service_health(self.client, self.docker.containers[service.name], service, ip)
                    if report is not None and (service.name == plan.primary_service or probe_report is None):
                        probe_report = report
                primary_name = plan.primary_service
                primary_inspect = self.docker.inspect(primary_name)
                process_id = container_process_id(
                    self.docker.containers[primary_name], primary_inspect, self.group.path,
                )
                after = observe_workspace_source(storage, spec.binding)
                if after.source_path != before.source_path or after.manifest_digest != before.manifest_digest:
                    raise ProbeFailure("workspace_development_probe_source_unstable")
                return after, process_id, probe_report
            except ProbeFailure as failure:
                if failure.category not in {
                    "workspace_development_http_probe_not_ready",
                    "workspace_development_tcp_probe_not_ready",
                    "workspace_development_exec_probe_not_ready",
                    "workspace_development_server_process_identity_unconfirmed",
                }:
                    raise
            time.sleep(0.5)
        raise ProbeFailure("workspace_development_application_readiness_timeout")

    def _ready_observation(
        self,
        operation_id: str,
        request_digest: str,
        spec: WorkspaceDevelopmentEnvironmentSpec,
        source: WorkspaceSourceObservation,
        process_id: str,
        probe_report: dict | None,
        data_generation: int,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        evidence = {
            "source_manifest_digest": source.manifest_digest,
            "process_id": process_id,
            "services": list(spec.services),
            "probe": probe_report,
        }
        runner = self._runner(operation_id, spec.binding, source.manifest_digest, evidence)
        runtime_fact = WorkspaceDevelopmentRuntimeFact(
            status="running",
            process_id=process_id,
            runner=runner,
            binding=spec.binding,
            source_manifest_digest=source.manifest_digest,
        )
        health_probe = None
        if probe_report is not None:
            health_probe = WorkspaceDevelopmentProbeFact(
                path=probe_report.get("path", ""),
                service=probe_report.get("service"),
                outcome="passed",
                response_digest=probe_report["response_digest"],
                process_id=process_id,
                runner=runner,
                binding=spec.binding,
                source_manifest_digest=source.manifest_digest,
                observed_migration_revision=spec.migration_revision,
            )
        observation = WorkspaceDevelopmentEnvironmentObservation(
            environment_id=spec.environment_id,
            operation_id=operation_id,
            request_digest=request_digest,
            profile_revision=spec.profile_revision,
            binding=spec.binding,
            storage_ref=spec.storage_ref,
            source_manifest_digest=source.manifest_digest,
            services=spec.services,
            dev_image=spec.dev_image,
            setup_commands=spec.setup_commands,
            migration_revision=spec.migration_revision,
            data_revision=spec.data_revision,
            data_generation=data_generation,
            state="ready",
            runtime_fact=runtime_fact,
            health_probe=health_probe,
            ready_probe=None,
        )
        self.latest_operation_id, self.latest_request_digest = operation_id, request_digest
        self.binding, self.spec, self.data_generation = spec.binding, spec, data_generation
        self.last_source_digest, self.last_process_id, self.state = source.manifest_digest, process_id, "ready"
        return observation

    def prepare(
        self,
        request: PrepareWorkspaceDevelopmentEnvironment,
        storage: EngineeringStorage,
        *,
        gate=None,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        if type(request) is not PrepareWorkspaceDevelopmentEnvironment:
            raise ProbeFailure("workspace_development_prepare_request_required")
        if request.spec != self.spec or request.environment_id != self.spec.environment_id or request.binding != self.spec.binding:
            raise ProbeFailure("workspace_development_prepare_request_mismatch")
        self._validate_spec(self.spec)
        self._hold_pin(storage)
        self._validate_storage(storage)
        self.prepare_operation_id = request.operation_id
        self.latest_operation_id = request.operation_id
        self.latest_request_digest = workspace_development_operation_digest(request)
        _invoke_gate(gate, request.operation_id)
        self._open_runtime_directories(storage, create=True)
        source = self._open_workspace_files(storage, request.binding)
        if source.manifest_digest != self.spec.source_manifest_digest:
            raise ProbeFailure("workspace_development_prepare_source_digest_mismatch")
        plan = resolve_workspace_development_plan(storage, request.binding)
        self.plan = plan
        _invoke_gate(gate, request.operation_id)
        self._make_client(create=True)
        self.group.acquire()
        _invoke_gate(gate, request.operation_id)
        receipt = prepare_workspace_dependency_cache(request.binding, storage, plan)
        self.cache_receipt = receipt
        docker = self._make_docker(plan, receipt)
        docker.ensure_images()
        _invoke_gate(gate, request.operation_id)
        docker.create_network()
        for service in plan.services:
            _invoke_gate(gate, request.operation_id)
            docker.create_service(service)
            _invoke_gate(gate, request.operation_id)
            docker.start(service.name)
        if plan.setup_commands and plan.primary_service in docker.containers:
            _invoke_gate(gate, request.operation_id)
            primary_svc = docker.service_map[plan.primary_service]
            run_setup_commands(
                self.client,
                docker.containers[plan.primary_service],
                plan.setup_commands,
                working_dir=primary_svc.working_dir or "/workspace",
            )
        source, process_id, probe_report = self._wait_ready(
            storage, self.spec, plan, self.spec.source_manifest_digest,
        )
        self.runtime_fingerprint = compute_runtime_fingerprint(
            storage, self.workspace_source, plan, cache_mounts=receipt.cache_mounts,
        )
        has_stateful = any(not svc.mount_workspace for svc in plan.services)
        data_generation = max(1, self.spec.data_generation + 1) if has_stateful else self.spec.data_generation
        return self._ready_observation(
            request.operation_id, self.latest_request_digest, self.spec,
            source, process_id, probe_report, data_generation,
        )

    def discover(self, storage: EngineeringStorage, *, prepare_operation_id: str) -> WorkspaceDevelopmentRuntime:
        _safe_id(prepare_operation_id, r"workspace-dev-env-prepare-[0-9a-f]{32}", "workspace_development_prepare_operation_invalid")
        self._validate_spec(self.spec)
        self._hold_pin(storage)
        self._validate_storage(storage)
        self.prepare_operation_id = prepare_operation_id
        self._open_runtime_directories(storage, create=False)
        self._open_workspace_files(storage, self.binding)
        if self.client is None:
            self._make_client(create=False)
        self.group.resource_binding.observe()
        plan = resolve_workspace_development_plan(storage, self.binding)
        self.plan = plan
        scope_id = workspace_runtime_scope_id(self.binding)
        records = WorkspaceDevelopmentDocker.discover_owned(
            self.spec.environment_id, scope_id, operation_id=prepare_operation_id,
        )
        network = WorkspaceDevelopmentDocker.discover_network(
            self.spec.environment_id, scope_id, prepare_operation_id,
        )
        if records and network is None:
            raise ProbeFailure("workspace_development_network_missing_for_containers")
        self.docker = WorkspaceDevelopmentDocker(
            client=self.client,
            environment_id=self.spec.environment_id,
            scope_id=scope_id,
            operation_id=prepare_operation_id,
            cgroup_parent=self.group.unit,
            cgroup_path=self.group.path,
            runtime_directory=self.runtime_directory,
            workspace_source=self.workspace_source,
            services=plan.services,
            profile_revision=plan.profile_revision,
            primary_service=plan.primary_service,
        )
        self.docker.containers = {item["service"]: item["container_id"] for item in records}
        self.docker.network_id = None if network is None else network["network_id"]
        self.last_source_digest = observe_workspace_source(storage, self.binding).manifest_digest
        return self

    def _rebuild_single_service(self, service: ResolvedDevService, operation_id: str, gate) -> None:
        _invoke_gate(gate, operation_id)
        self.docker.ensure_service_image_for(service)
        if service.name in self.docker.containers:
            _invoke_gate(gate, operation_id)
            self.docker.stop(service.name)
            self.docker.remove_exited(service.name)
        _invoke_gate(gate, operation_id)
        self.docker.create_service(service)
        _invoke_gate(gate, operation_id)
        self.docker.start(service.name)

    def start_existing(
        self,
        request,
        storage: EngineeringStorage,
        *,
        current_spec: WorkspaceDevelopmentEnvironmentSpec | None = None,
        gate=None,
        previous_fingerprint: dict | None = None,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        if self.docker is None:
            raise ProbeFailure("workspace_development_environment_not_discovered")
        if type(request) is ResumeWorkspaceDevelopmentEnvironment:
            spec = request.spec
            data_generation = spec.data_generation
        elif type(request) is ResetWorkspaceDevelopmentData:
            if type(current_spec) is not WorkspaceDevelopmentEnvironmentSpec:
                raise ProbeFailure("workspace_development_reset_current_spec_required")
            spec = current_spec
            data_generation = spec.data_generation
        else:
            raise ProbeFailure("workspace_development_start_existing_request_invalid")
        self._validate_spec(spec)
        self._hold_pin(storage)
        self._validate_storage(storage)
        self.spec, self.binding, self.data_generation = spec, spec.binding, data_generation
        source = self._open_workspace_files(storage, spec.binding)
        if source.manifest_digest != spec.source_manifest_digest:
            raise ProbeFailure("workspace_development_source_spec_stale")
        if self.group.lock is None:
            self.group.acquire()
        plan = resolve_workspace_development_plan(storage, spec.binding)
        self.plan = plan
        receipt = prepare_workspace_dependency_cache(spec.binding, storage, plan)
        self.cache_receipt = receipt
        self.docker.services = plan.services
        self.docker.service_map = {svc.name: svc for svc in plan.services}
        self.docker.primary_service = plan.primary_service
        self.docker.cache_mounts = receipt.cache_mounts
        self.docker.cache_env = receipt.cache_env
        operation_id = request.operation_id
        self.latest_operation_id = operation_id
        self.latest_request_digest = workspace_development_operation_digest(request)

        current_fingerprint = compute_runtime_fingerprint(
            storage, self.workspace_source, plan, cache_mounts=receipt.cache_mounts,
        )
        baseline_fingerprint = previous_fingerprint if previous_fingerprint is not None else self.runtime_fingerprint
        diff = diff_runtime_fingerprints(baseline_fingerprint, current_fingerprint)
        changed_aspects = set(diff["changed_aspects"])
        planned_names = {svc.name for svc in plan.services}
        for obsolete in sorted(name for name in list(self.docker.containers) if name not in planned_names):
            _invoke_gate(gate, operation_id)
            self.docker.stop(obsolete)
            self.docker.remove_exited(obsolete)

        unmounted_build_services = {svc.name for svc in plan.services if svc.dockerfile and not svc.mount_workspace}
        running_map = {
            name: bool(self.docker.inspect(name)["State"].get("Running"))
            for name in self.docker.containers
            if name in planned_names
        }
        all_containers_present = planned_names.issubset(self.docker.containers)
        all_running = all_containers_present and all(running_map.get(name, False) for name in planned_names)

        if self.docker.network_id is None:
            _invoke_gate(gate, operation_id)
            self.docker.ensure_images()
            _invoke_gate(gate, operation_id)
            self.docker.create_network()
            for service in plan.services:
                if service.name not in self.docker.containers:
                    _invoke_gate(gate, operation_id)
                    self.docker.create_service(service)
                if not self.docker.inspect(service.name)["State"].get("Running"):
                    _invoke_gate(gate, operation_id)
                    self.docker.start(service.name)
            need_setup = bool(plan.setup_commands)
        elif not changed_aspects and all_running and not diff["removed_services"]:
            # 仅源码文件变动且全部容器运行中：跳过镜像准备与 setup_commands，仅按需重启常驻应用服务或重建未挂载工作区的构建服务。
            for service in plan.services:
                if service.name in unmounted_build_services:
                    self._rebuild_single_service(service, operation_id, gate)
                elif _is_custom_resident_service(service):
                    _invoke_gate(gate, operation_id)
                    self.docker.restart_service(service.name)
            need_setup = bool(plan.setup_commands) and type(request) is ResetWorkspaceDevelopmentData
        elif not changed_aspects and all_containers_present and not diff["removed_services"] and not unmounted_build_services:
            # 锁文件、Dockerfile、服务拓扑与初始化命令均未变（例如 suspend 后恢复）：直接拉起已停止容器，不重建镜像也不销毁中间件数据。
            for service in plan.services:
                if not running_map.get(service.name, False):
                    _invoke_gate(gate, operation_id)
                    self.docker.start(service.name)
                elif _is_custom_resident_service(service):
                    _invoke_gate(gate, operation_id)
                    self.docker.restart_service(service.name)
            need_setup = bool(plan.setup_commands) and type(request) is ResetWorkspaceDevelopmentData
        else:
            # 仅重建受 Dockerfile、服务配置或缓存挂载变化影响的服务，保留网络与未变动的数据库/Redis 等中间件容器及数据目录。
            affected_services: set[str] = (
                set(diff["dockerfile_changed_services"])
                | set(diff["config_changed_services"])
                | set(diff["added_services"])
                | unmounted_build_services
                | {svc.name for svc in plan.services if svc.name not in self.docker.containers}
            )
            if "cache_mounts" in changed_aspects or "fingerprint_missing" in changed_aspects:
                affected_services |= {svc.name for svc in plan.services if svc.mount_workspace}

            for service in plan.services:
                if service.name in affected_services:
                    self._rebuild_single_service(service, operation_id, gate)
                elif not running_map.get(service.name, False):
                    _invoke_gate(gate, operation_id)
                    self.docker.start(service.name)
                elif _is_custom_resident_service(service):
                    _invoke_gate(gate, operation_id)
                    self.docker.restart_service(service.name)

            need_setup = bool(plan.setup_commands) and (
                type(request) is ResetWorkspaceDevelopmentData
                or bool(changed_aspects & {"lockfile", "cache_mounts", "setup_commands", "fingerprint_missing"})
                or plan.primary_service in affected_services
            )

        if need_setup and plan.primary_service in self.docker.containers:
            _invoke_gate(gate, operation_id)
            primary_svc = self.docker.service_map[plan.primary_service]
            run_setup_commands(
                self.client,
                self.docker.containers[plan.primary_service],
                plan.setup_commands,
                working_dir=primary_svc.working_dir or "/workspace",
            )
        source, process_id, probe_report = self._wait_ready(
            storage, spec, plan, spec.source_manifest_digest,
        )
        self.runtime_fingerprint = current_fingerprint
        return self._ready_observation(
            operation_id, self.latest_request_digest, spec,
            source, process_id, probe_report, data_generation,
        )

    def sync_source(
        self,
        current_spec: WorkspaceDevelopmentEnvironmentSpec,
        storage: EngineeringStorage,
        *,
        operation_id: str | None = None,
        request_digest: str | None = None,
        previous_fingerprint: dict | None = None,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        """在容器已就绪且环境指纹匹配时直接做轻量源码同步，不重建容器与依赖。"""
        self._validate_spec(current_spec)
        self._hold_pin(storage)
        self._validate_storage(storage)
        effective_op_id = operation_id or self.latest_operation_id or self.prepare_operation_id
        effective_digest = request_digest or self.latest_request_digest
        if not isinstance(effective_op_id, str) or not isinstance(effective_digest, str):
            raise ProbeFailure("workspace_development_operation_not_found")
        _safe_id(
            effective_op_id,
            r"workspace-dev-env-(prepare|suspend|resume|reset_data|dispose)-[0-9a-f]{32}",
            "workspace_development_operation_id_invalid",
        )
        _safe_id(effective_digest, r"sha256:[0-9a-f]{64}", "workspace_development_request_digest_invalid")

        if self.docker is None:
            if self.prepare_operation_id is None:
                raise ProbeFailure("workspace_development_environment_not_discovered")
            self.discover(storage, prepare_operation_id=self.prepare_operation_id)

        source = self._open_workspace_files(storage, current_spec.binding)
        if source.manifest_digest != current_spec.source_manifest_digest:
            raise ProbeFailure("workspace_development_source_spec_stale")

        plan = resolve_workspace_development_plan(storage, current_spec.binding)
        current_fingerprint = compute_runtime_fingerprint(storage, self.workspace_source, plan)
        baseline_fingerprint = previous_fingerprint if previous_fingerprint is not None else self.runtime_fingerprint
        diff = diff_runtime_fingerprints(baseline_fingerprint, current_fingerprint)
        aspects: set[str] = set(diff["changed_aspects"])

        if source.migration is not None and source.migration.revision != current_spec.migration_revision:
            aspects.add("migration")
        if any(svc.dockerfile and not svc.mount_workspace for svc in plan.services):
            aspects.add("unmounted_build_service")
        if self.docker.network_id is None:
            aspects.add("network_missing")
        for service in plan.services:
            if service.name not in self.docker.containers:
                aspects.add("missing_container")
                continue
            if not self.docker.inspect(service.name)["State"].get("Running"):
                aspects.add("container_stopped")

        if aspects:
            sorted_aspects = sorted(aspects)
            labels = [_ASPECT_LABELS.get(item, item) for item in sorted_aspects]
            raise ProbeFailure(
                "workspace_development_sync_requires_resume",
                details={
                    "reason": f"检测到{'、'.join(labels)}，不能直接增量同步，请恢复开发环境。",
                    "changed_aspects": sorted_aspects,
                },
            )

        self.plan = plan
        self.docker.services = plan.services
        self.docker.service_map = {svc.name: svc for svc in plan.services}
        self.docker.primary_service = plan.primary_service
        if self.group.lock is None:
            self.group.acquire()
        for service in plan.services:
            if _is_custom_resident_service(service):
                self.docker.restart_service(service.name)
        source, process_id, probe_report = self._wait_ready(
            storage, current_spec, plan, current_spec.source_manifest_digest,
        )
        self.runtime_fingerprint = current_fingerprint
        return self._ready_observation(
            effective_op_id, effective_digest, current_spec,
            source, process_id, probe_report, current_spec.data_generation,
        )

    def observe_current(
        self,
        operation_id: str,
        request_digest: str,
        current_spec: WorkspaceDevelopmentEnvironmentSpec,
        storage: EngineeringStorage,
        *,
        prepare_operation_id: str | None = None,
    ) -> WorkspaceDevelopmentEnvironmentObservation | None:
        _safe_id(operation_id, r"workspace-dev-env-(prepare|suspend|resume|reset_data|dispose)-[0-9a-f]{32}", "workspace_development_operation_id_invalid")
        _safe_id(request_digest, r"sha256:[0-9a-f]{64}", "workspace_development_request_digest_invalid")
        self._validate_spec(current_spec)
        self._hold_pin(storage)
        self._validate_storage(storage)
        self.spec, self.binding = current_spec, current_spec.binding
        source = observe_workspace_source(storage, current_spec.binding, resolve_migration=True)
        if source.manifest_digest != current_spec.source_manifest_digest:
            return None
        if self.docker is None:
            selected_prepare = prepare_operation_id or self.prepare_operation_id
            if selected_prepare is None:
                return None
            try:
                self.discover(storage, prepare_operation_id=selected_prepare)
            except ProbeFailure:
                return None
        if self.docker is None or self.plan is None:
            return None
        expected_services = set(current_spec.services) or {svc.name for svc in self.plan.services}
        if not expected_services.issubset(self.docker.containers):
            return None
        try:
            self.group.acquire()
            probe_report = None
            for service in self.plan.services:
                if not self.docker.inspect(service.name)["State"].get("Running"):
                    return None
                self.docker.verify_container(service.name, require_running=True)
                ip = self.docker.container_ip(service.name)
                report = probe_service_health(self.client, self.docker.containers[service.name], service, ip)
                if report is not None and (service.name == self.plan.primary_service or probe_report is None):
                    probe_report = report
            primary_name = self.plan.primary_service
            process_id = container_process_id(
                self.docker.containers[primary_name], self.docker.inspect(primary_name), self.group.path,
            )
            after = observe_workspace_source(storage, current_spec.binding)
            if after.manifest_digest != source.manifest_digest:
                return None
            return self._ready_observation(
                operation_id, request_digest, current_spec,
                after, process_id, probe_report, current_spec.data_generation,
            )
        except ProbeFailure:
            return None
        except (OSError, ValueError, WorkspaceFileError):
            return None

    def refresh(
        self,
        operation_id: str,
        request_digest: str,
        current_spec: WorkspaceDevelopmentEnvironmentSpec,
        storage: EngineeringStorage,
        *,
        gate=None,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        _safe_id(operation_id, r"workspace-dev-env-(prepare|suspend|resume|reset_data|dispose)-[0-9a-f]{32}", "workspace_development_operation_id_invalid")
        _safe_id(request_digest, r"sha256:[0-9a-f]{64}", "workspace_development_request_digest_invalid")
        self._validate_spec(current_spec)
        if self.state != "ready" or self.docker is None:
            raise ProbeFailure("workspace_development_refresh_requires_ready")
        self._hold_pin(storage)
        self._validate_storage(storage)
        source = self._open_workspace_files(storage, current_spec.binding)
        if source.manifest_digest != current_spec.source_manifest_digest:
            raise ProbeFailure("workspace_development_refresh_source_spec_stale")
        plan = resolve_workspace_development_plan(storage, current_spec.binding)
        self.plan = plan
        if self.group.lock is None:
            self.group.acquire()
        self.spec, self.binding = current_spec, current_spec.binding
        source, process_id, probe_report = self._wait_ready(
            storage, current_spec, plan, current_spec.source_manifest_digest,
        )
        return self._ready_observation(
            operation_id, request_digest, current_spec,
            source, process_id, probe_report, self.data_generation,
        )

    def _primary_process_id(self) -> str | None:
        if self.docker is None:
            return None
        primary = self.plan.primary_service if self.plan is not None else next(iter(self.docker.containers), None)
        if primary is None or primary not in self.docker.containers:
            return None
        try:
            return container_process_id(
                self.docker.containers[primary], self.docker.inspect(primary), self.group.path,
            )
        except ProbeFailure:
            return None

    def _stop_order(self) -> tuple[str, ...]:
        if self.docker is None:
            return ()
        if self.plan is not None:
            ordered = [svc.name for svc in reversed(self.plan.services) if svc.name in self.docker.containers]
            extras = sorted(name for name in self.docker.containers if name not in ordered)
            return tuple(ordered + extras)
        return tuple(sorted(self.docker.containers, reverse=True))

    def stop_services(self, storage: EngineeringStorage, *, gate=None) -> WorkspaceDevelopmentStopFact:
        if self.docker is None or self.prepare_operation_id is None:
            raise ProbeFailure("workspace_development_runtime_not_discovered")
        operation_id = self.latest_operation_id or self.prepare_operation_id
        self._hold_pin(storage)
        self._validate_storage(storage)
        if self.group.lock is None:
            self.group.acquire()
        app_process = self._primary_process_id()
        try:
            for service_name in self._stop_order():
                _invoke_gate(gate, operation_id)
                self.docker.stop(service_name)
            self.group.release()
            source = observe_workspace_source(storage, self.binding)
            runner = self._runner(
                operation_id,
                self.binding,
                source.manifest_digest,
                {
                    "stop_confirmed": True,
                    "process_id": app_process,
                    "container_ids": sorted(self.docker.containers.values()),
                },
            )
            return WorkspaceDevelopmentStopFact(
                outcome="confirmed_stopped", process_id=app_process, runner=runner, binding=self.binding,
            )
        except ProbeFailure:
            raise
        except Exception:
            raise ProbeFailure("workspace_development_stop_unconfirmed") from None

    def stop(
        self,
        request: DisposeWorkspaceDevelopmentEnvironment,
        storage: EngineeringStorage,
        *,
        gate=None,
    ) -> WorkspaceDevelopmentEnvironmentObservation:
        if type(request) is not DisposeWorkspaceDevelopmentEnvironment:
            raise ProbeFailure("workspace_development_dispose_request_required")
        if request.environment_id != self.spec.environment_id or not self._same_workspace(self.binding, request.binding):
            raise ProbeFailure("workspace_development_dispose_request_mismatch")
        self._hold_pin(storage)
        self._validate_storage(storage)
        self.binding = request.binding
        if self.docker is None:
            self.discover(storage, prepare_operation_id=self.prepare_operation_id)
        if self.group.lock is None:
            self.group.acquire()
        _invoke_gate(gate, request.operation_id)
        try:
            app_process = self._primary_process_id()
            for service_name in self._stop_order():
                _invoke_gate(gate, request.operation_id)
                self.docker.stop(service_name)
                _invoke_gate(gate, request.operation_id)
                self.docker.remove_exited(service_name)
            _invoke_gate(gate, request.operation_id)
            self.docker.remove_network()
            self.group.release()
            source = observe_workspace_source(storage, self.binding)
            if self.pin is not None:
                self.pin.observe()
            runner = self._runner(
                request.operation_id,
                self.binding,
                source.manifest_digest,
                {
                    "physical_stop_confirmed": True,
                    "app_process_id": app_process,
                    "containers_removed": True,
                    "network_removed": True,
                },
            )
            stop_fact = WorkspaceDevelopmentStopFact(
                outcome="confirmed_stopped", process_id=app_process, runner=runner, binding=self.binding,
            )
            runtime_fact = WorkspaceDevelopmentRuntimeFact(
                status="stopped", process_id=None, runner=runner,
                binding=self.binding, source_manifest_digest=source.manifest_digest,
            )
            result = WorkspaceDevelopmentEnvironmentObservation(
                environment_id=self.spec.environment_id,
                operation_id=request.operation_id,
                request_digest=workspace_development_operation_digest(request),
                profile_revision=self.spec.profile_revision,
                binding=self.binding,
                storage_ref=self.spec.storage_ref,
                source_manifest_digest=source.manifest_digest,
                services=self.spec.services,
                dev_image=self.spec.dev_image,
                setup_commands=self.spec.setup_commands,
                migration_revision=self.spec.migration_revision,
                data_revision=self.spec.data_revision,
                data_generation=self.data_generation,
                state="disposed",
                runtime_fact=runtime_fact,
                stop_fact=stop_fact,
            )
            self.latest_operation_id = request.operation_id
            self.latest_request_digest = result.request_digest
            self.state = "disposed"
            self._release_pin()
            self._close_fds()
            return result
        except ProbeFailure:
            raise
        except Exception:
            raise ProbeFailure("workspace_development_dispose_unconfirmed") from None

    def close(self, *, stopped_process_binding: str | None = None) -> None:
        if stopped_process_binding is not None:
            if self.group.resource_binding.binding != stopped_process_binding:
                raise ProbeFailure("workspace_development_close_requires_confirmed_stop")
        elif self.docker is not None:
            for service_name in tuple(self.docker.containers):
                value = self.docker.inspect(service_name)
                state = value.get("State", {})
                if state.get("Running") is True or state.get("Pid") not in (0, None):
                    raise ProbeFailure("workspace_development_close_requires_confirmed_stop")
        self.group.release()
        self._release_pin()
        self._close_fds()

    def _release_pin(self) -> None:
        if self.pin_context is not None:
            try:
                self.pin_context.__exit__(None, None, None)
            except Exception:
                raise ProbeFailure("workspace_development_storage_pin_release_unconfirmed") from None
        self.pin_context = self.pin = None
        self.pinned_storage = None

    def _close_fds(self) -> None:
        for name in ("_workspace_files_fd", "_runtime_fd"):
            descriptor = getattr(self, name)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)
        if self._workspace_root is not None:
            self._workspace_root.close()
            self._workspace_root = None

    @staticmethod
    def _same_workspace(left: WorkspaceBinding, right: WorkspaceBinding) -> bool:
        fixed = (
            "workspace_id", "project_id", "task_id", "work_item_id",
            "owner_user_id", "source_id", "source_revision", "base_commit",
        )
        return all(getattr(left, field) == getattr(right, field) for field in fixed)
