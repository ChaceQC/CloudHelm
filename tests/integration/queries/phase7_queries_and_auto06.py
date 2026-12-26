"""阶段 7（QRY-01/02/03 与 AUTO-06）综合集成、性能对比与端到端无人值守验收套件。"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import traceback
from unittest.mock import patch

from tests.fixtures.hub import isolated_hub, services
from tests.integration.queries._group1_qry01 import run_group1_qry01
from tests.integration.queries._group2_qry03 import run_group2_qry03
from tests.integration.queries._group3_auto06_waking import run_group3_auto06_waking
from tests.integration.queries._group4_auto06_e2e import run_group4_auto06_e2e


def _run_in_isolated_hub(label: str, fn) -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    with TemporaryDirectory(prefix=f"ch-p7-{label}-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            result = fn(source[0], hub)
    elapsed = round(time.perf_counter() - t0, 3)
    return {
        **result,
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "duration_seconds": elapsed,
    }


def _print_summary_table(report: dict[str, object]) -> None:
    print("\n================ 阶段 7（QRY-01 / QRY-03 / AUTO-06）验收汇总 ================")
    groups = report.get("groups") or {}
    g1 = groups.get("1")
    if isinstance(g1, dict) and g1.get("ok"):
        ov = g1["overview_metrics"]
        print("\n[QRY-01 项目概览与改前 baseline.md 对比]")
        print(f"{'场景':<22} {'改前 SQL':>10} {'改后 SQL':>10} {'改后事务':>8} {'改后审计行':>10} {'耗时(s)':>10}")
        print(f"{'首页 1 个任务':<20} {'68':>10} {ov['tasks_1']['total_sql']:>10} {ov['tasks_1']['total_tx']:>8} {ov['tasks_1']['audit_rows_added']:>10} {ov['tasks_1']['wall_seconds']:>10.4f}")
        print(f"{'首页 8 个任务':<20} {'404':>10} {ov['tasks_8']['total_sql']:>10} {ov['tasks_8']['total_tx']:>8} {ov['tasks_8']['audit_rows_added']:>10} {ov['tasks_8']['wall_seconds']:>10.4f}")
        print(f"{'首页 110任务+110计划':<18} {'409 拒绝':>10} {ov['tasks_110']['total_sql']:>10} {ov['tasks_110']['total_tx']:>8} {ov['tasks_110']['audit_rows_added']:>10} {ov['tasks_110']['wall_seconds']:>10.4f}")

    g2 = groups.get("2")
    if isinstance(g2, dict) and g2.get("ok"):
        idle = g2["idle_25s_sse"]
        ws1 = g2["agent_summary_1_vs_8"]["workspaces_1"]
        ws8 = g2["agent_summary_1_vs_8"]["workspaces_8"]
        print("\n[QRY-03 空闲日志 SSE 与任务摘要 1 vs 8 工作区对比]")
        print(f"{'指标':<24} {'改前 baseline':>16} {'改后实测':>16}")
        print(f"{'25s 空闲日志事务数':<20} {'95 ~ 96':>16} {idle['sse_batches_tx']:>16}")
        print(f"{'25s 空闲日志 SQL 数':<20} {'1805 ~ 1824':>16} {idle['sse_normal_sql']:>16}")
        print(f"{'25s 空闲日志控制池 SQL':<19} {'1805 ~ 1824':>16} {idle['sse_control_sql']:>16}")
        print(f"{'25s 空闲日志审计行数':<19} {'190 ~ 192':>16} {idle['audit_rows_added']:>16}")
        print(f"{'t=2s 并发控制命令耗时(ms)':<18} {'可能争抢超时':>16} {idle['concurrent_control_command']['latency_ms']:>16}")
        print(f"{'活跃首条日志延迟(s)':<20} {'—':>16} {g2['active_sse']['first_chunk_latency_seconds']:>16}")
        print(f"{'任务摘要 1 工作区 SQL/权限':<17} {'32+':>16} {str(ws1['total_sql']) + ' / ' + str(ws1['auth_sql_total']):>16}")
        print(f"{'任务摘要 8 工作区 SQL/权限':<17} {'151+':>16} {str(ws8['total_sql']) + ' / ' + str(ws8['auth_sql_total']):>16}")

    g3 = groups.get("3")
    if isinstance(g3, dict):
        passed_c = g3.get("checks_passed") or g3.get("checks") or []
        failed_c = g3.get("checks_failed") or {}
        status_str = "全部通过" if g3.get("ok") else f"部分失败（通过 {len(passed_c)} / 失败 {len(failed_c)}）"
        print(f"\n[AUTO-06 全链路反查与 7 类唤醒] {status_str}，耗时：{g3.get('duration_seconds', '-')}s")
        for item in passed_c:
            print(f"  [PASS] {item}")
        for name, detail in failed_c.items():
            print(f"  [FAIL] {name}: {detail.get('error_type')}: {str(detail.get('error_message'))[:180]}")

    g4 = groups.get("4")
    if isinstance(g4, dict):
        status_str = "全部通过" if g4.get("ok") else f"部分失败（失败子场景：{g4.get('failed_subscenarios')}）"
        print(f"\n[AUTO-06 三组端到端无人值守验收] {status_str}，耗时：{g4.get('duration_seconds', '-')}s")
        s1 = g4.get("scenario_1_full_autopilot")
        if isinstance(s1, dict) and s1.get("ok"):
            print(f"  - [PASS] 场景 1 交付 ID：{s1['delivery_id']}，Release：{s1['release_id']}")
        elif isinstance(s1, dict):
            print(f"  - [FAIL] 场景 1：{s1.get('error_type')}: {str(s1.get('error_message'))[:180]}")
        s2 = g4.get("scenario_2_incident_auto_repair")
        if isinstance(s2, dict) and s2.get("ok"):
            print(f"  - [PASS] 场景 2 故障 ID：{s2['incident_id']}，修复 Release：{s2['repair_release_id']}")
        elif isinstance(s2, dict):
            print(f"  - [FAIL] 场景 2：{s2.get('error_type')}: {str(s2.get('error_message'))[:180]}")
        s3 = g4.get("scenario_3_pauses_and_worker_restart") or {}
        for sub_k in ("scenario_3a_cert", "scenario_3b_approval", "scenario_3c_human_test"):
            sub = s3.get(sub_k)
            if isinstance(sub, dict) and sub.get("ok"):
                print(f"  - [PASS] {sub_k}：{sub.get('release_id') or sub.get('deployed_release_id') or sub.get('operation_id')}")
            elif isinstance(sub, dict):
                print(f"  - [FAIL] {sub_k}：{sub.get('error_type')}: {str(sub.get('error_message'))[:180]}")
    print("=============================================================================\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--groups",
        default="1,2,3,4",
        help="要运行的测试组编号，逗号分隔（默认 1,2,3,4）",
    )
    args = parser.parse_args()
    selected = [g.strip() for g in args.groups.split(",") if g.strip()]

    dispatch = {
        "1": ("qry01", run_group1_qry01),
        "2": ("qry03", run_group2_qry03),
        "3": ("auto06-waking", run_group3_auto06_waking),
        "4": ("auto06-e2e", run_group4_auto06_e2e),
    }

    overall_started = datetime.now(UTC).isoformat()
    t0 = time.perf_counter()
    results: dict[str, object] = {}
    failed: list[str] = []

    for gid in selected:
        if gid not in dispatch:
            print(f"未知测试组编号：{gid}")
            return 2
        label, fn = dispatch[gid]
        try:
            out = _run_in_isolated_hub(label, fn)
            results[gid] = out
            if not out.get("ok"):
                failed.append(gid)
        except Exception as error:
            frames = [
                f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                for f in traceback.extract_tb(error.__traceback__)[-10:]
            ]
            results[gid] = {
                "group": label,
                "ok": False,
                "error_type": type(error).__name__,
                "error_message": str(error)[:2000],
                "frames": frames,
            }
            failed.append(gid)

    report = {
        "suite": "phase7_queries_and_auto06",
        "status": "passed" if not failed else "failed",
        "started_at_utc": overall_started,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "total_duration_seconds": round(time.perf_counter() - t0, 3),
        "failed_groups": failed,
        "groups": results,
    }
    _print_summary_table(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
