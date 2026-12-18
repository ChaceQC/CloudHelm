"""在同一批历史决策上比较两种规则。只读离线记录，不启动下游操作。"""

import csv
import sys
from collections import Counter
from pathlib import Path


def compare(path):
    decisions = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            key = tuple(row[k] for k in ("source", "checkpoint", "consumer", "evidence"))
            expected, observed = row["expected"], row["observed"]
            if (not all(key) or not row["reason"] or row["finished"] not in {"yes", "no", "unknown"}
                    or {expected, observed} - {"allow", "deny", "unknown", "missing", "disputed"}):
                raise SystemExit(f"决策记录缺少必要信息或分类无效，来源为 {key[0]}")
            status = {"yes": "allow", "no": "deny", "unknown": "unknown"}[row["finished"]]
            decision = expected, status, observed
            if decisions.setdefault(key, decision) != decision:
                raise SystemExit(f"相同证据在同一时刻出现不同记录，请复核 {key}")

    for column, name in ((1, "只看完成状态"), (2, "核对输入和版本")):
        counts = Counter((values[0], values[column]) for values in decisions.values())
        print(name)
        for expected, wrong, label in (("deny", "allow", "错误允许"), ("allow", "deny", "错误阻塞")):
            errors = counts[expected, wrong]
            total = counts[expected, expected] + errors
            print(label, f"{errors}/{total}" if total else "不可计算", "正确", counts[expected, expected])
        unresolved = {(a, b): n for (a, b), n in counts.items() if {a, b} - {"allow", "deny"}}
        print("无法比较", sum(unresolved.values()), "分类", unresolved, "记录总数", len(decisions))


if __name__ == "__main__":
    compare(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("trial-decisions.csv"))
