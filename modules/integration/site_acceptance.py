"""从平台仓库读取观星手册的独立检查，按登记版本核对实际渲染结果。"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from pydantic import TypeAdapter, ValidationError
import rfc8785

from modules.collaboration.errors import TaskBoundaryError
from modules.projects.reference_assets import _digest, _read_public_file
from modules.workspaces.reference_seed import _seed_root
from packages.contracts.p1.task_facts import AcceptanceMetadata, MethodMetadata
from packages.contracts.p2.verification import FailureDetail, HANDBOOK_CHECK_IDS, HANDBOOK_PROFILES

_CHECK = "scripts/static_site/check.py"
_ADAPTER = "modules/integration/site_edge.py"


@dataclass(frozen=True, slots=True)
class SiteAssets:
    profile: str
    method: MethodMetadata
    bundle_digest: str
    check: bytes = field(repr=False)
    adapter: bytes = field(repr=False)
    required_check_ids = HANDBOOK_CHECK_IDS

    def acceptance(self, method_ref):
        return AcceptanceMetadata(required_check_ids=self.required_check_ids, method_ref=method_ref)


def load_handbook_assets(profile: str, repository) -> SiteAssets:
    if profile not in HANDBOOK_PROFILES.values():
        raise TaskBoundaryError("verification_asset_revision_unsupported")
    try:
        with _seed_root(repository) as root:
            check = _read_public_file(root, _CHECK)
            adapter = _read_public_file(root, _ADAPTER)
    except (ValueError, OSError):
        raise TaskBoundaryError("project_acceptance_unavailable") from None
    digest = _digest(check)
    bundle = _digest(rfc8785.dumps({"profile": profile, _CHECK: digest, _ADAPTER: _digest(adapter)}))
    method = MethodMetadata(description=(
        f"独立验收观星手册 {profile[-2:]}。由 {_CHECK} 在 Edge 中检查首页、入口脚本和帮助页。"
        f"脚本摘要 {digest}。包含版本和执行程序的验收包摘要 {bundle}。"
    ))
    return SiteAssets(profile, method, bundle, check, adapter)


def collect_site_phase(repository, assets: SiteAssets, *, origin, timeout_seconds):
    from .reference_acceptance import CollectedPhase

    # WSL 复用 Windows 的 Edge，独立 Linux Runner 使用本机 Edge 和当前 Python 环境。
    python = shutil.which("python.exe") or sys.executable
    try:
        with tempfile.TemporaryDirectory(prefix="cloudhelm-site-", dir="/tmp") as directory:
            (Path(directory) / "check.py").write_bytes(assets.check)
            run = subprocess.run(
                [python, "-I", "-B", "-X", "utf8", "-", origin, assets.profile[-2:]],
                input=assets.adapter, cwd=directory, env={"LANG": "C.UTF-8", "HOME": directory},
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(timeout_seconds, 300),
            )
    except subprocess.TimeoutExpired:
        return CollectedPhase("site", assets, (), (), ("reference_execution_timeout",), None, "", datetime.now(UTC))
    except (OSError, subprocess.SubprocessError):
        return CollectedPhase("site", assets, (), (), ("reference_execution_unavailable",), None, "", datetime.now(UTC))

    errors, passed, failed, detail = [], (), (), None
    if not run.stdout:
        errors.append("reference_execution_unavailable")
    else:
        data = json.loads(run.stdout)
        passed = tuple(line.partition(" ")[0] for line in data["output"].splitlines())
        if message := data["failure"]:
            failed = (message.partition(" ")[0],)
            # 只保留断言中的资源路径、HTTP 状态、媒体类型或预期文案。
            try:
                detail = TypeAdapter(FailureDetail).validate_python(message)
            except ValidationError:
                detail = f"{failed[0]} 资源信息无法展示。"
        checks = passed + failed
        if checks != HANDBOOK_CHECK_IDS[:len(checks)] or not failed and checks != HANDBOOK_CHECK_IDS:
            errors.append("reference_check_set_incomplete")
            passed, failed, detail = (), (), None
        elif run.returncode != int(bool(failed)):
            errors.append("reference_exit_code_mismatch")
    if load_handbook_assets(assets.profile, repository) != assets:
        errors.append("reference_assets_after_execution_changed")
    return CollectedPhase("site", assets, passed, failed, tuple(errors), run.returncode,
                          _digest(run.stdout), datetime.now(UTC), detail)
