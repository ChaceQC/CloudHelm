import type { AppNavigation } from "../../lib/navigation";
import type { MergeQueueEntry, ProjectOperationListView, Task } from "../../types";
import { IconFileCheck, IconGitMerge, IconPlay, IconRefresh } from "../Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge } from "../Primitives";
import { CheckProgress, type useProductCheck } from "../ProductCheck";

type ProductCheckState = ReturnType<typeof useProductCheck>;

export function VerificationEmptyState({
  task,
  nav,
  canRead,
  isExpert,
  refreshing,
  latestMergeEntry,
  finalCheck,
  latestFailedBuildOp,
  failedCheckRun,
  verificationAttention,
  preReportDiagnosis,
  canTriggerRerunHere,
  rerunDisabledReason,
  onTriggerRerun,
  onRefreshAll,
  onReloadList,
}: {
  task: Task;
  nav: AppNavigation;
  canRead: boolean;
  isExpert: boolean;
  refreshing: boolean;
  latestMergeEntry: MergeQueueEntry | null;
  finalCheck: ProductCheckState;
  latestFailedBuildOp: ProjectOperationListView["items"][number] | null;
  failedCheckRun: ProductCheckState["run"] | null;
  verificationAttention: Task["attention"] | null;
  preReportDiagnosis: { title: string; hint: string };
  canTriggerRerunHere: boolean;
  rerunDisabledReason?: string;
  onTriggerRerun: () => void;
  onRefreshAll: () => void;
  onReloadList: () => void;
}) {
  const hasPreReportFailure = Boolean(failedCheckRun || latestFailedBuildOp || verificationAttention);
  const preReportBuildOpId = failedCheckRun?.build_operation_id ?? latestFailedBuildOp?.operation_id ?? null;

  if (finalCheck.active) {
    return (
      <section className="ch-card">
        <div className="ch-row-between ch-row-wrap">
          <div className="ch-row">
            <IconFileCheck size={15} />
            <h3 className="ch-section-title">正在执行构建与正式验收</h3>
          </div>
          {latestMergeEntry && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openMergeQueue(latestMergeEntry.entry_id, task.task_id)}
            >
              <IconGitMerge size={12} />
              <span>前往合并队列查看</span>
            </button>
          )}
        </div>
        <CheckProgress check={finalCheck} />
      </section>
    );
  }

  if (hasPreReportFailure) {
    const isUnknown = failedCheckRun?.state === "unknown" || latestFailedBuildOp?.state === "unknown";
    return (
      <section className="ch-card">
        <div className="ch-row-between ch-row-wrap">
          <div className="ch-row ch-row-wrap">
            <StatusBadge
              value={isUnknown ? "unknown" : "failed"}
              label={isUnknown ? "验收结果待核对" : "最近一次构建或验收失败"}
            />
            <h3 className="ch-section-title">
              {verificationAttention?.summary ?? preReportDiagnosis.title}
            </h3>
            {isExpert && (failedCheckRun?.reason_code || verificationAttention?.code) && (
              <span className="ch-code-tag">{failedCheckRun?.reason_code ?? verificationAttention?.code}</span>
            )}
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={refreshing}
            onClick={onRefreshAll}
          >
            <IconRefresh size={12} />
            <span>刷新状态</span>
          </button>
        </div>

        <Callout tone={failedCheckRun?.state === "unknown" ? "warn" : "danger"} title="排障建议">
          <div className="ch-stack-xs">
            <span>{verificationAttention?.next_action ?? preReportDiagnosis.hint}</span>
            {latestFailedBuildOp?.summary && (
              <span className="ch-muted">最近构建记录：{latestFailedBuildOp.summary}</span>
            )}
          </div>
        </Callout>

        {finalCheck.error && <ErrorNotice code={finalCheck.error} prefix="触发构建与验收失败" />}

        <div className="ch-row ch-row-wrap">
          {canTriggerRerunHere && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={Boolean(rerunDisabledReason)}
              disabledReason={rerunDisabledReason}
              onClick={onTriggerRerun}
            >
              <IconPlay size={12} />
              <span>重新构建并验收</span>
            </ActionButton>
          )}
          <button
            type="button"
            className={`ch-btn ch-btn-sm ${canTriggerRerunHere ? "" : "ch-btn-primary"}`}
            onClick={() => nav.openMergeQueue(latestMergeEntry?.entry_id, task.task_id)}
          >
            <IconGitMerge size={12} />
            <span>{latestMergeEntry ? "前往合并队列重新构建并验收" : "前往合并队列查看"}</span>
          </button>
          {preReportBuildOpId && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openOperation({
                kind: "build",
                ownerId: task.task_id,
                operationId: preReportBuildOpId,
                autoQuery: true,
              })}
            >
              <span>查看构建日志</span>
            </button>
          )}
          {failedCheckRun && (
            <IdChip
              value={failedCheckRun.operation_id}
              label="验收操作"
              onClick={() => nav.openOperation({ operationId: failedCheckRun.operation_id, autoQuery: true })}
            />
          )}
        </div>
      </section>
    );
  }

  return (
    <EmptyState
      icon={<IconFileCheck size={20} />}
      title="暂无正式验收报告"
      description="候选版本进入合并队列并执行构建与正式验收后，验收结论与失败日志会显示在这里。"
      action={canRead ? (
        <div className="ch-btn-group">
          {latestMergeEntry && (
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-primary"
              onClick={() => nav.openMergeQueue(latestMergeEntry.entry_id, task.task_id)}
            >
              <IconGitMerge size={12} />
              <span>前往合并队列构建并验收</span>
            </button>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={refreshing}
            onClick={onReloadList}
          >
            <IconRefresh size={12} />
            <span>刷新</span>
          </button>
        </div>
      ) : undefined}
    />
  );
}
