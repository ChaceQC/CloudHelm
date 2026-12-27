import { shortenId } from "../../lib/format";
import type { MergeQueueEntry, PendingCommand } from "../../types";
import { ConfirmDialog } from "../ConfirmDialog";
import { ActionButton, ErrorNotice } from "../Primitives";

export function MergeQueueConfirmDialogs({
  entry,
  taskTitle,
  targetBranch,
  candidateCommit,
  useBuildEvidence,
  buildOpId,
  reportId,
  confirmAction,
  mergeRunning,
  withdrawRunning,
  dialogError,
  dialogPending,
  retryingDialogPending,
  onRetryPending,
  onClose,
  onConfirm,
}: {
  entry: MergeQueueEntry;
  taskTitle: string;
  targetBranch?: string | null;
  candidateCommit?: string | null;
  useBuildEvidence: boolean;
  buildOpId: string;
  reportId: string;
  confirmAction: "merge" | "withdraw" | null;
  mergeRunning: boolean;
  withdrawRunning: boolean;
  dialogError: string;
  dialogPending: PendingCommand | null;
  retryingDialogPending: boolean;
  onRetryPending: () => void;
  onClose: () => void;
  onConfirm: (action: "merge" | "withdraw") => void;
}) {
  const pendingRetryButton = dialogPending ? (
    <ActionButton
      type="button"
      size="sm"
      disabled={retryingDialogPending}
      onClick={onRetryPending}
    >
      {retryingDialogPending ? "核对中…" : "核对结果"}
    </ActionButton>
  ) : undefined;

  return (
    <>
      <ConfirmDialog
        open={confirmAction === "merge"}
        title="确认合入目标分支？"
        confirmLabel="确认提交合入"
        danger={false}
        busy={mergeRunning}
        description={
          <div className="ch-stack-sm">
            <p className="ch-mq-paragraph">
              即将把「<strong>{taskTitle}</strong>」的集成提交合入目标分支
              {targetBranch ? <> <strong>{targetBranch}</strong></> : "（项目默认分支）"}。
            </p>
            <p className="ch-muted">最终提交：{candidateCommit}</p>
            <p className="ch-muted">
              {useBuildEvidence ? `已批准的构建操作：${buildOpId}` : `已批准的正式报告：${reportId}`}
            </p>
            {dialogError && (
              <ErrorNotice code={dialogError} prefix="提交合入失败" action={pendingRetryButton} />
            )}
          </div>
        }
        onCancel={() => { if (!mergeRunning) onClose(); }}
        onConfirm={() => onConfirm("merge")}
      />

      <ConfirmDialog
        open={confirmAction === "withdraw"}
        title="确认撤回此合并队列条目？"
        confirmLabel="确认撤回"
        busy={withdrawRunning}
        description={
          <div className="ch-stack-sm">
            <p className="ch-mq-paragraph">
              确定撤回「<strong>{taskTitle}</strong>」的合并队列条目（<span className="ch-code-inline">{shortenId(entry.entry_id, 14, 6)}</span>）？
            </p>
            {dialogError && (
              <ErrorNotice code={dialogError} prefix="撤回条目失败" action={pendingRetryButton} />
            )}
          </div>
        }
        onCancel={() => { if (!withdrawRunning) onClose(); }}
        onConfirm={() => onConfirm("withdraw")}
      />
    </>
  );
}
