import type { AppNavigation } from "../lib/navigation";
import type { AcceptanceMode, IntegrationReview } from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconCheckCircle, IconFileCheck } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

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
  onSubmit: (e: React.FormEvent) => void;
  nav: AppNavigation;
}) {
  const activeEvidenceId = useBuildEvidence ? buildOperationId : reportId;

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">人工审查</h3>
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
                ...(review.verification_report_id ? [{
                  label: "绑定正式验收报告",
                  value: (
                    <IdChip
                      value={review.verification_report_id}
                      onClick={() => nav.openVerification(taskId, review.verification_report_id!)}
                      jumpTitle="查看该正式验收报告详情与可读 Markdown"
                    />
                  ),
                }] : []),
                ...(review.build_operation_id ? [{
                  label: "绑定构建操作",
                  value: (
                    <IdChip
                      value={review.build_operation_id}
                      onClick={() => nav.openOperation({
                        kind: "build",
                        ownerId: taskId,
                        operationId: review.build_operation_id!,
                        autoQuery: true,
                      })}
                      jumpTitle="查询该构建操作详情"
                    />
                  ),
                }] : []),
                { label: "绑定尝试", value: <IdChip value={review.attempt_id} /> },
              ]}
            />
            <div style={{ fontSize: 13 }}><strong>审查理由：</strong>{review.reason}</div>
          </div>
        </Callout>
      )}

      {entryState === "awaiting_evidence" && !activeEvidenceId && (
        <Callout tone="info">
          {useBuildEvidence
            ? "当前集成提交还没有适用的成功构建记录。请先执行构建，构建完成后会自动带入。"
            : "当前集成提交还没有适用的通过报告。请先完成正式验收，报告通过后会自动带入。"}
        </Callout>
      )}
      {entryState === "awaiting_evidence" && activeEvidenceId && (
        <form className="ch-card" onSubmit={onSubmit}>
          <div className="ch-section-head">
            <strong style={{ fontSize: 13 }}>{review ? "提交新的集成审查结论" : "提交人工集成审查"}</strong>
            <span className="ch-muted">
              {useBuildEvidence
                ? "该项目未配置自动验收，请亲自核对集成提交与构建产物后提交结论。"
                : "请亲自核对提交和报告，选择结论并填写理由。"}
            </span>
          </div>

          {useBuildEvidence ? (
            <div className="ch-field">
              <span className="ch-field-label">本次集成的构建记录（{acceptanceMode === "none" ? "无自动验收" : acceptanceMode}）</span>
              <div style={{ display: "flex", gap: 8 }}>
                <select
                  className="ch-select ch-input-mono"
                  aria-label="本次集成的成功构建记录"
                  value={buildOperationId}
                  onChange={e => setBuildOperationId(e.target.value)}
                  disabled={buildOperationIds.length === 1}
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
                  title="查看该构建操作的完整结果与产物摘要"
                >
                  <IconFileCheck size={13} />
                  <span>查看构建</span>
                </button>
              </div>
              <span className="ch-field-hint">
                {buildOperationIds.length === 1
                  ? "已带入与最终集成候选匹配的成功构建记录。"
                  : "仅列出与本次集成匹配的成功构建记录，按完成时间从新到旧排列。切换记录后需重新选择结论。"}
              </span>
            </div>
          ) : (
            <div className="ch-field">
              <span className="ch-field-label">本次集成的正式验收报告</span>
              <div style={{ display: "flex", gap: 8 }}>
                <select className="ch-select" aria-label="本次集成的通过报告" value={reportId}
                  onChange={e => setReportId(e.target.value)} disabled={reportIds.length === 1}>
                  {reportIds.map(id => <option key={id} value={id}>{id}</option>)}
                </select>
                <button
                  type="button"
                  className="ch-btn"
                  onClick={() => nav.openVerification(taskId, reportId)}
                  title="跳转查看该正式验收报告的检查明细与可读 Markdown"
                >
                  <IconFileCheck size={13} />
                  <span>查看报告</span>
                </button>
              </div>
              <span className="ch-field-hint">
                {reportIds.length === 1 ? "已带入与最终集成候选匹配的通过报告。" : "仅列出与本次集成匹配的通过报告，按生成时间从新到旧排列。切换报告后需重新选择结论。"}
              </span>
            </div>
          )}

          <div className="ch-choice-grid" style={{ gridTemplateColumns: "repeat(2, minmax(0, 1fr))" }}>
            <button
              type="button"
              className={`ch-choice-card ${conclusion === "approved" ? "selected pass" : ""}`}
              onClick={() => setConclusion("approved")}
            >
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                <IconCheckCircle size={14} />
                <span>批准合入</span>
              </strong>
              <span className="ch-muted">
                {useBuildEvidence
                  ? "确认最终集成候选与构建记录符合要求，允许队首推进合入。"
                  : "确认最终集成候选与正式报告符合要求，允许队首推进合入。"}
              </span>
            </button>
            <button
              type="button"
              className={`ch-choice-card ${conclusion === "changes_requested" ? "selected changes" : ""}`}
              onClick={() => setConclusion("changes_requested")}
            >
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                <IconAlert size={14} />
                <span>要求修改</span>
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
              placeholder={useBuildEvidence
                ? "写明审阅确认的候选提交、构建产物核对结果及批准/退回依据…"
                : "写明审阅确认的候选提交、正式验收结果及批准/退回依据…"}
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
