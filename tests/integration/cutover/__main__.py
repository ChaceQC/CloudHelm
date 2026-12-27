"""阶段 8（CUT-01 同版安装协作 + AUTO-06 无人值守 + CUT-02 场景 A～J）统一验收入口。"""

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
from tests.integration.cutover._harness import pick_free_port
from tests.integration.cutover._helpers import API_SCHEMA, assert_sanitized
from tests.integration.queries._group4_auto06_e2e import run_group4_auto06_e2e

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GROUPS = ("cut01", "a", "b", "c", "d", "e", "f", "g", "h", "i", "j")
GROUP_REGISTRY: dict[str, tuple[str, str]] = {
    "cut01": ("tests.integration.cutover.cut01_stack_collaboration", "run_cut01"),
    "a": ("tests.integration.cutover.cut02_dev_ab", "run_scenario_a"),
    "b": ("tests.integration.cutover.cut02_dev_ab", "run_scenario_b"),
    "c": ("tests.integration.cutover.cut02_release_cap_cd", "run_scenario_c"),
    "d": ("tests.integration.cutover.cut02_release_cap_cd", "run_scenario_d"),
    "e": ("tests.integration.cutover.cut02_deploy_ef", "run_scenario_e"),
    "f": ("tests.integration.cutover.cut02_deploy_ef", "run_scenario_f"),
    "g": ("tests.integration.cutover.cut02_ops_gh", "run_scenario_g"),
    "h": ("tests.integration.cutover.cut02_ops_gh", "run_scenario_h"),
    "i": ("tests.integration.cutover.cut02_scale_i", "run_scenario_i"),
    "j": ("tests.integration.cutover.cut02_config_j_docker", "run_scenario_j"),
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


def _run_auto06_group() -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    with TemporaryDirectory(prefix="ch-p8-auto06-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            raw = run_group4_auto06_e2e(source[0], hub)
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
        "group": "auto06",
        "title": "AUTO-06 三组端到端无人值守主流程",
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
    if group_key == "auto06":
        return _run_auto06_group()
    module_name, func_name = GROUP_REGISTRY[group_key]
    fn = getattr(importlib.import_module(module_name), func_name)
    result = fn()
    assert_sanitized(result)
    return result


def _parse_groups(raw: str | None, with_auto06: bool) -> list[str]:
    if raw:
        items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    else:
        items = list(DEFAULT_GROUPS)
        if with_auto06:
            items.insert(1, "auto06")
    valid = set(GROUP_REGISTRY) | {"auto06"}
    unknown = [item for item in items if item not in valid]
    if unknown:
        raise SystemExit(f"未知验收组: {', '.join(unknown)}，可选: {', '.join(sorted(valid))}")
    return items


def _print_summary(report: dict[str, object]) -> None:
    meta = report["candidate"]
    print("\n================ 阶段 8（CUT-01 / AUTO-06 / CUT-02）整体验收汇总 ================")
    print(f"候选提交: {meta['git_head'][:12]} | 软件: {meta['software_version']} | 工作流: {meta['workflow_application']}")
    print(f"接口协议: Hub {meta['hub_api_schema']} | Remote {meta['remote_protocol']} | Runner {meta['runner_protocol']}")
    print(f"\n{'组别':<8} {'状态':<8} {'耗时(s)':>9}  {'说明'}")
    for item in report["results"]:
        print(f"{item['group']:<8} {item['status']:<8} {item['duration_seconds']:>9.3f}  {item['title']}")
    print(f"\n总计: {report['passed_count']}/{report['total_count']} 通过，总耗时 {report['duration_seconds']:.3f}s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 CloudHelm 阶段 8 切换与端到端验收套件")
    parser.add_argument("--groups", help="逗号分隔的验收组（可选 cut01,auto06,a..j）")
    parser.add_argument("--with-auto06", action="store_true", help="默认组基础上同时运行 AUTO-06 三组场景")
    parser.add_argument("--json-out", help="将脱敏 JSON 验收结果写入指定路径")
    args = parser.parse_args(argv)
    groups = _parse_groups(args.groups, args.with_auto06)
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    results: list[dict[str, object]] = []
    for key in groups:
        print(f"\n>>> 开始运行阶段 8 验收组 [{key}] ...", flush=True)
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
        "schema": "phase8-cutover-report-r1",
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
