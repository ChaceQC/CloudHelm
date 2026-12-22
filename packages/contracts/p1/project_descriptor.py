"""Declarative ProjectDescriptor contract for project-scoped developer tools and mutable scope."""

from __future__ import annotations

import fnmatch
import json
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.reference_build_scope import REFERENCE_BUILD_MUTABLE_PATHS
from packages.contracts.p1.workspace_git import workspace_path


DESCRIPTOR_SCHEMA_REVISION = "p2-project-descriptor-r1"
DESCRIPTOR_FILENAME = "cloudhelm.project.json"
MAX_DESCRIPTOR_BYTES = 32 * 1024

ALLOWED_TEST_RUNNERS = Literal["pytest", "python_unittest", "vitest", "npm_test"]
ALLOWED_LINT_RUNNERS = Literal["python_syntax", "ruff", "mypy", "tsc", "eslint"]


class ProjectTestSuite(Contract):
    suite_id: Identifier
    runner: ALLOWED_TEST_RUNNERS
    working_dir: str = Field(default=".", max_length=256)
    default_target: str = Field(default=".", max_length=256)
    allowed_path_prefix: str = Field(default="", max_length=256)
    timeout_seconds: int = Field(default=20, strict=True, ge=1, le=30)

    @field_validator("working_dir", "default_target")
    @classmethod
    def check_rel_path(cls, value: str) -> str:
        return "." if value == "." else workspace_path(value, allow_root=True)

    @field_validator("allowed_path_prefix")
    @classmethod
    def check_prefix(cls, value: str) -> str:
        return "" if not value else workspace_path(value, allow_root=True)


class ProjectLintTarget(Contract):
    target_id: Identifier
    runner: ALLOWED_LINT_RUNNERS
    working_dir: str = Field(default=".", max_length=256)
    paths: tuple[str, ...] = Field(default=(), max_length=32)
    timeout_seconds: int = Field(default=15, strict=True, ge=1, le=30)

    @field_validator("working_dir")
    @classmethod
    def check_dir(cls, value: str) -> str:
        return "." if value == "." else workspace_path(value, allow_root=True)

    @field_validator("paths")
    @classmethod
    def check_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(workspace_path(item) for item in values)


class ProjectHttpService(Contract):
    service: Identifier
    host: Literal["127.0.0.1", "localhost", "backend", "frontend"] = "127.0.0.1"
    port: int = Field(strict=True, ge=1, le=65535)
    allowed_methods: tuple[Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"], ...] = (
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
    )


class ProjectDependencyManifest(Contract):
    ecosystem: Literal["python-uv", "node-npm"]
    manifest_path: str
    lock_path: str

    @field_validator("manifest_path", "lock_path")
    @classmethod
    def check_manifest(cls, value: str) -> str:
        return workspace_path(value)


ServiceKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
DatabaseMode = Literal["none", "postgres_no_change", "postgres_alembic"]


class DeliveryDatabase(Contract):
    mode: DatabaseMode
    service: ServiceKey | None = None
    migration_service: ServiceKey | None = None

    @model_validator(mode="after")
    def check_mode(self):
        if ((self.mode == "none") != (self.service is None)
                or (self.mode == "postgres_alembic") != (self.migration_service is not None)):
            raise ValueError("project_database_services_mismatch")
        return self


class DeliveryCheck(Contract):
    service: ServiceKey
    check_id: Identifier


class ProjectDelivery(Contract):
    entry_service: ServiceKey
    database: DeliveryDatabase
    checks: tuple[DeliveryCheck, ...] = Field(min_length=1, max_length=64)

    @field_validator("checks")
    @classmethod
    def unique_checks(cls, checks):
        if len({check.check_id for check in checks}) != len(checks):
            raise ValueError("project_delivery_check_duplicate")
        return checks

    def check_services(self, services: set[str]) -> None:
        required = {self.entry_service, *(check.service for check in self.checks)}
        required.update(key for key in (self.database.service, self.database.migration_service) if key)
        if not required <= services:
            raise ValueError("project_delivery_service_missing")


class ProjectDescriptor(Contract):
    """Thin project extension declaring safe developer checks, probes, dependency files and edit scope."""

    schema_revision: Literal["p2-project-descriptor-r1"] = DESCRIPTOR_SCHEMA_REVISION
    project_kind: Identifier = "generic-web"
    compose_path: str = "compose.yaml"
    delivery: ProjectDelivery | None = Field(default=None, exclude_if=lambda value: value is None)
    mutable_path_globs: tuple[str, ...] = Field(default=(), max_length=64)
    protected_path_globs: tuple[str, ...] = Field(
        default=(
            "**/.env", "**/.env.*", "*.pem", "*.key", ".gitmodules", ".lfsconfig",
            "docs/acceptance/**",
        ),
        max_length=64,
    )
    test_suites: tuple[ProjectTestSuite, ...] = Field(default=(), max_length=16)
    lint_targets: tuple[ProjectLintTarget, ...] = Field(default=(), max_length=16)
    http_probe_services: tuple[ProjectHttpService, ...] = Field(default=(), max_length=8)
    dependency_manifests: tuple[ProjectDependencyManifest, ...] = Field(default=(), max_length=8)
    sandbox_exec_enabled: bool = True

    @field_validator("compose_path")
    @classmethod
    def check_compose_path(cls, value: str) -> str:
        return workspace_path(value)

    @field_validator("mutable_path_globs", "protected_path_globs")
    @classmethod
    def check_globs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in values:
            if not pattern or pattern.startswith("/") or "\\" in pattern or ".." in pattern.split("/"):
                raise ValueError("project_descriptor_glob_invalid")
        return values


REFERENCE_NOTES_DESCRIPTOR = ProjectDescriptor(
    project_kind="reference-notes-fastapi-react",
    compose_path="compose.yaml",
    mutable_path_globs=REFERENCE_BUILD_MUTABLE_PATHS,
    test_suites=(
        ProjectTestSuite(
            suite_id="backend.unittest",
            runner="python_unittest",
            working_dir="backend",
            default_target="tests",
            allowed_path_prefix="backend",
            timeout_seconds=20,
        ),
        ProjectTestSuite(
            suite_id="backend.pytest",
            runner="pytest",
            working_dir="backend",
            default_target="tests",
            allowed_path_prefix="backend",
            timeout_seconds=20,
        ),
    ),
    lint_targets=(
        ProjectLintTarget(
            target_id="backend.syntax",
            runner="python_syntax",
            working_dir="backend",
            paths=("backend/app", "backend/migrations"),
            timeout_seconds=10,
        ),
    ),
    http_probe_services=(
        ProjectHttpService(service="backend", host="127.0.0.1", port=8000),
    ),
    dependency_manifests=(
        ProjectDependencyManifest(
            ecosystem="python-uv",
            manifest_path="backend/pyproject.toml",
            lock_path="backend/uv.lock",
        ),
        ProjectDependencyManifest(
            ecosystem="node-npm",
            manifest_path="frontend/package.json",
            lock_path="frontend/package-lock.json",
        ),
    ),
    sandbox_exec_enabled=True,
)


def match_workspace_glob(path: str, pattern: str) -> bool:
    """Match a portable relative path against a simple POSIX glob (supporting **/)."""
    if pattern == path:
        return True
    if "**/" in pattern:
        prefix, suffix = pattern.split("**/", 1)
        if prefix and not path.startswith(prefix):
            return False
        rest = path[len(prefix):]
        parts = rest.split("/")
        return any(fnmatch.fnmatchcase("/".join(parts[i:]), suffix) for i in range(len(parts)))
    if pattern.endswith("/**"):
        base = pattern[:-3]
        return path == base or path.startswith(base + "/")
    return fnmatch.fnmatchcase(path, pattern)


def is_path_mutable(path: str, descriptor: ProjectDescriptor) -> bool:
    """Protected paths always win; when mutable_path_globs is non-empty, require a match."""
    if any(match_workspace_glob(path, pattern) for pattern in descriptor.protected_path_globs):
        return False
    if not descriptor.mutable_path_globs:
        return True
    return any(match_workspace_glob(path, pattern) for pattern in descriptor.mutable_path_globs)


def parse_project_descriptor_bytes(raw: bytes) -> ProjectDescriptor:
    if len(raw) > MAX_DESCRIPTOR_BYTES:
        raise ValueError("project_descriptor_too_large")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("project_descriptor_invalid_json") from None
    return ProjectDescriptor.model_validate(parsed)


def diagnose_project_descriptor_bytes(raw: bytes) -> list[dict[str, str]]:
    """Return bounded, value-free field diagnostics for an invalid cloudhelm.project.json."""
    from pydantic import ValidationError

    if len(raw) > MAX_DESCRIPTOR_BYTES:
        return [{"loc": "$", "type": "too_large", "msg": "Descriptor exceeds 32 KiB limit"}]
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return [{"loc": "$", "type": "invalid_json", "msg": "Descriptor must be valid UTF-8 JSON"}]
    try:
        ProjectDescriptor.model_validate(parsed)
    except ValidationError as error:
        diagnostics: list[dict[str, str]] = []
        for item in error.errors(include_url=False, include_input=False)[:8]:
            loc = ".".join(str(part) for part in item.get("loc", ())) or "$"
            diagnostics.append({
                "loc": loc[:128],
                "type": str(item.get("type", "validation_error"))[:64],
                "msg": str(item.get("msg", "invalid value"))[:200],
            })
        return diagnostics
    return []


PROJECT_DESCRIPTOR_SCHEMA_HINT = (
    "ProjectDescriptor (p2-project-descriptor-r1) fields: "
    "schema_revision='p2-project-descriptor-r1', project_kind, compose_path, "
    "mutable_path_globs, protected_path_globs, sandbox_exec_enabled; "
    "test_suites[{suite_id, runner('pytest'|'python_unittest'|'vitest'|'npm_test'), working_dir, default_target, allowed_path_prefix, timeout_seconds}]; "
    "lint_targets[{target_id, runner('python_syntax'|'ruff'|'mypy'|'tsc'|'eslint'), working_dir, paths, timeout_seconds}]; "
    "http_probe_services[{service, host('127.0.0.1'|'localhost'|'backend'|'frontend'), port, allowed_methods}]; "
    "dependency_manifests[{ecosystem('python-uv'|'node-npm'), manifest_path, lock_path}]; "
    "delivery{entry_service,database{mode('none'|'postgres_no_change'|'postgres_alembic'),"
    "service?,migration_service?},checks[{service,check_id}]}."
)
