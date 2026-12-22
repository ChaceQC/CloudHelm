"""离线构建便签前端、静态站点和 Node 服务，核对导出的 OCI 归档。"""

from __future__ import annotations

import json
import re
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from modules.artifacts.errors import ArtifactContentError
from packages.contracts.p1.npm_cache import NPM_VERSION, NpmDownloadSpec

from .frontend_build_boundary import FrontendBuildBoundary, OUTPUT_BYTES
from .frontend_build_inputs import NODE_RECIPE_VARIANT, VerifiedFrontendSource, prepare_context
from .frontend_images import verify_frontend_image
from .npm_downloads import NpmDownloadError, NpmDownloadStore
from .buildkit_container import SOCKET
from .build_logs import retain_build_output
from .toolchain import ProbeFailure, ensure_toolchain, private_directory, safe_diagnostic


def _sentinel(output: str, prefix: str):
    values = []
    for line in output.splitlines():
        if prefix in line:
            try:
                values.append(json.loads(line.split(prefix, 1)[1]))
            except ValueError:
                pass  # The progress heading contains the literal command text.
    if len(values) != 1:
        raise ProbeFailure("frontend_build_fact_not_unique")
    return values[0]


class FrontendBuildRuntime(FrontendBuildBoundary):
    def build(self, bases: dict) -> dict:
        output = "type=oci,dest=/probe/output/image.oci.tar,oci-mediatypes=true,compression=gzip,force-compression=true"
        arguments = ["buildctl", "--addr", SOCKET, "build", "--frontend=dockerfile.v0",
            "--local=context=/probe/context", "--local=dockerfile=/probe/context",
            "--opt=platform=linux/amd64", "--opt=target=runtime", "--no-cache", "--progress=plain",
            "--metadata-file=/probe/output/build-metadata.json"]
        if self.base_names == ("node",):
            # 配置、构建历史和复制进镜像的文件时间都不随本次构建时间变化。
            arguments.append("--opt=build-arg:SOURCE_DATE_EPOCH=0")
            output += ",rewrite-timestamp=true"
        arguments.append("--output=" + output)
        if self.seed is not None:
            arguments += ["--local=npmseed=/probe/npm-seed", "--opt=context:npmseed=local:npmseed"]
        for name in self.base_names:
            arguments += [f"--oci-layout={name}=/probe/{name}",
                f"--opt=context:{name}base=oci-layout://{name}@" + bases[name]["manifest"]["digest"]]
        with ThreadPoolExecutor(max_workers=1) as executor:
            build = executor.submit(self.execute, *arguments, ceiling=300, required=False)
            while not build.done():
                self._observe_processes()
                time.sleep(0.25)
            result = build.result()
        retain_build_output(self.directory, result)
        output = result.stdout + result.stderr
        if result.returncode:
            lines = [line for line in output.splitlines() if len(line) < 1500 and re.search(
                r"error|permission denied|read-only file system|no space left|ERR!", line, re.IGNORECASE)]
            raise ProbeFailure("frontend_offline_build_failed", detail=safe_diagnostic("\n".join(lines)))
        versions = _sentinel(output, "CLOUDHELM_FRONTEND_TOOLCHAIN=")
        checks = {"no_ipv4_routes", "control_paths_absent"}
        if self.seed is not None:
            checks.add("seed_readonly")
        if (not isinstance(versions, dict)
                or set(versions) != {"node", "npm", *checks}
                or versions["node"] != "v22.23.2" or versions["npm"] != NPM_VERSION
                or any(versions[name] is not True for name in checks)):
            raise ProbeFailure("frontend_actual_toolchain_or_boundary_mismatch")
        dist = self._dist(output) if "nginx" in self.base_names else None
        metadata = json.loads(self.execute("cat", "/probe/output/build-metadata.json").stdout)
        digest = self.execute("sha256sum", "/probe/output/image.oci.tar").stdout.split()[0]
        size = int(self.execute("stat", "-c", "%s", "/probe/output/image.oci.tar").stdout)
        if not 0 < size <= OUTPUT_BYTES:
            raise ProbeFailure("frontend_output_archive_size_invalid")
        target = self.directory / "image.oci.tar"
        self._collect_archive(target)
        if target.stat().st_size != size:
            raise ProbeFailure("frontend_collected_archive_size_mismatch")
        self._observe_processes()
        return {"archive_path": str(target), "archive_digest": "sha256:" + digest, "archive_bytes": size,
            "exporter_manifest_digest": metadata.get("containerimage.digest"),
            "exporter_config_digest": metadata.get("containerimage.config.digest"),
            "actual_toolchain": versions, "dist": dist, "build_cache_policy": "no-cache",
            "npm_cacache": "private_tmpfs_from_verified_tgz" if self.seed is not None else "private_tmpfs_empty",
            "lifecycle_scripts": "ignored",
            "runtime_loaded": False, "http_checked": False}

    def _dist(self, output):
        dist = _sentinel(output, "CLOUDHELM_FRONTEND_DIST=")
        # 站点入口脚本是否可访问由正式验收检查。便签仍要求至少三个文件。
        minimum_files = 3 if self.seed is not None else 1
        if not isinstance(dist, list) or not minimum_files <= len(dist) <= 64:
            raise ProbeFailure("frontend_dist_manifest_invalid")
        allowed_path = (r"(?:assets/[A-Za-z0-9_.-]+|index\.html)" if self.seed is not None
                        else r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*")
        for entry in dist:
            if (not isinstance(entry, dict) or set(entry) != {"path", "bytes", "sha256"}
                    or not isinstance(entry["path"], str) or not isinstance(entry["sha256"], str)
                    or not re.fullmatch(allowed_path, entry["path"])
                    or type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= 2 * 1024**2
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", entry["sha256"])):
                raise ProbeFailure("frontend_dist_file_unsupported")
        paths = [entry["path"] for entry in dist]
        if (paths != sorted(set(paths)) or "index.html" not in paths
                or sum(entry["bytes"] for entry in dist) > 8 * 1024**2):
            raise ProbeFailure("frontend_dist_manifest_not_unique_or_bounded")
        return dist

    def stopped_resources(self) -> dict:
        stopped = self.stop_and_remove()
        return {"confirmation": stopped.model_dump(mode="json"),
            "process_resources_released": stopped.status == "verified",
            "memory_peak_bytes": getattr(self, "memory_peak", None),
            "private_builder_and_npm_cache_removed": stopped.status == "verified"}


def _verify_node_image(store, receipt, source, base):
    """只允许在已核对的 Node 镜像上增加配方中列出的三个运行文件。"""
    base_layers = [layer["digest"] for layer in base["layers"]]
    if [layer.digest for layer in receipt.layers[:len(base_layers)]] != base_layers:
        raise ProbeFailure("node_base_layers_mismatch")
    expected = {"app/" + name: source.inputs[name] for name in ("version.txt", "server.mjs", "health.mjs")}
    with store.open_archive(receipt.storage_id) as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
        settings = json.load(archive.extractfile("blobs/sha256/" + receipt.config.digest[7:]))["config"]
        if (settings.get("Cmd") != ["node", "server.mjs"] or settings.get("WorkingDir") != "/app"
                or settings.get("User") != "1000:1000" or settings.get("Entrypoint") != ["docker-entrypoint.sh"]):
            raise ProbeFailure("node_runtime_configuration_mismatch")
        for layer in receipt.layers[len(base_layers):]:
            with archive.extractfile("blobs/sha256/" + layer.digest[7:]) as blob, tarfile.open(
                    fileobj=blob, mode="r|gz") as members:
                for item in members:
                    if item.isdir() and item.name == "app":
                        if not item.mode & (0o100 if item.uid == 1000 else 0o001):
                            raise ProbeFailure("node_runtime_directory_inaccessible")
                        continue
                    raw = expected.pop(item.name, None)
                    if (not item.isfile() or not item.mode & (0o400 if item.uid == 1000 else 0o004)
                            or raw is None or item.size != len(raw)
                            or members.extractfile(item).read() != raw):
                        raise ProbeFailure("node_runtime_file_mismatch")
    if expected:
        raise ProbeFailure("node_runtime_file_missing")
    return {"node_base_layers": base_layers, "verified_runtime_files": {
        name: source.receipt["files"][name] for name in ("version.txt", "server.mjs", "health.mjs")}}


def build_frontend(client, operation_id: str, directory: Path, seed_root: Path | None = None,
                   expected_seed_manifest_digest: str | None = None, *, recipe: bytes,
                   source_inputs: dict[str, bytes] | VerifiedFrontendSource,
                   expected_source_manifest_digest: str, content_store,
                   seed_spec: NpmDownloadSpec | None = None, bases: dict) -> dict:
    """调用方已核对配方和基础镜像。仅便签需要挂载已校验的 npm 离线包。"""
    result = {"all_required_verified": False, "failures": []}
    probe = None
    try:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,95}", operation_id):
            raise ProbeFailure("frontend_operation_identity_invalid")
        if seed_root is not None and (seed_spec is None or not expected_seed_manifest_digest):
            raise ProbeFailure("frontend_expected_input_digests_required")
        private_directory(directory)
        source = (source_inputs if isinstance(source_inputs, VerifiedFrontendSource)
                  else VerifiedFrontendSource.from_inputs(source_inputs))
        if source.receipt["manifest_digest"] != expected_source_manifest_digest:
            raise ProbeFailure("frontend_source_manifest_digest_mismatch")
        candidate = source.inputs
        result["source"] = prepare_context(directory, source, recipe=recipe)
        seed_path = None
        if seed_root is not None:
            with NpmDownloadStore(seed_root) as seeds:
                seed = seeds.verify(seed_spec, expected_manifest_digest=expected_seed_manifest_digest)
            result["seed"] = seed.model_dump(mode="json")
            seed_path = seed_root / seed.manifest.cache_id
        result["toolchain"] = ensure_toolchain(client)
        node_service = source.recipe_variant == NODE_RECIPE_VARIANT
        result["bases"] = {"node": bases["node"]} if node_service else bases
        probe = FrontendBuildRuntime(client, operation_id, directory,
            result["toolchain"]["reference"], time.monotonic(), seed_path)
        if node_service:
            probe.base_names = ("node",)
        probe.create()
        result["limits"] = probe.observe_boundary()
        result["output"] = probe.build(result["bases"])
        receipt = content_store.publish(result["output"]["archive_path"],
            expected_archive_digest=result["output"]["archive_digest"])
        result["content_receipt"] = receipt.model_dump(mode="json")
        if (receipt.manifest.digest != result["output"]["exporter_manifest_digest"]
                or receipt.config.digest != result["output"]["exporter_config_digest"]
                or content_store.query(receipt.storage_id) != receipt):
            raise ProbeFailure("frontend_exporter_and_artifact_identity_mismatch")
        result["runtime_image_contents"] = (
            _verify_node_image(content_store, receipt, source, bases["node"]) if node_service else
            verify_frontend_image(content_store, receipt, result["output"]["dist"], candidate["nginx.conf"]))
        result["artifact"] = receipt.model_dump(mode="json")
        if seed_root is not None:
            with NpmDownloadStore(seed_root) as seeds:
                if seeds.verify(seed_spec, expected_manifest_digest=seed.manifest_digest) != seed:
                    raise ProbeFailure("frontend_seed_changed_after_build")
    except ProbeFailure as failure:
        result["failures"].append({"category": failure.category, "diagnostic": failure.diagnostic,
                                   "detail": failure.detail})
    except (ArtifactContentError, NpmDownloadError) as failure:
        result["failures"].append({"category": str(failure)})
    except Exception as failure:
        result["failures"].append({"category": "frontend_exception_" + type(failure).__name__})
    finally:
        if probe is not None and probe.container_id is not None:
            try:
                result["stop"] = probe.stopped_resources()
            except ProbeFailure as failure:
                result["failures"].append({"category": failure.category, "detail": failure.detail})
            except Exception as failure:
                result["failures"].append({"category": "frontend_stop_exception_" + type(failure).__name__})
        if probe is not None:
            try:
                (directory / "image.oci.tar").unlink(missing_ok=True)
                result["collected_archive_removed"] = True
            except OSError:
                result["failures"].append({"category": "frontend_archive_cleanup_failed"})
        result["all_required_verified"] = (not result["failures"] and "artifact" in result
            and result.get("stop", {}).get("process_resources_released") is True)
    return result
