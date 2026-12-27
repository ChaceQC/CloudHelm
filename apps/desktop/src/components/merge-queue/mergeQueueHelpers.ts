import { statusInfo } from "../../lib/status";
import type { AcceptanceMode, MergeQueueView, Task } from "../../types";
import type { Hub } from "../../useHub";

export const ACCEPTANCE_MODE_LABELS: Record<AcceptanceMode, string> = {
  none: "构建核验（无自动验收）",
  commands: "命令验收",
  http_checks: "HTTP 检查验收",
};

export interface MergeQueueDisabledReasons {
  stale: boolean;
  blocked?: string;
  mergeDisabledReason?: string;
  retryDisabledReason?: string;
  withdrawDisabledReason?: string;
  reconcileDisabledReason?: string;
  reviewDisabledReason?: string;
}

export function computeMergeQueueDisabledReasons({
  hub,
  view,
  task,
  isHead,
  useBuildEvidence,
  buildOpId,
  reportId,
  conclusion,
  reason,
  locks,
}: {
  hub: Hub;
  view?: MergeQueueView;
  task?: Task;
  isHead: boolean;
  useBuildEvidence: boolean;
  buildOpId: string;
  reportId: string;
  conclusion: "" | "approved" | "changes_requested";
  reason: string;
  locks: {
    merge: string;
    retry: string;
    withdraw: string;
    reconcile: string;
    review: string;
  };
}): MergeQueueDisabledReasons {
  const entry = view?.entry;
  const attempt = view?.attempt;
  const review = view?.review;
  const selectedEvidence = useBuildEvidence ? buildOpId : reportId;

  const stale = Boolean(
    task && entry && (
      task.control_revision !== entry.control_revision
      || task.input_validity_revision !== entry.input_validity_revision
      || task.input_status !== "valid"
    ),
  );
  const blocked = !task ? "请先刷新任务状态"
    : stale ? "条目绑定的输入已过期，请核对任务和工作区"
      : task.state !== "active" || task.ordinary_progress_closed || task.cancellation ? "当前任务不能继续推进" : undefined;

  if (!entry) return { stale, blocked };

  const reviewMatchesCurrent = Boolean(
    review?.conclusion === "approved"
    && review.attempt_id === entry.attempt_id
    && review.integrated_commit === attempt?.snapshot?.candidate_commit
    && (useBuildEvidence
      ? review.build_operation_id === buildOpId
      : review.verification_report_id === reportId),
  );

  const stateLabel = statusInfo(entry.state, "review").label;

  const mergeDisabledReason = hub.whyCannot("candidate.submit", locks.merge)
    ?? blocked
    ?? (!isHead ? "仅当前目标分支队首允许合入"
      : entry.state !== "awaiting_evidence" ? `当前状态为「${stateLabel}」，需等待集成与构建验收`
        : !selectedEvidence ? (useBuildEvidence ? "还没有适用于本次集成的成功构建记录" : "还没有适用于本次集成的通过报告")
          : !reviewMatchesCurrent
            ? (useBuildEvidence ? "请先审查并批准本次集成提交和所选构建记录" : "请先审查并批准本次集成提交和所选报告")
            : undefined);

  const retryDisabledReason = hub.whyCannot("candidate.submit", locks.retry)
    ?? blocked
    ?? (!["conflict", "awaiting_evidence", "queued"].includes(entry.state)
      ? `当前状态「${stateLabel}」不可发起重新集成` : undefined);

  const withdrawDisabledReason = hub.whyCannot("candidate.submit", locks.withdraw)
    ?? (["applying", "merged", "withdrawn"].includes(entry.state)
      ? `当前状态「${stateLabel}」不可撤回` : undefined);

  const reconcileDisabledReason = hub.whyCannot("candidate.submit", locks.reconcile)
    ?? (!["preparing", "applying"].includes(entry.state)
      ? "仅准备中或合入中的条目需要核对原尝试" : undefined);

  const reviewDisabledReason = hub.whyCannot("review.submit", locks.review)
    ?? blocked
    ?? (entry.state !== "awaiting_evidence" ? "仅等待验收状态的条目可提交审查"
      : !selectedEvidence ? (useBuildEvidence ? "请先完成本次集成的构建" : "请先完成本次集成的正式验收")
        : !conclusion ? "请选择审查结论"
          : !reason.trim() ? "请填写明确的审查理由" : undefined);

  return {
    stale,
    blocked,
    mergeDisabledReason,
    retryDisabledReason,
    withdrawDisabledReason,
    reconcileDisabledReason,
    reviewDisabledReason,
  };
}
