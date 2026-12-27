import type { AppNavigation } from "../../lib/navigation";
import { mergeItemName } from "../../lib/useTaskMergeQueue";
import type { FixedCandidateView, MergeQueueEntry, PendingCommand, Task, VerificationView, WorkItem } from "../../types";
import type { Hub } from "../../useHub";
import { IconCheck, IconCopy, IconGitMerge, IconPlay, IconRefresh } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "../Primitives";
import { CheckProgress, type useProductCheck } from "../ProductCheck";

type ProductCheckState = ReturnType<typeof useProductCheck>;
import { VerificationChecksTable } from "./VerificationChecksTable";
import { VerificationFailedList } from "./VerificationFailedList";
import { VerificationTraceSection } from "./VerificationTraceAndLookup";
import { translateApplicability, translateReasonCode, type FailedVerificationEntries } from "./verificationHelpers";

export function VerificationReportCard({
  hub,
  task,
  nav,
  isExpert,
  view,
  reasonText,
  selectLockKey,
  selecting,
  selectDisabledReason,
  selectError,
  activeSelectPending,
  onSelectOfficial,
  onRetrySelectPending,
  toAccept,
  onOpenAccept,
  queueError,
  reportRefreshing,
  onRefreshReport,
  latestMergeEntry,
  finalCheck,
  canTriggerRerunHere,
  rerunDisabledReason,
  onTriggerRerun,
  failedEntries,
  viewMode,
  setViewMode,
  markdown,
  loadingMd,
  mdError,
  copiedMd,
  onLoadMarkdown,
  onCopyMarkdown,
  expandedSections,
  onToggleSection,
  candidate,
  loadingCand,
  candError,
  onLoadCandidate,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  isExpert: boolean;
  view: VerificationView;
  reasonText: string;
  selectLockKey: string;
  selecting: boolean;
  selectDisabledReason?: string;
  selectError: string;
  activeSelectPending: PendingCommand | null;
  onSelectOfficial: () => void;
  onRetrySelectPending: () => void;
  toAccept: Array<{ item: WorkItem }>;
  onOpenAccept: (item: WorkItem) => void;
  queueError: string;
  reportRefreshing: boolean;
  onRefreshReport: () => void;
  latestMergeEntry: MergeQueueEntry | null;
  finalCheck: ProductCheckState;
  canTriggerRerunHere: boolean;
  rerunDisabledReason?: string;
  onTriggerRerun: () => void;
  failedEntries: FailedVerificationEntries;
  viewMode: "structured" | "markdown";
  setViewMode: (mode: "structured" | "markdown") => void;
  markdown: string | null;
  loadingMd: boolean;
  mdError: string;
  copiedMd: boolean;
  onLoadMarkdown: (reportId: string) => void;
  onCopyMarkdown: () => void;
  expandedSections: Record<string, boolean>;
  onToggleSection: (sectionId: string) => void;
  candidate: FixedCandidateView | null;
  loadingCand: boolean;
  candError: string;
  onLoadCandidate: (candidateId: string) => void;
}) {
  const retryBusyKey = activeSelectPending ? `retry:${activeSelectPending.idempotency_key}` : "";
  const missingOrIntegrity = view.report.missing_check_ids.length + view.report.integrity_errors.length;

  return (
    <div className="ch-card">
      <div className="ch-section-head ch-row-wrap">
        <div className="ch-row ch-row-wrap">
          <StatusBadge value={view.report.evidence.result} />
          <StatusBadge value={view.applicability} label={translateApplicability(view.applicability)} />
          <span className={`ch-valid-pill ${view.usable ? "ok" : "bad"}`}>
            {view.usable ? "可用于当前任务" : `暂不可用 · ${reasonText}`}
          </span>
          <IdChip value={view.report.report_id} label="报告" />
        </div>

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!hub.can("task.command", selectLockKey) || selecting || !!selectDisabledReason}
            disabledReason={selectDisabledReason}
            onClick={onSelectOfficial}
          >
            {selecting ? "选用中…" : "选用为当前正式报告"}
          </ActionButton>
          {toAccept.map(({ item }) => (
            <ActionButton
              key={item.work_item_id}
              size="sm"
              title={item.goal}
              disabled={!!selectDisabledReason}
              disabledReason={selectDisabledReason}
              onClick={() => onOpenAccept(item)}
            >
              用此报告接受{mergeItemName(item.assignment?.key)}
            </ActionButton>
          ))}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={reportRefreshing}
            onClick={onRefreshReport}
          >
            <IconRefresh size={12} />
            <span>{reportRefreshing ? "刷新中…" : "刷新"}</span>
          </button>
        </div>
      </div>

      {selectError && (
        <ErrorNotice
          code={selectError}
          prefix="选用正式报告失败"
          action={activeSelectPending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(retryBusyKey)}
              disabledReason={hub.whyCannot(undefined, retryBusyKey)}
              onClick={onRetrySelectPending}
            >
              {hub.isBusy(retryBusyKey) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}

      {queueError && <ErrorNotice code={queueError} prefix="核对报告对应的工作项失败" />}
      {(!view.usable || view.report.evidence.result !== "passed") && (
        <Callout
          tone={view.report.evidence.result === "failed" ? "danger" : "warn"}
          title={!view.usable ? `当前报告暂不可用：${reasonText}` : "本次正式验收未全部通过"}
          action={(
            <div className="ch-btn-group">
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
                <span>前往合并队列重新构建并验收</span>
              </button>
            </div>
          )}
        >
          请先排查下方未通过检查项或代码改动，修复后重新构建并运行正式验收。
        </Callout>
      )}
      {finalCheck.active && <CheckProgress check={finalCheck} />}
      {finalCheck.error && <ErrorNotice code={finalCheck.error} prefix="触发构建与验收失败" />}

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">必需检查总数</span>
          <span className="ch-stat-value ch-mono">{view.report.expected_check_ids.length}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">通过检查</span>
          <span className="ch-stat-value ch-mono ch-verify-num-ok">
            {view.report.passed_check_ids.length}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">失败检查</span>
          <span className={`ch-stat-value ch-mono ${view.report.failed_check_ids.length ? "ch-verify-num-fail" : ""}`}>
            {view.report.failed_check_ids.length}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">缺失 / 完整性异常</span>
          <span className={`ch-stat-value ch-mono ${missingOrIntegrity ? "ch-verify-num-warn" : ""}`}>
            {view.report.missing_check_ids.length} / {view.report.integrity_errors.length}
          </span>
        </div>
      </div>

      {view.report.integrity_errors.length > 0 && (
        <Callout tone="danger" title="验收证据完整性异常">
          <div className="ch-row ch-row-wrap ch-gap-xs ch-mt-xs">
            {view.report.integrity_errors.map(err => (
              <span className="ch-code-tag" key={err} title={err}>{translateReasonCode(err)}</span>
            ))}
          </div>
        </Callout>
      )}

      <VerificationFailedList failedEntries={failedEntries} />

      <div className="ch-row-between ch-row-wrap">
        <div className="ch-preset-row" role="tablist" aria-label="报告视图模式">
          <button
            type="button"
            className={`ch-preset-btn ${viewMode === "structured" ? "active" : ""}`}
            onClick={() => setViewMode("structured")}
          >
            阶段与检查明细
          </button>
          <button
            type="button"
            className={`ch-preset-btn ${viewMode === "markdown" ? "active" : ""}`}
            onClick={() => onLoadMarkdown(view.report.report_id)}
          >
            可读 Markdown 报告
          </button>
        </div>
        {viewMode === "markdown" && markdown && (
          <button type="button" className="ch-btn ch-btn-sm" onClick={onCopyMarkdown}>
            {copiedMd ? <IconCheck size={12} /> : <IconCopy size={12} />}
            <span>{copiedMd ? "已复制 Markdown" : "复制原始 Markdown"}</span>
          </button>
        )}
      </div>

      {viewMode === "structured" ? (
        <div className="ch-stack-lg">
          <VerificationChecksTable
            sections={view.report.phases}
            expandedSections={expandedSections}
            onToggleSection={onToggleSection}
          />
          <VerificationTraceSection
            view={view}
            taskId={task.task_id}
            nav={nav}
            isExpert={isExpert}
            candidate={candidate}
            loadingCand={loadingCand}
            candError={candError}
            onLoadCandidate={onLoadCandidate}
          />
        </div>
      ) : (
        <div>
          {loadingMd && <p className="ch-muted">正在加载可读 Markdown 报告…</p>}
          {mdError && <ErrorNotice code={mdError} prefix="读取可读 Markdown 失败" />}
          {markdown !== null && <MarkdownView content={markdown} />}
        </div>
      )}
    </div>
  );
}
