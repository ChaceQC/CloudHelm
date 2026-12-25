import type { AppNavigation } from "../lib/navigation";
import type { AcceptanceMode, IntegrationReview, PendingCommand } from "../types";
import type { Hub } from "../useHub";
import { IconFileCheck } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export function MergeReviewSection({
  hub,
  taskId,
  entryState,
  review,
  acceptanceMode,
  useBuildEvidence,
  reportIds,
  reportId,
  setReportId,
  buildOperationIds,
  buildOperationId,
  setBuildOperationId,
  conclusion,
  setConclusion,
  reason,
  setReason,
  reviewError,
  reviewDisabledReason,
  reviewLockKey,
  submitting = false,
  reviewPending = null,
  retryingPending = false,
  onRetryPending,
  onSubmit,
  nav,
}: {
  hub: Hub;
  taskId: string;
  entryState: string;
  review: IntegrationReview | null;
  acceptanceMode: AcceptanceMode;
  useBuildEvidence: boolean;
  reportIds: string[];
  reportId: string;
  setReportId: (v: string) => void;
  buildOperationIds: string[];
  buildOperationId: string;
  setBuildOperationId: (v: string) => void;
  conclusion: "" | "approved" | "changes_requested";
  setConclusion: (v: "approved" | "changes_requested") => void;
  reason: string;
  setReason: (v: string) => void;
  reviewError: string;
  reviewDisabledReason?: string;
  reviewLockKey?: string;
  submitting?: boolean;
  reviewPending?: PendingCommand | null;
  retryingPending?: boolean;
  onRetryPending?: () => void;
  onSubmit: (e: React.FormEvent) => void;
  nav: AppNavigation;
}) {
  const activeEvidenceId = useBuildEvidence ? buildOperationId : reportId;

  const reviewerDisplay = review
    ? (review.reviewed_by.subject_id === hub.identity?.user_id && hub.identity?.display_name
      ? hub.identity.display_name
      : review.reviewed_by.subject_id)
    : "";

  const submitLabel = submitting
    ? "提交中…"
    : conclusion === "approved"
      ? "批准并允许合入"
      : conclusion === "changes_requested"
        ? "提交修改要求"
        : "请选择审查结论";

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">代码审查</h3>
        {review && <StatusBadge value={review.conclusion} domain="review" />}
      </div>

      {/* 历史审查结论：干净的普通卡片排版 */}
      {review && (
        <div className="ch-review-record" aria-label="已记录的代码审查结论">
          <div className="ch-review-record-head">
            <div className="ch-review-record-author">
              <strong>{reviewerDisplay}</strong>
              <StatusBadge value={review.conclusion} domain="review" />
            </div>
            <TimeText value={review.reviewed_at} />
          </div>

          <div className="ch-review-record-body">
            <MarkdownView content={review.reason} />
          </div>

          <div className="ch-review-record-meta">
            <IdChip value={review.integrated_commit} label="审查提交" />
            {review.verification_report_id && (
              <IdChip
                value={review.verification_report_id}
                label="验收报告"
                onClick={() => nav.openVerification(taskId, review.verification_report_id!)}
                jumpTitle="查看该正式验收报告"
              />
            )}
            {review.build_operation_id && (
              <IdChip
                value={review.build_operation_id}
                label="构建记录"
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: taskId,
                  operationId: review.build_operation_id!,
                  autoQuery: true,
                })}
                jumpTitle="查看该构建操作详情"
              />
            )}
            <IdChip value={review.review_id} label="审查 ID" />
          </div>
        </div>
      )}

      {entryState === "awaiting_evidence" && !activeEvidenceId && (
        <Callout tone="info">
          {useBuildEvidence
            ? "当前集成提交还没有可用的成功构建记录，完成构建后会自动填入。"
            : "当前集成提交还没有可用的通过报告，完成正式验收后会自动填入。"}
        </Callout>
      )}

      {entryState === "awaiting_evidence" && activeEvidenceId && (
        <form className="ch-card" onSubmit={onSubmit}>
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>{review ? "提交新的审查结论" : "提交代码审查结论"}</strong>
            <span className="ch-muted">
              {useBuildEvidence
                ? "确认代码差异与构建产物无误后，选择结论并填写说明。"
                : "确认代码差异与正式验收结果无误后，选择结论并填写说明。"}
            </span>
          </div>

          {/* 依据展示：单条静态 IdChip，多条下拉选择 */}
          {useBuildEvidence ? (
            <div className="ch-field">
              <span className="ch-field-label">
                本次集成的构建依据{acceptanceMode === "none" ? "（项目未配置自动验收）" : ""}
              </span>
              {buildOperationIds.length <= 1 ? (
                <div className="ch-evidence-static">
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <IdChip
                      value={buildOperationId}
                      label="构建记录"
                      onClick={() => nav.openOperation({
                        kind: "build",
                        ownerId: taskId,
                        operationId: buildOperationId,
                        autoQuery: true,
                      })}
                      jumpTitle="查看该构建操作详情"
                    />
                    <span className="ch-muted" style={{ fontSize: 12 }}>已自动匹配本次集成的成功构建</span>
                  </div>
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => nav.openOperation({
                      kind: "build",
                      ownerId: taskId,
                      operationId: buildOperationId,
                      autoQuery: true,
                    })}
                  >
                    <IconFileCheck size={13} />
                    <span>查看构建</span>
                  </button>
                </div>
              ) : (
                <>
                  <div style={{ display: "flex", gap: 8 }}>
                    <select
                      className="ch-select ch-input-mono"
                      aria-label="本次集成的成功构建记录"
                      value={buildOperationId}
                      onChange={e => setBuildOperationId(e.target.value)}
                      disabled={submitting}
                    >
                      {buildOperationIds.map(id => <option key={id} value={id}>{id}</option>)}
                    </select>
                    <button
                      type="button"
                      className="ch-btn"
                      onClick={() => nav.openOperation({
                        kind: "build",
                        ownerId: taskId,
                        operationId: buildOperationId,
                        autoQuery: true,
                      })}
                    >
                      <IconFileCheck size={13} />
                      <span>查看构建</span>
                    </button>
                  </div>
                  <span className="ch-field-hint">
                    按完成时间从新到旧排列，切换构建记录后需要重新确认审查结论。
                  </span>
                </>
              )}
            </div>
          ) : (
            <div className="ch-field">
              <span className="ch-field-label">本次集成的正式验收报告</span>
              {reportIds.length <= 1 ? (
                <div className="ch-evidence-static">
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <IdChip
                      value={reportId}
                      label="验收报告"
                      onClick={() => nav.openVerification(taskId, reportId)}
                      jumpTitle="查看该正式验收报告详情"
                    />
                    <span className="ch-muted" style={{ fontSize: 12 }}>已自动匹配本次集成的通过报告</span>
                  </div>
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => nav.openVerification(taskId, reportId)}
                  >
                    <IconFileCheck size={13} />
                    <span>查看报告</span>
                  </button>
                </div>
              ) : (
                <>
                  <div style={{ display: "flex", gap: 8 }}>
                    <select
                      className="ch-select"
                      aria-label="本次集成的通过报告"
                      value={reportId}
                      onChange={e => setReportId(e.target.value)}
                      disabled={submitting}
                    >
                      {reportIds.map(id => <option key={id} value={id}>{id}</option>)}
                    </select>
                    <button
                      type="button"
                      className="ch-btn"
                      onClick={() => nav.openVerification(taskId, reportId)}
                    >
                      <IconFileCheck size={13} />
                      <span>查看报告</span>
                    </button>
                  </div>
                  <span className="ch-field-hint">
                    按生成时间从新到旧排列，切换报告后需要重新确认审查结论。
                  </span>
                </>
              )}
            </div>
          )}

          {/* 二选一审查卡片（带明确单选圆点指示） */}
          <div
            className="ch-choice-grid"
            role="radiogroup"
            aria-label="代码审查结论"
            style={{ gridTemplateColumns: "repeat(2, minmax(0, 1fr))" }}
          >
            <button
              type="button"
              role="radio"
              aria-checked={conclusion === "approved"}
              disabled={submitting}
              className={`ch-choice-card ${conclusion === "approved" ? "selected pass" : ""}`}
              onClick={() => setConclusion("approved")}
            >
              <span className="ch-radio-choice-head">
                <span className="ch-radio-dot" aria-hidden="true" />
                <span>批准并允许合入</span>
              </span>
              <span className="ch-muted">
                {useBuildEvidence
                  ? "确认代码改动与构建记录符合要求，允许合入目标分支。"
                  : "确认代码改动与正式验收报告符合要求，允许合入目标分支。"}
              </span>
            </button>

            <button
              type="button"
              role="radio"
              aria-checked={conclusion === "changes_requested"}
              disabled={submitting}
              className={`ch-choice-card ${conclusion === "changes_requested" ? "selected changes" : ""}`}
              onClick={() => setConclusion("changes_requested")}
            >
              <span className="ch-radio-choice-head">
                <span className="ch-radio-dot" aria-hidden="true" />
                <span>要求修改</span>
              </span>
              <span className="ch-muted">发现问题需要返工，暂不合入目标分支。</span>
            </button>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">审查理由（必填）</span>
            <textarea
              className="ch-textarea"
              rows={3}
              maxLength={1024}
              disabled={submitting}
              value={reason}
              onChange={e => setReason(e.target.value)}
              required
              placeholder={conclusion === "changes_requested"
                ? "写明需要修改的具体文件、问题原因与期望改动…"
                : useBuildEvidence
                  ? "写明审阅确认的代码改动、构建核对情况与批准说明…"
                  : "写明审阅确认的代码改动、验收结果与批准说明…"}
            />
          </label>

          {reviewError && (
            <ErrorNotice
              code={reviewError}
              prefix="提交审查结论失败"
              action={reviewPending && onRetryPending ? (
                <ActionButton
                  type="button"
                  size="sm"
                  disabled={retryingPending}
                  onClick={onRetryPending}
                >
                  {retryingPending ? "核对中…" : "核对结果"}
                </ActionButton>
              ) : undefined}
            />
          )}

          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              variant={conclusion === "changes_requested" ? "default" : "primary"}
              className={conclusion === "changes_requested" ? "ch-btn-warn" : ""}
              disabled={!hub.can("review.submit", reviewLockKey) || !!reviewDisabledReason || submitting}
              disabledReason={reviewDisabledReason}
            >
              {submitLabel}
            </ActionButton>
          </div>
        </form>
      )}
    </section>
  );
}
