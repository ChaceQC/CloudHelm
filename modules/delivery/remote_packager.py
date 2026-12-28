"""Deterministic minimal bundle builder for standalone Remote Agent distribution."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from importlib.metadata import PackageNotFoundError, version as pkg_version
import io
import json
import os
from pathlib import Path
import tarfile
import tomllib

from modules.platform_paths import state_path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Exact minimal source globs required for `python -B -m services.remote-agent`
# to run on an isolated target host without Hub control-plane, DB, or DBOS modules.
_BUNDLE_PATTERNS: tuple[str, ...] = (
    "services/remote-agent/*.py",
    "packages/contracts/**/*.py",
    "modules/artifacts/content_files.py",
    "modules/artifacts/oci_archive.py",
    "modules/common/errors.py",
    "modules/compose/compose.py",
    "modules/compose/compose_fields.py",
    "modules/compose/compose_parse.py",
    "modules/compose/compose_slots.py",
    "modules/compose/permit_clock.py",
    "modules/compose/step_inputs.py",
    "modules/compose/step_planning.py",
    "modules/compose/step_probes.py",
    "modules/platform_paths.py",
    "modules/secret_box.py",
    "scripts/ops/backup.py",
    "scripts/ops/target_inventory.py",
)

# `release_validation.py` is a dev-runner/Hub local release verification module that
# imports `modules.delivery.node_runtime` and `services.dev-runner.*`; it is not
# executed on standalone Remote Agent target hosts.
_EXCLUDED_FILES: frozenset[str] = frozenset({
    "services/remote-agent/release_validation.py",
})

_RUNTIME_PACKAGES: tuple[tuple[str, str], ...] = (
    ("pydantic", "pydantic"),
    ("httpx", "httpx"),
    ("rfc8785", "rfc8785"),
    ("sqlalchemy", "SQLAlchemy"),
    ("psycopg", "psycopg[binary]"),
    ("PyYAML", "PyYAML"),
)


@dataclass(frozen=True, slots=True)
class RemoteAgentBundle:
    archive_path: Path
    sha256: str
    file_count: int
    size_bytes: int


def _pinned_requirements() -> bytes:
    lines: list[str] = []
    for dist_name, install_spec in _RUNTIME_PACKAGES:
        try:
            ver = pkg_version(dist_name)
            lines.append(f"{install_spec}=={ver}")
        except PackageNotFoundError:
            lines.append(install_spec)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _bundle_version_metadata(repo_root: Path) -> bytes:
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(pyproject["project"]["version"])
    return (json.dumps({"version": version}, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _collect_files(repo_root: Path) -> list[tuple[str, bytes]]:
    seen: dict[str, bytes] = {}
    for pattern in _BUNDLE_PATTERNS:
        for path in sorted(repo_root.glob(pattern)):
            if path.is_file() and "__pycache__" not in path.parts:
                rel = path.relative_to(repo_root).as_posix()
                if rel not in _EXCLUDED_FILES:
                    seen[rel] = path.read_bytes()
    # Ensure empty package __init__.py markers exist for every parent directory without
    # pulling in Hub control-plane re-export facades (such as modules/artifacts/__init__.py).
    for rel in list(seen):
        parts = rel.split("/")[:-1]
        for idx in range(1, len(parts) + 1):
            init_rel = "/".join(parts[:idx]) + "/__init__.py"
            if init_rel not in seen:
                seen[init_rel] = b""
    seen["remote-version.json"] = _bundle_version_metadata(repo_root)
    seen["requirements-remote.txt"] = _pinned_requirements()
    return sorted(seen.items(), key=lambda item: item[0])


def build_remote_agent_bundle(
    *, repo_root: Path | None = None, output_dir: Path | None = None
) -> RemoteAgentBundle:
    """Create (or reuse cached) deterministic tar.gz for Remote Agent deployment."""
    root = repo_root or REPO_ROOT
    items = _collect_files(root)
    hasher = hashlib.sha256()
    for rel, content in items:
        hasher.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(content).digest())
    content_digest = hasher.hexdigest()

    dest_dir = output_dir or state_path("remote-bundles")
    dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive_path = dest_dir / f"remote-agent-{content_digest[:16]}.tar.gz"

    if not archive_path.is_file():
        tmp_path = dest_dir / f".remote-agent-{content_digest[:16]}.tmp-{os.getpid()}"
        try:
            with tarfile.open(tmp_path, mode="w:gz", compresslevel=6) as tar:
                for rel, content in items:
                    info = tarfile.TarInfo(name=rel)
                    info.size = len(content)
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = "root"
                    info.gname = "root"
                    info.mode = 0o644
                    tar.addfile(info, io.BytesIO(content))
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, archive_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    archive_bytes = archive_path.read_bytes()
    return RemoteAgentBundle(
        archive_path=archive_path,
        sha256="sha256:" + hashlib.sha256(archive_bytes).hexdigest(),
        file_count=len(items),
        size_bytes=len(archive_bytes),
    )
