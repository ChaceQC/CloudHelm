"""按候选文件和独立验收包选择构建流程，记录实际使用的输入。"""

from collections.abc import Mapping
from dataclasses import dataclass

from modules.delivery.compose_compiler import _load_raw_document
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
from .offline_images import SOURCE_REFERENCE
from .site_build_inputs import PreparedSiteBuild, prepare_site_build
from .toolchain import TOOLCHAIN_DIGEST

CONTROLLED_ROOT = "infra/p1/reference-build/"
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


def prepare_build(files: Mapping[str, bytes], acceptance_ref: EngineeringRef) -> PreparedBuild | PreparedSiteBuild:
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
        return prepare_site_build(files, descriptor, acceptance_ref, toolchain, frontend_bases)
    if acceptance_ref.object_id not in NOTES_ACCEPTANCE or acceptance_ref.authority != "integration":
        raise WorkspaceFileError("build_project_delivery_required" if not delivery else "build_acceptance_unsupported")
    if delivery:
        document, diagnostics = _load_raw_document(files[compose_path].decode("utf-8"))
        if diagnostics or not isinstance(document.get("services"), dict):
            raise WorkspaceFileError("build_candidate_compose_invalid")
        services = document["services"]
        delivery.check_services(set(services))
        if (set(services) != {"frontend", "backend", "postgres"} or delivery.entry_service != "frontend"
                or delivery.database.mode != "postgres_alembic" or delivery.database.service != "postgres"
                or delivery.database.migration_service != "backend"):
            raise WorkspaceFileError("build_reference_delivery_unsupported")
        if (not all(isinstance(spec, dict) for spec in services.values())
                or services["postgres"].get("image") != POSTGRES_REFERENCE
                or not all(services[role].get("build") for role in ("backend", "frontend"))):
            raise WorkspaceFileError("build_reference_image_source_mismatch")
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

    runtime = EngineeringRef(kind="runtime", object_id="reference-local-artifact-verification",
        revision="p1-reference-runtime-r1", authority="runner",
        digest=content_digest(_controlled("runtime.compose.yaml")), digest_algorithm="sha256")
    backend_recipe_input, backend_recipe = controlled("backend.offline.Dockerfile")
    frontend_recipe_input, frontend_recipe = controlled("frontend.offline.Dockerfile")
    validate_recipe(frontend_recipe)
    fixed = dict(recipes=(backend_recipe_input, frontend_recipe_input),
        locks=tuple(candidate(path) for path in ("backend/uv.lock", "frontend/package-lock.json")),
        toolchain_refs=(toolchain,), base_image_refs=(_reference("python-base", SOURCE_REFERENCE),
            *frontend_bases, _reference("postgres-dependency", POSTGRES_REFERENCE)),
        descriptor=controlled("project-descriptor.json")[0],
        compose=candidate(compose_path),
        runtime_contract_ref=runtime, config_schema=controlled("config.schema.json")[0],
        migrations=tuple(candidate(path) for path in sorted(files) if path.startswith("backend/migrations/")),
        acceptance_assets_ref=acceptance_ref)
    if descriptor is None and NOTES_TITLE_PATH not in files:
        definition = BuildDefinition(**fixed)
    else:
        try:
            if descriptor is None:
                chain = (*REFERENCE_CHAIN, read_notes_title_revision(files[NOTES_TITLE_PATH]))
            else:
                chain = tuple(read_migration_revision(item.path, files[item.path])
                              for item in fixed["migrations"] if is_revision_script(item.path))
            definition = BuildDefinition(schema_revision="p1-build-definition-r2", migration_chain=chain, **fixed)
        except (SyntaxError, ValueError):
            raise WorkspaceFileError("build_migration_chain_unsupported") from None
    return PreparedBuild(definition, backend, frontend, backend_recipe, frontend_recipe)


def definition_for_candidate(files: Mapping[str, bytes], acceptance_ref: EngineeringRef) -> BuildDefinition:
    """Return only the definition for local methods that do not start a build."""
    return prepare_build(files, acceptance_ref).definition
