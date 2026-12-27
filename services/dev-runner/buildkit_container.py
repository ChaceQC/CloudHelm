"""Generic Docker Buildx image build engine with process-group stop and OCI export."""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from modules.common.errors import ArtifactContentError
from modules.execution.docker_endpoint import socket_path, use_socket
from packages.contracts.nodes.runner_capabilities import CapabilityEvidence

from .artifact_environment_docker import engine
from .build_logs import retain_build_output
from modules.builds.toolchain import DOCKER, ProbeFailure, classify_diagnostic, private_directory, safe_diagnostic
from .oci_image_io import MAX_EXPORT_BYTES, normalize_oci_archive, platform_arch
from .resource_context import current_group

POLL_INTERVAL_SECONDS = 0.25
TERMINATE_GRACE_SECONDS = 5.0
DEFAULT_BUILD_TIMEOUT_SECONDS = 900.0
_STREAM_MEMORY_LIMIT = 512 * 1024

_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ROLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BUILD_ARG_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_PROXY_ENV_MAP = (
    ("CLOUDHELM_BUILD_HTTP_PROXY", ("HTTP_PROXY", "http_proxy")),
    ("CLOUDHELM_BUILD_HTTPS_PROXY", ("HTTPS_PROXY", "https_proxy")),
    ("CLOUDHELM_BUILD_NO_PROXY", ("NO_PROXY", "no_proxy")),
)
_MIRROR_ENV = "CLOUDHELM_REGISTRY_MIRROR"


def _build_timeout_seconds() -> float:
    raw = os.environ.get("CLOUDHELM_BUILD_TIMEOUT_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_BUILD_TIMEOUT_SECONDS
    try:
        value = float(raw.strip())
    except ValueError:
        return DEFAULT_BUILD_TIMEOUT_SECONDS
    return max(30.0, min(value, 3600.0))


def _resolve_docker_socket(client) -> str:
    group = current_group()
    if group is not None and getattr(group, "socket", None) is not None:
        return str(group.socket)
    endpoint = getattr(client, "endpoint", None)
    if isinstance(endpoint, str) and endpoint:
        return endpoint
    return socket_path()


def _resolve_config_dir(client, directory: Path) -> Path:
    configured = getattr(client, "config_directory", None)
    if configured is not None:
        path = Path(configured)
        private_directory(path)
        return path
    fallback = directory / "docker-config"
    private_directory(fallback)
    return fallback


def _daemon_bridge_disabled(docker_socket: str) -> bool:
    with use_socket(docker_socket):
        try:
            info = engine("GET", "/info")
        except ProbeFailure:
            return False
        if isinstance(info, dict) and info.get("IPv4Forwarding") is False:
            return True
        try:
            networks = engine("GET", "/networks")
        except ProbeFailure:
            return False
    if isinstance(networks, list):
        default_bridges = [
            net for net in networks
            if isinstance(net, dict)
            and net.get("Driver") == "bridge"
            and (
                net.get("Name") == "bridge"
                or (net.get("Options") or {}).get("com.docker.network.bridge.default_bridge") == "true"
            )
        ]
        if not default_bridges:
            return True
        bridge_name = (default_bridges[0].get("Options") or {}).get("com.docker.network.bridge.name")
        if isinstance(bridge_name, str) and bridge_name and not (Path("/sys/class/net") / bridge_name).exists():
            return True
    return False


def _materialize_workspace(workspace_root: Path, context_files: Mapping[str, bytes]) -> Path:
    if os.path.lexists(workspace_root):
        raise ProbeFailure("build_workspace_already_exists")
    os.mkdir(workspace_root, 0o755)
    resolved_root = workspace_root.resolve()
    for rel_path, content in context_files.items():
        if not isinstance(rel_path, str) or not isinstance(content, bytes):
            raise ProbeFailure("build_context_file_invalid")
        if not rel_path or rel_path.startswith("/") or "\\" in rel_path or "\x00" in rel_path:
            raise ProbeFailure("build_context_path_invalid")
        parts = PurePosixPath(rel_path).parts
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise ProbeFailure("build_context_path_invalid")
        target = workspace_root.joinpath(*parts)
        current = workspace_root
        for segment in parts[:-1]:
            current = current / segment
            if os.path.lexists(current):
                info = current.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    raise ProbeFailure("build_context_path_conflict")
            else:
                os.mkdir(current, 0o755)
        if not target.parent.resolve().is_relative_to(resolved_root):
            raise ProbeFailure("build_context_path_escape")
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
    return resolved_root


def _resolve_build_paths(
    workspace_root: Path,
    compose_dir: PurePosixPath,
    build_spec,
) -> tuple[Path, Path]:
    base_posix = PurePosixPath(compose_dir)
    if base_posix.is_absolute() or ".." in base_posix.parts:
        raise ProbeFailure("build_compose_dir_invalid")
    raw_context = getattr(build_spec, "context", ".")
    raw_dockerfile = getattr(build_spec, "dockerfile", "Dockerfile") or "Dockerfile"
    if (
        not isinstance(raw_context, str) or not raw_context
        or raw_context.startswith("/") or "\\" in raw_context or "\x00" in raw_context
    ):
        raise ProbeFailure("build_context_path_invalid")
    if (
        not isinstance(raw_dockerfile, str) or not raw_dockerfile
        or raw_dockerfile.startswith("/") or "\\" in raw_dockerfile or "\x00" in raw_dockerfile
    ):
        raise ProbeFailure("build_dockerfile_path_invalid")

    base_str = "." if str(base_posix) in {"", "."} else base_posix.as_posix()
    joined_context = posixpath.normpath(posixpath.join(base_str, raw_context))
    if joined_context == ".." or joined_context.startswith("../") or joined_context.startswith("/"):
        raise ProbeFailure("build_context_path_escape")

    resolved_root = workspace_root.resolve()
    context_dir = (resolved_root if joined_context == "." else resolved_root / joined_context).resolve(strict=False)
    if not context_dir.is_relative_to(resolved_root) or not context_dir.is_dir() or context_dir.is_symlink():
        raise ProbeFailure("build_context_directory_missing")

    joined_dockerfile = posixpath.normpath(posixpath.join(joined_context, raw_dockerfile))
    if joined_dockerfile == ".." or joined_dockerfile.startswith("../") or joined_dockerfile.startswith("/"):
        raise ProbeFailure("build_dockerfile_path_escape")
    dockerfile_path = (resolved_root / joined_dockerfile).resolve(strict=False)
    if not dockerfile_path.is_relative_to(resolved_root) or not dockerfile_path.is_file() or dockerfile_path.is_symlink():
        raise ProbeFailure("build_dockerfile_missing")
    return context_dir, dockerfile_path


def _ephemeral_tag(operation_id: str, role: str) -> str:
    safe_role = re.sub(r"[^a-z0-9._-]", "-", role.lower()).strip(".-") or "service"
    digest = hashlib.sha256(f"{operation_id}:{role}".encode("utf-8")).hexdigest()[:24]
    return f"cloudhelm-build/{safe_role[:32]}:{digest}"


def _build_env_and_args(
    *,
    docker_socket: str,
    config_dir: Path,
    network_mode: str,
    build_spec,
) -> tuple[dict[str, str], list[str], list[str]]:
    docker_bin_dir = str(Path(DOCKER).parent)
    path_parts = [docker_bin_dir, "/usr/local/bin", "/usr/bin", "/bin"]
    env = {
        "PATH": ":".join(dict.fromkeys(path_parts)),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "DOCKER_HOST": "unix://" + docker_socket,
        "DOCKER_CONFIG": str(config_dir),
        "DOCKER_BUILDKIT": "1",
    }
    extra_args: list[str] = []
    sensitive_values: list[str] = []

    raw_args = getattr(build_spec, "args", None) or {}
    if not isinstance(raw_args, Mapping):
        raise ProbeFailure("build_args_invalid")
    declared_keys: set[str] = set()
    for key, value in raw_args.items():
        if (
            not isinstance(key, str) or not _BUILD_ARG_KEY_RE.fullmatch(key)
            or not isinstance(value, str) or "\x00" in value
        ):
            raise ProbeFailure("build_args_invalid")
        extra_args.extend(("--build-arg", f"{key}={value}"))
        declared_keys.add(key)

    if network_mode == "online_cached":
        for source_env, targets in _PROXY_ENV_MAP:
            val = (os.environ.get(source_env) or "").strip()
            if not val:
                continue
            sensitive_values.append(val)
            for target_key in targets:
                env[target_key] = val
                if target_key not in declared_keys:
                    extra_args.extend(("--build-arg", f"{target_key}={val}"))
        mirror = (os.environ.get(_MIRROR_ENV) or "").strip()
        if mirror:
            sensitive_values.append(mirror)
            env[_MIRROR_ENV] = mirror
            if _MIRROR_ENV not in declared_keys:
                extra_args.extend(("--build-arg", f"{_MIRROR_ENV}={mirror}"))
    return env, extra_args, sensitive_values


def _scrub_sensitive(text: str, sensitive_values: list[str]) -> str:
    scrubbed = text
    for secret in sorted(set(sensitive_values), key=len, reverse=True):
        if secret:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    return scrubbed


def _drain_stream(stream, chunks: deque[bytes], limit: int) -> None:
    kept = 0
    try:
        while data := stream.read(16384):
            chunks.append(data)
            kept += len(data)
            while kept > limit and len(chunks) > 1:
                kept -= len(chunks.popleft())
    finally:
        stream.close()


def _terminate_process_group(proc: subprocess.Popen[bytes], pgid: int | None) -> bool:
    if proc.poll() is not None:
        return True
    target = pgid if pgid is not None else proc.pid
    try:
        os.killpg(target, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=TERMINATE_GRACE_SECONDS)
        return True
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(target, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return proc.poll() is not None


def _cleanup_operation_containers(client, operation_id: str) -> bool:
    label_filter = f"label=cloudhelm.operation_id={operation_id}"
    listed = client.run("ps", "--all", "--quiet", "--filter", label_filter, timeout=20, required=False)
    if listed.returncode != 0:
        return False
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    for cid in ids:
        client.run("rm", "--force", "--volumes", cid, timeout=30, required=False)
    remaining = client.run("ps", "--all", "--quiet", "--filter", label_filter, timeout=20, required=False)
    return remaining.returncode == 0 and not remaining.stdout.strip()


def _extract_error_detail(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    error_lines = [
        line for line in lines
        if len(line) < 1200 and re.search(r"ERROR:|failed to solve|exit code:|error:", line, re.IGNORECASE)
    ]
    selected = error_lines[-12:] if error_lines else lines[-15:]
    return safe_diagnostic("\n".join(selected))


def _check_control(gate, stop_check) -> None:
    if callable(gate):
        gate()
    if callable(stop_check) and stop_check():
        raise ProbeFailure("build_stop_requested")


def _cleanup_workspace(directory: Path, workspace_root: Path) -> None:
    if not os.path.lexists(workspace_root):
        return
    info = workspace_root.lstat()
    parent_dev = directory.stat().st_dev
    if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_dev != parent_dev:
        raise ProbeFailure("build_workspace_cleanup_rejected")
    shutil.rmtree(workspace_root)


def build_service_image(
    client,
    operation_id: str,
    role: str,
    directory: Path,
    *,
    context_files: Mapping[str, bytes],
    build_spec,
    compose_dir: PurePosixPath,
    platform: str = "linux/amd64",
    network_mode: str = "online_cached",
    content_store,
    gate,
    stop_check,
) -> dict[str, Any]:
    """Build one service image via Docker Buildx, export normalized OCI tar, and publish it."""
    result: dict[str, Any] = {
        "kind": "build",
        "role": role,
        "operation_id": operation_id,
        "platform": platform,
        "network_mode": network_mode,
        "all_required_verified": False,
        "failures": [],
    }
    workspace_root = directory / "workspace"
    token = uuid4().hex[:12]
    raw_tar = directory / f"build-{token}-raw.tar"
    oci_tar = directory / f"build-{token}-oci.tar"
    ephemeral_tag: str | None = None
    proc: subprocess.Popen[bytes] | None = None
    pgid: int | None = None
    stdout_chunks: deque[bytes] = deque()
    stderr_chunks: deque[bytes] = deque()
    stdout_thread: threading.Thread | None = None
    stderr_thread: threading.Thread | None = None
    sensitive_values: list[str] = []
    output_retained = False
    build_started = False

    def flush_build_output(exit_code: int) -> str:
        nonlocal output_retained
        for thread in (stdout_thread, stderr_thread):
            if thread is not None:
                thread.join(timeout=2.0)
        stdout_text = _scrub_sensitive(b"".join(stdout_chunks).decode("utf-8", errors="replace"), sensitive_values)
        stderr_text = _scrub_sensitive(b"".join(stderr_chunks).decode("utf-8", errors="replace"), sensitive_values)
        if not output_retained:
            retain_build_output(
                directory,
                SimpleNamespace(stdout=stdout_text, stderr=stderr_text, returncode=exit_code),
                name="build-output",
            )
            output_retained = True
        return stdout_text + stderr_text

    try:
        if not isinstance(operation_id, str) or not _OPERATION_ID_RE.fullmatch(operation_id):
            raise ProbeFailure("build_operation_identity_invalid")
        if not isinstance(role, str) or not _ROLE_RE.fullmatch(role):
            raise ProbeFailure("build_service_role_invalid")
        if network_mode not in {"online_cached", "strict_offline"}:
            raise ProbeFailure("build_network_mode_unsupported")
        platform_arch(platform)
        private_directory(directory)
        _check_control(gate, stop_check)

        _materialize_workspace(workspace_root, context_files)
        context_dir, dockerfile_path = _resolve_build_paths(workspace_root, compose_dir, build_spec)
        docker_socket = _resolve_docker_socket(client)
        config_dir = _resolve_config_dir(client, directory)
        ephemeral_tag = _ephemeral_tag(operation_id, role)
        env, build_arg_flags, sensitive_values = _build_env_and_args(
            docker_socket=docker_socket,
            config_dir=config_dir,
            network_mode=network_mode,
            build_spec=build_spec,
        )

        command = [
            DOCKER,
            "--host", "unix://" + docker_socket,
            "--config", str(config_dir),
            "buildx", "build",
            "--provenance=false",
            "--sbom=false",
            "--progress=plain",
            "--platform", platform,
            "--label", f"cloudhelm.operation_id={operation_id}",
            "--label", f"cloudhelm.service={role}",
            "--load",
            "-t", ephemeral_tag,
        ]
        if network_mode == "strict_offline":
            command.extend(["--network=none", "--no-cache", "--pull=false"])
        elif _daemon_bridge_disabled(docker_socket):
            command.append("--network=host")
        else:
            command.append("--network=default")

        target = getattr(build_spec, "target", None)
        if target is not None:
            if not isinstance(target, str) or not _TARGET_RE.fullmatch(target):
                raise ProbeFailure("build_target_invalid")
            command.extend(["--target", target])
        command.extend(build_arg_flags)
        command.extend(["-f", str(dockerfile_path), str(context_dir)])

        _check_control(gate, stop_check)
        build_started = True
        proc = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            pgid = proc.pid
        stdout_thread = threading.Thread(
            target=_drain_stream, args=(proc.stdout, stdout_chunks, _STREAM_MEMORY_LIMIT), daemon=True,
        )
        stderr_thread = threading.Thread(
            target=_drain_stream, args=(proc.stderr, stderr_chunks, _STREAM_MEMORY_LIMIT), daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        deadline = time.monotonic() + _build_timeout_seconds()
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                _terminate_process_group(proc, pgid)
                flush_build_output(proc.returncode if proc.returncode is not None else -15)
                raise ProbeFailure("buildx_build_timeout")
            try:
                _check_control(gate, stop_check)
            except BaseException:
                _terminate_process_group(proc, pgid)
                flush_build_output(proc.returncode if proc.returncode is not None else -15)
                raise
            time.sleep(POLL_INTERVAL_SECONDS)

        exit_code = proc.returncode if proc.returncode is not None else 1
        combined_output = flush_build_output(exit_code)
        if exit_code != 0:
            raise ProbeFailure(
                "buildx_build_failed",
                classify_diagnostic(combined_output),
                _extract_error_detail(combined_output),
            )

        _check_control(gate, stop_check)
        client.run("image", "save", f"--platform={platform}", "-o", str(raw_tar), ephemeral_tag, timeout=180)
        if not raw_tar.exists() or not 0 < raw_tar.stat().st_size <= MAX_EXPORT_BYTES:
            raise ProbeFailure("build_output_archive_size_invalid")
        normalize_oci_archive(raw_tar, oci_tar, expected_platform=platform)
        _check_control(gate, stop_check)
        receipt = content_store.publish(oci_tar)
        if receipt.platform != platform or content_store.query(receipt.storage_id) != receipt:
            raise ProbeFailure("build_artifact_identity_mismatch")

        result["artifact"] = receipt.model_dump(mode="json")
        result["output"] = {
            "exporter_manifest_digest": receipt.manifest.digest,
            "exporter_config_digest": receipt.config.digest,
            "archive_digest": receipt.archive_digest,
            "archive_bytes": receipt.archive_bytes,
        }
    except ProbeFailure as failure:
        result["failures"].append({
            "category": failure.category,
            "diagnostic": failure.diagnostic,
            "detail": failure.detail,
        })
    except ArtifactContentError as failure:
        result["failures"].append({"category": str(failure)})
    except Exception as failure:
        result["failures"].append({"category": "build_exception_" + type(failure).__name__})
    finally:
        process_exited = True
        if proc is not None and proc.poll() is None:
            process_exited = _terminate_process_group(proc, pgid)
        if build_started and not output_retained:
            try:
                flush_build_output(proc.returncode if proc is not None and proc.returncode is not None else -1)
            except Exception:
                pass
        containers_cleared = True
        if isinstance(operation_id, str) and _OPERATION_ID_RE.fullmatch(operation_id):
            try:
                containers_cleared = _cleanup_operation_containers(client, operation_id)
            except Exception:
                containers_cleared = False
        if build_started and ephemeral_tag is not None:
            try:
                client.run("image", "rm", "-f", ephemeral_tag, timeout=30, required=False)
            except Exception:
                pass
        raw_tar.unlink(missing_ok=True)
        oci_tar.unlink(missing_ok=True)
        try:
            _cleanup_workspace(directory, workspace_root)
        except ProbeFailure as failure:
            result["failures"].append({"category": failure.category, "detail": failure.detail})
        except Exception as failure:
            result["failures"].append({"category": "build_cleanup_exception_" + type(failure).__name__})

        verified_stop = process_exited and containers_cleared
        confirmation = CapabilityEvidence(
            capability="stop_confirmation",
            status="verified" if verified_stop else "unverified",
            reason=(
                "process_group_exited_and_containers_cleared"
                if verified_stop
                else "process_group_or_container_cleanup_unconfirmed"
            ),
            observations=(
                f"process_group_exited={str(process_exited).lower()}",
                f"owned_containers_cleared={str(containers_cleared).lower()}",
            ),
        )
        result["stop"] = {
            "confirmation": confirmation.model_dump(mode="json"),
            "process_resources_released": verified_stop,
        }
        if not verified_stop:
            result["failures"].append({"category": "build_stop_cleanup_unconfirmed"})
        result["all_required_verified"] = (
            not result["failures"] and "artifact" in result and verified_stop
        )
    return result
