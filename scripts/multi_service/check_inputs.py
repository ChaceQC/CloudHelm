"""用两个示例核对多服务声明和部署计划。制品与连接只在内存中模拟。"""

from importlib import import_module
import json
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace as Obj
from unittest import TestCase

import yaml
from sqlalchemy.engine import URL

from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.delivery.deployment_requirements import inspect_compose
from modules.delivery.release_recipe import build_runtime, delivery_digest
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.build_records import BuildArtifactRecord
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.development_environment import POSTGRES_MANIFEST
from packages.contracts.p1.migration_chain import (
    NOTES_TITLE_PATH, REFERENCE_HEAD, is_revision_script, order_migration_chain, read_migration_revision,
)
from packages.contracts.p1.project_descriptor import DESCRIPTOR_FILENAME
from scripts.static_site.check_inputs import files

SAMPLE_DATABASE_REFS = {
    "POSTGRES_PASSWORD": "secret://hub/sample/POSTGRES_PASSWORD@v1",
    "DATABASE_URL": "secret://hub/sample/DATABASE_URL@v1",
}

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
prepare = import_module("services.dev-runner.engineering_definition").definition_for_candidate
remote = import_module("services.remote-agent.backend")
reject = TestCase().assertRaisesRegex


def artifact(role):
    digest = delivery_digest(role)
    storage = "oci-" + digest[7:]
    config = delivery_digest([role, "config"])
    content = EngineeringRef(kind="artifact", object_id=storage, revision="r1", authority="artifacts",
        digest=delivery_digest(storage), digest_algorithm="sha256")
    return BuildArtifactRecord(role=role, storage_id=storage, archive_digest=digest, archive_bytes=1024,
        content_ref=content, config_digest=config, image_id=config,
        manifest_digest=POSTGRES_MANIFEST if role == "store" else delivery_digest([role, "manifest"]))


def _rename_node_descriptor(raw: bytes) -> bytes:
    data = json.loads(raw.decode("utf-8"))
    rename = {"web": "portal", "api": "catalog"}
    data["entry_service"] = rename[data["entry_service"]]
    data["preview"]["entry_service"] = rename[data["preview"]["entry_service"]]
    services = {}
    for name, spec in data["services"].items():
        updated = dict(spec)
        if "depends_on" in updated:
            updated["depends_on"] = [rename.get(dep, dep) for dep in updated["depends_on"]]
        if "environment" in updated and "API_HOST" in updated["environment"]:
            updated["environment"] = {**updated["environment"], "API_HOST": "catalog"}
        services[rename.get(name, name)] = updated
    data["services"] = services
    for check in data["acceptance"]["http_checks"]:
        if check.get("service") in rename:
            check["service"] = rename[check["service"]]
    return json.dumps(data).encode("utf-8")


def plan(definition, artifacts, revision=None):
    runtime = build_runtime(definition, artifacts)
    if definition.has_migrations:
        configuration = ComposeEnvironmentConfig(config_revision_id="trial", secret_refs=SAMPLE_DATABASE_REFS,
            parameters={"NGINX_WORKER_PROCESSES": "1"})
    else:
        configuration = ComposeEnvironmentConfig(config_revision_id="trial")
    spec = bind_environment_config(runtime, configuration)
    state = EnvironmentState(environment_revision=int(revision is not None), database_revision=revision)
    config = Obj(configuration=configuration, secret_digests={}, resources=ResourceVector(disk_bytes=1024**3))
    _, inputs = plan_steps(Obj(definition=definition, artifacts=artifacts), Obj(namespace="trial"), config,
        spec, state, Obj(docker_identity_kind="oci_manifest"))
    return Obj(step_inputs=inputs, configuration=config, expected_state=state, normalized_spec=spec)


def check_node(ref):
    node = files(EXAMPLES / "node-pair")
    source = node["compose.yaml"]
    definition = prepare(node, ref)
    assert definition.output_roles == ("web", "api") and len(definition.recipes) == 2
    assert b".listen(3000," in node["api/server.mjs"] and b":3000/status" in node["api/health.mjs"]
    with reject(ValueError, "dependency_cycle"):
        prepare(node | {"compose.yaml": source.replace(b"build: ./api", b"build: ./api\n    depends_on: [web]")}, ref)
    multi_port = prepare(
        node | {
            "compose.yaml": source.replace(
                b'      - "127.0.0.1:58130:8080"',
                b'      - "127.0.0.1:58130:8080"\n      - "127.0.0.1:58131:8081"',
            ),
        },
        ref,
    )
    with reject(ValueError, "remote_ports_unsupported"):
        build_runtime(multi_port, (artifact("web"), artifact("api")))
    compose = yaml.safe_load(source)
    del compose["services"]["api"]["healthcheck"]
    with reject(ValueError, "dependency_healthcheck_missing"):
        prepare(node | {"compose.yaml": json.dumps(compose).encode()}, ref)

    renamed = node | {
        "compose.yaml": source.replace(b"  web:", b"  portal:").replace(b"  api:", b"  catalog:")
            .replace(b"API_HOST: api", b"API_HOST: catalog").replace(b"58130", b"58230"),
        DESCRIPTOR_FILENAME: _rename_node_descriptor(node[DESCRIPTOR_FILENAME]),
    }
    definition = prepare(renamed, ref)
    assert definition.output_roles == ("portal", "catalog")
    _, issues = inspect_compose("compose.yaml", renamed["compose.yaml"], set(renamed))
    assert not issues, issues
    candidate = plan(definition, (artifact("portal"), artifact("catalog")))
    entry = candidate.normalized_spec.services["portal"]
    assert entry.ports[0].published == 58230 and entry.environment["API_HOST"] == "catalog"
    assert candidate.step_inputs["service_update"]["order"] == ["catalog", "portal"]
    probes = candidate.step_inputs["health_verify"]["http_probes"]
    assert [(p["service"], p["port"], p["path"]) for p in probes] == [
        ("portal", 8080, "/"), ("catalog", 80, "/status")]

    shared = prepare(node | {"compose.yaml": source.replace(b"build: ./api", b"build: ./web")}, ref)
    web = artifact("web")
    pair = (web, web.model_copy(update={"role": "api"}))
    assert len(shared.recipes) == 1
    assert plan(shared, pair).step_inputs["artifact_prepare"]["archive_bytes"] == web.archive_bytes
    conflict = BuildArtifactRecord.model_validate(pair[1].model_dump() | {"manifest_digest": delivery_digest("other")})
    for records in ((web,), (web, conflict)):
        with reject(ValueError, "release_artifact_roles_incomplete"):
            build_runtime(shared, records)


def check_notes(ref):
    notes = {f"{folder}/{name}": raw for folder in ("backend", "frontend")
             for name, raw in files(EXAMPLES / "standalone-project" / folder).items()}
    notes.update(files(EXAMPLES / "renamed-notes"))
    definition = prepare(notes, ref)
    assert definition.output_roles == ("web", "api", "store")
    expected_chain = order_migration_chain(tuple(
        read_migration_revision(path, notes[path])
        for path in sorted(notes) if is_revision_script(path)
    ))
    assert expected_chain[-1].revision == REFERENCE_HEAD
    assert definition.deployment_migrations() == expected_chain
    _, issues = inspect_compose("compose.yaml", notes["compose.yaml"], set(notes))
    assert not issues, issues
    with reject(ValueError, "build_migration_chain_unsupported|migration_chain_not_linear"):
        prepare({name: raw for name, raw in notes.items() if name != expected_chain[0].path}, ref)
    with reject(ValueError, "build_migration_chain_unsupported|migration_chain_not_linear"):
        prepare(notes | {NOTES_TITLE_PATH: b'revision = "0003_notes_title"\ndown_revision = "0001_create_notes"\n'}, ref)
    descriptor = json.loads(notes[DESCRIPTOR_FILENAME])
    descriptor["migrations"]["stop_before_migration"] = ["api"]
    with reject(ValueError, "workspace_project_descriptor_invalid"):
        prepare(notes | {DESCRIPTOR_FILENAME: json.dumps(descriptor).encode()}, ref)
    with reject(ValueError, "invalid_image_reference|digest_pinned_image_required"):
        prepare(notes | {"compose.yaml": notes["compose.yaml"].replace(b"image: postgres:", b"image: bad image:")}, ref)

    artifacts = tuple(artifact(name) for name in definition.output_roles)
    alt_store = artifact("other").model_copy(update={"role": "store"})
    assert build_runtime(definition, (*artifacts[:2], alt_store)).services["store"].image == (
        f"cloudhelm-store@{alt_store.manifest_digest}"
    )
    with reject(ValueError, "deployment_migration_baseline_incompatible"):
        plan(definition, artifacts, revision="unknown")
    candidate = plan(definition, artifacts)
    step = candidate.step_inputs["database_migrate"]
    assert (step["database_service"], step["migration_service"]) == ("store", "api")
    assert step["database_instance_id"] == "trial-store"
    assert candidate.step_inputs["service_update"]["order"] == ["store", "api", "web"]

    # 节点在变更前按计划核对连接指向的服务和数据库。
    database = URL.create("postgresql+psycopg", username="reference_app", password=token_hex(),
                          host="store", database="reference_notes")
    env = {"store": {"POSTGRES_DB": database.database, "POSTGRES_USER": "reference_owner",
                     "POSTGRES_PASSWORD": token_hex()},
           "api": {"DATABASE_URL": database.render_as_string(hide_password=False)}}
    executor = Obj(_environment=lambda deployment, service: env[service])
    deployment = Obj(plan=candidate)
    assert remote.Backend._check_database_inputs(executor, deployment)[:2] == ("api", database)
    for wrong in (database.set(host="postgres"), database.set(database="other")):
        env["api"]["DATABASE_URL"] = wrong.render_as_string(hide_password=False)
        with reject(remote.RemoteError, "remote_database_secret_scope_invalid"):
            remote.Backend._check_database_inputs(executor, deployment)


def check():
    ref = EngineeringRef(kind="acceptance_assets", object_id="node-pair-v1-checks", authority="integration",
        revision="v1", digest_algorithm="sha256", digest=delivery_digest("sample"))
    check_node(ref)
    check_notes(ref.model_copy(update={"object_id": "reference-acceptance-r1"}))
    print("Node 双服务与改名便签的声明、制品、依赖顺序、迁移和数据库连接检查通过。")


if __name__ == "__main__":
    check()
