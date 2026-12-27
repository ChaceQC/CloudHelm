import type { AppNavigation } from "../../lib/navigation";
import type { AcceptanceMode, MergeQueueEntry } from "../../types";
import type { Hub } from "../../useHub";
import { IconGitMerge, IconRefresh } from "../Icons";
import { ActionButton, IdChip, StatusBadge, TimeText } from "../Primitives";
import { ACCEPTANCE_MODE_LABELS } from "./mergeQueueHelpers";

export function MergeQueueHeader({
  hub,
  entry,
  taskTitle,
  acceptanceMode,
  effectiveRank,
  isHead,
  isTerminal,
  loading,
  refreshing,
  mergeLockKey,
  mergeDisabledReason,
  mergeRunning,
  reconcileLockKey,
  reconcileDisabledReason,
  reconcileRunning,
  retryLockKey,
  retryDisabledReason,
  retryRunning,
  withdrawLockKey,
  withdrawDisabledReason,
  withdrawRunning,
  nav,
  onOpenMergeDialog,
  onOpenWithdrawDialog,
  onRunReconcile,
  onRunRetry,
  onRefresh,
}: {
  hub: Hub;
  entry: MergeQueueEntry;
  taskTitle: string;
  acceptanceMode: AcceptanceMode;
  effectiveRank: number | null;
  isHead: boolean;
  isTerminal: boolean;
  loading: boolean;
  refreshing: boolean;
  mergeLockKey: string;
  mergeDisabledReason?: string;
  mergeRunning: boolean;
  reconcileLockKey: string;
  reconcileDisabledReason?: string;
  reconcileRunning: boolean;
  retryLockKey: string;
  retryDisabledReason?: string;
  retryRunning: boolean;
  withdrawLockKey: string;
  withdrawDisabledReason?: string;
  withdrawRunning: boolean;
  nav: AppNavigation;
  onOpenMergeDialog: () => void;
  onOpenWithdrawDialog: () => void;
  onRunReconcile: () => void;
  onRunRetry: () => void;
  onRefresh: () => void;
}) {
  const targetBranch = entry.source?.target_branch;

  return (
    <div className="ch-detail-header no-tabs">
      <div className="ch-detail-title-bar">
        <div className="ch-detail-heading">
          <h2 className="ch-detail-title">
            <span>{taskTitle}</span>
            <StatusBadge value={entry.state} domain="review" />
            {effectiveRank !== null && (
              <span className="ch-code-tag">{isHead ? "#1 分支队首" : `队列 #${effectiveRank}`}</span>
            )}
            {targetBranch && <span className="ch-code-tag ch-mono">目标 {targetBranch}</span>}
          </h2>
          <div className="ch-detail-subtitle">
            <IdChip
              value={entry.task_id}
              label="所属任务"
              onClick={() => nav.openTask(entry.task_id, "overview")}
              jumpTitle="打开所属任务详情"
            />
            <span>入队于 <TimeText value={entry.created_at} /></span>
            <span>{ACCEPTANCE_MODE_LABELS[acceptanceMode]}</span>
          </div>
        </div>

        <div className="ch-btn-group">
          {!isTerminal && (
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!hub.can("candidate.submit", mergeLockKey) || !!mergeDisabledReason || mergeRunning}
              disabledReason={mergeDisabledReason}
              onClick={onOpenMergeDialog}
            >
              <IconGitMerge size={13} />
              <span>{mergeRunning ? "合入中…" : "执行合入"}</span>
            </ActionButton>
          )}
          {["preparing", "applying"].includes(entry.state) && (
            <ActionButton
              size="sm"
              disabled={!hub.can("candidate.submit", reconcileLockKey) || !!reconcileDisabledReason || reconcileRunning}
              disabledReason={reconcileDisabledReason}
              onClick={onRunReconcile}
            >
              {reconcileRunning ? "核对中…" : "核对原尝试"}
            </ActionButton>
          )}
          {["conflict", "awaiting_evidence", "queued"].includes(entry.state) && (
            <ActionButton
              size="sm"
              disabled={!hub.can("candidate.submit", retryLockKey) || !!retryDisabledReason || retryRunning}
              disabledReason={retryDisabledReason}
              onClick={onRunRetry}
            >
              {retryRunning ? "集成中…" : "重新集成"}
            </ActionButton>
          )}
          {!["applying", "merged", "withdrawn"].includes(entry.state) && (
            <ActionButton
              size="sm"
              variant="danger"
              disabled={!hub.can("candidate.submit", withdrawLockKey) || !!withdrawDisabledReason || withdrawRunning}
              disabledReason={withdrawDisabledReason}
              onClick={onOpenWithdrawDialog}
            >
              {withdrawRunning ? "撤回中…" : "撤回条目"}
            </ActionButton>
          )}
          <button type="button" className="ch-btn ch-btn-sm" disabled={loading || refreshing} onClick={onRefresh}>
            <IconRefresh size={12} />
            <span>{refreshing ? "刷新中…" : "刷新"}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
