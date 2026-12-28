"""全栈多进程协作与端到端无人值守统一验收入口。"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tomllib
from unittest.mock import patch

from database.tables import BUSINESS_REVISION
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION
from tests.fixtures.hub import isolated_hub, services
from tests.integration.end_to_end_stack._harness import pick_free_port
from tests.integration.end_to_end_stack._helpers import API_SCHEMA, assert_sanitized
from tests.integration.queries._unattended_delivery import run_unattended_delivery

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GROUPS = (
    "stack_collaboration",
    "dev_streaming_pause",
    "dev_dependencies_and_rework",
    "independent_release",
    "shared_host_capacity",
    "deployment_rework_triage",
    "mixed_versions_and_migration",
    "monitoring_and_webhooks",
    "live_hotfix_and_backmerge",
    "scale_and_queries",
    "container_secret_mounts",
)
GROUP_REGISTRY: dict[str, tuple[str, str]] = {
    "stack_collaboration": ("tests.integration.end_to_end_stack.stack_collaboration", "run_stack_collaboration"),
    "dev_streaming_pause": ("tests.integration.end_to_end_stack.development_flows", "run_dev_streaming_pause"),
    "dev_dependencies_and_rework": ("tests.integration.end_to_end_stack.development_flows", "run_dev_dependencies_and_rework"),
    "independent_release": ("tests.integration.end_to_end_stack.release_and_capacity", "run_independent_release"),
    "shared_host_capacity": ("tests.integration.end_to_end_stack.release_and_capacity", "run_shared_host_capacity"),
    "deployment_rework_triage": ("tests.integration.end_to_end_stack.deployment_and_migration", "run_deployment_rework_triage"),
    "mixed_versions_and_migration": ("tests.integration.end_to_end_stack.deployment_and_migration", "run_mixed_versions_and_migration"),
    "monitoring_and_webhooks": ("tests.integration.end_to_end_stack.operations_and_remediation", "run_monitoring_and_webhooks"),
    "live_hotfix_and_backmerge": ("tests.integration.end_to_end_stack.operations_and_remediation", "run_live_hotfix_and_backmerge"),
    "scale_and_queries": ("tests.integration.end_to_end_stack.scale_and_queries", "run_scale_and_queries"),
    "container_secret_mounts": ("tests.integration.end_to_end_stack.container_secret_mounts", "run_container_secret_mounts"),
}


def _git_head() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True)
        return out.strip()
    except Exception:
        return "unknown"


def _openapi_version(name: str) -> str:
    doc = json.loads((ROOT / "packages/contracts/openapi" / name).read_text(encoding="utf-8"))
    return str(doc["info"]["version"])


def _candidate_metadata() -> dict[str, object]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    desktop_pkg = json.loads((ROOT / "apps/desktop/package.json").read_text(encoding="utf-8"))
    return {
        "git_head": _git_head(),
        "software_version": pyproject["project"]["version"],
        "desktop_version": desktop_pkg["version"],
        "workflow_application": f"{APPLICATION_NAME}/{APPLICATION_VERSION}",
        "database_baseline": BUSINESS_REVISION,
        "hub_api_schema": API_SCHEMA,
        "remote_protocol": _openapi_version("remote.json"),
        "runner_protocol": _openapi_version("runner.json"),
    }


def _run_unattended_group() -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    with TemporaryDirectory(prefix="ch-e2e-unattended-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            raw = run_unattended_delivery(source[0], hub)
    elapsed = round(time.perf_counter() - t0, 3)
    op_ids: list[str] = []
    for key in ("scenario_1_full_autopilot", "scenario_2_incident_auto_repair"):
        item = raw.get(key)
        if isinstance(item, dict):
            for field in ("delivery_id", "release_id", "deployment_operation_id", "incident_id", "repair_release_id"):
                val = item.get(field)
                if isinstance(val, str) and val:
                    op_ids.append(val)
    result: dict[str, object] = {
        "group": "unattended_delivery",
        "title": "三组端到端无人值守主流程",
        "status": "passed" if raw.get("ok") else "failed",
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        "duration_seconds": elapsed,
        "operation_ids": sorted(set(op_ids)),
        "details": raw,
    }
    assert_sanitized(result)
    return result


def _run_one_group(group_key: str) -> dict[str, object]:
    if group_key == "unattended_delivery":
        return _run_unattended_group()
    module_name, func_name = GROUP_REGISTRY[group_key]
    fn = getattr(importlib.import_module(module_name), func_name)
    result = fn()
    assert_sanitized(result)
    return result


def _parse_groups(raw: str | None, with_unattended: bool) -> list[str]:
    if raw:
        items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    else:
        items = list(DEFAULT_GROUPS)
        if with_unattended:
            items.insert(1, "unattended_delivery")
    valid = set(GROUP_REGISTRY) | {"unattended_delivery"}
    unknown = [item for item in items if item not in valid]
    if unknown:
        raise SystemExit(f"未知验收组: {', '.join(unknown)}，可选: {', '.join(sorted(valid))}")
    return items


def _print_summary(report: dict[str, object]) -> None:
    meta = report["candidate"]
    print("\n================ 全栈多进程协作与端到端整体验收汇总 ================")
    print(f"候选提交: {meta['git_head'][:12]} | 软件: {meta['software_version']} | 工作流: {meta['workflow_application']}")
    print(f"接口协议: Hub {meta['hub_api_schema']} | Remote {meta['remote_protocol']} | Runner {meta['runner_protocol']}")
    print(f"\n{'组别':<30} {'状态':<8} {'耗时(s)':>9}  {'说明'}")
    for item in report["results"]:
        print(f"{item['group']:<30} {item['status']:<8} {item['duration_seconds']:>9.3f}  {item['title']}")
    print(f"\n总计: {report['passed_count']}/{report['total_count']} 通过，总耗时 {report['duration_seconds']:.3f}s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 CloudHelm 全栈多进程协作与端到端验收套件")
    parser.add_argument(
        "--groups",
        help="逗号分隔的验收组（可选 stack_collaboration,unattended_delivery 及各业务场景组）",
    )
    parser.add_argument("--with-unattended", action="store_true", help="默认组基础上同时运行端到端无人值守三组场景")
    parser.add_argument("--json-out", help="将脱敏 JSON 验收结果写入指定路径")
    args = parser.parse_args(argv)
    groups = _parse_groups(args.groups, args.with_unattended)
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    results: list[dict[str, object]] = []
    for key in groups:
        print(f"\n>>> 开始运行全栈验收组 [{key}] ...", flush=True)
        try:
            item = _run_one_group(key)
        except Exception as exc:
            item = {
                "group": key,
                "title": key,
                "status": "failed",
                "started_at": datetime.now(UTC).isoformat(),
                "finished_at": datetime.now(UTC).isoformat(),
                "duration_seconds": 0.0,
                "operation_ids": [],
                "details": {"error_type": type(exc).__name__, "error": str(exc)[:400]},
            }
        results.append(item)
        print(f"<<< 完成 [{key}]: {item['status']} ({item['duration_seconds']:.3f}s)", flush=True)
    passed = sum(1 for item in results if item.get("status") == "passed")
    report = {
        "schema": "end-to-end-stack-report-r1",
        "candidate": _candidate_metadata(),
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        "duration_seconds": round(time.perf_counter() - t0, 3),
        "ok": passed == len(results),
        "passed_count": passed,
        "total_count": len(results),
        "results": results,
    }
    assert_sanitized(report)
    _print_summary(report)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
