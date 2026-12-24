"""核对站点和便签的构建声明，以及错误服务、平台和镜像能否被拒绝。"""

from datetime import UTC, datetime
from importlib import import_module
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from modules.artifacts.content_store import ArtifactStore
from modules.delivery.deployment_requirements import inspect_compose
from modules.delivery.release_recipe import build_runtime
from modules.integration.verification import verification_assets, verification_phases
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_records import (
    BuildExecutionArtifact, BuildExecutionObservation, build_artifact_record, build_digest,
)
from packages.contracts.p1.build_requests import BuildDefinition
from packages.contracts.p1.project_descriptor import DESCRIPTOR_FILENAME
from packages.contracts.p1.workspace_git import content_digest
from scripts.p1.check_artifact_content import archive, image
from scripts.static_site.prepare import SOURCE

prepare = import_module("services.dev-runner.engineering_definition").definition_for_candidate
reject = TestCase().assertRaises


def files(root):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root, encoding="utf-8")
    return {name: (root / name).read_bytes() for name in names.rstrip("\0").split("\0")}


def check():
    site = files(SOURCE / "delivery") | {"site/" + name: raw for name, raw in files(SOURCE / "site").items()}
    ref = EngineeringRef(kind="acceptance_assets", object_id="handbook-v1-checks", authority="integration",
                         revision="v1", digest_algorithm="sha256", digest=content_digest(b"sample"))
    definition = prepare(site, ref)
    assert definition.output_roles == ("site",) and definition.deployment_migrations() == ()
    assert definition.platform == "linux/amd64" and definition.network_mode == "online_cached"
    assert [f.path for f in definition.recipes] == ["site/Dockerfile"]
    assert any(f.path == "site/package-lock.json" for f in definition.locks)
    assert definition == prepare(site | {"README.md": b"docs"}, ref)
    arm_definition = prepare(site, ref, platform="linux/arm64", network_mode="strict_offline")
    assert arm_definition.platform == "linux/arm64" and arm_definition.network_mode == "strict_offline"
    assert build_digest(arm_definition) != build_digest(definition)
    for path in ("site/package-lock.json", "site/Dockerfile", "compose.yaml", DESCRIPTOR_FILENAME):
        changed = prepare(site | {path: site[path] + b"\n"}, ref)
        assert build_digest(changed) != build_digest(definition)
    compose = site["compose.yaml"]
    _, issues = inspect_compose("compose.yaml", compose, set(site))
    assert not [issue for issue in issues if issue.source in {"runner", "compose"}]
    for change in (
        {DESCRIPTOR_FILENAME: b'{"unknown_field": 1}'},
        {"compose.yaml": b"services: {site: {}}"},
        {"compose.yaml": compose.replace(b"  site:", b"  site: {}\n  site:")},
        {"compose.yaml": b"services:\n  site:\n    image: \"bad image!\"\n    restart: unless-stopped\n    networks: [application]\n"},
    ):
        with reject(ValueError):
            prepare(site | change, ref)
    with reject(ValueError):
        prepare({name: raw for name, raw in site.items() if name != "site/Dockerfile"}, ref)
    for change in (
        {"output_roles": ("site", "site")},
        {"platform": "windows/amd64"},
        {"network_mode": "arbitrary"},
        {"entry_service": "missing"},
    ):
        with reject(ValueError):
            BuildDefinition.model_validate(definition.model_dump() | change)
    with reject(ValueError):
        verification_assets(Path.cwd(), ref.model_copy(update={"object_id": "unregistered"}))

    notes_ref = ref.model_copy(update={"object_id": "reference-acceptance-r1"})
    notes = {f"{folder}/{name}": raw for folder in ("backend", "frontend")
             for name, raw in files(SOURCE.parent / "standalone-project" / folder).items()}
    notes_compose = (SOURCE.parent / "renamed-notes" / "compose.yaml").read_text(encoding="utf-8")
    notes_compose = (
        notes_compose
        .replace("  web:", "  frontend:")
        .replace("  api:", "  backend:")
        .replace("  store:", "  postgres:")
        .replace("      api:", "      backend:")
        .replace("      store:", "      postgres:")
        .replace("service: web", "service: frontend")
        .replace("service: api", "service: backend")
        .replace("service: store", "service: postgres")
    ).encode("utf-8")
    notes["compose.yaml"] = notes_compose
    notes[DESCRIPTOR_FILENAME] = json.dumps({
        "schema_revision": "p2-project-descriptor-r2",
        "project_kind": "standalone-notes",
        "compose_path": "compose.yaml",
        "entry_service": "frontend",
        "services": {
            "frontend": {
                "build": {"context": "frontend", "dockerfile": "Dockerfile"},
                "ports": [80],
                "depends_on": ["backend"],
            },
            "backend": {
                "build": {"context": "backend", "dockerfile": "Dockerfile"},
                "ports": [8000],
                "healthcheck": {"kind": "http", "path": "/ready"},
                "depends_on": ["postgres"],
            },
            "postgres": {
                "image": "postgres:16.13@sha256:5d143123fdf80462d1778cd4f24b9f7ca13c87174bca19141fb194c5a1ebca59",
                "ports": [5432],
                "volumes": ["database:/var/lib/postgresql/data"],
            },
        },
        "preview": {"mode": "web_http", "entry_service": "frontend", "container_port": 80, "health_path": "/"},
        "acceptance": {
            "mode": "http_checks",
            "http_checks": [{"id": "notes.home", "service": "frontend", "path": "/"}],
        },
        "migrations": {
            "service": "backend",
            "command": ["alembic", "upgrade", "head"],
            "version_command": ["alembic", "current"],
            "database_service": "postgres",
        },
    }).encode()
    built = prepare(notes, notes_ref)
    assert built.output_roles == ("frontend", "backend", "postgres") and built.deployment_migrations()
    assert verification_phases(verification_assets(Path.cwd(), ref)) == ("site",)
    assert verification_phases(verification_assets(Path.cwd(), ref.model_copy(update={"object_id": "node-pair-v1-checks"}))) == ("node-pair",)
    # 干跑校验放行不带 @sha256 的合法第三方镜像，并拒绝非法镜像名。
    unpinned_compose = notes_compose.replace(
        b"postgres:16.13@sha256:5d143123fdf80462d1778cd4f24b9f7ca13c87174bca19141fb194c5a1ebca59",
        b"postgres:17-alpine",
    )
    assert prepare(notes | {"compose.yaml": unpinned_compose}, notes_ref).output_roles == ("frontend", "backend", "postgres")
    with reject(ValueError):
        prepare(notes | {"compose.yaml": notes_compose.replace(b"image: postgres:", b"image: bad image:")}, notes_ref)

    with TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "store").mkdir(mode=0o700)
        source = root / "sample.tar"
        source.write_bytes(archive(image()))
        with ArtifactStore(root / "store") as store:
            record = build_artifact_record("site", store.publish(source, expected_platform="linux/amd64"))
    assert build_runtime(definition, (record,)).services["site"].ports[0].target == 8080
    for records in ((), (record, record), (record.model_copy(update={"role": "backend"}),)):
        with reject(ValueError):
            build_runtime(definition, records)
    loaded = BuildExecutionArtifact(role="site", storage_id=record.storage_id, manifest_digest=record.manifest_digest,
        config_digest=record.config_digest, loaded_image_id=record.manifest_digest, docker_identity_kind="oci_manifest")
    observed = BuildExecutionObservation(observation_id="obs", operation_id="build", request_digest=build_digest(ref),
        build_input_digest=build_digest(definition), executor_instance_id="runner", executor_generation=1,
        closure="ended_reconciled", exit_code=0, artifacts=(loaded,), observed_at=datetime.now(UTC),
        method_ref=ref.model_copy(update={"kind": "method"}))
    assert observed.matches_artifacts((record,))
    wrong = loaded.model_copy(update={"loaded_image_id": content_digest(b"other")})
    assert not observed.model_copy(update={"artifacts": (wrong,)}).matches_artifacts((record,))
    arm_loaded = loaded.model_copy(update={"platform": "linux/arm64"})
    assert not observed.model_copy(update={"artifacts": (arm_loaded,)}).matches_artifacts((record,))
    with reject(ValueError):
        BuildExecutionArtifact.model_validate(loaded.model_dump() | {"platform": "windows/amd64"})
    print("站点、便签、输入变更以及错误声明、验收包、归档、平台和加载镜像检查通过。")


if __name__ == "__main__":
    check()
