import { useEffect, useRef, useState } from "react";
import { taskPath } from "../../api";
import { shortenId } from "../../lib/format";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type { AcceptanceMode, MergeQueueView, PendingCommand, Task } from "../../types";
import type { Hub } from "../../useHub";
import type { MergedEntryNotice } from "./MergedSuccessCard";
import { computeMergeQueueDisabledReasons } from "./mergeQueueHelpers";

export function useMergeQueueDetail({
  hub,
  entryId,
  queueRank,
  onMutated,
  onEntryMerged,
}: {
  hub: Hub;
  entryId: string;
  queueRank: number | null;
  onMutated: () => void;
  onEntryMerged?: (notice: MergedEntryNotice) => void;
}) {
  const [reportId, setReportId] = useState("");
  const [buildOpId, setBuildOpId] = useState("");
  const [conclusion, setConclusion] = useState<"" | "approved" | "changes_requested">("");
  const [reason, setReason] = useState("");
  const [confirmAction, setConfirmAction] = useState<"merge" | "withdraw" | null>(null);
  const prevStateByEntryRef = useRef<{ entryId: string; state: string } | null>(null);
  const onEntryMergedRef = useRef(onEntryMerged);
  onEntryMergedRef.current = onEntryMerged;

  const inlineAction = useCommandAction(hub);
  const dialogAction = useCommandAction(hub);
  const reviewAction = useCommandAction(hub);

  const detailQuery = useScopedQuery<MergeQueueView>({
    hub,
    route: entryId ? `/api/merge-queue/${encodeURIComponent(entryId)}` : undefined,
    enabled: Boolean(entryId),
    resetKey: `${hub.generation ?? ""}\0${entryId}`,
    deps: [hub.domainRevs.mergeQueue],
  });
  const view = detailQuery.data;

  const entryTaskId = view?.entry.task_id ?? "";
  const taskQuery = useScopedQuery<Task>({
    hub,
    route: entryTaskId ? taskPath(entryTaskId) : undefined,
    enabled: Boolean(entryTaskId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0mq-task\0${entryTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = taskQuery.data;

  const refresh = () => {
    onMutated();
    detailQuery.reload();
  };

  // 仅在切换到另一个 entryId 时重置表单与弹窗状态，后台刷新绝不清空已填审查理由。
  useEffect(() => {
    setReportId("");
    setBuildOpId("");
    setConclusion("");
    setReason("");
    setConfirmAction(null);
    inlineAction.clearError();
    dialogAction.clearError();
    reviewAction.clearError();
  }, [entryId]);

  useEffect(() => {
    if (!view) return;
    const reports = view.eligible_report_ids ?? [];
    const reviewedReport = view.review?.verification_report_id;
    setReportId(previous => (
      previous && reports.includes(previous)
        ? previous
        : reviewedReport && reports.includes(reviewedReport)
          ? reviewedReport
          : reports[0] ?? ""
    ));
    const builds = view.eligible_build_operation_ids ?? [];
    const reviewedBuild = view.review?.build_operation_id;
    setBuildOpId(previous => (
      previous && builds.includes(previous)
        ? previous
        : reviewedBuild && builds.includes(reviewedBuild)
          ? reviewedBuild
          : builds[0] ?? ""
    ));
  }, [view]);

  useEffect(() => {
    if (!view) return;
    const prev = prevStateByEntryRef.current;
    const currentId = view.entry.entry_id;
    const currentState = view.entry.state;
    if (
      prev
      && prev.entryId === currentId
      && prev.state !== "merged"
      && prev.state !== "withdrawn"
      && currentState === "merged"
    ) {
      onEntryMergedRef.current?.({
        entryId: currentId,
        taskId: view.entry.task_id,
        taskTitle: task?.title || task?.declaration.title || `任务 ${shortenId(view.entry.task_id, 10, 4)}`,
        targetBranch: view.entry.source?.target_branch ?? null,
        verificationReportId: view.entry.verification_report_id,
        buildOperationId: view.entry.build_operation_id,
        mergedCommit: view.attempt?.snapshot?.candidate_commit ?? null,
      });
    }
    prevStateByEntryRef.current = { entryId: currentId, state: currentState };
  }, [view, task?.title, task?.declaration.title]);

  const entry = view?.entry;
  const composition = view?.composition;

  const acceptanceMode: AcceptanceMode = view?.acceptance_mode ?? entry?.acceptance_mode ?? "none";
  const eligibleReports = view?.eligible_report_ids ?? [];
  const eligibleBuilds = view?.eligible_build_operation_ids ?? [];
  const useBuildEvidence = acceptanceMode === "none" && (eligibleBuilds.length > 0 || eligibleReports.length === 0);
  const isTerminal = entry ? (entry.state === "merged" || entry.state === "withdrawn") : false;
  const isMultiDev = Boolean(composition && composition.sources.length > 1);

  const lockPrefix = entry ? `merge:${entry.entry_id}` : "merge:none";
  const mergeLockKey = `${lockPrefix}:merge`;
  const withdrawLockKey = `${lockPrefix}:withdraw`;
  const retryLockKey = `${lockPrefix}:retry`;
  const reconcileLockKey = `${lockPrefix}:reconcile`;
  const reviewLockKey = `${lockPrefix}:review`;

  const mergeRunning = dialogAction.isRunning(mergeLockKey);
  const withdrawRunning = dialogAction.isRunning(withdrawLockKey);
  const retryRunning = inlineAction.isRunning(retryLockKey);
  const reconcileRunning = inlineAction.isRunning(reconcileLockKey);
  const reviewSubmitting = reviewAction.isRunning(reviewLockKey);

  const taskTitle = entry ? (task?.title || task?.declaration.title || `任务 ${shortenId(entry.task_id, 10, 4)}`) : "";
  const taskGoal = task?.declaration.goal?.trim() || "";
  const workItemId = entry?.candidate.binding.work_item_id ?? "";

  const taskRevs = task
    ? {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    }
    : {
      expected_version: entry?.version ?? 0,
      expected_control_revision: entry?.control_revision ?? 0,
      expected_input_validity_revision: entry?.input_validity_revision ?? 0,
    };

  const effectiveRank = isTerminal ? null : (view?.queue_rank ?? queueRank);
  const isHead = !isTerminal && (view?.is_head ?? (effectiveRank === 1));

  const reasons = computeMergeQueueDisabledReasons({
    hub,
    view,
    task,
    isHead,
    useBuildEvidence,
    buildOpId,
    reportId,
    conclusion,
    reason,
    locks: {
      merge: mergeLockKey,
      retry: retryLockKey,
      withdraw: withdrawLockKey,
      reconcile: reconcileLockKey,
      review: reviewLockKey,
    },
  });

  const findPending = (conflict: PendingCommand | null): PendingCommand | null => (
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null
  );

  const inlinePending = findPending(inlineAction.pendingConflict);
  const dialogPending = findPending(dialogAction.pendingConflict);
  const reviewPending = findPending(reviewAction.pendingConflict);

  const retryingInlinePending = Boolean(inlinePending && hub.isBusy(`retry:${inlinePending.idempotency_key}`));
  const retryingDialogPending = Boolean(dialogPending && hub.isBusy(`retry:${dialogPending.idempotency_key}`));
  const retryingReviewPending = Boolean(reviewPending && hub.isBusy(`retry:${reviewPending.idempotency_key}`));

  const retryPending = async (
    target: PendingCommand,
    actionHook: ReturnType<typeof useCommandAction>,
    onOk?: () => void,
  ) => {
    const outcome = await hub.retry(target);
    if (outcome.ok) {
      actionHook.clearError();
      refresh();
      onOk?.();
    } else if (outcome.error) {
      actionHook.setError(outcome.error);
    }
  };

  const runInlineAdvance = async (action: "retry" | "reconcile") => {
    if (!entry) return;
    const lockKey = action === "retry" ? retryLockKey : reconcileLockKey;
    const outcome = await inlineAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/advance`,
      { ...taskRevs, attempt_id: entry.attempt_id, action },
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok) refresh();
  };

  const runDialogAdvance = async (action: "merge" | "withdraw"): Promise<boolean> => {
    if (!entry) return false;
    const body: Record<string, unknown> = {
      ...taskRevs,
      attempt_id: entry.attempt_id,
      action,
    };
    if (action === "merge") {
      if (reasons.mergeDisabledReason) return false;
      if (useBuildEvidence) body.build_operation_id = buildOpId;
      else body.verification_report_id = reportId;
    }
    const lockKey = action === "merge" ? mergeLockKey : withdrawLockKey;
    const outcome = await dialogAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/advance`,
      body,
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok) {
      refresh();
      return true;
    }
    return false;
  };

  const handleReviewSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!entry || reasons.reviewDisabledReason || reviewSubmitting) return;
    const outcome = await reviewAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/review`,
      {
        ...taskRevs,
        attempt_id: entry.attempt_id,
        ...(useBuildEvidence ? { build_operation_id: buildOpId } : { verification_report_id: reportId }),
        conclusion,
        reason: reason.trim(),
      },
      "POST",
      { lockKey: reviewLockKey },
    );
    if (outcome.ok) {
      setReason("");
      setConclusion("");
      refresh();
    }
  };

  const handleSelectReport = (nextId: string) => {
    if (nextId !== reportId) {
      setReportId(nextId);
      setConclusion("");
    }
  };

  const handleSelectBuild = (nextId: string) => {
    if (nextId !== buildOpId) {
      setBuildOpId(nextId);
      setConclusion("");
    }
  };

  return {
    detailQuery,
    view,
    task,
    refresh,
    reportId,
    buildOpId,
    conclusion,
    setConclusion,
    reason,
    setReason,
    confirmAction,
    setConfirmAction,
    inlineAction,
    dialogAction,
    reviewAction,
    acceptanceMode,
    eligibleReports,
    eligibleBuilds,
    useBuildEvidence,
    isTerminal,
    isMultiDev,
    mergeLockKey,
    withdrawLockKey,
    retryLockKey,
    reconcileLockKey,
    reviewLockKey,
    mergeRunning,
    withdrawRunning,
    retryRunning,
    reconcileRunning,
    reviewSubmitting,
    taskTitle,
    taskGoal,
    workItemId,
    taskRevs,
    effectiveRank,
    isHead,
    ...reasons,
    inlinePending,
    dialogPending,
    reviewPending,
    retryingInlinePending,
    retryingDialogPending,
    retryingReviewPending,
    retryPending,
    runInlineAdvance,
    runDialogAdvance,
    handleReviewSubmit,
    handleSelectReport,
    handleSelectBuild,
  };
}
