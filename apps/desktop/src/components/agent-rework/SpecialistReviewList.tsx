import type { ReactNode } from "react";
import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId, workItemName } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import { ROLE_LABELS } from "../../lib/status";
import { useUxMode } from "../../lib/uxMode";
import type { Task, VerificationSummaryItem } from "../../types";
import { IconChevronDown, IconEye, IconFileCheck } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { IdChip, StatusBadge, TimeText } from "../Primitives";

export function SpecialistReviewList({
  task,
  specialistSessions,
  verificationSummaries,
  nav,
  forceOpenLaunch,
  launchForm,
}: {
  task: Task;
  specialistSessions: AgentSummary["sessions"];
  verificationSummaries: VerificationSummaryItem[];
  nav: AppNavigation;
  forceOpenLaunch: boolean;
  launchForm: ReactNode;
}) {
  const { isExpert } = useUxMode();
  const workItemLabel = (workItemId: string | null) => {
    if (!workItemId) return "任务整体";
    const found = task.work_items.find(w => w.work_item_id === workItemId);
    return found?.assignment ? workItemName(found.assignment.key) : shortenId(workItemId, 6, 4);
  };

  const hasReviews = specialistSessions.length > 0 || verificationSummaries.length > 0;

  return (
    <section className="ch-card">
      <div className="ch-row-between ch-row-wrap">
        <div className="ch-row ch-row-wrap">
          <IconEye size={15} />
          <h3 className="ch-section-title">代码审查与验收结论</h3>
          <span className="ch-code-tag">
            审查/验收会话 {specialistSessions.length} · 正式报告 {verificationSummaries.length}
          </span>
        </div>
        {verificationSummaries.length > 0 && (
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => nav.openVerification(task.task_id, verificationSummaries[0].report_id)}
          >
            <IconFileCheck size={12} />
            <span>查看最新验收报告</span>
          </button>
        )}
      </div>

      {!hasReviews ? (
        <p className="ch-muted">
          尚未产生独立的代码审查或正式验收结论。后台推进到验收环节后，这里会汇总审查发现与通过情况。
        </p>
      ) : (
        <div className="ch-stack-sm">
          {verificationSummaries.slice(0, isExpert ? 8 : 2).map((report, idx) => (
            <div key={report.report_id} className="ch-card-subtle ch-stack-xs">
              <div className="ch-row-between ch-row-wrap">
                <div className="ch-row ch-row-wrap">
                  <span className="ch-code-tag">{idx === 0 ? "最新正式验收" : `验收 ${report.round_id}`}</span>
                  <StatusBadge
                    value={report.result}
                    label={report.result === "passed" ? `通过 ${report.passed_count} 项` : `失败 ${report.failed_count} 项`}
                  />
                  {!report.usable && <span className="ch-code-tag">待更新</span>}
                </div>
                <div className="ch-row">
                  <TimeText value={report.observed_at} />
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => nav.openVerification(task.task_id, report.report_id)}
                  >
                    查看明细
                  </button>
                </div>
              </div>
              {isExpert && (
                <div className="ch-row ch-row-wrap ch-gap-xs">
                  <IdChip value={report.report_id} label="报告" />
                  <IdChip value={report.candidate_id} label="候选" />
                  <IdChip value={report.evidence_ref.object_id} label="证据" />
                </div>
              )}
            </div>
          ))}

          {specialistSessions.map(session => {
            const latestRun = session.runs[0] ?? null;
            const roleKey = session.policy?.role ?? "reviewer";
            const roleLabel = ROLE_LABELS[roleKey] ?? roleKey;
            return (
              <div key={session.session_id} className="ch-card-subtle ch-stack-xs">
                <div className="ch-row-between ch-row-wrap">
                  <div className="ch-row ch-row-wrap">
                    <span className="ch-code-tag">{roleLabel}</span>
                    <strong>{workItemLabel(session.work_item_id)}</strong>
                    <StatusBadge value={latestRun?.state ?? session.state} domain="run" />
                    <span className="ch-muted">共 {session.runs.length} 轮</span>
                  </div>
                  {latestRun && <TimeText value={latestRun.created_at} />}
                </div>
                {latestRun?.handoff_summary ? (
                  <MarkdownView content={latestRun.handoff_summary} />
                ) : (
                  <span className="ch-muted">本轮尚未写入文字结论。</span>
                )}
                {isExpert && (
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    <IdChip value={session.session_id} label="会话" />
                    {latestRun && <IdChip value={latestRun.run_id} label="最近 Run" />}
                    {session.policy?.model_name && <span className="ch-code-inline">{session.policy.model_name}</span>}
                    {latestRun && <span className="ch-muted">请求 {latestRun.request_count} 次</span>}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {isExpert ? (
        <div className="ch-expert-section">
          <div className="ch-expert-section-head">
            <span>手动发起只读审查 / 独立验收</span>
          </div>
          <div className="ch-expert-section-body">{launchForm}</div>
        </div>
      ) : (
        <details className="ch-expert-section" open={forceOpenLaunch || undefined}>
          <summary>
            <span>专家操作：手动发起只读审查或独立验收</span>
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-expert-section-body">{launchForm}</div>
        </details>
      )}
    </section>
  );
}
