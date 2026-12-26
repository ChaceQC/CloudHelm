import { useMemo, useState } from "react";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import { statusInfo } from "../lib/status";
import { useScopedQuery } from "../lib/useScopedQuery";
import { mergeItemName, useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { Task, TaskPage } from "../types";
import type { Hub } from "../useHub";
import { ModalShell } from "./ModalShell";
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
  tasks?: Task[];
  initialTaskId?: string;
  initialCandidateId?: string;
  close: () => void;
  onSuccess: (entryId: string) => void;
}) {
  const projectId = hub.project?.project_id ?? "";
  const tasksPageQuery = useScopedQuery<TaskPage>({
    hub,
    route: !tasks && projectId ? `/api/projects/${encodeURIComponent(projectId)}/tasks?limit=50` : undefined,
    enabled: Boolean(!tasks && projectId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0enqueue-tasks`,
    deps: [hub.domainRevs.tasks],
  });

  const taskChoices = useMemo(() => {
    if (tasks) {
      return tasks.map(t => ({
        task_id: t.task_id,
        title: t.declaration.title,
        state: t.state,
        activeReady: t.state === "active" && !t.ordinary_progress_closed && !t.cancellation,
      }));
    }
    return (tasksPageQuery.data?.items ?? []).map(t => ({
      task_id: t.task_id,
      title: t.title,
      state: t.state,
      activeReady: t.state === "active" && !t.ordinary_progress_closed && !t.cancellation,
    }));
  }, [tasks, tasksPageQuery.data]);

  const [pickedTaskId, setPickedTaskId] = useState(initialTaskId ?? "");
  const [candidateId, setCandidateId] = useState(initialCandidateId ?? "");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const effectiveTaskId = useMemo(() => {
    if (pickedTaskId && taskChoices.some(t => t.task_id === pickedTaskId)) return pickedTaskId;
    if (initialTaskId && taskChoices.some(t => t.task_id === initialTaskId)) return initialTaskId;
    return taskChoices.find(t => t.activeReady)?.task_id ?? taskChoices[0]?.task_id ?? pickedTaskId;
  }, [pickedTaskId, initialTaskId, taskChoices]);

  const providedTask = tasks?.find(t => t.task_id === effectiveTaskId);
  const fetchedTaskQuery = useScopedQuery<Task>({
    hub,
    route: !providedTask && effectiveTaskId ? taskPath(effectiveTaskId) : undefined,
    enabled: Boolean(!providedTask && effectiveTaskId),
    resetKey: `${hub.generation ?? ""}\0enqueue-task-detail\0${effectiveTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const selectedTask = providedTask ?? fetchedTaskQuery.data;

  const dirty = pickedTaskId !== (initialTaskId ?? "")
    || candidateId !== (initialCandidateId ?? "");
  const { view, available, error: loadError } = useTaskMergeQueue(hub, selectedTask);
  const candidate = candidateId
    ? available.find(item => item.candidate_id === candidateId)
    : available.length === 1 ? available[0] : undefined;
  const hasIntegration = selectedTask?.work_items.some(item => item.assignment?.key === "integration");
  const composition = selectedTask?.latest_composition;
  const taskBlockedReason = !selectedTask
    ? "请先选择任务"
    : selectedTask.ordinary_progress_closed || selectedTask.cancellation
      ? "所选任务已暂停或正在取消"
      : selectedTask.state !== "active"
        ? `所选任务处于「${statusInfo(selectedTask.state).label}」，仅进行中任务可入队`
        : selectedTask.input_status !== "valid"
          ? `所选任务输入状态为「${statusInfo(selectedTask.input_status).label}」，需先复核有效`
          : undefined;

  const disabledReason = hub.whyCannot("candidate.submit")
    ?? taskBlockedReason
    ?? (!candidate ? "请选择当前任务的有效候选" : undefined);
  const unavailable = taskBlockedReason
    ?? (view && initialCandidateId && !candidate ? "这个候选已入队或不再适用，请返回任务核对合入记录和工作区版本。" : undefined)
    ?? (view && !available.length && hasIntegration ? "当前没有可入队的组合候选。请核对合入历史，或在「Agent 推进」中查看组合结果。" : undefined)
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
    <ModalShell
      size="md"
      title="将候选版本加入合并队列"
      asForm
      onSubmit={handleSubmit}
      busy={submitting}
      dirty={dirty}
      onClose={close}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在入队…" : "加入合并队列"}
          </ActionButton>
        </>
      )}
    >
      <p className="ch-field-hint" style={{ margin: 0 }}>项目按入队顺序集成。提交后可在队列中查看进度。</p>

      <label className="ch-field">
        <span className="ch-field-label">所属任务</span>
        <select className="ch-select" value={effectiveTaskId} disabled={!!initialCandidateId || submitting}
          onChange={e => { setPickedTaskId(e.target.value); setCandidateId(""); setError(""); }} required>
          {taskChoices.length === 0 && (
            <option value="">{tasksPageQuery.loading ? "正在加载任务…" : "当前项目暂无任务"}</option>
          )}
          {taskChoices.map(t => (
            <option key={t.task_id} value={t.task_id}>
              {t.title} ({shortenId(t.task_id, 8, 4)} · {statusInfo(t.state).label})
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
        <>
          <label className="ch-field">
            <span className="ch-field-label">{hasIntegration ? "本次组合候选" : "工作区保存的原始候选"}</span>
            <select className="ch-select" value={candidate?.candidate_id ?? ""}
              disabled={!!initialCandidateId || submitting} onChange={e => setCandidateId(e.target.value)} required>
              <option value="" disabled>选择要集成的候选</option>
              {available.map(item => (
                <option key={item.candidate_id} value={item.candidate_id}>
                  {item.candidate_commit.slice(0, 12)} · {shortenId(item.candidate_id, 16, 6)} · {selectedTask?.work_items.find(w => w.work_item_id === item.binding.work_item_id)?.goal}
                </option>
              ))}
            </select>
            {view.has_more_candidates && (
              <span className="ch-field-hint">当前仅展示最近候选版本。</span>
            )}
          </label>
        </>
      )}
      {candidate && (
        <KeyValueGrid items={[
          { label: "目标分支", value: selectedTask?.declaration.target_branch?.replace(/^refs\/heads\//, "") },
          { label: hasIntegration ? "组合候选" : "原始候选", value: <IdChip value={candidate.candidate_id} /> },
          { label: "提交", value: <IdChip value={candidate.candidate_commit} /> },
          { label: "工作项", value: <IdChip value={candidate.binding.work_item_id} /> },
          { label: "工作区", value: <IdChip value={candidate.binding.workspace_id} /> },
        ]} />
      )}
      {candidate && composition?.candidate_id === candidate.candidate_id && (
        <div className="ch-card-subtle">
          <strong>以下版本随组合候选一起入队</strong>
          {composition.sources.map(source => (
            <div className="ch-btn-group" key={source.work_item_id}>
              {mergeItemName(source.key)}
              <IdChip label="候选" value={source.candidate_id} />
              <IdChip label="原始提交" value={source.candidate_commit} />
            </div>
          ))}
        </div>
      )}

      {error && <ErrorNotice code={error} prefix="加入合并队列失败" />}
    </ModalShell>
  );
}
