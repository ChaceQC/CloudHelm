"""从平台仓库读取独立的 Node 双服务检查，候选代码不能指定脚本和预期版本。"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import subprocess
import sys
import tempfile

import rfc8785

from modules.collaboration.errors import TaskBoundaryError
from modules.projects.reference_assets import _digest, _read_public_file
from modules.workspaces.reference_seed import _seed_root
from packages.contracts.p1.task_facts import AcceptanceMetadata, MethodMetadata
from packages.contracts.p2.verification import NODE_CHECK_IDS, NODE_PROFILES

_CHECK = "scripts/node_pair/check.py"


@dataclass(frozen=True, slots=True)
class NodeAssets:
    profile: str
    method: MethodMetadata
    bundle_digest: str
    check: bytes = field(repr=False)
    required_check_ids = NODE_CHECK_IDS

    def acceptance(self, method_ref):
        return AcceptanceMetadata(required_check_ids=self.required_check_ids, method_ref=method_ref)


def load_node_assets(profile: str, repository) -> NodeAssets:
    if profile not in NODE_PROFILES.values():
        raise TaskBoundaryError("verification_asset_revision_unsupported")
    try:
        with _seed_root(repository) as root:
            check = _read_public_file(root, _CHECK)
    except (ValueError, OSError):
        raise TaskBoundaryError("project_acceptance_unavailable") from None
    digest = _digest(check)
    bundle = _digest(rfc8785.dumps({"profile": profile, _CHECK: digest}))
    method = MethodMetadata(description=(
        f"由 {_CHECK} 独立核对 Node 首页版本 {profile[-2:]}、API 的 /status 和前端代理的 /api/status。"
        f"脚本摘要 {digest}。验收包摘要 {bundle}。"
    ))
    return NodeAssets(profile, method, bundle, check)


def collect_node_phase(repository, assets: NodeAssets, *, origin, timeout_seconds):
    from .reference_acceptance import CollectedPhase

    try:
        with tempfile.TemporaryDirectory(prefix="cloudhelm-node-", dir="/tmp") as directory:
            run = subprocess.run(
                [sys.executable, "-I", "-S", "-X", "utf8", "-", origin, assets.profile[-2:]],
                input=assets.check, cwd=directory, env={"LANG": "C.UTF-8"},
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(timeout_seconds, 300),
            )
    except subprocess.TimeoutExpired:
        return CollectedPhase("node-pair", assets, (), (), ("reference_execution_timeout",), None, "", datetime.now(UTC))
    except OSError:
        return CollectedPhase("node-pair", assets, (), (), ("reference_execution_unavailable",), None, "", datetime.now(UTC))

    errors = []
    lines = run.stdout.decode("utf-8").splitlines()
    detail = lines.pop() if run.returncode == 1 and lines else None
    passed = tuple(lines)
    failed = (detail.partition(" ")[0],) if detail else ()
    checks = passed + failed
    if (checks != NODE_CHECK_IDS[:len(checks)] or not failed and checks != NODE_CHECK_IDS
            or run.returncode != int(bool(failed))):
        errors.append("reference_output_invalid")
        passed, failed, detail = (), (), None
    if load_node_assets(assets.profile, repository) != assets:
        errors.append("reference_assets_after_execution_changed")
    return CollectedPhase("node-pair", assets, passed, failed, tuple(errors), run.returncode,
                          _digest(run.stdout), datetime.now(UTC), detail)
