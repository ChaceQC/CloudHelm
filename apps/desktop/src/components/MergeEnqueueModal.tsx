import { useEffect, useState } from "react";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import { statusInfo } from "../lib/status";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { Task } from "../types";
import type { Hub } from "../useHub";
import { IconClose } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";

export function MergeEnqueueModal({
  hub,
  tasks,
  initialTaskId,
  initialCandidateId,
  close,
  onSuccess,
}: {
  hub: Hub;
  tasks: Task[];
  initialTaskId?: string;
  initialCandidateId?: string;
  close: () => void;
  onSuccess: (entryId: string) => void;
}) {
  const activeTasks = tasks.filter(t => t.state === "active" && !t.ordinary_progress_closed && !t.cancellation);
  const defaultTask = (initialTaskId && tasks.find(t => t.task_id === initialTaskId)?.task_id)
    || activeTasks[0]?.task_id
    || tasks[0]?.task_id
    || "";
  const [taskId, setTaskId] = useState(defaultTask);
  const [candidateId, setCandidateId] = useState(initialCandidateId ?? "");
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
  const { view, available, error: loadError } = useTaskMergeQueue(hub, selectedTask);
  const candidate = candidateId
    ? available.find(item => item.candidate_id === candidateId)
    : available.length === 1 ? available[0] : undefined;
  const taskBlockedReason = !selectedTask
    ? "请先选择任务"
    : selectedTask.ordinary_progress_closed || selectedTask.cancellation
      ? "所选任务已关闭普通推进或已请求取消"
      : selectedTask.state !== "active"
        ? `所选任务处于「${statusInfo(selectedTask.state).label}」，仅进行中任务可入队`
        : selectedTask.input_status !== "valid"
          ? `所选任务输入状态为「${statusInfo(selectedTask.input_status).label}」，需先复核有效`
          : undefined;

  const disabledReason = hub.whyCannot("candidate.submit")
    ?? taskBlockedReason
    ?? (!candidate ? "请选择当前任务的有效原始候选" : undefined);
  const unavailable = taskBlockedReason
    ?? (view && initialCandidateId && !candidate ? "这个候选已入队或不再适用，请返回任务核对合入记录和工作区版本。" : undefined)
    ?? (view && !available.length ? "当前没有可入队的原始候选。请在任务中查看合入记录，或让开发 Agent 保存当前工作区的候选。" : undefined);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedTask || !candidate || disabledReason) return;
    setError("");
    setSubmitting(true);
    const outcome = await hub.command(`${taskPath(selectedTask.task_id)}/merge-queue`, {
      expected_version: selectedTask.version,
      expected_control_revision: selectedTask.control_revision,
      expected_input_validity_revision: selectedTask.input_validity_revision,
      candidate_id: candidate.candidate_id,
    });
    setSubmitting(false);
    if (outcome.ok) {
      onSuccess(String(outcome.receipt?.result.entry_id ?? ""));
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
            <span className="ch-field-hint">项目按入队顺序集成。提交后可在队列中查看进度。</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <label className="ch-field">
            <span className="ch-field-label">所属任务</span>
            <select className="ch-select" value={taskId} disabled={!!initialCandidateId || submitting}
              onChange={e => { setTaskId(e.target.value); setCandidateId(""); setError(""); }} required>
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

          {loadError && <ErrorNotice code={loadError} prefix="读取候选失败" />}
          {unavailable && <Callout tone="info">{unavailable}</Callout>}
          {!view && !loadError && !unavailable && <p className="ch-muted">正在核对当前任务和工作区的候选…</p>}
          {view && !unavailable && (
            <label className="ch-field">
              <span className="ch-field-label">工作区保存的原始候选</span>
              <select className="ch-select" value={candidate?.candidate_id ?? ""}
                disabled={!!initialCandidateId || submitting} onChange={e => setCandidateId(e.target.value)} required>
                <option value="" disabled>选择要集成的候选</option>
                {available.map(item => (
                  <option key={item.candidate_id} value={item.candidate_id}>
                    {item.candidate_commit.slice(0, 12)} · {shortenId(item.candidate_id, 16, 6)} · {selectedTask?.work_items.find(w => w.work_item_id === item.binding.work_item_id)?.goal}
                  </option>
                ))}
              </select>
            </label>
          )}
          {candidate && (
            <KeyValueGrid items={[
              { label: "原始候选", value: <IdChip value={candidate.candidate_id} /> },
              { label: "提交", value: <IdChip value={candidate.candidate_commit} /> },
              { label: "工作项", value: <IdChip value={candidate.binding.work_item_id} /> },
              { label: "工作区", value: <IdChip value={candidate.binding.workspace_id} /> },
            ]} />
          )}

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
