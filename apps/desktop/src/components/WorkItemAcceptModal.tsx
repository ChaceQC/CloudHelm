import { useEffect, useState } from "react";
import { bodyOf, codeOf, sessionChanged, stringify, taskPath } from "../api";
import type { EngineeringRef, Task, VerificationView, WorkItem } from "../types";
import type { Hub } from "../useHub";
import { IconCheck, IconClose, IconSearch } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export function WorkItemAcceptModal({
  hub,
  task,
  workItem,
  initialReport,
  close,
}: {
  hub: Hub;
  task: Task;
  workItem: WorkItem;
  initialReport?: VerificationView | null;
  close: () => void;
}) {
  const [reportId, setReportId] = useState(initialReport?.report.report_id ?? "");
  const [inputSetText, setInputSetText] = useState(
    initialReport ? stringify(initialReport.report.evidence.input_set_ref) : "",
  );
  const [loadedView, setLoadedView] = useState<VerificationView | null>(initialReport ?? null);
  const [fetching, setFetching] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  const fetchReport = () => {
    const clean = reportId.trim();
    if (!clean) return;
    setFetching(true);
    setError("");
    void hub.query<VerificationView>(`${taskPath(task.task_id)}/verifications/${encodeURIComponent(clean)}`).then(view => {
      setLoadedView(view);
      setInputSetText(stringify(view.report.evidence.input_set_ref));
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setFetching(false));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    let inputSetRef: EngineeringRef;
    try {
      inputSetRef = bodyOf(JSON.parse(inputSetText)) as unknown as EngineeringRef;
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }
    setSubmitting(true);
    const outcome = await hub.command(`${taskPath(task.task_id)}/work-items/accept`, {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
      work_item_id: workItem.work_item_id,
      expected_work_item_revision: workItem.revision,
      report_id: reportId.trim(),
      input_set_ref: inputSetRef,
    });
    setSubmitting(false);
    if (outcome.ok) close();
    else if (outcome.error) setError(outcome.error);
  };

  const disabledReason = hub.whyCannot("task.command")
    ?? (workItem.state !== "submitted" ? "仅已提交 (submitted) 状态的工作项可以接受"
      : !reportId.trim() ? "请先填写已选用的正式验证报告 ID"
        : !inputSetText.trim() ? "请先读取报告或填入报告的 evidence.input_set_ref" : undefined);

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-accept-wi-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-accept-wi-title" className="ch-modal-title">接受工作项结果</h2>
            <span className="ch-field-hint">
              工作项 r{workItem.revision} · 任务 v{task.version} / 控制 r{task.control_revision} / 输入 r{task.input_validity_revision}
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-card-subtle">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <IdChip value={workItem.work_item_id} label="工作项" />
              <StatusBadge value={workItem.state} />
              <span className="ch-code-tag">{workItem.required ? "必需工作项" : "可选工作项"}</span>
            </div>
            <p style={{ margin: 0, fontSize: 13 }}>{workItem.goal}</p>
          </div>

          <Callout tone="info">
            接受工作项要求项目合并队列已完成合入、当前已选用同一适用正式报告，且工作项无未解决阻塞返工。接受仅解除本项完成门槛，需另行执行 Task 完成。
          </Callout>

          <div className="ch-field">
            <span className="ch-field-label">已选用的正式验收报告 ID</span>
            <div style={{ display: "flex", gap: 8 }}>
              <input
                className="ch-input ch-input-mono"
                value={reportId}
                onChange={e => setReportId(e.target.value)}
                required
                maxLength={160}
                placeholder="例如 verification-..."
              />
              <button
                type="button"
                className="ch-btn"
                disabled={fetching || !reportId.trim()}
                onClick={fetchReport}
                title="从 Hub 读取该报告并自动填充 evidence.input_set_ref"
              >
                <IconSearch size={13} />
                <span>{fetching ? "读取中…" : "读取并带入 InputSet"}</span>
              </button>
            </div>
          </div>

          {loadedView && (
            <div className="ch-card-subtle" style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <StatusBadge value={loadedView.report.evidence.result} />
                <StatusBadge value={loadedView.applicability} />
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  通过 {loadedView.report.passed_check_ids.length}/{loadedView.report.expected_check_ids.length}
                </span>
              </div>
              <span className={`ch-valid-pill ${loadedView.usable ? "ok" : "bad"}`}>
                {loadedView.usable && <IconCheck size={12} />}
                <span>{loadedView.usable ? "当前可用" : `不可用 (${loadedView.reason_code})`}</span>
              </span>
            </div>
          )}

          <label className="ch-field">
            <span className="ch-field-label">报告绑定 InputSet 引用 (`evidence.input_set_ref`)</span>
            <textarea
              className="ch-textarea ch-input-mono"
              value={inputSetText}
              onChange={e => setInputSetText(e.target.value)}
              required
              rows={7}
              spellCheck={false}
              placeholder='点击上方「读取并带入 InputSet」，或粘贴 kind="input_set" 的 EngineeringRef JSON'
            />
          </label>

          {error && <ErrorNotice code={error} prefix="工作项接受未完成" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在提交接受…" : "确认接受工作项"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
