"""Trusted local maintenance of fixed-reference seeds and frontend images."""

from __future__ import annotations

import argparse
import json
import os
import sys

from modules.artifacts.errors import ArtifactContentError
from modules.platform_paths import runtime_uid
from modules.workspaces.safe_paths import WorkspaceFileError

from . import python_dependencies
from .engineering_registry import NPM_DOWNLOAD_ROOT, REPOSITORY
from .engineering_seeds import read_npm_seed, reference_npm_spec
from .npm_download_io import NpmDownloadError
from .npm_downloads import NpmDownloadStore
from .toolchain import ProbeFailure, private_directory


def _npm_summary(receipt):
    return {"seed_id": receipt.manifest.cache_id, "manifest_digest": receipt.manifest_digest,
            "file_count": receipt.manifest.file_count, "seed_bytes": receipt.seed_bytes,
            "cache_hit": receipt.cache_hit}


def _python_summary(receipt):
    return {key: receipt[key] for key in (
        "cache_key", "manifest_digest", "wheel_count", "retained_bytes", "cache_hit", "downloaded_bytes")
        if key in receipt}


def prepare():
    """Only this explicit maintenance action may acquire fixed public downloads."""
    private_directory(NPM_DOWNLOAD_ROOT.parent)
    private_directory(NPM_DOWNLOAD_ROOT)
    with NpmDownloadStore(NPM_DOWNLOAD_ROOT) as store:
        npm = store.prepare(reference_npm_spec(), REPOSITORY / "examples/standalone-project/frontend")
    python = python_dependencies.prepare_seed(python_dependencies.PythonDependencyInput())
    return {"npm": _npm_summary(npm), "python": _python_summary(python)}


def verify():
    """No directory creation, acquisition or installation."""
    npm = read_npm_seed()
    inputs = python_dependencies.PythonDependencyInput()
    python = python_dependencies.verify_seed(python_dependencies.CACHE_ROOT / inputs.cache_key, inputs)
    return {"npm": _npm_summary(npm), "python": _python_summary(python)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare", help="Acquire or reuse the fixed npm and Python seeds")
    commands.add_parser("verify", help="Verify both registered seeds offline")
    commands.add_parser("prepare-frontend-images", help="Acquire or reuse the fixed frontend image layouts")
    commands.add_parser("verify-frontend-images", help="Verify both fixed frontend image layouts offline")
    arguments = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.getuid() != runtime_uid():
            raise ProbeFailure("engineering_seed_trusted_linux_service_uid_required")
        if arguments.action == "prepare":
            result = prepare()
        elif arguments.action == "verify":
            result = verify()
        elif arguments.action == "prepare-frontend-images":
            from .frontend_images import prepare_frontend_layouts

            result = {"frontend_images": prepare_frontend_layouts()}
        else:
            from .frontend_images import verify_frontend_layouts

            result = {"frontend_images": verify_frontend_layouts()}
        print(json.dumps({"action": arguments.action, **result}, sort_keys=True))
        return 0
    except (ProbeFailure, NpmDownloadError, WorkspaceFileError, ArtifactContentError) as error:
        print(json.dumps({"error": str(error)}, sort_keys=True))
        return 1
    except (OSError, ValueError):
        print(json.dumps({"error": "engineering_seed_maintenance_rejected"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
