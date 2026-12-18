import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { CandidateSnapshot, MergeQueueEntry, Task } from "../types";
import type { Hub } from "../useHub";

interface TaskMergeQueueView {
  entries: MergeQueueEntry[];
  candidates: CandidateSnapshot[];
  selected_report_id: string | null;
}

const roles: Record<string, string> = { frontend: "前端", backend: "后端", integration: "集成" };
export const mergeItemName = (key?: string) => key ? `${roles[key] ?? key}工作项` : "工作项";

export function useTaskMergeQueue(hub: Hub, task?: Task) {
  const [view, setView] = useState<TaskMergeQueueView | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { setView(null); }, [task?.task_id]);
  useEffect(() => {
    setError("");
    if (!task) return;
    let current = true;
    void hub.query<TaskMergeQueueView>(`${taskPath(task.task_id)}/merge-queue`, () => current)
      .then(setView)
      .catch(reason => {
        if (!sessionChanged(reason)) {
          setView(null);
          setError(codeOf(reason));
        }
      });
    return () => { current = false; };
  }, [task?.task_id, task?.version, hub.snapshot?.captured_at]);

  const available = view?.candidates.filter(candidate => !view.entries.some(entry =>
    entry.candidate.candidate_id === candidate.candidate_id && entry.state !== "withdrawn")) ?? [];
  const merged = view?.entries.filter(entry => entry.state === "merged" && entry.verification_report_id
    && view.candidates.some(candidate => candidate.candidate_id === entry.candidate.candidate_id)) ?? [];
  const submitted = task?.work_items.filter(item => item.state === "submitted" && item.required
    && !item.assignment?.transferred_to) ?? [];
  const composition = task?.latest_composition;
  const acceptances = merged.flatMap(entry => {
    const { candidate } = entry;
    // 只有本次组合与已合入候选相同时，才可用它的来源确认开发工作项。
    const matches = composition?.state === "ready" && composition.candidate_id === candidate.candidate_id;
    return submitted.flatMap(item => {
      const source = item.work_item_id === candidate.binding.work_item_id ? candidate
        : matches ? composition.sources.find(s => s.work_item_id === item.work_item_id) : undefined;
      if (!source || (item.assignment && (!matches || item.submitted_candidate_id !== source.candidate_id))) return [];
      return [{ entry, item, source }];
    });
  });
  return { view, error, available, merged, acceptances };
}
