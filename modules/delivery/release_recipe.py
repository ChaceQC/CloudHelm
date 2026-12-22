"""One versioned archive recipe; it cannot select caller commands or images."""

import json
import hashlib

import rfc8785

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import parse_release_source
from modules.delivery.compose_compiler import compile_source_compose_to_release
from packages.contracts.p1.build_records import build_digest
from packages.contracts.p1.delivery_records import ARCHIVE_VARIANT, SITE_VARIANT
from packages.contracts.p1.workspace_git import content_digest

def build_variant(definition):
    return SITE_VARIANT if definition.database_mode == "none" else ARCHIVE_VARIANT


def build_runtime(definition, artifacts):
    """按构建时锁定的源文件和实测镜像编译，供验收、试跑与发布共用。"""
    if not definition.matches_services(artifacts):
        raise TaskBoundaryError("release_artifact_roles_incomplete")
    if definition.database_mode == "none":
        runtime = compile_release_runtime(definition.compose_source, artifacts)
        if (set(runtime.services) != set(definition.output_roles)
                or any(runtime.services[item.role].image != f"cloudhelm-{item.role}@{item.manifest_digest}"
                       for item in artifacts)):
            raise TaskBoundaryError("release_runtime_image_mismatch")
        return runtime
    if (definition.descriptor.origin != "controlled_recipe"
            or definition.descriptor.path != "infra/p1/reference-build/project-descriptor.json"):
        raise TaskBoundaryError("release_build_variant_unsupported")
    return archive_runtime(artifacts)


def compile_release_runtime(compose_source_text: str, artifacts, *, default_network: str = "application"):
    """Compile a controlled source Compose (r2 subset with build blocks) into a digest-pinned ReleaseComposeSpec."""
    built_images = {item.role: f"cloudhelm-{item.role}@{item.manifest_digest}" for item in artifacts}
    return compile_source_compose_to_release(
        compose_source_text, built_images, default_network=default_network,
    ).release


def parameter_contract_digest(runtime):
    return delivery_digest({"recipe": SITE_VARIANT if len(runtime.services) == 1 else ARCHIVE_VARIANT,
        "parameters": {key: slot.model_dump(mode="json") for key, slot in runtime.parameter_contract.items()},
        "secrets": {key: slot.model_dump(mode="json") for key, slot in runtime.secret_reference_contract.items()}})


def delivery_digest(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return "sha256:" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()


def archive_runtime(artifacts):
    images = {item.role: f"cloudhelm-{item.role}@{item.manifest_digest}" for item in artifacts}
    services = {role: {"image": image, "networks": ["application"], "restart": "unless-stopped"}
                for role, image in images.items()}
    services["postgres"].update(
        environment={"POSTGRES_DB": "reference_notes", "POSTGRES_USER": "reference_owner",
                     "POSTGRES_PASSWORD": "__CH_SECRET_REF:POSTGRES_PASSWORD__"},
        volumes=[{"type": "volume", "source": "database", "target": "/var/lib/postgresql/data"}],
        healthcheck={"test": ["CMD", "pg_isready", "-U", "reference_owner", "-d", "reference_notes"]},
    )
    services["backend"].update(
        environment={"DATABASE_URL": "__CH_SECRET_REF:DATABASE_URL__"},
        healthcheck={"test": ["CMD", "python", "-c",
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)"]},
    )
    services["frontend"].update(
        environment={"NGINX_WORKER_PROCESSES": "__CH_PARAMETER:NGINX_WORKER_PROCESSES__"},
        ports=[{"host_ip": "127.0.0.1", "published": 58080, "target": 80}],
        healthcheck={"test": ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1/"]},
    )
    source = {"name": "cloudhelm-notes-archive", "services": services,
              "networks": {"application": {"internal": True}}, "volumes": {"database": {}},
              "x-cloudhelm": {"contract": "cloudhelm.p1.compose-r1", "parameters": {
                  "NGINX_WORKER_PROCESSES": {"service": "frontend", "target": "environment.NGINX_WORKER_PROCESSES",
                                             "kind": "enum", "allowed_values": ["1", "2"]}},
                  "secret_refs": {name: {"service": service, "target": "environment." + name}
                                  for name, service in (("POSTGRES_PASSWORD", "postgres"), ("DATABASE_URL", "backend"))}}}
    return parse_release_source(json.dumps(source, ensure_ascii=False, sort_keys=True))


def variant_digest(record):
    definition = record.fixed_inputs.definition
    return content_digest((build_variant(definition) + ":" + build_digest(definition)).encode("utf-8"))


def runtime_verification_digest(record, artifacts, configuration, *, runtime=None):
    definition = record.fixed_inputs.definition
    runtime = runtime or build_runtime(definition, artifacts)
    return delivery_digest({"recipe": build_variant(definition), "build_operation_id": record.operation_id,
        "build_input_digest": record.build_input_digest,
        "artifacts": [item.model_dump(mode="json") for item in sorted(artifacts, key=lambda item: item.role)],
        "runtime_digest": runtime.release_digest,
        "test_configuration": configuration.model_dump(mode="json")})
