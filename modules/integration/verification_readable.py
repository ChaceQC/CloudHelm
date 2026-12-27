"""根据正式验收报告生成面向审查人员的 Markdown 报告与摘要。"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from modules.agent_runtime.source_context import safe_context_text
from packages.contracts.integration.verification import (
    VerificationCheckResult,
    VerificationPhase,
    VerificationView,
)

_RESULT = {"passed": "通过", "failed": "未通过", "unknown": "证据不完整，无法判定通过", "not_run": "未执行"}
_CHECK_STATUS = {"passed": "通过", "failed": "失败", "skipped": "跳过", "error": "异常"}
_CHECK_KIND = {"command": "命令", "http": "HTTP", "custom": "自定义"}

_INTEGRITY = {
    "verification_execution_unavailable": "未能启动或执行指定的验收阶段。",
    "verification_execution_timeout": "验收阶段执行超时，未取得完整结果。",
    "verification_phase_unfinished": "部分验收阶段缺少完成记录。",
    "verification_duplicate_phase": "同一轮验收包含重复的阶段记录。",
    "verification_asset_bundle_changed": "阶段执行使用的验收配置与本轮登记不一致。",
    "verification_check_set_incomplete": "阶段上报的检查项与本阶段要求不一致。",
    "verification_exit_code_mismatch": "阶段退出码与检查项结果不一致。",
    "verification_output_invalid": "阶段输出无法解析为有效验收结果。",
    "verification_output_too_large": "阶段输出超出记录上限，无法确认完整性。",
    "verification_duplicate_check_id": "检查结果中出现重复的检查项编号。",
    "reference_execution_timeout": "验收检查运行超时，没有取得完整结果。",
    "reference_execution_unavailable": "无法启动或读取验收检查的执行结果。",
    "reference_check_set_incomplete": "上报的检查集合与本阶段要求不一致。",
    "reference_exit_code_mismatch": "检查退出状态与逐项结果不一致。",
    "reference_output_invalid": "验收检查输出无法解析为规定的结果。",
}


@dataclass(frozen=True, slots=True)
class VerificationPublication:
    view: VerificationView
    summary: str
    markdown: str


def verification_report_path(view: VerificationView) -> str:
    report = view.report
    return f"/api/tasks/{quote(report.task_id, safe='')}/verifications/{quote(report.report_id, safe='')}"


def verification_headline(view: VerificationView) -> str:
    report = view.report
    if view.applicability == "needs_review":
        usage = "当前输入已变化，需要复核，这份报告不能作为当前通过依据。"
    elif view.usable:
        usage = "这份报告可用于当前候选的审查。"
    else:
        usage = "这份报告未满足通过条件。"
    return (
        f"验收结论：{_RESULT[report.evidence.result]}。"
        f"应检查 {len(report.expected_check_ids)} 项，{len(report.passed_check_ids)} 项通过，"
        f"{len(report.failed_check_ids)} 项失败，{len(report.missing_check_ids)} 项缺少结果。{usage}"
    )


def _cell(text: str) -> str:
    cleaned = safe_context_text(text).replace("\x00", "").replace("|", "\\|")
    return " ".join(cleaned.splitlines()).strip()


def _code_block(label: str, text: str, *, limit: int = 4096) -> list[str]:
    cleaned = safe_context_text(text).replace("\x00", "").strip()
    if not cleaned:
        return []
    if len(cleaned) > limit:
        cleaned = "[...截断]\n" + cleaned[-(limit - 8):]
    safe_body = cleaned.replace("````", "` ` ` `")
    return [f"**{label}**", "", "````text", safe_body, "````", ""]


def _format_code_column(check: VerificationCheckResult) -> str:
    if check.http_status is not None:
        return f"HTTP `{check.http_status}`"
    if check.exit_code is not None:
        return f"退出码 `{check.exit_code}`"
    return "-"


@dataclass(frozen=True, slots=True)
class _PhaseRow:
    check_id: str
    kind_label: str
    status_label: str
    is_passed: bool
    code_col: str
    duration: str
    detail: str


def _phase_rows(
    phase: VerificationPhase, passed: set[str], failed: set[str],
) -> tuple[list[_PhaseRow], list[tuple[str, str | None, str | None]]]:
    rows: list[_PhaseRow] = []
    logs: list[tuple[str, str | None, str | None]] = []
    if phase.checks:
        for item in phase.checks:
            duration = f"{item.duration_ms} ms" if item.duration_ms is not None else "-"
            rows.append(_PhaseRow(
                check_id=item.check_id,
                kind_label=_CHECK_KIND.get(item.kind, item.kind),
                status_label=_CHECK_STATUS.get(item.status, item.status),
                is_passed=item.status == "passed",
                code_col=_format_code_column(item),
                duration=duration,
                detail=_cell(item.summary),
            ))
            if item.stdout_tail or item.stderr_tail:
                logs.append((item.check_id, item.stdout_tail, item.stderr_tail))
        return rows, logs

    reported = list(dict.fromkeys((*phase.passed_check_ids, *phase.failed_check_ids)))
    for check_id in reported:
        if check_id in failed:
            status_code = "failed"
            status_label = _CHECK_STATUS["failed"]
            detail = (
                _cell(phase.failure_detail)
                if phase.failure_detail and check_id in phase.failure_detail
                else f"阶段 `{phase.phase}` 返回失败（退出码 `{phase.exit_code}`）。"
            )
        elif check_id in passed:
            status_code = "passed"
            status_label = _CHECK_STATUS["passed"]
            detail = f"阶段 `{phase.phase}` 检查通过。"
        else:
            status_code = "missing"
            status_label = "缺少结果"
            detail = f"阶段 `{phase.phase}` 未确认最终判定。"
        code_col = f"退出码 `{phase.exit_code}`" if phase.exit_code is not None else "-"
        rows.append(_PhaseRow(
            check_id=check_id,
            kind_label="自定义",
            status_label=status_label,
            is_passed=status_code == "passed",
            code_col=code_col,
            duration="-",
            detail=detail,
        ))
    return rows, logs


def publish_verification(view: VerificationView) -> VerificationPublication:
    report = view.report
    summary = verification_headline(view)
    passed, failed = set(report.passed_check_ids), set(report.failed_check_ids)
    assigned: set[str] = set()

    lines = ["# 正式验收报告", "", f"**{summary}**", ""]
    for phase in report.phases:
        if phase.failure_detail:
            lines.extend((f"阶段 `{phase.phase}` 失败摘要：{_cell(phase.failure_detail)}", ""))
    if report.integrity_errors:
        problems = dict.fromkeys(
            _INTEGRITY.get(code, f"完整性问题 `{code}`，详见原始报告。")
            for code in report.integrity_errors
        )
        lines.extend(("## 影响判定的问题", "", *(f"- {problem}" for problem in problems), ""))

    lines.extend(("## 各阶段检查结果", ""))
    for phase in report.phases:
        rows, logs = _phase_rows(phase, passed, failed)
        assigned.update(row.check_id for row in rows)
        passed_count = sum(1 for row in rows if row.is_passed)
        lines.extend((f"### 阶段 `{phase.phase}`（{passed_count}/{len(rows)} 项通过）", ""))
        if rows:
            lines.extend((
                "| 检查项 | 类型 | 状态 | 退出码 / HTTP | 耗时 | 摘要 |",
                "|---|---|---|---|---|---|",
                *(
                    f"| `{row.check_id}` | {row.kind_label} | {row.status_label} | {row.code_col} | {row.duration} | {row.detail} |"
                    for row in rows
                ),
                "",
            ))
        if logs:
            for cid, out_tail, err_tail in logs:
                if out_tail:
                    lines.extend(_code_block(f"检查 `{cid}` 标准输出片段", out_tail))
                if err_tail:
                    lines.extend(_code_block(f"检查 `{cid}` 错误输出片段", err_tail))
        else:
            if phase.stdout_tail:
                lines.extend(_code_block(f"阶段 `{phase.phase}` 标准输出片段", phase.stdout_tail))
            if phase.stderr_tail:
                lines.extend(_code_block(f"阶段 `{phase.phase}` 错误输出片段", phase.stderr_tail))

    missing_rows = [
        (
            check_id,
            "failed" if check_id in failed else "passed" if check_id in passed else "missing",
            "未在已完成的验收阶段中上报此检查项。",
        )
        for check_id in report.expected_check_ids
        if check_id not in assigned
    ]
    if missing_rows:
        count = sum(status_code == "passed" for _, status_code, _ in missing_rows)
        lines.extend((
            f"### 未上报的检查项（{count}/{len(missing_rows)} 项通过）",
            "",
            "| 检查项 | 状态 | 摘要 |",
            "|---|---|---|",
            *(
                f"| `{cid}` | {_CHECK_STATUS.get(status_code, '缺少结果')} | {detail} |"
                for cid, status_code, detail in missing_rows
            ),
            "",
        ))

    lines.extend((
        "## 原始证据引用",
        "",
        f"- 报告编号：`{quote(report.report_id, safe='')}`",
        f"- 候选提交：`{quote(report.source_ref.revision, safe='')}`",
        f"- 验收资产：`{quote(report.acceptance_assets_ref.object_id, safe='')}`",
        f"- 报告时间（UTC）：{report.evidence.observed_at.isoformat()}",
        f"- [查看原始验收报告]({verification_report_path(view)})",
        "",
    ))
    return VerificationPublication(view=view, summary=summary, markdown="\n".join(lines) + "\n")
