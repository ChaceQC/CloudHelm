import type { AppNavigation, VerificationJumpTarget } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import "../../styles/merge-test.css";
import type { Task } from "../../types";
import type { Hub } from "../../useHub";
import { IconFileCheck, IconRefresh } from "../Icons";
import { Callout, EmptyState, ErrorNotice, StatusBadge } from "../Primitives";
import { VerificationEnvSection } from "../VerificationEnvSection";
import { WorkItemAcceptModal } from "../WorkItemAcceptModal";
import { useVerificationPanel } from "./useVerificationPanel";
import { VerificationEmptyState } from "./VerificationEmptyState";
import { translateApplicability } from "./verificationHelpers";
import { VerificationReportCard } from "./VerificationReportCard";
import { VerificationLookupForm } from "./VerificationTraceAndLookup";
import "./verification.css";

export function VerificationPanel({
  hub,
  task,
  jumpTarget,
  nav,
}: {
  hub: Hub;
  task: Task;
  jumpTarget?: VerificationJumpTarget | null;
  nav: AppNavigation;
}) {
  const { isExpert } = useUxMode();
  const state = useVerificationPanel({ hub, task, jumpTarget });
  const { listQuery, reportQuery, reportList, view } = state;
  const isEmptyNoReports = !view && !reportQuery.loading && !reportQuery.error && !listQuery.loading && reportList.length === 0;

  return (
    <div className="ch-stack-lg">
      {!state.canRead && (
        <Callout tone="warn">当前账号需要同时具备读取项目资源和查询操作权限，才能查看正式验收报告。</Callout>
      )}

      {listQuery.error && <ErrorNotice code={listQuery.error} prefix="读取验收报告列表失败" />}
      {listQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={listQuery.refreshError}
          prefix="后台刷新验收列表失败（已保留上次结果）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={listQuery.reload}>
              重试
            </button>
          )}
        />
      )}

      {reportList.length > 1 && (
        <div className="ch-section ch-gap-sm">
          <div className="ch-section-head">
            <strong className="ch-verify-title-sm">验收报告历史（{reportList.length} 份）</strong>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={!state.canRead || listQuery.loading || listQuery.refreshing}
              onClick={listQuery.reload}
            >
              <IconRefresh size={12} />
              <span>{listQuery.loading || listQuery.refreshing ? "刷新中…" : "刷新列表"}</span>
            </button>
          </div>
          <div className="ch-round-strip" role="tablist" aria-label="切换验收报告">
            {reportList.map((item, idx) => {
              const selected = view?.report.report_id === item.report_id || state.activeReportId === item.report_id;
              return (
                <button
                  key={item.report_id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={`ch-round-pill ${selected ? "active" : ""}`}
                  onClick={() => { state.setReportIdInput(item.report_id); state.openReport(item.report_id); }}
                >
                  <span className="ch-code-tag">{idx === 0 ? "最新" : `#${reportList.length - idx}`}</span>
                  <StatusBadge value={item.result} />
                  <StatusBadge value={item.applicability} label={translateApplicability(item.applicability)} />
                  <span className="ch-muted">
                    通过 {item.passed_count} / 失败 {item.failed_count}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {reportQuery.error && <ErrorNotice code={reportQuery.error} prefix="读取正式验收报告失败" />}
      {reportQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={reportQuery.refreshError}
          prefix="后台刷新验收报告失败（已保留当前报告）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={reportQuery.reload}>
              重试
            </button>
          )}
        />
      )}

      {!view && (reportQuery.loading || listQuery.loading) && (
        <EmptyState icon={<IconFileCheck size={20} />} title="正在加载正式验收报告…" />
      )}

      {isEmptyNoReports && !listQuery.error && (
        <VerificationEmptyState
          task={task}
          nav={nav}
          canRead={state.canRead}
          isExpert={isExpert}
          refreshing={listQuery.loading || listQuery.refreshing}
          latestMergeEntry={state.latestMergeEntry}
          finalCheck={state.finalCheck}
          latestFailedBuildOp={state.latestFailedBuildOp}
          failedCheckRun={state.failedCheckRun}
          verificationAttention={state.verificationAttention}
          preReportDiagnosis={state.preReportDiagnosis}
          canTriggerRerunHere={state.canTriggerRerunHere}
          rerunDisabledReason={state.rerunDisabledReason}
          onTriggerRerun={state.triggerRerunFinalCheck}
          onRefreshAll={() => {
            listQuery.reload();
            state.finalCheck.refresh();
            state.recentBuildsQuery.reload();
          }}
          onReloadList={listQuery.reload}
        />
      )}

      {view && (
        <VerificationReportCard
          hub={hub}
          task={task}
          nav={nav}
          isExpert={isExpert}
          view={view}
          reasonText={state.reasonText}
          selectLockKey={state.selectLockKey}
          selecting={state.selecting}
          selectDisabledReason={state.selectDisabledReason}
          selectError={state.selectAction.error}
          activeSelectPending={state.activeSelectPending}
          onSelectOfficial={state.selectReportAsOfficial}
          onRetrySelectPending={state.retrySelectPending}
          toAccept={state.toAccept}
          onOpenAccept={state.setAcceptTarget}
          queueError={state.queueError}
          reportRefreshing={reportQuery.loading || reportQuery.refreshing}
          onRefreshReport={() => { listQuery.reload(); reportQuery.reload(); }}
          latestMergeEntry={state.latestMergeEntry}
          finalCheck={state.finalCheck}
          canTriggerRerunHere={state.canTriggerRerunHere}
          rerunDisabledReason={state.rerunDisabledReason}
          onTriggerRerun={state.triggerRerunFinalCheck}
          failedEntries={state.failedEntries}
          viewMode={state.viewMode}
          setViewMode={state.setViewMode}
          markdown={state.markdown}
          loadingMd={state.loadingMd}
          mdError={state.mdError}
          copiedMd={state.copiedMd}
          onLoadMarkdown={state.loadMarkdown}
          onCopyMarkdown={state.copyMarkdown}
          expandedSections={state.expandedSections}
          onToggleSection={state.toggleSection}
          candidate={state.candidate}
          loadingCand={state.loadingCand}
          candError={state.candError}
          onLoadCandidate={state.loadCandidate}
        />
      )}

      <VerificationLookupForm
        canRead={state.canRead}
        loading={reportQuery.loading}
        reportIdInput={state.reportIdInput}
        setReportIdInput={state.setReportIdInput}
        activeReportId={view?.report.report_id}
        history={state.history}
        onOpenReport={state.openReport}
      />

      <VerificationEnvSection hub={hub} projectId={task.project_id} />

      {state.acceptTarget && (
        <WorkItemAcceptModal
          hub={hub}
          task={task}
          workItem={state.acceptTarget}
          initialReport={view}
          close={() => state.setAcceptTarget(null)}
        />
      )}
    </div>
  );
}
