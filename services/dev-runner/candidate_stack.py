"""候选容器栈公共生命周期管理，供预览与正式验收组合复用。"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import shutil
import stat
from pathlib import Path

from modules.artifacts.content_store import ArtifactStore
from modules.builds.toolchain import ProbeFailure
from modules.execution.development_storage import StorageAdmission
from packages.contracts.integration.candidates import FixedCandidateRecord
from packages.contracts.integration.human_tests import HumanTestSession
from packages.contracts.releases.build_records import BuildView, build_artifact_record, build_digest
from packages.contracts.workspaces.git import content_digest

from .candidate_preview_journal import read, write
from .oci_image_io import load_oci_archive
from .resource_context import current_group

_CORE_BINDING_KEYS = frozenset({
    "profile",
    "operation_id",
    "candidate_id",
    "input_set_digest",
    "build_input_digest",
    "resource_binding",
    "artifacts",
})
_FORBIDDEN_BINDING_KEYS = frozenset({
    "runtime_env",
    "secret_files",
    "secrets",
    "plaintext",
    "password",
    "passwords",
    "private_key",
    "api_key",
    "token",
})
_CLEANUP_DIRS = ("database", "data", "volumes", "secrets", "configs", "mounted", "docker-public")


def _validate_extra_binding(extra_binding: dict | None) -> dict:
    if extra_binding is None:
        return {}
    if not isinstance(extra_binding, dict):
        raise ProbeFailure("candidate_stack_extra_binding_invalid")
    for key in extra_binding:
        if (
            not isinstance(key, str)
            or key in _CORE_BINDING_KEYS
            or key.lower() in _FORBIDDEN_BINDING_KEYS
        ):
            raise ProbeFailure("candidate_stack_extra_binding_invalid")
    try:
        json.dumps(extra_binding, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        raise ProbeFailure("candidate_stack_extra_binding_invalid") from None
    return dict(extra_binding)


def _validate_build_and_candidate(candidate: FixedCandidateRecord | HumanTestSession, build: BuildView) -> dict:
    record, content, execution = build.record, build.content, build.execution
    if (
        build.state != "succeeded"
        or not build.content_verified
        or content is None
        or execution is None
        or not content.applicable
        or not execution.applicable
        or record.operation_id != candidate.build_operation_id
        or record.task_id != candidate.task_id
        or record.project_id != candidate.project_id
        or record.fixed_inputs.source_input_set_ref != candidate.source_input_set_ref
        or content.operation_id != record.operation_id
        or content.build_input_digest != record.build_input_digest
        or execution.observation.operation_id != record.operation_id
        or execution.observation.request_digest != record.request_digest
        or execution.observation.build_input_digest != record.build_input_digest
        or execution.observation.closure != "ended_reconciled"
        or execution.observation.exit_code != 0
        or not execution.observation.matches_artifacts(content.artifacts)
    ):
        raise ProbeFailure("candidate_stack_successful_build_required")

    refs = candidate.input_set.references
    build_refs = [item for item in refs if item.kind == "build" and item.object_id == record.build_run_id]
    artifacts = {item.role: item for item in content.artifacts}
    if (
        len(build_refs) != 1
        or build_refs[0].authority != "builds"
        or build_refs[0].digest != build_digest(record)
        or any(item.content_ref not in refs for item in artifacts.values())
    ):
        raise ProbeFailure("candidate_stack_fixed_inputs_unsupported")
    if isinstance(candidate, HumanTestSession):
        snapshot = record.fixed_inputs.candidate
        if (candidate.candidate_id != snapshot.candidate_id or candidate.candidate_ref.digest != build_digest(snapshot)
                or candidate.candidate_ref not in refs or candidate.build_evidence_ref is None
                or any(item not in refs for item in record.fixed_inputs.source_input_set.references)):
            raise ProbeFailure("candidate_stack_fixed_inputs_unsupported")
        return artifacts
    evidence = {item.scope: item for item in candidate.evidence}
    if (
        any(item not in refs for item in record.fixed_inputs.input_set.references)
        or "build_execution" not in evidence
        or "artifact_content" not in evidence
        or evidence["build_execution"].subject_ref != build_refs[0]
        or evidence["build_execution"].evidence_ref.digest != build_digest(execution)
        or evidence["artifact_content"].subject_ref != build_refs[0]
        or evidence["artifact_content"].evidence_ref.digest != build_digest(content)
    ):
        raise ProbeFailure("candidate_stack_fixed_inputs_unsupported")
    return artifacts


def _remove_private_tree(target: Path) -> None:
    if not target.exists() and not target.is_symlink():
        return
    if target.is_symlink() or not target.is_dir():
        raise ProbeFailure("candidate_stack_cleanup_directory_invalid")

    def _on_error(func, path, _exc_info):
        try:
            parent = Path(path).parent
            if parent.is_dir() and not parent.is_symlink():
                os.chmod(parent, 0o700)
            target_path = Path(path)
            if target_path.is_dir() and not target_path.is_symlink():
                os.chmod(target_path, 0o700)
            elif target_path.exists() and not target_path.is_symlink():
                os.chmod(target_path, 0o600)
            func(path)
        except OSError:
            raise

    try:
        shutil.rmtree(target, onerror=_on_error)
    except OSError:
        raise ProbeFailure("candidate_stack_cleanup_failed") from None


def _stored_binding(admission, directory):
    admission.observe()
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_dev != os.fstat(admission.directory_fd).st_dev):
        raise ProbeFailure("candidate_stack_directory_invalid")
    return read(directory / "binding.json")


def _remove_data(admission, directory):
    for name in _CLEANUP_DIRS:
        _remove_private_tree(directory / name)
    admission.observe()


def reclaim_stopped_data(admission, operation_prefix, operation_id, resource_binding):
    """执行器已停止时，按原操作和资源绑定清理共享盘上的实例数据。"""
    directory = admission.directory / (operation_prefix + hashlib.sha256(operation_id.encode()).hexdigest()[:32])
    if not directory.exists():
        return
    binding = _stored_binding(admission, directory)
    if binding["operation_id"] != operation_id or binding["resource_binding"] != resource_binding:
        raise ProbeFailure("candidate_stack_operation_identity_conflict")
    _remove_data(admission, directory)


def _invoke_runtime_factory(lifecycle: CandidateStackLifecycle, factory):
    sig = inspect.signature(factory)
    params = list(sig.parameters.values())
    runtime_args = {
        "operation_id": lifecycle.operation_id,
        "binding_digest": lifecycle.binding_digest,
        "group": lifecycle.group,
        "directory": lifecycle.directory,
        "artifacts": lifecycle.artifacts,
    }
    available = runtime_args | {"lifecycle": lifecycle}
    if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params):
        return factory(**runtime_args)
    pos_or_kw = [
        param for param in params
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    kw_only = [param for param in params if param.kind is inspect.Parameter.KEYWORD_ONLY]
    if not pos_or_kw and kw_only:
        return factory(**{param.name: available[param.name] for param in kw_only if param.name in available})
    if len(pos_or_kw) == 1 and not kw_only:
        name = pos_or_kw[0].name
        if name in runtime_args:
            return factory(runtime_args[name])
        return factory(lifecycle)
    if params and all(param.name in available for param in params):
        pos_values = [available[param.name] for param in params if param.kind is inspect.Parameter.POSITIONAL_ONLY]
        kw_values = {param.name: available[param.name] for param in params if param.kind is not inspect.Parameter.POSITIONAL_ONLY}
        return factory(*pos_values, **kw_values)
    if len(pos_or_kw) == 5 or any(param.kind is inspect.Parameter.VAR_POSITIONAL for param in params):
        return factory(
            lifecycle.operation_id,
            lifecycle.binding_digest,
            lifecycle.group,
            lifecycle.directory,
            lifecycle.artifacts,
        )
    if len(pos_or_kw) == 4:
        return factory(lifecycle.binding_digest, lifecycle.group, lifecycle.directory, lifecycle.artifacts)
    if len(pos_or_kw) == 3:
        return factory(lifecycle.binding_digest, lifecycle.directory, lifecycle.artifacts)
    return factory(lifecycle)


class CandidateStackLifecycle:
    """管理固定候选容器栈的输入核对、私有目录、OCI 加载、观测与停止。"""

    def __init__(
        self,
        *,
        operation_id: str,
        operation_prefix: str,
        profile: str,
        envelope,
        candidate: FixedCandidateRecord | HumanTestSession,
        build: BuildView,
        store: ArtifactStore,
        admission: StorageAdmission,
        start_gate=None,
        runtime_factory=None,
        extra_binding: dict | None = None,
    ):
        group = current_group()
        if (
            not isinstance(operation_prefix, str)
            or not operation_prefix
            or not isinstance(operation_id, str)
            or not re.fullmatch(re.escape(operation_prefix) + r"[0-9a-f]{32}", operation_id)
            or not isinstance(profile, str)
            or not profile
            or envelope is None
            or (type(candidate) is not FixedCandidateRecord and not (
                type(candidate) is HumanTestSession and operation_prefix == "candidate-preview-"
                and candidate.environment_id == operation_id and candidate.verification_mode == "live_preview"
            ))
            or type(build) is not BuildView
            or type(store) is not ArtifactStore
            or type(admission) is not StorageAdmission
            or group is None
        ):
            raise ProbeFailure("candidate_stack_trusted_inputs_required")

        resources = group.request.resources
        if (
            resources.identity.operation_id != operation_id
            or resources.request_vector != envelope
            or resources.accounted_vector != envelope
            or resources.hard_limits != envelope
            or group.registration.storage.storage_id != admission.snapshot.registration.storage_id
            or group.registration.storage.instance_revision != admission.snapshot.registration.instance_revision
            or admission.snapshot.purpose != "workspace"
        ):
            raise ProbeFailure("candidate_stack_resource_binding_mismatch")

        artifacts = _validate_build_and_candidate(candidate, build)
        extra = _validate_extra_binding(extra_binding)

        self.operation_id = operation_id
        self.operation_prefix = operation_prefix
        self.profile = profile
        self.envelope = envelope
        self.candidate = candidate
        self.build = build
        self.definition = build.record.fixed_inputs.definition
        self.store = store
        self.admission = admission
        self.group = group
        self.artifacts = artifacts
        self.start_gate = start_gate
        self.directory = admission.directory / (
            operation_prefix + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:32]
        )
        self.binding = {
            "profile": profile,
            "operation_id": operation_id,
            "candidate_id": candidate.candidate_id,
            "input_set_digest": candidate.input_set.set_digest,
            "build_input_digest": build.record.build_input_digest,
            "resource_binding": group.binding,
            "artifacts": {role: item.model_dump(mode="json") for role, item in sorted(artifacts.items())},
            **extra,
        }
        self.binding_digest = content_digest(
            json.dumps(self.binding, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        self.runtime = _invoke_runtime_factory(self, runtime_factory) if runtime_factory is not None else None

    def gate(self) -> None:
        if self.group.stopped or not callable(self.start_gate):
            raise ProbeFailure("candidate_stack_current_authorization_required")
        self.start_gate()
        self.admission.observe()
        self.group.observe()

    def check_directory(self) -> None:
        if _stored_binding(self.admission, self.directory) != self.binding:
            raise ProbeFailure("candidate_stack_operation_identity_conflict")

    def identity(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "candidate_id": self.candidate.candidate_id,
            "input_set_digest": self.candidate.input_set.set_digest,
            "profile": self.profile,
            "build_operation_id": self.build.record.operation_id,
            "artifact_manifests": {role: item.manifest_digest for role, item in self.artifacts.items()},
        }

    def prepare(self) -> dict:
        if self.runtime is None:
            raise ProbeFailure("candidate_stack_runtime_required")
        self.gate()
        try:
            os.mkdir(self.directory, 0o700)
        except FileExistsError:
            raise ProbeFailure("candidate_stack_existing_operation_requires_reconciliation") from None
        write(self.directory / "binding.json", self.binding)
        write(
            self.directory / "execution.json",
            {"binding_digest": self.binding_digest, "attempted_roles": [], "stop_facts": {}},
        )
        receipts = {}
        for role, item in self.artifacts.items():
            if item.storage_id not in receipts:
                self.gate()
                receipts[item.storage_id] = self.store.query(item.storage_id)
            if build_artifact_record(role, receipts[item.storage_id]) != item:
                raise ProbeFailure("candidate_stack_artifact_content_changed")
        for receipt in receipts.values():
            self.gate()
            load_oci_archive(self.store, receipt)
        self.runtime.prepare(self.gate)
        return self.runtime.wait_ready(self.gate) | self.identity()

    def observe(self) -> dict:
        self.check_directory()
        marker = self.directory / "stopped.json"
        if marker.exists():
            result = read(marker)
            if result.get("binding_digest") != self.binding_digest:
                raise ProbeFailure("candidate_stack_stop_identity_conflict")
            return self.identity() | result
        if self.group.stopped:
            raise ProbeFailure("candidate_stack_physical_observation_unavailable")
        if self.runtime is None:
            raise ProbeFailure("candidate_stack_runtime_required")
        return self.identity() | self.runtime.observe()

    def stop(self) -> dict:
        self.check_directory()
        marker = self.directory / "stopped.json"
        if marker.exists():
            return self.observe()
        if self.group.stopped:
            raise ProbeFailure("candidate_stack_physical_stop_unavailable")
        if self.runtime is None:
            raise ProbeFailure("candidate_stack_runtime_required")
        facts = self.runtime.stop()
        _remove_data(self.admission, self.directory)
        result = {
            "binding_digest": self.binding_digest,
            "state": "stopped",
            "stop_facts": facts,
            "data_removed": True,
            "backing_pool_retained": True,
            "resource_release_confirmed": False,
        }
        write(marker, result)
        return self.identity() | result
