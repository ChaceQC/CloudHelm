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
    assert {f.path for f in definition.context_files} == {name for name in site if name.startswith("site/")}
    assert definition == prepare(site | {"README.md": b"docs"}, ref)
    for path in ("site/package-lock.json", "site/src/app.js", "compose.yaml", DESCRIPTOR_FILENAME):
        changed = prepare(site | {path: site[path] + b"\n"}, ref)
        assert build_digest(changed) != build_digest(definition)
    compose = site["compose.yaml"]
    _, issues = inspect_compose("compose.yaml", compose, set(site))
    assert not [issue for issue in issues if issue.source in {"runner", "compose"}]
    for change in ({DESCRIPTOR_FILENAME: b"{}"}, {"compose.yaml": b"services: {site: {}}"},
                   {"compose.yaml": compose.replace(b"  site:", b"  site: {}\n  site:")},
                   {"site/Dockerfile": b"FROM other"}, {"site/nginx.conf": b"listen 80;"}):
        with reject(ValueError):
            prepare(site | change, ref)
    for change in ({"output_roles": ("site", "site")}, {"platform": "linux/arm64"}, {"database_mode": None}):
        with reject(ValueError):
            BuildDefinition.model_validate(definition.model_dump() | change)
    with reject(ValueError):
        verification_assets(Path.cwd(), ref.model_copy(update={"object_id": "unregistered"}))

    notes_ref = ref.model_copy(update={"object_id": "reference-acceptance-r1"})
    notes = files(SOURCE.parent / "standalone-project")
    notes[DESCRIPTOR_FILENAME] = json.dumps({"delivery": {"entry_service": "frontend",
        "database": {"mode": "postgres_alembic", "service": "postgres", "migration_service": "backend"},
        "checks": [{"service": "frontend", "check_id": "notes.home"}]}}).encode()
    built = prepare(notes, notes_ref)
    assert set(built.output_roles) == {"frontend", "backend", "postgres"} and built.deployment_migrations()
    assert verification_phases(verification_assets(Path.cwd(), notes_ref)) == (
        "baseline", "seed", "verify-persisted", "not-ready")
    with reject(ValueError):
        prepare(notes | {"compose.yaml": notes["compose.yaml"].replace(b"image: postgres:", b"image: other:")}, notes_ref)

    with TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "store").mkdir(mode=0o700)
        source = root / "sample.tar"
        source.write_bytes(archive(image()))
        with ArtifactStore(root / "store") as store:
            record = build_artifact_record("site", store.publish(source))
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
    with reject(ValueError):
        BuildExecutionArtifact.model_validate(loaded.model_dump() | {"platform": "linux/arm64"})
    print("站点、便签、输入变更以及错误声明、验收包、归档、平台和加载镜像检查通过。")


if __name__ == "__main__":
    check()
