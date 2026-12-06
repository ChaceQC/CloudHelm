import { useEffect, useState } from "react";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import { statusInfo } from "../lib/status";
import type { Task } from "../types";
import type { Hub } from "../useHub";
import { IconClose } from "./Icons";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";

export function MergeEnqueueModal({
  hub,
  tasks,
  initialTaskId,
  close,
  onSuccess,
}: {
  hub: Hub;
  tasks: Task[];
  initialTaskId?: string;
  close: () => void;
  onSuccess?: () => void;
}) {
  const activeTasks = tasks.filter(t => t.state === "active" && !t.ordinary_progress_closed && !t.cancellation);
  const defaultTask = (initialTaskId && tasks.find(t => t.task_id === initialTaskId)?.task_id)
    || activeTasks[0]?.task_id
    || tasks[0]?.task_id
    || "";
  const [taskId, setTaskId] = useState(defaultTask);
  const [candidateId, setCandidateId] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  const selectedTask = tasks.find(t => t.task_id === taskId);
  const taskBlockedReason = !selectedTask
    ? "请先选择所属 Task"
    : selectedTask.ordinary_progress_closed || selectedTask.cancellation
      ? "所选任务已关闭普通推进或已请求取消"
      : selectedTask.state !== "active"
        ? `所选任务处于「${statusInfo(selectedTask.state).label}」，仅进行中任务可入队`
        : selectedTask.input_status !== "valid"
          ? `所选任务输入状态为「${statusInfo(selectedTask.input_status).label}」，需先复核有效`
          : undefined;

  const disabledReason = hub.whyCannot("candidate.submit")
    ?? taskBlockedReason
    ?? (!candidateId.trim() ? "请输入已固定的原始工作区 Candidate ID" : undefined);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedTask || disabledReason) return;
    setError("");
    setSubmitting(true);
    const outcome = await hub.command(`${taskPath(selectedTask.task_id)}/merge-queue`, {
      expected_version: selectedTask.version,
      expected_control_revision: selectedTask.control_revision,
      expected_input_validity_revision: selectedTask.input_validity_revision,
      candidate_id: candidateId.trim(),
    });
    setSubmitting(false);
    if (outcome.ok) {
      onSuccess?.();
      close();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-enqueue-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-enqueue-title" className="ch-modal-title">将固定候选加入合并队列</h2>
            <span className="ch-field-hint">项目按 FIFO 串行准备集成尝试，HTTP 202 仅表示已受理入队</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <Callout tone="info">
            必须使用工作区已冻结固定的原始物理候选（不能填写 <code>merge-attempt-</code> 生成的尝试候选）。入队后由队首依次执行真实三方合并并生成最终集成候选。
          </Callout>

          <label className="ch-field">
            <span className="ch-field-label">所属 Task</span>
            <select className="ch-select" value={taskId} onChange={e => setTaskId(e.target.value)} required>
              {tasks.length === 0 && <option value="">当前项目暂无任务</option>}
              {tasks.map(t => (
                <option key={t.task_id} value={t.task_id}>
                  {t.declaration.title} ({shortenId(t.task_id, 8, 4)} · {statusInfo(t.state).label})
                </option>
              ))}
            </select>
          </label>

          {selectedTask && (
            <div className="ch-card-subtle" style={{ flexDirection: "row", gap: 14, flexWrap: "wrap", fontSize: 12 }}>
              <span className="ch-tabular">业务版本：v{selectedTask.version}</span>
              <span className="ch-tabular">控制修订：r{selectedTask.control_revision}</span>
              <span className="ch-tabular">输入修订：r{selectedTask.input_validity_revision} ({statusInfo(selectedTask.input_status).label})</span>
            </div>
          )}

          <label className="ch-field">
            <span className="ch-field-label">固定原始候选 ID (`candidate_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={candidateId}
              onChange={e => setCandidateId(e.target.value)}
              required
              maxLength={160}
              placeholder="例如 candidate-..."
            />
          </label>

          {error && <ErrorNotice code={error} prefix="加入合并队列失败" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在入队…" : "加入合并队列"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
