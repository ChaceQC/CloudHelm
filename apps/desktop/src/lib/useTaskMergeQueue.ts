import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { CandidateSnapshot, MergeQueueEntry, Task } from "../types";
import type { Hub } from "../useHub";

interface TaskMergeQueueView {
  entries: MergeQueueEntry[];
  candidates: CandidateSnapshot[];
  selected_report_id: string | null;
}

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
  return { view, error, available, merged };
}
