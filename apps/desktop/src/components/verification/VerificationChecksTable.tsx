import { Fragment } from "react";
import type { VerificationPhase } from "../../types";
import { IconChevronDown, IconChevronRight } from "../Icons";
import { StatusBadge, TimeText } from "../Primitives";
import {
  CHECK_KIND_LABELS,
  CHECK_SECTION_LABELS,
  formatDuration,
  translateReasonCode,
} from "./verificationHelpers";

export function VerificationChecksTable({
  sections,
  expandedSections,
  onToggleSection,
}: {
  sections: VerificationPhase[];
  expandedSections: Record<string, boolean>;
  onToggleSection: (sectionId: string) => void;
}) {
  if (sections.length === 0) return null;

  return (
    <div className="ch-table-wrap">
      <table className="ch-table">
        <thead>
          <tr>
            <th>验收阶段</th>
            <th className="num">通过</th>
            <th className="num">失败</th>
            <th className="num">退出码</th>
            <th>完整性</th>
            <th>完成时间</th>
          </tr>
        </thead>
        <tbody>
          {sections.map(section => {
            const checks = section.checks ?? [];
            const hasDetails = checks.length > 0 || Boolean(section.stdout_tail || section.stderr_tail);
            const isExpanded = !!expandedSections[section.phase_id];
            const sectionLabel = CHECK_SECTION_LABELS[section.phase] ?? section.phase;
            return (
              <Fragment key={section.phase_id}>
                <tr>
                  <td className="ch-verify-cell-title">
                    <div className="ch-row ch-row-wrap ch-gap-xs">
                      {hasDetails && (
                        <button
                          type="button"
                          className="ch-btn ch-btn-ghost ch-btn-sm ch-verify-expand-btn"
                          aria-expanded={isExpanded}
                          onClick={() => onToggleSection(section.phase_id)}
                        >
                          {isExpanded ? <IconChevronDown size={12} /> : <IconChevronRight size={12} />}
                          <span>{checks.length > 0 ? `${checks.length} 项明细` : "输出日志"}</span>
                        </button>
                      )}
                      <span>{sectionLabel}</span>
                    </div>
                    {section.failure_detail && (
                      <div className="ch-mono ch-verify-code-sm ch-mt-xs">{section.failure_detail}</div>
                    )}
                  </td>
                  <td className="num ch-verify-num-ok">{section.passed_check_ids.length}</td>
                  <td className={section.failed_check_ids.length ? "num ch-verify-num-fail" : "num"}>
                    {section.failed_check_ids.length}
                  </td>
                  <td className="num">{section.exit_code ?? "—"}</td>
                  <td>
                    {section.integrity_errors.length > 0
                      ? section.integrity_errors.map(err => (
                        <span className="ch-code-tag" key={err} title={err}>{translateReasonCode(err)}</span>
                      ))
                      : <span className="ch-muted">正常</span>}
                  </td>
                  <td><TimeText value={section.observed_at} /></td>
                </tr>
                {hasDetails && isExpanded && (
                  <tr>
                    <td colSpan={6} className="ch-verify-detail-cell">
                      <div className="ch-stack">
                        {checks.length > 0 && (
                          <div className="ch-stack-sm">
                            {checks.map(chk => {
                              const duration = formatDuration(chk.duration_ms);
                              return (
                                <div key={chk.check_id} className="ch-card-subtle ch-gap-xs">
                                  <div className="ch-row-between ch-row-wrap">
                                    <div className="ch-row ch-row-wrap ch-gap-xs">
                                      <StatusBadge
                                        value={chk.status === "error" ? "failed" : chk.status}
                                        label={chk.status === "error" ? "执行异常" : undefined}
                                      />
                                      <span className="ch-code-tag">{CHECK_KIND_LABELS[chk.kind] ?? chk.kind}</span>
                                      <strong className="ch-mono ch-verify-code-sm">{chk.check_id}</strong>
                                    </div>
                                    <div className="ch-row ch-muted ch-verify-code-sm">
                                      {chk.exit_code !== null && <span>退出码 {chk.exit_code}</span>}
                                      {chk.http_status !== null && <span>HTTP {chk.http_status}</span>}
                                      {duration && <span>{duration}</span>}
                                    </div>
                                  </div>
                                  <div className="ch-verify-text-pre">{chk.summary}</div>
                                  {chk.stderr_tail && (
                                    <div>
                                      <span className="ch-muted">错误输出（stderr 末尾）</span>
                                      <pre className="ch-verify-log-pre">{chk.stderr_tail}</pre>
                                    </div>
                                  )}
                                  {chk.stdout_tail && (
                                    <div>
                                      <span className="ch-muted">标准输出（stdout 末尾）</span>
                                      <pre className="ch-verify-log-pre">{chk.stdout_tail}</pre>
                                    </div>
                                  )}
                                </div>
                              );
                            })}
                          </div>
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
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
