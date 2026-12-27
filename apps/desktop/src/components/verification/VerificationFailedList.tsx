import { StatusBadge, TimeText } from "../Primitives";
import {
  CHECK_KIND_LABELS,
  CHECK_SECTION_LABELS,
  formatDuration,
  type FailedVerificationEntries,
} from "./verificationHelpers";

export function VerificationFailedList({
  failedEntries,
}: {
  failedEntries: FailedVerificationEntries;
}) {
  const totalFailed = failedEntries.checks.length + failedEntries.sections.length;
  if (totalFailed === 0) return null;

  return (
    <div className="ch-verify-failed-list" aria-label="未通过的检查项明细">
      <div className="ch-section-head">
        <strong className="ch-verify-danger-title">
          未通过检查项（{totalFailed}）
        </strong>
        <span className="ch-muted">已默认展开日志尾部，便于直接排查</span>
      </div>

      {failedEntries.checks.map(({ sectionLabel, check }) => {
        const duration = formatDuration(check.duration_ms);
        return (
          <div key={`${sectionLabel}:${check.check_id}`} className="ch-verify-failed-item">
            <div className="ch-verify-failed-head">
              <div className="ch-row ch-row-wrap ch-gap-xs">
                <StatusBadge value="failed" label={check.status === "error" ? "执行异常" : "失败"} />
                <span className="ch-code-tag">{sectionLabel}</span>
                <span className="ch-code-tag">{CHECK_KIND_LABELS[check.kind] ?? check.kind}</span>
                <strong className="ch-mono ch-verify-code-sm">{check.check_id}</strong>
              </div>
              <div className="ch-verify-meta-row ch-muted">
                {check.exit_code !== null && <span>退出码 {check.exit_code}</span>}
                {check.http_status !== null && <span>HTTP {check.http_status}</span>}
                {duration && <span>耗时 {duration}</span>}
              </div>
            </div>
            {check.summary && (
              <div className="ch-verify-text-pre">{check.summary}</div>
            )}
            {check.stderr_tail && (
              <div>
                <span className="ch-muted">错误输出（stderr 末尾）</span>
                <pre className="ch-verify-log-pre">{check.stderr_tail}</pre>
              </div>
            )}
            {check.stdout_tail && (
              <div>
                <span className="ch-muted">标准输出（stdout 末尾）</span>
                <pre className="ch-verify-log-pre">{check.stdout_tail}</pre>
              </div>
            )}
          </div>
        );
      })}

      {failedEntries.sections.map(section => {
        const sectionLabel = CHECK_SECTION_LABELS[section.phase] ?? section.phase;
        return (
          <div key={section.phase_id} className="ch-verify-failed-item">
            <div className="ch-verify-failed-head">
              <div className="ch-row ch-row-wrap ch-gap-xs">
                <StatusBadge value="failed" label="阶段未通过" />
                <strong className="ch-verify-title-md">{sectionLabel}</strong>
              </div>
              <div className="ch-verify-meta-row ch-muted">
                {section.exit_code !== null && <span>退出码 {section.exit_code}</span>}
                <TimeText value={section.observed_at} />
              </div>
            </div>
            {section.failure_detail && (
              <div className="ch-mono ch-verify-text-pre">{section.failure_detail}</div>
            )}
            {section.stderr_tail && (
              <div>
                <span className="ch-muted">阶段错误输出（stderr 末尾）</span>
                <pre className="ch-verify-log-pre">{section.stderr_tail}</pre>
              </div>
            )}
            {section.stdout_tail && (
              <div>
                <span className="ch-muted">阶段标准输出（stdout 末尾）</span>
                <pre className="ch-verify-log-pre">{section.stdout_tail}</pre>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
