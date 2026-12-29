import { useState } from "react";
import type { AgentSummary } from "../hub-contract.generated";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type {
  MergeQueueView,
  PendingCommand,
  Task,
  TaskCompletionReport,
  VerificationSummaryItem,
} from "../types";
import type { Hub } from "../useHub";
import {
  QuickFlowModal,
  resolveTaskSourceRevisionId,
  useRegisterFlowRuntime,
  type QuickFlowKind,
} from "./flow-launcher";
import { IconCheckCircle, IconChevronDown, IconCode, IconFileCheck, IconRocket } from "./Icons";
import { Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function CompletionReportView({
  hub,
  task,
  agent,
  latestReport,
  taskHasRelease,
  releaseId,
  canPushRemote,
  pushingRemote,
  pushNotice,
  pushError,
  livePushPending,
  onOpenPushConfirm,
  onRetryPendingPush,
  onOpenDiff,
  canOpenDiff,
  nav,
}: {
  hub: Hub;
  task: Task;
  agent?: AgentSummary;
  latestReport?: VerificationSummaryItem;
  taskHasRelease: boolean;
  releaseId?: string | null;
  canPushRemote: boolean;
  pushingRemote: boolean;
  pushNotice?: string;
  pushError?: string;
  livePushPending?: PendingCommand | null;
  onOpenPushConfirm: () => void;
  onRetryPendingPush?: () => void;
  onOpenDiff?: () => void;
  canOpenDiff?: boolean;
  nav: AppNavigation;
}) {
  useRegisterFlowRuntime(hub, nav);
  const [quickFlow, setQuickFlow] = useState<QuickFlowKind | null>(null);
  const canRead = hub.availableActions.includes("resource.read")
    && hub.availableActions.includes("operation.query");
  const reportId = task.completion_report_id;

  const reportQuery = useScopedQuery<TaskCompletionReport>({
    hub,
    route: reportId ? `${taskPath(task.task_id)}/completion-report` : undefined,
    enabled: Boolean(reportId && canRead),
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0${reportId ?? ""}`,
    deps: [task.version],
  });
  const report = reportQuery.data ?? null;

  const { view: mergeView } = useTaskMergeQueue(hub, canRead ? task : undefined);
  const mergedEntry = mergeView?.entries.find(entry => entry.state === "merged") ?? null;

  const mergedDetailQuery = useScopedQuery<MergeQueueView>({
    hub,
    route: mergedEntry ? `/api/merge-queue/${encodeURIComponent(mergedEntry.entry_id)}` : undefined,
    enabled: Boolean(mergedEntry && canRead),
    resetKey: `${hub.generation ?? ""}\0${mergedEntry?.entry_id ?? ""}`,
    deps: [hub.domainRevs.mergeQueue],
  });

  const changedFileCount = mergedDetailQuery.data?.attempt?.changed_paths.length ?? null;
  const requiredItems = task.work_items.filter(item => item.required);
  const doneItems = requiredItems.filter(item => item.state === "submitted" || item.state === "accepted").length;

  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const workflow = task.declaration.workflow;
  const completionStage = report?.basis.completion_stage
    ?? (workflow?.after_code === "keep_candidate"
      ? "candidate_only"
      : workflow?.mode === "code_only" && !workflow.run_build
        ? "merged_code_only"
        : "integrated");
  const isMergedCodeOnly = completionStage === "merged_code_only";
  const isCandidateOnly = completionStage === "candidate_only";

  const title = isCandidateOnly
    ? "任务已完成（仅保留改动）"
    : isMergedCodeOnly
      ? "任务已完成（代码已合入分支）"
      : taskHasRelease
        ? "任务已完成并打包"
        : stage === "preparing_release"
          ? "任务已完成，正在打包 Release"
          : "任务已完成";

  const quickSourceRevisionId = resolveTaskSourceRevisionId(task, mergeView, undefined, report);

  const costText = (() => {
    const cap = `${task.declaration.budget.amount} ${task.declaration.budget.currency}`;
    if (!agent) return `上限 ${cap}`;
    const used = agent.budget.known_calculated_cost ?? "0";
    return `${used} / ${cap}`;
  })();

  const verificationSummary = (() => {
    if (isCandidateOnly) {
      return "仅保留改动，未运行自动验收";
    }
    if (isMergedCodeOnly) {
      return "已跳过镜像构建与自动验收";
    }
    const parts: string[] = [];
    if (latestReport) {
      parts.push(
        latestReport.result === "passed"
          ? `自动验收通过 ${latestReport.passed_count} 项`
          : `自动验收失败 ${latestReport.failed_count} 项`,
      );
    } else if (report) {
      parts.push(
        report.basis.required_check_ids.length > 0
          ? `已覆盖 ${report.basis.required_check_ids.length} 项检查`
          : "已通过交付核验",
      );
    } else {
      parts.push("已完成验收");
    }
    if (report) {
      const ht = report.basis.human_test;
      if (ht.conclusion === "passed") parts.push("人工测试通过");
      else if (ht.conclusion === "skipped") parts.push("人工测试已跳过");
      else if (!ht.is_completion_gate) parts.push("免人工测试");
    }
    return parts.join(" · ");
  })();

  const retryBusy = livePushPending ? hub.isBusy(`retry:${livePushPending.idempotency_key}`) : false;

  return (
    <section className="ch-delivery-summary-card" aria-label="交付摘要">
      <div className="ch-delivery-summary-head">
        <div className="ch-delivery-summary-title">
          <IconCheckCircle size={17} style={{ color: "var(--success-fg)", flexShrink: 0 }} />
          <strong style={{ fontSize: 14 }}>{title}</strong>
          <StatusBadge
            value="completed"
            domain="task"
            label={isCandidateOnly ? "只留改动" : isMergedCodeOnly ? "只改代码" : "可交付"}
          />
          {report?.committed_at_utc && (
            <span className="ch-muted" style={{ fontSize: 12 }}>
              <TimeText value={report.committed_at_utc} />
            </span>
          )}
        </div>

        <div className="ch-btn-group">
          {onOpenDiff && canOpenDiff && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenDiff}>
              <IconCode size={12} />
              <span>查看改动</span>
            </button>
          )}
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => setQuickFlow("test_only")}>
            <IconFileCheck size={12} />
            <span>去测试此提交</span>
          </button>
          {canPushRemote && !isCandidateOnly && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={pushingRemote}
              onClick={onOpenPushConfirm}
            >
              <span>{pushingRemote ? "提交推送中…" : "推送远端"}</span>
            </button>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            onClick={() => setQuickFlow("release_only")}
          >
            <IconRocket size={12} />
            <span>去打包发布</span>
          </button>
        </div>
      </div>

      {isMergedCodeOnly && (
        <Callout tone="info">
          本次按「只改代码」模式执行，改动已直接合入目标分支，跳过了镜像构建、自动验收和发布。你可以随时对本次提交发起测试或打包发布。
        </Callout>
      )}

      {isCandidateOnly && (
        <Callout tone="info">
          本次按「只留改动」模式完成，已保存冻结候选代码，未合入目标分支也未构建发布。你可以随时查看改动，或选择仓库提交去测试与发布。
        </Callout>
      )}

      <div className="ch-delivery-summary-metrics">
        <div className="ch-delivery-metric">
          <span className="ch-delivery-metric-label">代码改动与合入</span>
          <span className="ch-delivery-metric-value">
            {isCandidateOnly
              ? "已冻结候选 · 暂未合入分支"
              : changedFileCount != null
                ? `改动 ${changedFileCount} 个文件 · 已合入`
                : requiredItems.length > 0
                  ? `${doneItems} / ${requiredItems.length} 项已合入`
                  : "已合入主分支"}
          </span>
        </div>

        <div className="ch-delivery-metric">
          <span className="ch-delivery-metric-label">验收结论</span>
          <span className="ch-delivery-metric-value" style={{ color: "var(--success-fg)" }}>
            {verificationSummary}
          </span>
        </div>

        <div className="ch-delivery-metric">
          <span className="ch-delivery-metric-label">任务费用</span>
          <span className="ch-delivery-metric-value ch-mono">{costText}</span>
        </div>

        <div className="ch-delivery-metric">
          <span className="ch-delivery-metric-label">发布版本</span>
          <span className="ch-delivery-metric-value">
            {releaseId ? (
              <IdChip
                value={releaseId}
                onClick={() => nav.openRelease(releaseId)}
                jumpTitle="查看版本详情"
              />
            ) : stage === "preparing_release" ? (
              "正在打包 Release"
            ) : isCandidateOnly || isMergedCodeOnly ? (
              "未打包（可按需发起）"
            ) : (
              "暂未生成 Release"
            )}
          </span>
        </div>
      </div>

      {pushNotice && (
        <div className="ch-muted" style={{ fontSize: 12 }}>
          {pushNotice}
        </div>
      )}

      {pushError && (
        <ErrorNotice
          code={pushError}
          prefix="推送失败"
          tone="warn"
          action={livePushPending && onRetryPendingPush ? (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={retryBusy}
              onClick={onRetryPendingPush}
            >
              {retryBusy ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}

      {reportId && (
        <details className="ch-disclosure">
          <summary>
            <span>审计详情（完成报告 {shortenId(reportId, 12, 6)}）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack">
            {reportQuery.loading && !report && (
              <span className="ch-muted">正在读取完成报告审计记录…</span>
            )}
            {reportQuery.error && <ErrorNotice code={reportQuery.error} prefix="读取完成报告失败" />}
            {report && (
              <>
                <KeyValueGrid
                  items={[
                    { label: "完成报告 ID", value: <IdChip value={report.report_id} /> },
                    { label: "提交时间", value: <TimeText value={report.committed_at_utc} /> },
                    { label: "提交业务版本", value: `v${report.committed_version}` },
                    { label: "提交控制修订", value: `r${report.committed_control_revision}` },
                    { label: "输入有效性修订", value: `r${report.basis.input_validity_revision}` },
                    { label: "最终候选", value: <IdChip value={report.basis.final_candidate_ref.object_id} /> },
                    { label: "已合入源码提交", value: <IdChip value={report.basis.integrated_source_ref.revision} /> },
                    { label: "需求引用", value: <IdChip value={report.basis.requirement_ref.object_id} /> },
                    { label: "验收资产引用", value: <IdChip value={report.basis.acceptance_assets_ref.object_id} /> },
                    { label: "输入集引用", value: <IdChip value={report.basis.input_set_ref.object_id} /> },
                  ]}
                />

                <div className="ch-section">
                  <div className="ch-section-head">
                    <span className="ch-field-label">人工测试核查记录</span>
                    <StatusBadge
                      value={report.basis.human_test.conclusion ?? (report.basis.human_test.is_completion_gate ? "unknown" : "skipped")}
                      label={report.basis.human_test.conclusion ? undefined : report.basis.human_test.is_completion_gate ? "待确认" : "未要求人测"}
                    />
                  </div>
                  <KeyValueGrid
                    items={[
                      { label: "策略要求人工测试", value: report.basis.human_test.is_completion_gate ? "是" : "否" },
                      { label: "允许按策略跳过", value: report.basis.human_test.skip_allowed ? "是" : "否" },
                      { label: "人测会话", value: <IdChip value={report.basis.human_test.session_id} /> },
                      {
                        label: "结论主体",
                        value: report.basis.human_test.concluded_by
                          ? <IdChip value={report.basis.human_test.concluded_by.subject_id} />
                          : "—",
                      },
                      { label: "结论时间", value: <TimeText value={report.basis.human_test.concluded_at_utc} /> },
                      { label: "跳过原因", value: report.basis.human_test.skip_reason ?? "—" },
                    ]}
                  />
                </div>

                {report.basis.required_evidence_refs.length > 0 && (
                  <div className="ch-section">
                    <div className="ch-section-head">
                      <span className="ch-field-label">
                        已覆盖必需检查 ({report.basis.required_check_ids.length}) 与绑定证据 ({report.basis.required_evidence_refs.length})
                      </span>
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                      {report.basis.required_evidence_refs.map((ref, idx) => (
                        <IdChip
                          key={`${ref.object_id}-${idx}`}
                          value={ref.object_id}
                          label={ref.authority ?? ref.kind}
                          onClick={ref.object_id.startsWith("verification-")
                            ? () => nav.openVerification(task.task_id, ref.object_id)
                            : undefined}
                          jumpTitle="在验收报告标签查看此报告"
                        />
                      ))}
                    </div>
                  </div>
                )}

                <JsonDrawer value={report} title="查看完整完成报告 JSON" />
              </>
            )}
          </div>
        </details>
      )}
      <QuickFlowModal
        open={quickFlow !== null}
        kind={quickFlow ?? "test_only"}
        hub={hub}
        nav={nav}
        initialSourceRevisionId={quickSourceRevisionId}
        initialReleaseId={releaseId ?? undefined}
        onClose={() => setQuickFlow(null)}
      />
    </section>
  );
}
