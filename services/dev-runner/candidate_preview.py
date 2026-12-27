"""在已预留的资源组内启动固定候选的多服务预览环境，调用方负责授权和释放资源。"""

from __future__ import annotations

from modules.artifacts.content_store import ArtifactStore
from modules.compose.validation_recipe import build_runtime
from packages.contracts.integration.candidates import FixedCandidateRecord
from packages.contracts.integration.human_tests import HumanTestSession
from packages.contracts.projects.descriptor import ProjectPreviewEntry
from packages.contracts.releases.build_records import BuildView

from modules.builds.toolchain import ProbeFailure
from modules.execution.development_storage import StorageAdmission
from modules.execution.resource_envelopes import PREVIEW_ENVELOPE
from .candidate_preview_docker import CandidatePreviewDocker
from .candidate_stack import CandidateStackLifecycle


def _merge_inline_configs(
    release_spec,
    caller_configs: dict[str, list[dict]] | None,
) -> dict[str, list[dict]]:
    merged: dict[str, list[dict]] = {
        role: [dict(item) for item in items]
        for role, items in (caller_configs or {}).items()
    }
    inline = release_spec.configs or {}
    for role, spec in release_spec.services.items():
        existing_targets = {item["target"] for item in merged.get(role, ())}
        for mount in (spec.configs or ()):
            if mount.target in existing_targets:
                continue
            obj = inline.get(mount.source)
            if obj is None:
                continue
            merged.setdefault(role, []).append({
                "target": mount.target,
                "content": obj.content_utf8.encode("utf-8"),
                "mode": mount.mode,
            })
            existing_targets.add(mount.target)
    return merged


class CandidatePreview:
    """组合公共栈生命周期与通用容器运行时，管理单个固定候选的隔离预览栈。"""

    operation_prefix = "candidate-preview-"
    envelope = PREVIEW_ENVELOPE

    def __init__(
        self,
        *,
        operation_id: str,
        candidate: FixedCandidateRecord | HumanTestSession,
        build: BuildView,
        store: ArtifactStore,
        admission: StorageAdmission,
        start_gate=None,
        preview_entries: tuple[ProjectPreviewEntry, ...] | None = None,
        runtime_env: dict[str, dict[str, str]] | None = None,
        secret_files: dict[str, list[dict]] | None = None,
        config_files: dict[str, list[dict]] | None = None,
        resource_limits: dict | None = None,
        default_resource_limit=None,
        seed_command=None,
        config_digest: str | None = None,
    ):
        if type(build) is not BuildView or build.content is None:
            raise ProbeFailure("candidate_preview_successful_build_required")
        definition = build.record.fixed_inputs.definition
        entries = tuple(preview_entries) if preview_entries is not None else definition.preview.all_entries()
        if not entries:
            raise ProbeFailure("candidate_preview_entries_required")

        release_spec = build_runtime(definition, build.content.artifacts)
        services = release_spec.services
        for entry in entries:
            service_name = entry["service"] if isinstance(entry, dict) else entry.service
            mode = entry["mode"] if isinstance(entry, dict) else entry.mode
            if service_name not in services or mode not in {"web_http", "api_http"}:
                raise ProbeFailure("candidate_preview_fixed_profile_or_inputs_unsupported")

        primary_mode = entries[0]["mode"] if isinstance(entries[0], dict) else entries[0].mode
        self.profile = f"{primary_mode}-candidate-preview-r1"
        resolved_limits = resource_limits if resource_limits is not None else definition.preview.resources
        resolved_default_limit = (
            default_resource_limit if default_resource_limit is not None else definition.preview.default_resources
        )
        resolved_seed = seed_command if seed_command is not None else definition.preview.seed_command
        merged_configs = _merge_inline_configs(release_spec, config_files)

        extra_binding: dict = {
            "preview_entries": [
                {
                    "name": entry["name"] if isinstance(entry, dict) else entry.name,
                    "service": entry["service"] if isinstance(entry, dict) else entry.service,
                    "container_port": entry["container_port"] if isinstance(entry, dict) else entry.container_port,
                    "mode": entry["mode"] if isinstance(entry, dict) else entry.mode,
                    "health_path": entry.get("health_path", "/") if isinstance(entry, dict) else entry.health_path,
                    "docs_path": entry.get("docs_path") if isinstance(entry, dict) else entry.docs_path,
                }
                for entry in entries
            ],
        }
        if config_digest is not None:
            extra_binding["config_digest"] = config_digest

        self.lifecycle = CandidateStackLifecycle(
            operation_id=operation_id,
            operation_prefix=self.operation_prefix,
            profile=self.profile,
            envelope=self.envelope,
            candidate=candidate,
            build=build,
            store=store,
            admission=admission,
            start_gate=start_gate,
            extra_binding=extra_binding,
            runtime_factory=lambda *, operation_id, binding_digest, group, directory, artifacts: CandidatePreviewDocker(
                operation_id,
                binding_digest,
                group,
                directory,
                artifacts,
                services=services,
                output_roles=definition.output_roles,
                preview_entries=entries,
                migration_config=definition.migration_config,
                runtime_env=runtime_env,
                secret_files=secret_files,
                config_files=merged_configs or None,
                seed_command=resolved_seed,
                resource_limits=resolved_limits,
                default_resource_limit=resolved_default_limit,
                network_mode="preview",
            ),
        )
        self.operation_id = self.lifecycle.operation_id
        self.directory = self.lifecycle.directory
        self.binding = self.lifecycle.binding
        self.binding_digest = self.lifecycle.binding_digest
        self.runtime = self.lifecycle.runtime

    def prepare(self) -> dict:
        return self.lifecycle.prepare()

    def observe(self) -> dict:
        return self.lifecycle.observe()

    def stop(self) -> dict:
        return self.lifecycle.stop()
