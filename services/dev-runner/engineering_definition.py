"""按候选文件和独立验收包选择构建流程，记录实际使用的输入。"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from modules.agent_runtime.source_context import safe_context_text
from modules.delivery.compose_compiler import validate_compose_source
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.p1.development_environment import POSTGRES_REFERENCE
from packages.contracts.p1.migration_chain import (
    NOTES_TITLE_PATH, REFERENCE_CHAIN, is_revision_script, read_migration_revision, read_notes_title_revision,
)
from packages.contracts.p1.project_descriptor import (
    DESCRIPTOR_FILENAME, ProjectDescriptor, parse_project_descriptor_bytes,
)
from packages.contracts.p1.workspace_git import content_digest

from .backend_build_inputs import VerifiedBackendSource, _read_fixed
from .frontend_build_inputs import SOURCE_DIGESTS, VerifiedFrontendSource, validate_recipe
from .frontend_images import BASES
from .node_build_inputs import PreparedNodeBuild, prepare_node_build
from .offline_images import SOURCE_REFERENCE
from .site_build_inputs import PreparedSiteBuild, prepare_site_build
from .toolchain import TOOLCHAIN_DIGEST

CONTROLLED_ROOT = "infra/p1/reference-build/"
# 旧便签示例的在线 Compose 仅参与摘要计算，离线运行配置来自平台。
REFERENCE_COMPOSE = "sha256:3a5fcea0d2885144e06e3040b25d0d2c8aa0679dec10f0406657622c483e8132"
NOTES_ACCEPTANCE = {
    "reference-acceptance-r1",
    *(f"p3-search-{field}-acceptance" for field in ("title", "body", "keyword")),
    *(f"p3-{family}-{stage}-acceptance" for family in ("copy", "migration") for stage in ("initial", "revised")),
}
FRONTEND_SOURCE_METADATA = {
    ".dockerignore": "80d80bd24d6f35ad894790ce2a9a23784ccfd69e84eb41d383c3c990dfc5c9b4",
    "Dockerfile": "33fab9b0b86547f6b5c049e66c767ce1d583215c2aea2fcad52245fffeb5087a",
}


@dataclass(frozen=True)
class PreparedBuild:
    definition: BuildDefinition
    backend: VerifiedBackendSource
    frontend: VerifiedFrontendSource
    backend_recipe: bytes
    frontend_recipe: bytes


def split_sources(files: Mapping[str, bytes], prefix: str, *, descriptor: ProjectDescriptor | None = None):
    selected = {name.removeprefix(prefix + "/"): raw for name, raw in files.items()
                if name.startswith(prefix + "/")}
    if prefix == "frontend":
        # The registered source includes the original online build metadata.
        # This explicit offline variant fixes it separately from its inputs.
        if (not set(FRONTEND_SOURCE_METADATA).issubset(selected)
                or any(type(selected[name]) is not bytes or content_digest(selected[name])[7:] != digest
                       for name, digest in FRONTEND_SOURCE_METADATA.items())):
            raise WorkspaceFileError("build_frontend_source_metadata_mismatch")
        if descriptor is None:
            if set(selected) != set(SOURCE_DIGESTS) | set(FRONTEND_SOURCE_METADATA):
                raise WorkspaceFileError("build_frontend_source_metadata_mismatch")
            return {name: selected[name] for name in SOURCE_DIGESTS}
        return {name: raw for name, raw in selected.items() if name not in FRONTEND_SOURCE_METADATA}
    return selected


def _controlled(name):
    from .engineering_registry import REPOSITORY

    return _read_fixed(REPOSITORY / CONTROLLED_ROOT / name)


def _reference(name, reference):
    digest = reference.rsplit("@", 1)[1]
    return EngineeringRef(kind="artifact", object_id=name, revision=digest[7:], authority="runner",
                          digest=digest, digest_algorithm="sha256")


def _notes_delivery(files, descriptor, compose, candidate):
    delivery = descriptor.delivery
    roles = (delivery.entry_service, delivery.database.migration_service, delivery.database.service)
    if delivery.database.mode != "postgres_alembic" or len(set(roles)) != 3:
        raise WorkspaceFileError("build_reference_delivery_unsupported")
    if compose.digest == REFERENCE_COMPOSE and roles == ("frontend", "backend", "postgres"):
        delivery.check_services(set(roles))
        return {}
    source = files[compose.path].decode("utf-8")
    # 通用文本检查能识别 ${...}，这里等价处理 Compose 中的密码引用，原文仍交给解析器校验。
    public_source = source.replace("__CH_SECRET_REF:POSTGRES_PASSWORD__", "${POSTGRES_PASSWORD}")
    if safe_context_text(public_source) != public_source:
        raise WorkspaceFileError("build_candidate_compose_sensitive_value")
    document = {}
    report = validate_compose_source(source, document_out=document, delivery=delivery)
    if not report.valid:
        raise WorkspaceFileError(report.diagnostics[0].code)
    services = document["services"]
    targets = {target.service: target for target in report.build_targets}
    web, api, store = roles
    if (set(services) != set(roles) or set(targets) != {web, api}
            or any("image" in services[role] for role in targets)
            or services[store].get("image") != POSTGRES_REFERENCE):
        raise WorkspaceFileError("build_reference_image_source_mismatch")
    for role, directory in ((api, "backend"), (web, "frontend")):
        target = targets[role]
        if (target.args or target.dockerfile != "Dockerfile"
                or PurePosixPath(compose.path).parent / target.context != PurePosixPath(directory)):
            raise WorkspaceFileError("build_reference_context_unsupported")
    runtime = EngineeringRef(kind="runtime", object_id="notes-artifact-verification",
        revision=report.parser_revision, authority="runner", digest=compose.digest, digest_algorithm="sha256")
    return dict(descriptor=candidate(DESCRIPTOR_FILENAME), delivery=delivery, output_roles=roles,
                compose_source=source, runtime_contract_ref=runtime,
                context_files=tuple(candidate(path) for path in sorted(files)
                                    if path.startswith(("backend/", "frontend/"))))


def prepare_build(files: Mapping[str, bytes], acceptance_ref: EngineeringRef
                  ) -> PreparedBuild | PreparedSiteBuild | PreparedNodeBuild:
    """Fix the definition from the same verified inputs the builders will use."""
    descriptor = None
    if DESCRIPTOR_FILENAME in files:
        if type(files[DESCRIPTOR_FILENAME]) is not bytes:
            raise WorkspaceFileError("workspace_project_descriptor_invalid")
        try:
            descriptor = parse_project_descriptor_bytes(files[DESCRIPTOR_FILENAME])
        except ValueError:
            raise WorkspaceFileError("workspace_project_descriptor_invalid") from None
    compose_path = descriptor.compose_path if descriptor is not None else "compose.yaml"
    if not isinstance(files.get(compose_path), bytes):
        raise WorkspaceFileError("build_candidate_compose_missing")
    toolchain = EngineeringRef(kind="artifact", object_id="moby-buildkit-rootless", revision="0.34.0",
        authority="runner", digest=TOOLCHAIN_DIGEST, digest_algorithm="sha256")
    frontend_bases = tuple(_reference(name + "-base", image) for name, image in BASES.items())
    delivery = descriptor.delivery if descriptor else None
    if delivery and delivery.database.mode == "none":
        if any(check.service != delivery.entry_service for check in delivery.checks):
            return prepare_node_build(files, descriptor, acceptance_ref, toolchain,
                                      _reference("node-base", BASES["node"]))
        return prepare_site_build(files, descriptor, acceptance_ref, toolchain, frontend_bases)
    if acceptance_ref.object_id not in NOTES_ACCEPTANCE or acceptance_ref.authority != "integration":
        raise WorkspaceFileError("build_project_delivery_required" if not delivery else "build_acceptance_unsupported")
    backend = VerifiedBackendSource.from_inputs(split_sources(files, "backend", descriptor=descriptor), descriptor=descriptor)
    frontend = VerifiedFrontendSource.from_inputs(split_sources(files, "frontend", descriptor=descriptor), descriptor=descriptor)

    def candidate(path):
        if path not in files or type(files[path]) is not bytes:
            raise WorkspaceFileError("build_candidate_file_missing")
        return BuildFileInput(path=path, digest=content_digest(files[path]))

    def controlled(name: str) -> tuple[BuildFileInput, bytes]:
        raw = _controlled(name)
        return BuildFileInput(origin="controlled_recipe", path=CONTROLLED_ROOT + name,
                              digest=content_digest(raw)), raw

    compose = candidate(compose_path)
    declared = _notes_delivery(files, descriptor, compose, candidate) if delivery else {}
    runtime_inputs = declared or dict(descriptor=controlled("project-descriptor.json")[0],
        runtime_contract_ref=EngineeringRef(kind="runtime", object_id="reference-local-artifact-verification",
            revision="p1-reference-runtime-r1", authority="runner",
            digest=content_digest(_controlled("runtime.compose.yaml")), digest_algorithm="sha256"))
    backend_recipe_input, backend_recipe = controlled("backend.offline.Dockerfile")
    frontend_recipe_input, frontend_recipe = controlled("frontend.offline.Dockerfile")
    validate_recipe(frontend_recipe)
    fixed = dict(recipes=(backend_recipe_input, frontend_recipe_input),
        locks=tuple(candidate(path) for path in ("backend/uv.lock", "frontend/package-lock.json")),
        toolchain_refs=(toolchain,), base_image_refs=(_reference("python-base", SOURCE_REFERENCE),
            *frontend_bases, _reference("postgres-dependency", POSTGRES_REFERENCE)),
        compose=compose, config_schema=controlled("config.schema.json")[0],
        migrations=tuple(candidate(path) for path in sorted(files) if path.startswith("backend/migrations/")),
        acceptance_assets_ref=acceptance_ref, **runtime_inputs)
    if descriptor is None and NOTES_TITLE_PATH not in files:
        definition = BuildDefinition(**fixed)
    else:
        try:
            if descriptor is None:
                chain = (*REFERENCE_CHAIN, read_notes_title_revision(files[NOTES_TITLE_PATH]))
            else:
                chain = tuple(read_migration_revision(item.path, files[item.path])
                              for item in fixed["migrations"] if is_revision_script(item.path))
        except (SyntaxError, ValueError):
            raise WorkspaceFileError("build_migration_chain_unsupported") from None
        revision = "p1-build-definition-r4" if declared else "p1-build-definition-r2"
        definition = BuildDefinition(schema_revision=revision, migration_chain=chain, **fixed)
    return PreparedBuild(definition, backend, frontend, backend_recipe, frontend_recipe)


def definition_for_candidate(files: Mapping[str, bytes], acceptance_ref: EngineeringRef) -> BuildDefinition:
    """Return only the definition for local methods that do not start a build."""
    return prepare_build(files, acceptance_ref).definition
