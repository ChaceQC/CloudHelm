import { taskPath } from "../api";
import { workItemName } from "./format";
import { useScopedQuery } from "./useScopedQuery";
import type { MergeQueueEntry, Task, TaskMergeQueueView } from "../types";
import type { Hub } from "../useHub";

export const mergeItemName = (key?: string) => key ? `${workItemName(key)}工作项` : "工作项";

export function isSelectedMergeEntry(entry: MergeQueueEntry, view: TaskMergeQueueView | null): boolean {
  if (!view || entry.state !== "merged") return false;
  if (entry.verification_report_id && view.selected_report_id) {
    return entry.verification_report_id === view.selected_report_id;
  }
  if (!entry.verification_report_id && entry.build_operation_id) {
    if (view.selected_build_operation_id) {
      return entry.build_operation_id === view.selected_build_operation_id;
    }
    return entry.acceptance_mode === "none";
  }
  return false;
}

export function useTaskMergeQueue(hub: Hub, task?: Task) {
  const { data, error, refreshError, refreshing, reload } = useScopedQuery<TaskMergeQueueView>({
    hub,
    route: task ? `${taskPath(task.task_id)}/merge-queue` : undefined,
    enabled: Boolean(task),
    resetKey: `${hub.generation ?? ""}\0${task?.task_id ?? ""}`,
    deps: [task?.version, hub.domainRevs.mergeQueue, hub.domainRevs.tasks],
  });
  const view = task ? (data ?? null) : null;

  const available = view?.candidates.filter(candidate => !view.entries.some(entry =>
    entry.candidate.candidate_id === candidate.candidate_id && entry.state !== "withdrawn")) ?? [];
  const merged = view?.entries.filter(entry =>
    entry.state === "merged"
    && Boolean(entry.verification_report_id || entry.build_operation_id)
    && view.candidates.some(candidate => candidate.candidate_id === entry.candidate.candidate_id),
  ) ?? [];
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
  return { view, error, refreshError, refreshing, reload, available, merged, acceptances };
}
