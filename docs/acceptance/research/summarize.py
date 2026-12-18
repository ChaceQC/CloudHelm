"""离线复算 P09 实跑记录。每行使用已去重的运行指标，时间以秒、人工操作以人分钟计。"""

import csv
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

LABELS = "run_id original_run_id protocol task group outcome unknown_cost_reason".split()
AMOUNTS = "elapsed_s queue_s human_minutes passive_wait_s known_usd".split()
COUNTS = "human_interventions reworks conflicts requests unknown_cost_requests usage_requests messages".split()
MESSAGES = "valid_messages duplicates expired misdirected unactionable".split()
OPTIONAL = "residual_defects input_tokens cached_tokens output_tokens".split()
UNKNOWN = {"unknown", "missing", "disputed"}
OUTCOMES = {"success", "failed", "blocked", "budget_exhausted", "timeout", "cancelled",
            "external_failure", "unfinished"} | UNKNOWN


def read_groups(path):
    runs = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames is None:
            return {}
        if reader.fieldnames != LABELS + AMOUNTS + COUNTS + MESSAGES + OPTIONAL:
            raise SystemExit("请使用 runs.csv 的表头。")
        for row in reader:
            error = f"第 {reader.line_num} 行"
            if None in row or None in row.values():
                raise SystemExit(f"{error}的列数与表头不符。")
            run_id = row["run_id"]
            if not run_id or run_id in runs or not row["protocol"]:
                raise SystemExit(f"{error}缺少运行编号、协议版本或重复使用了运行编号。")
            if row["task"] not in {"A", "B", "C"} or row["group"] not in {"S", "D"} or row["outcome"] not in OUTCOMES:
                raise SystemExit(f"{error}的题目、组别或结果不符合实验方案。")
            for key in AMOUNTS + COUNTS + MESSAGES + OPTIONAL:
                if (key in OPTIONAL or key == "known_usd") and row[key] in UNKNOWN:
                    continue
                value = Decimal(row[key]) if key in AMOUNTS else int(row[key])
                if (key in AMOUNTS and not value.is_finite()) or value < 0:
                    raise SystemExit(f"{error}的 {key} 应为非负有限数。")
                row[key] = value
            requests, unknown = row["requests"], row["unknown_cost_requests"]
            if max(unknown, row["usage_requests"]) > requests or sum(row[k] for k in MESSAGES) > row["messages"]:
                raise SystemExit(f"{error}的请求或消息分类数超过总数。")
            if (row["known_usd"] in UNKNOWN) != (requests == unknown > 0) or (not requests and row["known_usd"] != 0):
                raise SystemExit(f"{error}有可核实请求时填已知小计，全部未知填 unknown，无请求填 0。")
            if unknown and not row["unknown_cost_reason"].strip():
                raise SystemExit(f"{error}需要说明费用未知的原因。")
            runs[run_id] = row
    groups = defaultdict(list)
    for row in runs.values():
        key = row["protocol"], row["task"], row["group"]
        original = row["original_run_id"]
        if original:
            prior = runs.get(original)
            if not prior or prior["original_run_id"] or key != (prior["protocol"], prior["task"], prior["group"]):
                raise SystemExit(f"{row['run_id']} 的补跑应关联同协议、同题、同组的原运行。")
        groups[(*key, "补跑" if original else "原计划")].append(row)
    return groups


def ratio(numerator, denominator):
    return f"{numerator}/{denominator}" if denominator else "不可计算（0/0）"


def summarize(rows):
    results = Counter(r["outcome"] for r in rows)
    successes = results["success"]
    totals = {k: sum(r[k] for r in rows) for k in AMOUNTS[:-1] + COUNTS + MESSAGES}
    active = sum(r["human_interventions"] > 0 for r in rows)
    print("成功", ratio(successes, len(rows)), "各结果次数", dict(results))
    print("总耗时", totals["elapsed_s"], "秒，排队", totals["queue_s"], "秒，成功各次耗时（秒）",
          [str(r["elapsed_s"]) for r in rows if r["outcome"] == "success"])
    print("人工介入", ratio(active, len(rows)), "共", totals["human_interventions"], "次，主动",
          totals["human_minutes"], "人分钟，被动等待", totals["passive_wait_s"], "秒")
    requests, unknown = totals["requests"], totals["unknown_cost_requests"]
    amounts = [r["known_usd"] for r in rows if r["known_usd"] not in UNKNOWN]
    known = "未知" if requests == unknown > 0 else sum(amounts)
    print("费用覆盖", ratio(requests - unknown, requests), "usage 覆盖", ratio(totals["usage_requests"], requests),
          "未知费用请求数", unknown, "原因", [r["unknown_cost_reason"] for r in rows if r["unknown_cost_requests"]])
    cost = "不可计算" if not successes else "未知" if unknown else known / successes
    print("总费用（美元）", "未知" if unknown else known, "每次成功交付成本（美元）", cost)
    if unknown:
        bound = "不可计算" if not successes else "未知" if unknown == requests else known / successes
        print("已知费用小计（美元）", known, "每次成功交付成本下界（美元）", bound)
    classified = sum(totals[k] for k in MESSAGES)
    print("返工", totals["reworks"], "次，冲突", totals["conflicts"], "次，消息分类", {k: totals[k] for k in MESSAGES})
    print("无效消息", ratio(classified - totals["valid_messages"], totals["messages"]),
          "分类覆盖", ratio(classified, totals["messages"]))
    for key in OPTIONAL:
        gaps = Counter(r[key] for r in rows if r[key] in UNKNOWN)
        print(key, f"未知，未确定的运行数 {dict(gaps)}" if gaps else sum(r[key] for r in rows))


if __name__ == "__main__":
    groups = read_groups(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("runs.csv"))
    if not groups:
        print("未采样，暂无已开始的运行。")
    for key, rows in sorted(groups.items()):
        print(*key)
        summarize(rows)
