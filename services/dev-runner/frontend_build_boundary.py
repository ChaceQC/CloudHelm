"""Fixed frontend builder envelope, observed at the real Linux boundary."""

from __future__ import annotations

from pathlib import Path

from .buildkit_container import (
    CPU_PERIOD, CPU_QUOTA, INSTALL_CACHE_BYTES, INSTALL_TEMP_BYTES, MEMORY_BYTES, OUTPUT_BYTES,
    PIDS_LIMIT, ProductBuildBoundary, SHM_BYTES, SOCKET, STATE_BYTES, TEMP_BYTES,
)
from .frontend_images import frontend_layout_path

from modules.platform_paths import state_path

METHOD = "p1-frontend-offline-build-r2"
SCOPE = "p1-frontend-offline-build"
RUNTIME_ROOT = state_path("frontend-build-check")
WALL_SECONDS = 360


class FrontendBuildBoundary(ProductBuildBoundary):
    scope, method, error_prefix, wall_seconds = SCOPE, METHOD, "frontend", WALL_SECONDS
    base_names = ("node", "nginx")

    def _sources(self) -> dict[str, Path]:
        sources = {"/probe/context": self.directory / "context"}
        sources.update({f"/probe/{name}": frontend_layout_path(name) for name in self.base_names})
        if self.seed is not None:
            sources["/probe/npm-seed"] = self.seed
        return sources
