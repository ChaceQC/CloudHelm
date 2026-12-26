"""从候选提交中的项目描述和 Compose 源码解析通用构建定义。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Literal

import rfc8785

from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.compose import is_secret_env_name
from modules.delivery.compose_compiler import validate_compose_source
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.common.references import EngineeringRef
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME, MAX_DESCRIPTOR_BYTES, ProjectDescriptor
from packages.contracts.releases.build_requests import (
    BuildDefinition,
    BuildFileInput,
    BuildNetworkMode,
    BuildPlatform,
    validate_build_args,
)
from packages.contracts.releases.compose import ComposeBuildSpec, ServiceConfigRequirement
from packages.contracts.releases.migrations import (
    MigrationRevision,
    is_revision_script,
    order_migration_chain,
    read_migration_revision,
)
from packages.contracts.workspaces.git import content_digest, workspace_path

from .toolchain import TOOLCHAIN_DIGEST

_SUPPORTED_PLATFORMS = frozenset({"linux/amd64", "linux/arm64"})
_SUPPORTED_NETWORK_MODES = frozenset({"online_cached", "strict_offline"})
_BUILD_ARG_TOKEN_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})(?::-([^}$]*))?\}")
_MAX_LOCKS = 32
_MAX_MIGRATION_FILES = 128
_COMMON_LOCK_FILENAMES = frozenset({
    "uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock",
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock",
    "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock", "mix.lock",
})


@dataclass(frozen=True)
class PreparedServiceBuild:
    role: str
    kind: Literal["build", "image"]
    build_spec: ComposeBuildSpec | None
    image_ref: str | None
    dedup_key: str


@dataclass(frozen=True)
class PreparedBuild:
    definition: BuildDefinition
    files: Mapping[str, bytes]
    compose_dir: PurePosixPath
    services: tuple[PreparedServiceBuild, ...]
    config_manifest: tuple[ServiceConfigRequirement, ...] = ()
    build_args: tuple[ServiceConfigRequirement, ...] = ()


def _build_dedup_key(spec: ComposeBuildSpec) -> str:
    payload = ["build", spec.context, spec.dockerfile, spec.target, sorted(spec.args.items())]
    return "build:" + hashlib.sha256(rfc8785.dumps(payload)).hexdigest()


def _image_dedup_key(image_ref: str) -> str:
    return "image:" + image_ref


def _candidate_input(files: Mapping[str, bytes], path: str, *, missing_code: str) -> BuildFileInput:
    raw = files.get(path)
    if type(raw) is not bytes:
        raise WorkspaceFileError(missing_code)
    try:
        canonical = workspace_path(path)
    except ValueError:
        raise WorkspaceFileError(missing_code) from None
    return BuildFileInput(path=canonical, digest=content_digest(raw))


def _resolve_dockerfile_path(compose_dir: PurePosixPath, spec: ComposeBuildSpec) -> str:
    if spec.context.startswith("/") or ".." in PurePosixPath(spec.context).parts:
        raise WorkspaceFileError("build_context_path_invalid")
    if spec.dockerfile.startswith("/") or ".." in PurePosixPath(spec.dockerfile).parts:
        raise WorkspaceFileError("build_dockerfile_path_invalid")
    try:
        return workspace_path(str(compose_dir / spec.context / spec.dockerfile))
    except ValueError:
        raise WorkspaceFileError("build_dockerfile_path_invalid") from None


def _parse_descriptor(files: Mapping[str, bytes]) -> tuple[ProjectDescriptor, BuildFileInput]:
    if DESCRIPTOR_FILENAME not in files:
        raise WorkspaceFileError("project_descriptor_required")
    raw = files[DESCRIPTOR_FILENAME]
    if type(raw) is not bytes or len(raw) > MAX_DESCRIPTOR_BYTES:
        raise WorkspaceFileError("workspace_project_descriptor_invalid")
    try:
        descriptor = ProjectDescriptor.model_validate_json(raw)
    except ValueError:
        raise WorkspaceFileError("workspace_project_descriptor_invalid") from None
    return descriptor, BuildFileInput(path=DESCRIPTOR_FILENAME, digest=content_digest(raw))


def _validate_override_build_args(raw: Mapping[str, str] | None) -> dict[str, str]:
    if not raw:
        return {}
    result = dict(raw)
    try:
        validate_build_args(result)
    except ValueError:
        raise WorkspaceFileError("build_args_invalid") from None
    for key, value in result.items():
        if is_secret_env_name(key) or "secret://" in value or safe_context_text(f"{key}={value}") != f"{key}={value}":
            raise WorkspaceFileError("build_arg_sensitive_value")
    return result


def _resolve_build_spec_args(spec: ComposeBuildSpec, effective_args: Mapping[str, str]) -> ComposeBuildSpec:
    if not effective_args and not spec.args:
        return spec
    resolved: dict[str, str] = {}
    for key, raw_value in spec.args.items():
        if key in effective_args:
            resolved[key] = effective_args[key]
            continue

        def _replace(match: re.Match[str]) -> str:
            var_name, default = match.group(1), match.group(2)
            if var_name in effective_args:
                return effective_args[var_name]
            if default is not None:
                return default
            return match.group(0)

        resolved[key] = _BUILD_ARG_TOKEN_RE.sub(_replace, raw_value)
    for key, value in effective_args.items():
        resolved.setdefault(key, value)
    if resolved == spec.args:
        return spec
    return spec.model_copy(update={"args": resolved})


def _parse_services(
    files: Mapping[str, bytes],
    document: Mapping[str, object],
    build_targets: Mapping[str, ComposeBuildSpec],
    compose_dir: PurePosixPath,
    *,
    effective_build_args: Mapping[str, str] = (),
) -> tuple[tuple[PreparedServiceBuild, ...], tuple[BuildFileInput, ...]]:
    raw_services = document.get("services")
    if not isinstance(raw_services, dict) or not 1 <= len(raw_services) <= 16:
        raise WorkspaceFileError("service_count_out_of_bounds")
    args_map = dict(effective_build_args) if effective_build_args else {}
    services: list[PreparedServiceBuild] = []
    recipes: list[BuildFileInput] = []
    seen_recipes: set[str] = set()
    for role, raw_service in raw_services.items():
        if not isinstance(raw_service, dict):
            raise WorkspaceFileError("object_required")
        if role in build_targets:
            spec = _resolve_build_spec_args(build_targets[role], args_map)
            dockerfile_path = _resolve_dockerfile_path(compose_dir, spec)
            recipe = _candidate_input(files, dockerfile_path, missing_code="build_dockerfile_missing")
            if recipe.path.casefold() not in seen_recipes:
                seen_recipes.add(recipe.path.casefold())
                recipes.append(recipe)
            services.append(PreparedServiceBuild(
                role=role, kind="build", build_spec=spec, image_ref=None, dedup_key=_build_dedup_key(spec),
            ))
            continue
        raw_image = raw_service.get("image")
        if isinstance(raw_image, str) and raw_image.strip():
            image_ref = raw_image.strip()
            services.append(PreparedServiceBuild(
                role=role, kind="image", build_spec=None, image_ref=image_ref, dedup_key=_image_dedup_key(image_ref),
            ))
            continue
        raise WorkspaceFileError("image_source_missing")
    return tuple(services), tuple(recipes)


def _collect_locks(files: Mapping[str, bytes], descriptor: ProjectDescriptor) -> tuple[BuildFileInput, ...]:
    locks: list[BuildFileInput] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        if len(locks) >= _MAX_LOCKS or type(files.get(path)) is not bytes:
            return
        try:
            canonical = workspace_path(path)
        except ValueError:
            return
        key = canonical.casefold()
        if key in seen:
            return
        seen.add(key)
        locks.append(BuildFileInput(path=canonical, digest=content_digest(files[path])))

    for manifest in descriptor.dependency_manifests:
        if manifest.lock_path is not None:
            add(manifest.lock_path)
    for path in sorted(files):
        if len(locks) >= _MAX_LOCKS:
            break
        if isinstance(path, str) and PurePosixPath(path).name in _COMMON_LOCK_FILENAMES:
            add(path)
    return tuple(locks)


def _collect_config_schema(
    files: Mapping[str, bytes], descriptor: ProjectDescriptor, compose_dir: PurePosixPath,
) -> BuildFileInput | None:
    declared = getattr(descriptor, "config_schema_path", None) or getattr(descriptor, "config_schema", None)
    if isinstance(declared, str) and declared:
        return _candidate_input(files, declared, missing_code="build_config_schema_missing")
    for candidate in (str(compose_dir / "config.schema.json"), "config.schema.json"):
        if type(files.get(candidate)) is bytes:
            return _candidate_input(files, candidate, missing_code="build_config_schema_missing")
    return None


def _collect_migrations(
    files: Mapping[str, bytes],
) -> tuple[tuple[BuildFileInput, ...], tuple[MigrationRevision, ...] | None]:
    """仅当仓库存在 Alembic 迁移脚本目录时收集可选线性迁移链，不阻碍其他语言或通用 migration_config。"""
    revision_paths = [
        path for path in sorted(files)
        if isinstance(path, str) and is_revision_script(path) and type(files[path]) is bytes
    ]
    if not revision_paths:
        return (), None
    if len(revision_paths) > _MAX_MIGRATION_FILES:
        raise WorkspaceFileError("build_migration_chain_unsupported")

    migration_prefixes: set[str] = set()
    for rev_path in revision_paths:
        parts = PurePosixPath(rev_path).parts
        for idx in range(len(parts) - 2):
            if parts[idx] == "migrations" and parts[idx + 1] == "versions":
                migration_prefixes.add("/".join(parts[: idx + 1]) + "/")
                break

    selected = list(revision_paths)
    seen = {path.casefold() for path in selected}
    for path in sorted(files):
        if len(selected) >= _MAX_MIGRATION_FILES:
            break
        if (
            isinstance(path, str)
            and any(path.startswith(prefix) for prefix in migration_prefixes)
            and type(files[path]) is bytes
            and path.casefold() not in seen
        ):
            seen.add(path.casefold())
            selected.append(path)
    selected.sort()
    migrations = tuple(
        _candidate_input(files, path, missing_code="build_migration_chain_unsupported") for path in selected
    )
    try:
        parsed = tuple(read_migration_revision(path, files[path]) for path in revision_paths)
        chain = order_migration_chain(parsed)
    except (SyntaxError, UnicodeDecodeError, ValueError):
        raise WorkspaceFileError("build_migration_chain_unsupported") from None
    return migrations, chain


def _parse_compose(
    files: Mapping[str, bytes],
    descriptor: ProjectDescriptor,
    *,
    effective_build_args: Mapping[str, str] = (),
):
    compose_path = descriptor.compose_path
    compose_input = _candidate_input(files, compose_path, missing_code="build_candidate_compose_missing")
    try:
        compose_source = files[compose_path].decode("utf-8")
    except UnicodeDecodeError:
        raise WorkspaceFileError("build_candidate_compose_invalid") from None
    if not compose_source or len(compose_source) > 65536:
        raise WorkspaceFileError("build_candidate_compose_invalid")
    if safe_context_text(compose_source) != compose_source:
        raise WorkspaceFileError("build_candidate_compose_sensitive_value")

    document: dict[str, object] = {}
    report = validate_compose_source(compose_source, allow_build=True, document_out=document)
    if not report.valid:
        raise WorkspaceFileError(report.diagnostics[0].code)

    compose_dir = PurePosixPath(compose_path).parent
    build_targets = {target.service: target for target in report.build_targets}
    services, recipes = _parse_services(
        files, document, build_targets, compose_dir, effective_build_args=effective_build_args,
    )
    role_set = {item.role for item in services}
    try:
        descriptor.preview.check_services(role_set)
    except ValueError:
        raise WorkspaceFileError("project_preview_service_missing") from None
    if descriptor.migrations is not None:
        if descriptor.migrations.service not in role_set:
            raise WorkspaceFileError("build_migration_service_missing")
        if (
            descriptor.migrations.database_service is not None
            and descriptor.migrations.database_service not in role_set
        ):
            raise WorkspaceFileError("build_migration_database_service_missing")
    if descriptor.backup is not None and descriptor.backup.service is not None:
        if descriptor.backup.service not in role_set:
            raise WorkspaceFileError("build_backup_service_missing")
    return (
        compose_input,
        compose_source,
        compose_dir,
        report.parser_revision,
        services,
        recipes,
        report.config_manifest,
        report.build_args,
    )


def prepare_build(
    files: Mapping[str, bytes],
    acceptance_ref: EngineeringRef | None = None,
    *,
    platform: BuildPlatform = "linux/amd64",
    network_mode: BuildNetworkMode = "online_cached",
    build_args: Mapping[str, str] | None = None,
    definition_build_args: Mapping[str, str] | None = None,
) -> PreparedBuild:
    """按项目描述、Compose 声明与编译参数生成通用容器构建定义。"""
    if acceptance_ref is not None and acceptance_ref.kind != "acceptance_assets":
        raise WorkspaceFileError("build_acceptance_unsupported")
    if platform not in _SUPPORTED_PLATFORMS:
        raise WorkspaceFileError("build_platform_unsupported")
    if network_mode not in _SUPPORTED_NETWORK_MODES:
        raise WorkspaceFileError("build_network_mode_unsupported")
    if any(not isinstance(path, str) or type(raw) is not bytes for path, raw in files.items()):
        raise WorkspaceFileError("build_candidate_file_invalid")

    def_args = _validate_override_build_args(
        definition_build_args if definition_build_args is not None else build_args,
    )
    effective_args = {**def_args, **_validate_override_build_args(build_args)}

    descriptor, descriptor_input = _parse_descriptor(files)
    (
        compose_input,
        compose_source,
        compose_dir,
        parser_rev,
        services,
        recipes,
        config_manifest,
        compose_build_args,
    ) = _parse_compose(files, descriptor, effective_build_args=effective_args)
    output_roles = tuple(item.role for item in services)
    raw_entry = descriptor.effective_entry_service()
    entry_service = raw_entry if raw_entry in output_roles else None

    locks = _collect_locks(files, descriptor)
    config_schema = _collect_config_schema(files, descriptor, compose_dir)
    migrations, migration_chain = _collect_migrations(files)
    toolchain = EngineeringRef(
        kind="artifact", object_id="moby-buildkit-rootless", revision="0.34.0",
        authority="runner", digest=TOOLCHAIN_DIGEST, digest_algorithm="sha256",
    )
    runtime_contract_ref = EngineeringRef(
        kind="runtime", object_id="universal-compose-runtime", revision=parser_rev,
        authority="runner", digest=compose_input.digest, digest_algorithm="sha256",
    )
    definition = BuildDefinition(
        recipes=recipes,
        locks=locks,
        toolchain_refs=(toolchain,),
        base_image_refs=(),
        platform=platform,
        network_mode=network_mode,
        build_args=def_args,
        descriptor=descriptor_input,
        compose=compose_input,
        runtime_contract_ref=runtime_contract_ref,
        config_schema=config_schema,
        migrations=migrations,
        migration_config=descriptor.migrations,
        backup=descriptor.backup,
        context_files=(),
        compose_source=compose_source,
        entry_service=entry_service,
        services=descriptor.services,
        preview=descriptor.preview,
        acceptance=descriptor.acceptance,
        migration_chain=migration_chain,
        acceptance_assets_ref=acceptance_ref,
        output_roles=output_roles,
    )
    return PreparedBuild(
        definition,
        MappingProxyType(dict(files)),
        compose_dir,
        services,
        config_manifest=config_manifest,
        build_args=compose_build_args,
    )


def definition_for_candidate(
    files: Mapping[str, bytes],
    acceptance_ref: EngineeringRef | None = None,
    *,
    platform: BuildPlatform = "linux/amd64",
    network_mode: BuildNetworkMode = "online_cached",
    build_args: Mapping[str, str] | None = None,
) -> BuildDefinition:
    """仅返回构建定义，不启动构建。"""
    return prepare_build(
        files,
        acceptance_ref,
        platform=platform,
        network_mode=network_mode,
        build_args=build_args,
    ).definition


def definition_for_source_revision(
    files: Mapping[str, bytes],
    *,
    platform: BuildPlatform = "linux/amd64",
    network_mode: BuildNetworkMode = "online_cached",
    build_args: Mapping[str, str] | None = None,
) -> BuildDefinition:
    """按只读源码版本解析构建定义，不依赖开发任务或任务验收资产。"""
    return prepare_build(
        files,
        None,
        platform=platform,
        network_mode=network_mode,
        build_args=build_args,
    ).definition
