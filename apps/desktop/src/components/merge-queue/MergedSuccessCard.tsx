import { taskPath } from "../../api";
import type { AppNavigation } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type { Task } from "../../types";
import type { Hub } from "../../useHub";
import { IconArrowUpRight, IconCheckCircle, IconGitMerge } from "../Icons";
import { IdChip, KeyValueGrid, StatusBadge } from "../Primitives";

export interface MergedEntryNotice {
  entryId: string;
  taskId: string;
  taskTitle: string;
  targetBranch?: string | null;
  verificationReportId?: string | null;
  buildOperationId?: string | null;
  mergedCommit?: string | null;
}

export function MergedSuccessCard({
  hub,
  notice,
  nav,
  onViewMergedRecord,
  onContinueNextPending,
  onDismiss,
}: {
  hub: Hub;
  notice: MergedEntryNotice;
  nav: AppNavigation;
  onViewMergedRecord?: (entryId: string) => void;
  onContinueNextPending?: () => void;
  onDismiss?: () => void;
}) {
  const taskQuery = useScopedQuery<Task>({
    hub,
    route: notice.taskId ? taskPath(notice.taskId) : undefined,
    enabled: Boolean(notice.taskId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0mq-merged-notice\0${notice.taskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = taskQuery.data;
  const needsHumanTest = task?.attention?.kind === "human_test";
  const branchText = notice.targetBranch || "默认分支";

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-scroll">
        <section className="ch-delivery-summary-card" aria-label="合入成功提示">
          <div className="ch-delivery-summary-head">
            <div className="ch-delivery-summary-title">
              <IconCheckCircle size={18} className="ch-mq-success-icon" />
              <strong className="ch-mq-success-heading">条目已通过验收并自动合入目标分支</strong>
              <StatusBadge value="merged" domain="review" />
            </div>
            {onDismiss && (
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-sm" onClick={onDismiss}>
                关闭提示
              </button>
            )}
          </div>

          <p className="ch-secondary ch-mq-paragraph">
            任务「<strong>{notice.taskTitle}</strong>」的集成候选已成功合入分支{" "}
            <span className="ch-code-inline">{branchText}</span>，该条目已从「待处理」移入左侧「已合入」分组。
          </p>

          <KeyValueGrid
            items={[
              { label: "队列条目", value: <IdChip value={notice.entryId} /> },
              {
                label: "所属任务",
                value: (
                  <IdChip
                    value={notice.taskId}
                    onClick={() => nav.openTask(notice.taskId, needsHumanTest ? "human_test" : "overview")}
                  />
                ),
              },
              { label: "目标分支", value: <span className="ch-code-inline">{branchText}</span> },
              ...(notice.mergedCommit ? [{ label: "合入提交", value: <IdChip value={notice.mergedCommit} /> }] : []),
              ...(notice.verificationReportId
                ? [{
                  label: "验收报告",
                  value: (
                    <IdChip
                      value={notice.verificationReportId}
                      onClick={() => nav.openVerification(notice.taskId, notice.verificationReportId!)}
                    />
                  ),
                }]
                : notice.buildOperationId
                  ? [{
                    label: "构建记录",
                    value: (
                      <IdChip
                        value={notice.buildOperationId}
                        onClick={() => nav.openOperation({
                          kind: "build",
                          ownerId: notice.taskId,
                          operationId: notice.buildOperationId!,
                          autoQuery: true,
                        })}
                      />
                    ),
                  }]
                  : []),
            ]}
          />

          <div className="ch-btn-group">
            {onViewMergedRecord && (
              <button
                type="button"
                className="ch-btn ch-btn-primary ch-btn-sm"
                onClick={() => onViewMergedRecord(notice.entryId)}
              >
                <IconGitMerge size={12} />
                <span>查看该已合入记录</span>
              </button>
            )}
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${onViewMergedRecord ? "" : "ch-btn-primary"}`}
              onClick={() => nav.openTask(notice.taskId, needsHumanTest ? "human_test" : "overview")}
            >
              <span>{needsHumanTest ? "前往任务进行人工测试" : "前往任务查看交付进度"}</span>
              <IconArrowUpRight size={12} />
            </button>
            {!needsHumanTest && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openTask(notice.taskId, "human_test")}
              >
                <span>前往人工测试</span>
              </button>
            )}
            {onContinueNextPending && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={onContinueNextPending}
              >
                <span>处理下一条待处理</span>
              </button>
            )}
          </div>
        </section>
      </div>
    </article>
  );
}
