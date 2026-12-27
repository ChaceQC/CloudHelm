"""按依赖锁哈希管理通用持久化依赖缓存卷与初始化命令执行。"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from packages.contracts.workspaces.git import WorkspaceBinding

from modules.builds.toolchain import DockerClient, ProbeFailure, private_directory
from .workspace_development_inputs import WorkspaceDevelopmentPlan
from .workspace_development_recipe import cache_config_for_ecosystem


@dataclass(frozen=True)
class WorkspaceDependencyCacheReceipt:
    binding: WorkspaceBinding
    cache_key: str | None
    lock_digest: str | None
    cache_mounts: tuple[tuple[str, str], ...]
    cache_env: tuple[tuple[str, str], ...]
    reused: bool


def _require_cache_root(storage) -> tuple[Path, int]:
    try:
        storage.observe()
        admission = storage.admission
        cache_root = Path(storage.cache_root)
        device = os.fstat(admission.directory_fd).st_dev
        if os.stat(cache_root).st_dev != device:
            raise ProbeFailure("workspace_development_cache_device_mismatch")
        return cache_root, device
    except ProbeFailure:
        raise
    except (OSError, AttributeError, TypeError):
        raise ProbeFailure("workspace_development_storage_admission_required") from None


def _private_cache_dir(path: Path, *, device: int) -> bool:
    existed = path.exists()
    private_directory(path)
    info = path.lstat()
    if info.st_dev != device or not stat.S_ISDIR(info.st_mode):
        raise ProbeFailure("workspace_development_cache_directory_invalid")
    return existed and any(path.iterdir())


def prepare_workspace_dependency_cache(
    binding: WorkspaceBinding,
    storage,
    plan: WorkspaceDevelopmentPlan,
) -> WorkspaceDependencyCacheReceipt:
    """为当前工作区准备按生态和依赖锁哈希命名的持久化缓存目录。"""
    if type(binding) is not WorkspaceBinding:
        raise ProbeFailure("workspace_development_binding_invalid")
    cache_root, device = _require_cache_root(storage)
    base_root = cache_root / "dev-deps"
    private_directory(base_root)
    if base_root.lstat().st_dev != device:
        raise ProbeFailure("workspace_development_cache_device_mismatch")

    hash_suffix = (
        plan.dependency_cache_key.removeprefix("sha256:")[:32]
        if plan.dependency_cache_key
        else "default"
    )
    mounts: list[tuple[str, str]] = []
    seen_targets: set[str] = set()
    env_map: dict[str, str] = {}
    reused_any = False

    ecosystems = plan.cache_ecosystems or ("generic",)
    for ecosystem in ecosystems:
        dir_name, container_path, env_vars = cache_config_for_ecosystem(ecosystem)
        if container_path in seen_targets:
            env_map.update(env_vars)
            continue
        seen_targets.add(container_path)
        eco_dir = base_root / dir_name
        private_directory(eco_dir)
        bucket = eco_dir / hash_suffix
        if _private_cache_dir(bucket, device=device):
            reused_any = True
        mounts.append((str(bucket), container_path))
        env_map.update(env_vars)

    storage.observe()
    return WorkspaceDependencyCacheReceipt(
        binding=binding,
        cache_key=plan.dependency_cache_key,
        lock_digest=plan.original_lock_digest,
        cache_mounts=tuple(mounts),
        cache_env=tuple(sorted(env_map.items())),
        reused=reused_any,
    )


def run_setup_commands(
    client: DockerClient,
    container_id: str,
    setup_commands: tuple[tuple[str, ...], ...],
    *,
    working_dir: str = "/workspace",
    timeout: int = 300,
) -> None:
    """在开发容器内按序执行项目声明的依赖安装/初始化命令。"""
    for argv in setup_commands:
        if not argv:
            continue
        result = client.run(
            "exec", "-w", working_dir, container_id, *argv,
            timeout=timeout, required=False,
        )
        if result.returncode != 0:
            raise ProbeFailure(
                "workspace_development_setup_command_failed",
                diagnostic=" ".join(argv)[:200],
                detail=(result.stderr or result.stdout)[-600:],
            )
