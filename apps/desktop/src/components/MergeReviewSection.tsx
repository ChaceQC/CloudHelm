import type { AppNavigation } from "../lib/navigation";
import type { IntegrationReview } from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconCheckCircle, IconFileCheck } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function MergeReviewSection({
  hub,
  taskId,
  entryState,
  review,
  reportId,
  setReportId,
  conclusion,
  setConclusion,
  reason,
  setReason,
  reviewError,
  reviewDisabledReason,
  onSubmit,
  nav,
}: {
  hub: Hub;
  taskId: string;
  entryState: string;
  review: IntegrationReview | null;
  reportId: string;
  setReportId: (v: string) => void;
  conclusion: "approved" | "changes_requested";
  setConclusion: (v: "approved" | "changes_requested") => void;
  reason: string;
  setReason: (v: string) => void;
  reviewError: string;
  reviewDisabledReason?: string;
  onSubmit: (e: React.FormEvent) => void;
  nav: AppNavigation;
}) {
  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">独立人工审查 (IntegrationReview)</h3>
        {review && <StatusBadge value={review.conclusion} />}
      </div>

      {review && (
        <Callout
          tone={review.conclusion === "approved" ? "success" : "warn"}
          title={review.conclusion === "approved" ? "已记录人工批准审查" : "人工审查结论：要求修改"}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 6 }}>
            <KeyValueGrid
              items={[
                { label: "审查 ID", value: <IdChip value={review.review_id} /> },
                { label: "审查主体", value: <IdChip value={review.reviewed_by.subject_id} label={review.reviewed_by.kind} /> },
                { label: "审查时间", value: <TimeText value={review.reviewed_at} /> },
                { label: "绑定提交", value: <IdChip value={review.integrated_commit} /> },
                {
                  label: "绑定正式验收报告",
                  value: (
                    <IdChip
                      value={review.verification_report_id}
                      onClick={() => nav.openVerification(taskId, review.verification_report_id)}
                      jumpTitle="查看该正式验收报告详情与可读 Markdown"
                    />
                  ),
                },
                { label: "绑定尝试", value: <IdChip value={review.attempt_id} /> },
              ]}
            />
            <div style={{ fontSize: 13 }}><strong>审查理由：</strong>{review.reason}</div>
          </div>
        </Callout>
      )}

      {entryState === "awaiting_evidence" && (
        <form className="ch-card" onSubmit={onSubmit}>
          <div className="ch-section-head">
            <strong style={{ fontSize: 13 }}>{review ? "提交新的集成审查结论" : "提交人工集成审查"}</strong>
            <span className="ch-muted">需人类主体具备 `review.submit`；Agent 不代填人工审查</span>
          </div>

          <div className="ch-field">
            <span className="ch-field-label">绑定正式验收报告 ID</span>
            <div style={{ display: "flex", gap: 8 }}>
              <input
                className="ch-input ch-input-mono"
                value={reportId}
                onChange={e => setReportId(e.target.value)}
                required
                maxLength={160}
                placeholder="输入针对最终集成候选的 Report ID（verification-...）"
              />
              <button
                type="button"
                className="ch-btn"
                disabled={!reportId.trim()}
                onClick={() => nav.openVerification(taskId, reportId.trim())}
                title="跳转核对该正式验收报告的检查明细与可读 Markdown"
              >
                <IconFileCheck size={13} />
                <span>核对报告</span>
              </button>
            </div>
          </div>

          <div className="ch-choice-grid" style={{ gridTemplateColumns: "repeat(2, minmax(0, 1fr))" }}>
            <button
              type="button"
              className={`ch-choice-card ${conclusion === "approved" ? "selected pass" : ""}`}
              onClick={() => setConclusion("approved")}
            >
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                <IconCheckCircle size={14} />
                <span>批准合入 (approved)</span>
              </strong>
              <span className="ch-muted">确认最终集成候选与正式报告符合要求，允许队首推进合入。</span>
            </button>
            <button
              type="button"
              className={`ch-choice-card ${conclusion === "changes_requested" ? "selected changes" : ""}`}
              onClick={() => setConclusion("changes_requested")}
            >
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                <IconAlert size={14} />
                <span>要求修改 (changes_requested)</span>
              </strong>
              <span className="ch-muted">记录不通过依据，阻止本次尝试合入目标分支。</span>
            </button>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">审查理由（必填）</span>
            <textarea
              className="ch-textarea"
              rows={3}
              maxLength={1024}
              value={reason}
              onChange={e => setReason(e.target.value)}
              required
              placeholder="写明审阅确认的候选提交、正式验收结果及批准/退回依据…"
            />
          </label>

          {reviewError && <ErrorNotice code={reviewError} prefix="提交集成审查失败" />}

          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              variant="primary"
              disabled={!hub.can("review.submit") || !!reviewDisabledReason}
              disabledReason={reviewDisabledReason}
            >
              提交审查结论
            </ActionButton>
          </div>
        </form>
      )}
    </section>
  );
}
