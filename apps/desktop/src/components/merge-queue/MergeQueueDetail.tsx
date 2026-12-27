import type { AppNavigation } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import type { Hub } from "../../useHub";
import { FinalVerification } from "../FinalVerification";
import { IconGitMerge } from "../Icons";
import { MergeReviewSection } from "../MergeReviewSection";
import { ActionButton, Callout, EmptyState, ErrorNotice } from "../Primitives";
import { MergedSuccessCard, type MergedEntryNotice } from "./MergedSuccessCard";
import { MergeQueueConfirmDialogs } from "./MergeQueueConfirmDialogs";
import { MergeQueueHeader } from "./MergeQueueHeader";
import { MergeQueueHero } from "./MergeQueueHero";
import { MergeQueueTraceSection } from "./MergeQueueTraceSection";
import { useMergeQueueDetail } from "./useMergeQueueDetail";
import "./merge-queue-detail.css";

export type { MergedEntryNotice };

export function MergeQueueDetail({
  hub,
  entryId,
  queueRank,
  nav,
  onMutated,
  mergedNotice,
  onEntryMerged,
  onViewMergedRecord,
  onContinueNextPending,
  onDismissMergedNotice,
}: {
  hub: Hub;
  entryId: string;
  queueRank: number | null;
  nav: AppNavigation;
  onMutated: () => void;
  mergedNotice?: MergedEntryNotice | null;
  onEntryMerged?: (notice: MergedEntryNotice) => void;
  onViewMergedRecord?: (entryId: string) => void;
  onContinueNextPending?: () => void;
  onDismissMergedNotice?: () => void;
}) {
  const { isExpert } = useUxMode();
  const state = useMergeQueueDetail({ hub, entryId, queueRank, onMutated, onEntryMerged });
  const { detailQuery, view, task } = state;

  if (mergedNotice) {
    return (
      <MergedSuccessCard
        hub={hub}
        notice={mergedNotice}
        nav={nav}
        onViewMergedRecord={onViewMergedRecord}
        onContinueNextPending={onContinueNextPending}
        onDismiss={onDismissMergedNotice}
      />
    );
  }

  if (!entryId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconGitMerge size={20} />}
          title="选择合并队列条目"
          description="从左侧选择待审查、排队中或历史合入条目，即可就地审阅代码差异并提交审查意见。"
        />
      </div>
    );
  }

  if (detailQuery.error && !view) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice
            code={detailQuery.error}
            prefix="读取合并队列条目失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={state.refresh}>重新读取</button>}
          />
        </div>
      </div>
    );
  }

  if (!view) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconGitMerge size={20} />} title={detailQuery.loading ? "正在读取队列条目…" : "等待加载"} />
      </div>
    );
  }

  const { entry, attempt, review } = view;
  const openDiffDrawer = (focusPath?: string) => {
    nav.openDrawer({
      kind: "diff",
      taskId: entry.task_id,
      workItemId: state.workItemId,
      title: focusPath ? `${state.taskTitle} · ${focusPath}` : `${state.taskTitle} · 代码差异`,
      ...(focusPath ? { focusPath } : {}),
    });
  };

  return (
    <article className="ch-detail-pane">
      <MergeQueueHeader
        hub={hub}
        entry={entry}
        taskTitle={state.taskTitle}
        acceptanceMode={state.acceptanceMode}
        effectiveRank={state.effectiveRank}
        isHead={state.isHead}
        isTerminal={state.isTerminal}
        loading={detailQuery.loading}
        refreshing={detailQuery.refreshing}
        mergeLockKey={state.mergeLockKey}
        mergeDisabledReason={state.mergeDisabledReason}
        mergeRunning={state.mergeRunning}
        reconcileLockKey={state.reconcileLockKey}
        reconcileDisabledReason={state.reconcileDisabledReason}
        reconcileRunning={state.reconcileRunning}
        retryLockKey={state.retryLockKey}
        retryDisabledReason={state.retryDisabledReason}
        retryRunning={state.retryRunning}
        withdrawLockKey={state.withdrawLockKey}
        withdrawDisabledReason={state.withdrawDisabledReason}
        withdrawRunning={state.withdrawRunning}
        nav={nav}
        onOpenMergeDialog={() => {
          state.dialogAction.clearError();
          state.setConfirmAction("merge");
        }}
        onOpenWithdrawDialog={() => {
          state.dialogAction.clearError();
          state.setConfirmAction("withdraw");
        }}
        onRunReconcile={() => { void state.runInlineAdvance("reconcile"); }}
        onRunRetry={() => { void state.runInlineAdvance("retry"); }}
        onRefresh={state.refresh}
      />

      <div className="ch-detail-scroll">
        {detailQuery.refreshError && (
          <ErrorNotice
            tone="warn"
            code={detailQuery.refreshError}
            prefix="刷新合并队列条目失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={detailQuery.reload}>重试</button>}
          />
        )}
        {state.inlineAction.error && (
          <ErrorNotice
            code={state.inlineAction.error}
            prefix="队列操作失败"
            action={state.inlinePending ? (
              <ActionButton
                type="button"
                size="sm"
                disabled={state.retryingInlinePending}
                onClick={() => { void state.retryPending(state.inlinePending!, state.inlineAction); }}
              >
                {state.retryingInlinePending ? "核对中…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}
        {task && state.stale && !state.isTerminal && (
          <Callout tone="warn" title="任务输入已变化">
            入队时为控制 r{entry.control_revision}、输入 r{entry.input_validity_revision}。请先核对原操作或撤回条目，再基于当前输入重新提交候选。
          </Callout>
        )}
        {entry.state === "merged" && (entry.verification_report_id || entry.build_operation_id) && (
          <Callout
            tone="success"
            title="本次集成已合入目标分支"
            action={entry.verification_report_id ? (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
              >
                查看正式报告
              </button>
            ) : entry.build_operation_id ? (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: entry.task_id,
                  operationId: entry.build_operation_id!,
                  autoQuery: true,
                })}
              >
                查看构建记录
              </button>
            ) : undefined}
          >
            {entry.verification_report_id
              ? (task?.state === "active" ? "可在所属任务中确认并接受对应工作项。" : "可查看当时批准的正式报告与下方审查记录。")
              : (task?.state === "active" ? "本次集成以构建产物完成合入，可在所属任务中接受对应工作项。" : "可查看当时批准的构建记录与下方审查记录。")}
          </Callout>
        )}

        <MergeQueueHero
          view={view}
          taskGoal={state.taskGoal}
          isMultiDev={state.isMultiDev}
          nav={nav}
          onOpenDiff={openDiffDrawer}
        />

        {task && state.isHead && !state.blocked && entry.state === "awaiting_evidence" && attempt?.state === "prepared" && attempt.snapshot && (
          <FinalVerification key={entry.attempt_id} hub={hub} view={view} task={task} nav={nav} onMutated={state.refresh} />
        )}

        <MergeReviewSection
          hub={hub}
          taskId={entry.task_id}
          entryState={entry.state}
          review={review}
          acceptanceMode={state.acceptanceMode}
          useBuildEvidence={state.useBuildEvidence}
          reportIds={state.eligibleReports}
          reportId={state.reportId}
          setReportId={state.handleSelectReport}
          buildOperationIds={state.eligibleBuilds}
          buildOperationId={state.buildOpId}
          setBuildOperationId={state.handleSelectBuild}
          conclusion={state.conclusion}
          setConclusion={state.setConclusion}
          reason={state.reason}
          setReason={state.setReason}
          reviewError={state.reviewAction.error}
          reviewDisabledReason={state.reviewDisabledReason}
          reviewLockKey={state.reviewLockKey}
          submitting={state.reviewSubmitting}
          reviewPending={state.reviewPending}
          retryingPending={state.retryingReviewPending}
          onRetryPending={state.reviewPending ? () => {
            void state.retryPending(state.reviewPending!, state.reviewAction, () => {
              state.setReason("");
              state.setConclusion("");
            });
          } : undefined}
          onSubmit={state.handleReviewSubmit}
          nav={nav}
        />

        <MergeQueueTraceSection
          view={view}
          acceptanceMode={state.acceptanceMode}
          workItemId={state.workItemId}
          taskRevs={state.taskRevs}
          isExpert={isExpert}
          nav={nav}
        />
      </div>

      <MergeQueueConfirmDialogs
        entry={entry}
        taskTitle={state.taskTitle}
        targetBranch={entry.source?.target_branch}
        candidateCommit={attempt?.snapshot?.candidate_commit}
        useBuildEvidence={state.useBuildEvidence}
        buildOpId={state.buildOpId}
        reportId={state.reportId}
        confirmAction={state.confirmAction}
        mergeRunning={state.mergeRunning}
        withdrawRunning={state.withdrawRunning}
        dialogError={state.dialogAction.error}
        dialogPending={state.dialogPending}
        retryingDialogPending={state.retryingDialogPending}
        onRetryPending={() => {
          if (!state.dialogPending) return;
          void state.retryPending(state.dialogPending, state.dialogAction, () => state.setConfirmAction(null));
        }}
        onClose={() => {
          state.dialogAction.clearError();
          state.setConfirmAction(null);
        }}
        onConfirm={action => {
          void (async () => {
            const ok = await state.runDialogAdvance(action);
            if (ok) state.setConfirmAction(null);
          })();
        }}
      />
    </article>
  );
}
