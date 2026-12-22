"""从两个服务的 Compose 构建目录收集 Node 输入。同一目录只准备一次。"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType

from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.delivery.compose_compiler import validate_compose_source
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.p1.project_descriptor import DESCRIPTOR_FILENAME, ProjectDescriptor
from packages.contracts.p1.workspace_git import content_digest

from .frontend_build_inputs import NODE_RECIPE_VARIANT, VerifiedFrontendSource, source_receipt

# examples/node-pair 中两个目录使用相同的离线配方和就绪检查。
NODE_RECIPE = "sha256:35f96f967da8d59df51fa208f06ea4fe65bbf48f31a4747981c32b116d76da16"
NODE_HEALTH = "sha256:c5365d6d89ceba5d965769fad3968ffe038c410fd5c357b11eb11d2c2c5c5aba"


@dataclass(frozen=True)
class PreparedNodeBuild:
    definition: BuildDefinition
    sources: dict[str, VerifiedFrontendSource]


def _node_source(files: Mapping[str, bytes], prefix: str) -> VerifiedFrontendSource:
    inputs = {path.removeprefix(prefix): data for path, data in files.items() if path.startswith(prefix)}
    required = {"Dockerfile", "server.mjs", "health.mjs", "version.txt", "package.json", "package-lock.json"}
    if not required <= inputs.keys():
        raise WorkspaceFileError("build_node_file_missing")
    if (any(secret_context_path(path) for path in inputs)
            or {".dockerignore", "Dockerfile.dockerignore"} & inputs.keys()):
        raise WorkspaceFileError("build_node_context_unsupported")
    receipt = source_receipt(inputs)
    if (receipt["files"]["Dockerfile"]["sha256"] != NODE_RECIPE
            or receipt["files"]["health.mjs"]["sha256"] != NODE_HEALTH):
        raise WorkspaceFileError("build_node_recipe_unsupported")
    try:
        lock = json.loads(inputs["package-lock.json"].decode("utf-8"))
        package = json.loads(inputs["package.json"].decode("utf-8"))
    except ValueError:
        raise WorkspaceFileError("build_node_npm_manifest_invalid") from None
    if (not isinstance(lock, dict) or lock.get("lockfileVersion") != 3
            or not isinstance(lock.get("packages"), dict) or lock["packages"].keys() != {""}
            or not isinstance(package, dict) or not isinstance(lock["packages"][""], dict)
            or any(manifest.get(key) for manifest in (package, lock["packages"][""])
                   for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                               "workspaces"))):
        raise WorkspaceFileError("build_node_offline_dependencies_unsupported")
    return VerifiedFrontendSource(MappingProxyType(inputs), receipt, recipe_variant=NODE_RECIPE_VARIANT)


def prepare_node_build(files: Mapping[str, bytes], descriptor: ProjectDescriptor, acceptance: EngineeringRef,
                       toolchain: EngineeringRef, node_base: EngineeringRef) -> PreparedNodeBuild:
    delivery = descriptor.delivery
    checks = {check.check_id: check.service for check in delivery.checks}
    if (acceptance.authority != "integration" or acceptance.object_id not in {"node-pair-v1-checks", "node-pair-v2-checks"}
            or set(checks) != {"web.home", "api.status"} or checks["web.home"] != delivery.entry_service):
        raise WorkspaceFileError("build_node_acceptance_mismatch")
    web, api = delivery.entry_service, checks["api.status"]
    compose_source = files[descriptor.compose_path].decode("utf-8")
    if safe_context_text(compose_source) != compose_source:
        raise WorkspaceFileError("build_node_compose_sensitive_value")
    document = {}
    report = validate_compose_source(compose_source, document_out=document, delivery=delivery)
    if not report.valid:
        raise WorkspaceFileError(report.diagnostics[0].code)
    targets = {target.service: target for target in report.build_targets}
    if (web == api or set(document["services"]) != {web, api} or set(targets) != {web, api}
            or any("image" in spec for spec in document["services"].values())
            or any(target.args or target.dockerfile != "Dockerfile" for target in targets.values())):
        raise WorkspaceFileError("build_node_sources_unsupported")
    manifests = {(item.manifest_path, item.lock_path) for item in descriptor.dependency_manifests
                 if item.ecosystem == "node-npm"}
    sources, directories, context = {}, {}, {}
    for role in (web, api):
        directory = PurePosixPath(descriptor.compose_path).parent / targets[role].context
        prefix = "" if directory == PurePosixPath(".") else f"{directory}/"
        if (prefix + "package.json", prefix + "package-lock.json") not in manifests:
            raise WorkspaceFileError("build_node_dependency_manifest_mismatch")
        if prefix not in directories:
            source = directories[prefix] = _node_source(files, prefix)
            context.update({prefix + path: BuildFileInput(path=prefix + path, digest=item["sha256"])
                            for path, item in source.receipt["files"].items()})
        sources[role] = directories[prefix]
    compose = BuildFileInput(path=descriptor.compose_path, digest=content_digest(files[descriptor.compose_path]))
    runtime = EngineeringRef(kind="runtime", object_id="node-pair-artifact-verification",
        revision=report.parser_revision, authority="runner", digest=compose.digest, digest_algorithm="sha256")
    definition = BuildDefinition(schema_revision="p1-build-definition-r4",
        descriptor=BuildFileInput(path=DESCRIPTOR_FILENAME, digest=content_digest(files[DESCRIPTOR_FILENAME])),
        compose=compose, compose_source=compose_source, delivery=delivery, runtime_contract_ref=runtime,
        context_files=tuple(context.values()), recipes=tuple(context[key + "Dockerfile"] for key in directories),
        locks=tuple(context[key + "package-lock.json"] for key in directories),
        toolchain_refs=(toolchain,), base_image_refs=(node_base,), database_mode="none", migrations=(),
        config_schema=None, acceptance_assets_ref=acceptance, output_roles=(web, api))
    return PreparedNodeBuild(definition, sources)
