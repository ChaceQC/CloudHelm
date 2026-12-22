"""检查无库站点的源 Compose、npm 锁和离线构建文件。"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType

from modules.agent_runtime.source_context import secret_context_path
from modules.delivery.deployment_requirements import site_compose
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.p1.project_descriptor import DESCRIPTOR_FILENAME, ProjectDescriptor
from packages.contracts.p1.workspace_git import content_digest
from packages.contracts.p2.verification import HANDBOOK_CHECK_IDS, HANDBOOK_PROFILES

from .frontend_build_inputs import VerifiedFrontendSource, source_receipt

# examples/static-site/delivery/site 中审核过的两个文件。Runner 只执行本次提交中的副本。
SITE_RECIPE = "sha256:3b0f03db7e783c6936a70485815d845ceb37a3d586ec48bdff3f3f9981060d19"
SITE_SERVER = "sha256:c6503776de63a2acb1b478e274877ffc841756c67c69d766546ceeca64bf53d5"


@dataclass(frozen=True)
class PreparedSiteBuild:
    definition: BuildDefinition
    frontend: VerifiedFrontendSource
    frontend_recipe: bytes


def _site_source(files: Mapping[str, bytes], prefix: str) -> VerifiedFrontendSource:
    inputs = {path.removeprefix(prefix): data for path, data in files.items() if path.startswith(prefix)}
    if (any(secret_context_path(path) for path in inputs)
            or {".dockerignore", "Dockerfile.dockerignore"} & inputs.keys()):
        raise WorkspaceFileError("build_site_context_unsupported")
    if not {"Dockerfile", "nginx.conf", "build.mjs", "package.json", "package-lock.json"} <= inputs.keys():
        raise WorkspaceFileError("build_site_file_missing")
    receipt = source_receipt(inputs)
    if receipt["files"]["Dockerfile"]["sha256"] != SITE_RECIPE:
        raise WorkspaceFileError("build_site_recipe_unsupported")
    if receipt["files"]["nginx.conf"]["sha256"] != SITE_SERVER:
        raise WorkspaceFileError("build_site_server_unsupported")
    try:
        lock = json.loads(inputs["package-lock.json"].decode("utf-8"))
        package = json.loads(inputs["package.json"].decode("utf-8"))
    except ValueError:
        raise WorkspaceFileError("build_site_npm_manifest_invalid") from None
    if (not isinstance(lock, dict) or lock.get("lockfileVersion") != 3
            or not isinstance(lock.get("packages"), dict) or lock["packages"].keys() != {""}
            or not isinstance(package, dict)
            or any(package.get(name) for name in ("dependencies", "devDependencies", "optionalDependencies",
                                                   "peerDependencies", "workspaces"))):
        raise WorkspaceFileError("build_site_offline_dependencies_unsupported")
    return VerifiedFrontendSource(MappingProxyType(inputs), receipt, recipe_variant="static-site-npm-offline-r1")


def prepare_site_build(files: Mapping[str, bytes], descriptor: ProjectDescriptor, acceptance: EngineeringRef,
                       toolchain: EngineeringRef, base_images: tuple[EngineeringRef, ...]) -> PreparedSiteBuild:
    delivery = descriptor.delivery
    if (acceptance.authority != "integration" or acceptance.object_id not in HANDBOOK_PROFILES
            or {item.check_id for item in delivery.checks} != set(HANDBOOK_CHECK_IDS)
            or any(item.service != delivery.entry_service for item in delivery.checks)):
        raise WorkspaceFileError("build_site_acceptance_mismatch")
    compose_source = files[descriptor.compose_path].decode("utf-8")
    report = site_compose(compose_source, delivery.entry_service)
    directory = PurePosixPath(descriptor.compose_path).parent / report.build_targets[0].context
    prefix = "" if directory == PurePosixPath(".") else f"{directory}/"
    dependencies = descriptor.dependency_manifests
    if (len(dependencies) != 1 or dependencies[0].ecosystem != "node-npm"
            or dependencies[0].manifest_path != prefix + "package.json"
            or dependencies[0].lock_path != prefix + "package-lock.json"):
        raise WorkspaceFileError("build_site_dependency_manifest_mismatch")
    source = _site_source(files, prefix)
    context = {path: BuildFileInput(path=prefix + path, digest=item["sha256"])
               for path, item in source.receipt["files"].items()}
    compose = BuildFileInput(path=descriptor.compose_path, digest=content_digest(files[descriptor.compose_path]))
    runtime = EngineeringRef(kind="runtime", object_id="static-site-artifact-verification",
        revision=report.parser_revision, authority="runner", digest=compose.digest, digest_algorithm="sha256")
    definition = BuildDefinition(schema_revision="p1-build-definition-r3",
        descriptor=BuildFileInput(path=DESCRIPTOR_FILENAME, digest=content_digest(files[DESCRIPTOR_FILENAME])),
        compose=compose, compose_source=compose_source, runtime_contract_ref=runtime,
        context_files=tuple(context.values()), recipes=(context["Dockerfile"],), locks=(context["package-lock.json"],),
        toolchain_refs=(toolchain,), base_image_refs=base_images, database_mode="none", migrations=(),
        config_schema=None, acceptance_assets_ref=acceptance, output_roles=(descriptor.delivery.entry_service,))
    return PreparedSiteBuild(definition, source, source.inputs["Dockerfile"])
