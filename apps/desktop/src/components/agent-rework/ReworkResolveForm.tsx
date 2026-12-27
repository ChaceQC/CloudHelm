import { useState } from "react";
import { ActionButton } from "../Primitives";
import type { SelectOption } from "./reworkOptions";

export function ReworkResolveForm({
  submitting,
  verificationOptions,
  buildOpOptions,
  reviewRunOptions,
  humanTestOptions,
  onCancel,
  onSubmit,
}: {
  submitting: boolean;
  verificationOptions: SelectOption[];
  buildOpOptions: SelectOption[];
  reviewRunOptions: SelectOption[];
  humanTestOptions: SelectOption[];
  onCancel: () => void;
  onSubmit: (payload: {
    verification_report_id?: string;
    build_operation_id?: string;
    review_run_id?: string;
    human_test_session_id?: string;
  }) => Promise<boolean>;
}) {
  const [manualIds, setManualIds] = useState(false);
  const [reportId, setReportId] = useState("");
  const [buildOpId, setBuildOpId] = useState("");
  const [reviewRunId, setReviewRunId] = useState("");
  const [humanSessionId, setHumanSessionId] = useState("");

  const handleConfirm = async () => {
    const trimmedReport = reportId.trim();
    const trimmedBuild = buildOpId.trim();
    if ((!trimmedReport && !trimmedBuild) || submitting) return;
    const ok = await onSubmit({
      verification_report_id: trimmedReport || undefined,
      build_operation_id: trimmedBuild || undefined,
      review_run_id: reviewRunId.trim() || undefined,
      human_test_session_id: humanSessionId.trim() || undefined,
    });
    if (ok) {
      setReportId("");
      setBuildOpId("");
      setReviewRunId("");
      setHumanSessionId("");
    }
  };

  return (
    <div className="ch-stack-sm ch-mt-xs" style={{ paddingTop: 8, borderTop: "1px solid var(--border-subtle)" }}>
      <div className="ch-row-between ch-row-wrap">
        <span className="ch-muted">请选择新的验收报告或构建操作（二选一），如来源为审查或人工测试可补充对应记录。</span>
        <label className="ch-manual-toggle">
          <input type="checkbox" checked={manualIds} onChange={e => setManualIds(e.target.checked)} />
          <span>手动输入 ID</span>
        </label>
      </div>
      {!manualIds ? (
        <>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">新验收报告（与构建操作二选一）</span>
              <select className="ch-select" value={reportId} onChange={e => setReportId(e.target.value)}>
                <option value="">不选择验收报告</option>
                {verificationOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">构建操作（无自动验收时选择）</span>
              <select className="ch-select" value={buildOpId} onChange={e => setBuildOpId(e.target.value)}>
                <option value="">不选择构建操作</option>
                {buildOpOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            </label>
          </div>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">复审 Run（可选）</span>
              <select className="ch-select" value={reviewRunId} onChange={e => setReviewRunId(e.target.value)}>
                <option value="">不关联复审 Run</option>
                {reviewRunOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">人工测试会话（可选）</span>
              <select className="ch-select" value={humanSessionId} onChange={e => setHumanSessionId(e.target.value)}>
                <option value="">不关联人工测试会话</option>
                {humanTestOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            </label>
          </div>
        </>
      ) : (
        <>
          <div className="ch-form-row">
            <input className="ch-input ch-input-mono" placeholder="新验收报告 ID（与构建操作 ID 二选一）" value={reportId} onChange={e => setReportId(e.target.value)} />
            <input className="ch-input ch-input-mono" placeholder="构建操作 ID（无自动验收时填写）" value={buildOpId} onChange={e => setBuildOpId(e.target.value)} />
          </div>
          <div className="ch-form-row">
            <input className="ch-input ch-input-mono" placeholder="复审 Run ID（可选）" value={reviewRunId} onChange={e => setReviewRunId(e.target.value)} />
            <input className="ch-input ch-input-mono" placeholder="人工测试会话 ID（可选）" value={humanSessionId} onChange={e => setHumanSessionId(e.target.value)} />
          </div>
        </>
      )}
      <div className="ch-row-end">
        <button type="button" className="ch-btn ch-btn-sm" disabled={submitting} onClick={onCancel}>
          取消
        </button>
        <ActionButton
          size="sm"
          variant="primary"
          disabled={submitting || (!reportId.trim() && !buildOpId.trim())}
          onClick={() => void handleConfirm()}
        >
          <span>{submitting ? "提交中…" : "确认关闭返工"}</span>
        </ActionButton>
      </div>
    </div>
  );
}
