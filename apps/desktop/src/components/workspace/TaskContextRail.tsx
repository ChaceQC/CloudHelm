import { useEffect, useRef, useState } from "react";
import { parseNumberSafe } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import { formatTaskAttentionLabel, TASK_STAGE_LABELS } from "../../lib/status";
import { useUxMode } from "../../lib/uxMode";
import type {
  AgentSessionMetrics,
  HumanTestSession,
  ReworkIssueView,
  Task,
  TaskAgentSessionSummary,
  TaskAgentSummary,
  TaskMergeQueueView,
  TaskSummaryItem,
  VerificationSummaryItem,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  extractSummaryMetrics,
  formatCacheHitRateFromTokens,
  formatContextWindow,
  formatTokenCount,
  mergeMetrics,
  shortBranchName,
} from "../agent-conversation";
import type { DeliveryProgressView } from "../DeliveryProgress";
import {
  createAiFixTaskForValidationFailure,
  describeWorkflowBadges,
  getReleaseCheckOperationId,
  QuickFlowModal,
  resolveTaskSourceRevisionId,
  retryReleaseValidation,
  useRegisterFlowRuntime,
  type QuickFlowKind,
} from "../flow-launcher";
import {
  IconActivity,
  IconAlert,
  IconArrowUpRight,
  IconBot,
  IconCheck,
  IconCheckCircle,
  IconClose,
  IconCode,
  IconEye,
  IconFileCheck,
  IconFolder,
  IconGitBranch,
  IconGitMerge,
  IconPause,
  IconPin,
  IconPlay,
  IconRefresh,
  IconRocket,
  IconShield,
  IconSparkles,
  IconStop,
  IconTrash,
  IconZap,
} from "../Icons";
import { useBackdropGuard, useFocusTrap, useOverlayLayer } from "../ModalShell";
import { ActionButton, ErrorNotice, IdChip, StatusBadge } from "../Primitives";
import { ResizablePane } from "../ResizablePane";
import { ExpertRunInspector } from "./ExpertRunInspector";
import { SessionRelationsCard } from "./SessionRelationsCard";

export interface TaskContextRailProps {
  hub: Hub;
  task: Task;
  summaryItem?: TaskSummaryItem | null;
  agent?: TaskAgentSummary | null;
  activeSession?: TaskAgentSessionSummary | null;
  liveMetrics?: AgentSessionMetrics | null;
  mergeView: TaskMergeQueueView | null;
  reports: readonly VerificationSummaryItem[];
  reworkIssues: readonly ReworkIssueView[];
  humanTests: readonly HumanTestSession[];
  delivery?: DeliveryProgressView | null;
  collapsed: boolean;
  isOverlay: boolean;
  isTopOverlay?: boolean;
  starting: boolean;
  toggling: boolean;
  canOpenDiff: boolean;
  diffDisabledReason?: string;
  takeoverDisabledReason?: string;
  nav: AppNavigation;
  onCloseOverlay: () => void;
  onStartTask: () => void;
  onPauseOrResume: () => void;
  onOpenCancel: () => void;
  onOpenDelete: () => void;
  onOpenDiff: () => void;
  onOpenTakeover: () => void;
  onOpenVerification: (reportId?: string) => void;
  onOpenHumanTest: () => void;
  onOpenCompletionReport: () => void;
  onOpenRework: () => void;
  onRefreshAgent: () => void;
  openSubagentIds?: readonly string[];
  activeSubagentId?: string;
  subagentPaneOpen?: boolean;
  onOpenSubagent?: (sessionId: string) => void;
  onShowSubagentPane?: () => void;
}

type PipelineTone = "done" | "active" | "warn" | "danger" | "pending";
type RailStepKey = "dev" | "candidate" | "verify" | "merge" | "release";

function hasTaskFrozenCandidate(task: Task, mergeView: TaskMergeQueueView | null): boolean {
  const hasSubmittedWorkItem = task.work_items.some(
    w => Boolean(w.submitted_candidate_id) || w.state === "submitted" || w.state === "accepted",
  );
  return (mergeView?.candidates.length ?? 0) > 0 || hasSubmittedWorkItem;
}

function computeDynamicSteps(
  task: Task,
  summaryItem: TaskSummaryItem | null | undefined,
  reports: readonly VerificationSummaryItem[],
  mergeView: TaskMergeQueueView | null,
  delivery?: DeliveryProgressView | null,
): Array<{ key: RailStepKey; label: string; tone: PipelineTone }> {
  const workflow = task.declaration.workflow ?? summaryItem?.workflow ?? delivery?.workflow ?? null;
  const workflowStages = summaryItem?.workflow_stages?.length
    ? summaryItem.workflow_stages
    : delivery?.workflow_stages?.length
      ? delivery.workflow_stages
      : null;

  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const latestReport = reports[0];
  const hasMerged = Boolean(mergeView?.entries.some(e => e.state === "merged")) || task.state === "completed";
  const hasConflict = Boolean(mergeView?.entries.some(e => e.state === "conflict"));
  const hasRelease = Boolean(delivery?.release_id);
  const hasFrozenCandidate = hasTaskFrozenCandidate(task, mergeView);
  const isKeepCandidate = workflow?.after_code === "keep_candidate";
  const isCodeOnlySkipBuild = workflow?.mode === "code_only" && !workflow.run_build && !workflow.run_acceptance;

  // 1. 开发
  let dev: PipelineTone = "active";
  if (
    task.state === "completed"
    || hasFrozenCandidate
    || (!isKeepCandidate && hasMerged)
    || ["verifying", "merging", "completing", "preparing_release", "done"].includes(stage)
  ) {
    dev = "done";
  } else if (task.state === "failed" || task.state === "cancelled") {
    dev = "danger";
  } else if (
    task.state === "paused"
    || task.state === "waiting_input"
    || task.attention?.kind === "human_handoff"
  ) {
    dev = "warn";
  } else if (task.state === "draft" || stage === "awaiting_reply") {
    dev = "pending";
  }

  // 仅保留候选模式：开发 → 候选
  if (isKeepCandidate) {
    let candidateTone: PipelineTone = "pending";
    if (task.state === "completed") {
      candidateTone = "done";
    } else if (task.state === "failed" || task.state === "cancelled") {
      candidateTone = "danger";
    } else if (hasFrozenCandidate || task.attention?.code === "candidate_kept_for_review") {
      candidateTone = "warn";
    }
    return [
      { key: "dev", label: "开发", tone: dev },
      { key: "candidate", label: "候选", tone: candidateTone },
    ];
  }

  // 2. 验收
  let verify: PipelineTone = "pending";
  if (task.state === "completed" || hasMerged || (latestReport?.result === "passed" && latestReport.usable)) {
    verify = "done";
  } else if (latestReport?.result === "failed" || task.attention?.kind === "rework_limit") {
    verify = "danger";
  } else if (task.attention?.kind === "human_test") {
    verify = "warn";
  } else if (stage === "verifying") {
    verify = "active";
  }

  // 3. 合入
  let merge: PipelineTone = "pending";
  if (hasMerged) {
    merge = "done";
  } else if (hasConflict || task.attention?.kind === "merge_conflict") {
    merge = "danger";
  } else if (mergeView?.entries.some(e => e.state === "awaiting_evidence")) {
    merge = "warn";
  } else if (stage === "merging" || stage === "completing" || (mergeView?.entries.length ?? 0) > 0) {
    merge = "active";
  }

  // 只改代码并直接合入模式：开发 → 合入
  if (isCodeOnlySkipBuild) {
    return [
      { key: "dev", label: "开发", tone: dev },
      { key: "merge", label: "合入", tone: merge },
    ];
  }

  // 4. 发布
  let release: PipelineTone = "pending";
  if (hasRelease || (stage === "done" && task.state === "completed" && !task.delivery_id)) {
    release = "done";
  } else if (task.state === "completed" && task.attention) {
    release = delivery?.release_check?.state === "failed" ? "danger" : "warn";
  } else if (stage === "preparing_release") {
    release = "active";
  }

  const includeVerify = workflow
    ? (workflow.run_build || workflow.run_acceptance)
    : (!workflowStages || workflowStages.includes("verify"));
  const includeMerge = workflow
    ? workflow.after_code === "merge"
    : (!workflowStages || workflowStages.includes("merge"));
  const includeRelease = workflow?.release_mode === "manual"
    ? false
    : workflowStages
      ? (workflowStages.includes("release") || workflowStages.includes("deploy") || hasRelease)
      : true;

  const result: Array<{ key: RailStepKey; label: string; tone: PipelineTone }> = [
    { key: "dev", label: "开发", tone: dev },
  ];
  if (includeVerify) result.push({ key: "verify", label: "验收", tone: verify });
  if (includeMerge) result.push({ key: "merge", label: "合入", tone: merge });
  if (includeRelease) result.push({ key: "release", label: "发布", tone: release });
  return result;
}

export function TaskContextRail({
  hub,
  task,
  summaryItem,
  agent,
  activeSession,
  liveMetrics,
  mergeView,
  reports,
  reworkIssues,
  humanTests,
  delivery,
  collapsed,
  isOverlay,
  isTopOverlay = false,
  starting,
  toggling,
  canOpenDiff,
  diffDisabledReason,
  takeoverDisabledReason,
  nav,
  onCloseOverlay,
  onStartTask,
  onPauseOrResume,
  onOpenCancel,
  onOpenDelete,
  onOpenDiff,
  onOpenTakeover,
  onOpenVerification,
  onOpenHumanTest,
  onOpenCompletionReport,
  onOpenRework,
  onRefreshAgent,
  openSubagentIds,
  activeSubagentId,
  subagentPaneOpen = false,
  onOpenSubagent,
  onShowSubagentPane,
}: TaskContextRailProps) {
  const { isExpert } = useUxMode();
  useRegisterFlowRuntime(hub, nav);
  const [quickFlow, setQuickFlow] = useState<QuickFlowKind | null>(null);
  const [recoveryBusy, setRecoveryBusy] = useState<"retry" | "ai_fix" | null>(null);
  const [recoveryError, setRecoveryError] = useState("");
  const [recoveryNotice, setRecoveryNotice] = useState("");
  const railRef = useRef<HTMLElement | null>(null);
  const releaseCheckOpId = getReleaseCheckOperationId(delivery?.release_check);
  const overlayOpen = isOverlay && !collapsed;
  const layerId = useOverlayLayer(overlayOpen, onCloseOverlay);
  useFocusTrap(overlayOpen, railRef, layerId);
  const backdrop = useBackdropGuard(onCloseOverlay, overlayOpen);

  useEffect(() => {
    setRecoveryError("");
    setRecoveryNotice("");
  }, [task.task_id, releaseCheckOpId]);

  if (collapsed) return null;

  const displayTitle = task.title || task.declaration.title;
  const isPinned = Boolean(task.pinned ?? summaryItem?.pinned);
  const isTerminal = task.state === "completed" || task.state === "cancelled";
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const isCompletedWithAttention = task.state === "completed" && Boolean(task.attention);
  const attentionLabel = task.attention ? formatTaskAttentionLabel(task.attention, task.state) : null;
  const stageLabel = task.state === "cancelled"
    ? "已取消"
    : task.state === "failed"
      ? "执行失败"
      : isCompletedWithAttention
        ? "已完成 · 待处理发布"
        : (TASK_STAGE_LABELS[stage] ?? stage);
  const statusBadgeValue = task.state === "cancelled" || task.state === "failed" || task.state === "paused"
    ? task.state
    : isCompletedWithAttention
      ? (task.attention!.kind === "failed" ? "failed" : "blocked")
      : task.state === "completed"
        ? "completed"
        : stage === "awaiting_reply" && !task.attention
          ? "awaiting_reply"
          : task.state;

  const handoffItem = (agent?.work_items ?? []).find(
    item => item.handoff_state && item.handoff_state !== "agent_owned",
  );
  const isHumanControlled = Boolean(
    handoffItem?.handoff_state === "human_owned"
    || handoffItem?.handoff_state === "return_pending"
    || handoffItem?.handoff_state === "handoff_pending"
    || task.input_status === "needs_review",
  );

  // 代码改动统计
  const changedFiles = summaryItem?.changed_files_count ?? 0;
  const linesAdded = summaryItem?.lines_added ?? 0;
  const linesRemoved = summaryItem?.lines_removed ?? 0;
  const hasDiffStats = changedFiles > 0 || linesAdded > 0 || linesRemoved > 0;

  // 分支与合入队列统计
  const sourceBranch = summaryItem?.source_branch
    ? shortBranchName(summaryItem.source_branch)
    : task.declaration.source_ref.revision.slice(0, 7);
  const targetBranch = shortBranchName(task.declaration.target_branch ?? summaryItem?.target_branch ?? "main");
  const mergeEntries = mergeView?.entries ?? [];
  const latestMergeEntry = mergeEntries[0] ?? null;
  const attentionMergeCount = mergeEntries.filter(
    e => e.state === "awaiting_evidence" || e.state === "conflict",
  ).length;
  const hasConflictEntry = mergeEntries.some(e => e.state === "conflict");

  // 动态进度、模式徽章、验收、人测、返工与下一步快捷入口
  const workflow = task.declaration.workflow ?? summaryItem?.workflow ?? delivery?.workflow ?? null;
  const workflowBadges = describeWorkflowBadges(workflow);
  const isCodeOnly = workflow?.mode === "code_only";
  const steps = computeDynamicSteps(task, summaryItem, reports, mergeView, delivery);
  const hasFrozenCandidate = hasTaskFrozenCandidate(task, mergeView);
  const showQuickNext = task.state === "completed" || hasFrozenCandidate;
  const quickSourceRevisionId = resolveTaskSourceRevisionId(task, mergeView, delivery);
  const latestReport = reports[0] ?? null;
  const openRework = reworkIssues.filter(issue => issue.state === "open");
  const blockingReworkCount = openRework.filter(issue => issue.severity === "blocking").length;
  const activeHumanTest = humanTests.find(s =>
    s.state === "preparing" || s.state === "awaiting_human" || s.state === "testing",
  );
  const latestHumanTest = humanTests[0] ?? null;
  const needsHumanTest = task.attention?.kind === "human_test" || Boolean(activeHumanTest);

  // 上下文与用量（汇总持久化 last_metrics/cumulative_usage 与实时流）
  const effectiveMetrics = mergeMetrics(
    extractSummaryMetrics(activeSession) ?? {},
    liveMetrics,
  );
  const formattedCtx = formatContextWindow(effectiveMetrics);
  const ctxPct = formattedCtx.ratioPercent ?? 0;
  const ctxBarClass = formattedCtx.tone === "danger" ? "danger" : formattedCtx.tone === "warn" ? "warn" : "";
  const ctxReading = formattedCtx.text
    || (formattedCtx.ratioPercent != null ? `${formattedCtx.ratioPercent}%` : "暂无读数");
  const tpsText = typeof effectiveMetrics.output_tps === "number" && effectiveMetrics.output_tps > 0
    ? `${effectiveMetrics.output_tps.toFixed(1)} tok/s`
    : "—";
  const usage = effectiveMetrics.session_usage ?? activeSession?.cumulative_usage ?? null;
  const hasUsage = Boolean(usage && usage.request_count > 0);
  const hasKnownUsage = Boolean(usage && usage.known_usage_request_count > 0);
  const cumulativeTotalText = hasUsage && usage
    ? (hasKnownUsage ? formatTokenCount(usage.total_tokens) : "待核对")
    : "—";
  const cumulativeBreakdown = hasUsage && usage
    ? (hasKnownUsage
      ? `入 ${formatTokenCount(usage.input_tokens)} · 出 ${formatTokenCount(usage.output_tokens)}`
      : `${usage.unknown_usage_request_count} 次待核对`)
    : "";
  const cumulativeTooltip = hasUsage && usage
    ? [
        hasKnownUsage ? `总计 ${formatTokenCount(usage.total_tokens)}（入 ${formatTokenCount(usage.input_tokens)} / 出 ${formatTokenCount(usage.output_tokens)}）` : "暂无完整用量",
        `共 ${usage.request_count} 次请求`,
        usage.unknown_usage_request_count > 0 ? `含 ${usage.unknown_usage_request_count} 次待核对` : null,
      ].filter(Boolean).join(" · ")
    : undefined;
  const cumulativeCacheRateText = hasKnownUsage && usage
    ? formatCacheHitRateFromTokens(usage.input_tokens, usage.cached_input_tokens)
    : "—";
  const cumulativeCacheSub = hasKnownUsage && usage
    ? [
        `命中 ${formatTokenCount(usage.cached_input_tokens)}`,
        usage.cache_write_tokens > 0 ? `写 ${formatTokenCount(usage.cache_write_tokens)}` : null,
      ].filter(Boolean).join(" · ")
    : "";

  // 子 Agent 并发计数
  const subagentSessions = (agent?.sessions ?? []).filter(
    s => s.session_kind === "subagent_write" || s.session_kind === "subagent_readonly",
  );
  const subagentTotal = Math.max(summaryItem?.subagent_count ?? 0, subagentSessions.length);
  const activeSubagentCount = Math.max(
    summaryItem?.active_subagent_count ?? 0,
    subagentSessions.filter(s => s.state === "queued" || s.state === "running" || s.state === "waiting_external").length,
  );

  // 预算与费用双色进度条
  const budgetCurrency = agent?.budget.currency ?? task.declaration.budget.currency;
  const budgetLimitStr = agent?.budget.budget_limit ?? task.declaration.budget.amount;
  const budgetCap = parseNumberSafe(budgetLimitStr);
  const knownCalculated = parseNumberSafe(agent?.budget.known_calculated_cost);
  const unknownReserved = parseNumberSafe(agent?.budget.unknown_reserved_cost);
  const effectiveBudgetCost = parseNumberSafe(agent?.budget.effective_budget_cost);
  const confirmedCost = Math.max(knownCalculated, Math.max(0, effectiveBudgetCost - unknownReserved));
  const knownPct = budgetCap > 0 ? Math.min(100, (confirmedCost / budgetCap) * 100) : 0;
  const reservedPct = budgetCap > 0 ? Math.min(100 - knownPct, (unknownReserved / budgetCap) * 100) : 0;
  const remainingText = agent?.budget.remaining_budget ?? task.declaration.budget.amount;

  const canStart = task.state === "draft" && !task.cancellation && hub.can("task.command");
  const canToggle = (task.state === "active" || task.state === "waiting_input" || task.state === "paused")
    && !task.cancellation
    && hub.can("task.command");
  const toggleDisabledReason = hub.whyCannot("task.command")
    ?? (task.state === "paused" && task.input_status !== "valid" ? "请先确认人工交还的改动后再继续" : undefined);
  const canCancel = !isTerminal && !task.cancellation && hub.can("task.cancel");
  const canDelete = hub.can("task.command");

  const handleRetryReleaseValidation = async (opId: string) => {
    if (recoveryBusy) return;
    setRecoveryBusy("retry");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await retryReleaseValidation({
        hub,
        projectId: task.project_id,
        releaseCheckOpId: opId,
        delivery,
      });
      if (res.ok) {
        setRecoveryNotice("已重新发起发布验证");
        onRefreshAgent();
        void hub.refresh(undefined, undefined, { silent: true });
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  const handleAiFixReleaseValidation = async (opId: string) => {
    if (recoveryBusy) return;
    setRecoveryBusy("ai_fix");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await createAiFixTaskForValidationFailure({
        hub,
        projectId: task.project_id,
        taskTitle: displayTitle,
        taskId: task.task_id,
        releaseCheckOpId: opId,
        delivery,
      });
      if (res.ok && res.taskId) {
        nav.openTask(res.taskId);
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  const renderAttentionAction = () => {
    const att = task.attention;
    if (!att) return null;
    if (task.state === "completed") {
      if (releaseCheckOpId) {
        const retryDisabledReason = hub.whyCannot("project.manage");
        const aiFixDisabledReason = hub.whyCannot("task.command");
        return (
          <div className="ch-stack-xs">
            <div className="ch-btn-group">
              <ActionButton
                type="button"
                variant="primary"
                className="ch-btn-xs"
                disabled={Boolean(recoveryBusy) || !hub.can("project.manage")}
                disabledReason={retryDisabledReason}
                onClick={() => { void handleRetryReleaseValidation(releaseCheckOpId); }}
              >
                <IconRefresh size={12} />
                <span>{recoveryBusy === "retry" ? "正在重试…" : "重试发布验证"}</span>
              </ActionButton>
              <ActionButton
                type="button"
                className="ch-btn-xs"
                disabled={Boolean(recoveryBusy) || !hub.can("task.command")}
                disabledReason={aiFixDisabledReason}
                onClick={() => { void handleAiFixReleaseValidation(releaseCheckOpId); }}
              >
                <IconSparkles size={12} />
                <span>{recoveryBusy === "ai_fix" ? "正在创建修复任务…" : "交给 AI 修复"}</span>
              </ActionButton>
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => nav.openOperation({ kind: "release_check", operationId: releaseCheckOpId, autoQuery: true })}
              >
                查看验证失败原因
              </button>
              {task.delivery_id && (
                <button
                  type="button"
                  className="ch-btn ch-btn-xs"
                  onClick={() => nav.openDelivery(task.delivery_id!)}
                >
                  查看交付进度
                </button>
              )}
            </div>
            {recoveryNotice && (
              <div role="status" style={{ fontSize: 12, color: "var(--success-fg)" }}>
                {recoveryNotice}
              </div>
            )}
            {recoveryError && <ErrorNotice code={recoveryError} prefix="操作未完成" />}
          </div>
        );
      }
      if (task.delivery_id) {
        return (
          <button
            type="button"
            className="ch-btn ch-btn-xs ch-btn-primary"
            onClick={() => nav.openDelivery(task.delivery_id!)}
          >
            查看交付进度
          </button>
        );
      }
      return (
        <button
          type="button"
          className="ch-btn ch-btn-xs ch-btn-primary"
          onClick={() => nav.openDeploy(undefined, "releases")}
        >
          前往版本库
        </button>
      );
    }
    if (att.kind === "merge_conflict") {
      return (
        <button
          type="button"
          className="ch-btn ch-btn-xs ch-btn-primary"
          onClick={() => nav.openMergeQueue(undefined, task.task_id)}
        >
          去处理合并冲突
        </button>
      );
    }
    if (att.kind === "human_test") {
      return (
        <button type="button" className="ch-btn ch-btn-xs ch-btn-primary" onClick={onOpenHumanTest}>
          去提交人工测试
        </button>
      );
    }
    if (att.kind === "human_handoff" || att.kind === "input_review") {
      return (
        <button type="button" className="ch-btn ch-btn-xs ch-btn-primary" onClick={onOpenTakeover}>
          打开人工接管
        </button>
      );
    }
    if (att.kind === "paused") {
      return (
        <ActionButton
          size="sm"
          variant="primary"
          disabled={!canToggle || toggling || Boolean(toggleDisabledReason)}
          disabledReason={toggleDisabledReason}
          onClick={onPauseOrResume}
        >
          <IconPlay size={14} />
          <span>继续运行</span>
        </ActionButton>
      );
    }
    if (att.kind === "operation_unknown") {
      return (
        <button type="button" className="ch-btn ch-btn-xs" onClick={() => nav.openOperation()}>
          核对操作状态
        </button>
      );
    }
    if (att.kind === "rework_limit" || att.code.startsWith("verification_") || att.code === "final_build_failed") {
      return (
        <button type="button" className="ch-btn ch-btn-xs ch-btn-primary" onClick={() => onOpenVerification()}>
          查看验收与排查
        </button>
      );
    }
    return null;
  };

  const handleStepClick = (key: RailStepKey) => {
    if (key === "verify") {
      if (needsHumanTest) onOpenHumanTest();
      else onOpenVerification();
    } else if (key === "merge") {
      nav.openMergeQueue(latestMergeEntry?.entry_id, task.task_id);
    } else if (key === "release") {
      if (task.delivery_id) nav.openDelivery(task.delivery_id);
      else nav.openDeploy(undefined, "releases");
    } else if (key === "candidate") {
      if (canOpenDiff) onOpenDiff();
    } else if (canOpenDiff) {
      onOpenDiff();
    }
  };

  const content = (
    <>
      {isOverlay && (
        <div className="ch-ws-rail-overlay-head">
          <strong style={{ fontSize: 13 }}>任务检查器</strong>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            data-modal-close="1"
            aria-label="收起任务检查器"
            onClick={onCloseOverlay}
          >
            <IconClose size={14} />
          </button>
        </div>
      )}

      <div className="ch-ws-rail-scroll">
        {/* 1. 任务状态与控制卡 */}
        <section className="ch-rail-card" aria-label="任务状态与控制">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <IconActivity size={14} />
              <span>状态与控制</span>
            </h2>
            <StatusBadge value={statusBadgeValue} domain="task" label={stageLabel} />
          </div>

          <div className="ch-rail-task-title-row">
            <h3 className="ch-rail-task-title" title={displayTitle}>
              {displayTitle}
            </h3>
            {isPinned && (
              <span className="ch-rail-task-pin" aria-label="已置顶" title="已置顶">
                <IconPin size={14} filled />
              </span>
            )}
          </div>

          {isExpert && (
            <div className="ch-row ch-row-wrap ch-gap-xs">
              <IdChip value={task.task_id} />
              <span className="ch-code-tag">
                v{task.version} · 控制 r{task.control_revision} · 输入 r{task.input_validity_revision}
              </span>
            </div>
          )}

          <div className="ch-btn-group">
            {task.state === "draft" && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!canStart || starting}
                disabledReason={hub.whyCannot("task.command")}
                onClick={onStartTask}
              >
                <IconPlay size={14} />
                <span>{starting ? "启动中…" : "启动"}</span>
              </ActionButton>
            )}

            {(task.state === "active" || task.state === "waiting_input" || task.state === "paused") && !task.cancellation && (
              <ActionButton
                size="sm"
                variant={task.state === "paused" ? "primary" : "default"}
                disabled={!canToggle || toggling || Boolean(toggleDisabledReason)}
                disabledReason={toggleDisabledReason}
                onClick={onPauseOrResume}
              >
                {task.state === "paused" ? <IconPlay size={14} /> : <IconPause size={14} />}
                <span>{toggling ? "处理中…" : task.state === "paused" ? "继续" : "暂停"}</span>
              </ActionButton>
            )}

            {!isTerminal && !task.cancellation && (
              <ActionButton
                size="sm"
                disabled={!canCancel}
                disabledReason={hub.whyCannot("task.cancel")}
                onClick={onOpenCancel}
              >
                <IconStop size={14} />
                <span>取消</span>
              </ActionButton>
            )}

            {(task.state === "completed" || task.completion_report_id) && (
              <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={onOpenCompletionReport}>
                <IconCheckCircle size={14} />
                <span>完成报告</span>
              </button>
            )}

            <ActionButton
              size="sm"
              variant="ghost"
              disabled={!canDelete}
              disabledReason={hub.whyCannot("task.command")}
              title="删除任务"
              onClick={onOpenDelete}
            >
              <IconTrash size={14} />
              <span>删除</span>
            </ActionButton>
          </div>

          {task.attention && (
            <div
              className={`ch-rail-attention${
                task.attention.kind === "failed" || task.attention.kind === "merge_conflict" ? " danger" : ""
              }`}
              role={task.attention.kind === "failed" ? "alert" : "status"}
            >
              <div className="ch-rail-attention-title">
                <IconAlert size={14} />
                <span>{attentionLabel ?? "需要处理"}</span>
              </div>
              <span>{task.attention.summary}</span>
              {task.attention.next_action && (
                <span style={{ opacity: 0.9 }}>建议：{task.attention.next_action}</span>
              )}
              {isExpert && <span className="ch-code-tag">{task.attention.code}</span>}
              {renderAttentionAction() && (
                <div style={{ marginTop: 2 }}>{renderAttentionAction()}</div>
              )}
            </div>
          )}
        </section>

        {/* 1.5 会话关系分组列表（仅存在子 Agent 时渲染） */}
        <SessionRelationsCard
          taskId={task.task_id}
          sessions={agent?.sessions ?? []}
          openSubagentIds={openSubagentIds}
          activeSubagentId={activeSubagentId}
          subagentPaneOpen={subagentPaneOpen}
          onOpenSubagent={sessionId => onOpenSubagent?.(sessionId)}
          onShowSubagentPane={onShowSubagentPane}
        />

        {/* 2. 代码改动与工作区卡 */}
        <section className="ch-rail-card" aria-label="代码改动与工作区">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <IconCode size={14} />
              <span>代码改动与工作区</span>
            </h2>
            {handoffItem?.handoff_state && handoffItem.handoff_state !== "agent_owned" && (
              <StatusBadge value={handoffItem.handoff_state} />
            )}
          </div>

          {hasDiffStats ? (
            <div className="ch-rail-diff-nums">
              <span className="ch-rail-diff-files">{changedFiles} 个文件</span>
              <span className="ch-rail-diff-lines">
                <span className="ch-ws-diff-add">+{linesAdded}</span>
                <span className="ch-ws-diff-del">-{linesRemoved}</span>
              </span>
            </div>
          ) : (
            <span className="ch-muted" style={{ fontSize: 12 }}>当前工作区尚未产生代码改动。</span>
          )}

          {isHumanControlled && (
            <div className="ch-rail-attention" role="status">
              <div className="ch-rail-attention-title">
                <IconFolder size={14} />
                <span>
                  {handoffItem?.handoff_state === "human_owned"
                    ? "工作区正由人工编辑中"
                    : handoffItem?.handoff_state === "return_pending"
                      ? "正在交还工作区给 Agent"
                      : "人工改动待确认输入"}
                </span>
              </div>
              <span>请点击下方「人工接管」完成交还或确认改动。</span>
            </div>
          )}

          <div className="ch-rail-btn-pair">
            <ActionButton
              size="sm"
              disabled={!canOpenDiff}
              disabledReason={diffDisabledReason}
              onClick={onOpenDiff}
            >
              <IconCode size={14} />
              <span>查看全部 Diff</span>
            </ActionButton>
            <ActionButton
              size="sm"
              variant={isHumanControlled ? "primary" : "default"}
              disabled={Boolean(takeoverDisabledReason)}
              disabledReason={takeoverDisabledReason}
              onClick={onOpenTakeover}
            >
              <IconFolder size={14} />
              <span>{isHumanControlled ? "交还 / 确认" : "人工接管"}</span>
            </ActionButton>
          </div>
        </section>

        {/* 3. 分支与合入卡 */}
        <section className="ch-rail-card" aria-label="分支与合入">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <IconGitBranch size={14} />
              <span>分支与合入</span>
            </h2>
            {latestMergeEntry ? (
              <StatusBadge value={latestMergeEntry.state} domain="review" />
            ) : (
              <span className="ch-muted" style={{ fontSize: 12 }}>未入队</span>
            )}
          </div>

          <div className="ch-rail-branch-row" title={`${sourceBranch} → ${targetBranch}`}>
            <span className="ch-rail-branch-name">{sourceBranch}</span>
            <span className="ch-rail-branch-arrow" aria-hidden="true">→</span>
            <span className="ch-rail-branch-name" style={{ fontWeight: 600 }}>{targetBranch}</span>
          </div>

          <button
            type="button"
            className={`ch-btn ch-btn-sm${attentionMergeCount > 0 ? " ch-btn-primary" : ""}`}
            style={{ width: "100%", justifyContent: "space-between" }}
            onClick={() => nav.openMergeQueue(latestMergeEntry?.entry_id, task.task_id)}
          >
            <span className="ch-inline-row ch-gap-xs">
              <IconGitMerge size={14} />
              <span>{hasConflictEntry ? "处理合并冲突" : "查看合并队列"}</span>
            </span>
            <span className="ch-inline-row ch-gap-xs">
              {attentionMergeCount > 0 && (
                <span className={`ch-nav-badge ${hasConflictEntry ? "danger" : "warn"}`}>
                  {attentionMergeCount}
                </span>
              )}
              <IconArrowUpRight size={14} />
            </span>
          </button>
        </section>

        {/* 4. 交付、验收与人测进度卡 */}
        <section className="ch-rail-card" aria-label="交付、验收与人测进度">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <IconRocket size={14} />
              <span>交付与验收进度</span>
            </h2>
            {workflowBadges.length > 0 && (
              <span className="ch-row ch-gap-xs">
                {workflowBadges.map(badge => (
                  <span key={badge} className="ch-flow-badge">{badge}</span>
                ))}
              </span>
            )}
          </div>

          <div
            className="ch-rail-pipeline"
            style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }}
            role="list"
            aria-label={steps.length === 4 ? "四阶段进度" : "任务阶段进度"}
          >
            {steps.map((step, idx) => (
              <button
                key={step.key}
                type="button"
                role="listitem"
                className={`ch-rail-step ${step.tone}`}
                onClick={() => handleStepClick(step.key)}
              >
                <span className="ch-rail-step-badge" aria-hidden="true">
                  {step.tone === "done" ? <IconCheck size={14} /> : idx + 1}
                </span>
                <span>{step.label}</span>
              </button>
            ))}
          </div>

          <div className="ch-rail-link-list">
            {(!isCodeOnly || reports.length > 0) && (
              <button
                type="button"
                className="ch-rail-link-row"
                onClick={() => onOpenVerification(latestReport?.report_id)}
              >
                <span className="ch-rail-link-left">
                  <IconFileCheck size={14} />
                  <span>正式验收报告</span>
                </span>
                <span className="ch-rail-link-right">
                  {latestReport ? (
                    <span style={{ color: latestReport.result === "passed" ? "var(--success-fg)" : "var(--danger-fg)" }}>
                      {latestReport.passed_count} 通过 / {latestReport.failed_count} 失败
                    </span>
                  ) : (
                    <span>暂无报告</span>
                  )}
                </span>
              </button>
            )}

            {(!isCodeOnly || needsHumanTest || humanTests.length > 0) && (
              <button
                type="button"
                className={`ch-rail-link-row${needsHumanTest ? " highlight" : ""}`}
                onClick={onOpenHumanTest}
              >
                <span className="ch-rail-link-left">
                  <IconEye size={14} />
                  <span>人工测试</span>
                </span>
                <span className="ch-rail-link-right">
                  {needsHumanTest ? (
                    <span>开始人测 / 预览</span>
                  ) : latestHumanTest?.conclusion ? (
                    <span>
                      {latestHumanTest.conclusion.conclusion === "passed"
                        ? "已通过"
                        : latestHumanTest.conclusion.conclusion === "skipped"
                          ? "已跳过"
                          : "需修改"}
                    </span>
                  ) : (
                    <span>{humanTests.length > 0 ? `${humanTests.length} 轮` : "未启动"}</span>
                  )}
                </span>
              </button>
            )}

            <button
              type="button"
              className="ch-rail-link-row"
              onClick={onOpenRework}
            >
              <span className="ch-rail-link-left">
                <IconShield size={14} />
                <span>返工与审查问题</span>
              </span>
              <span className="ch-rail-link-right">
                {openRework.length > 0 ? (
                  <span className={`ch-nav-badge ${blockingReworkCount > 0 ? "danger" : "warn"}`}>
                    {openRework.length} 待修
                  </span>
                ) : (
                  <span>无待修</span>
                )}
              </span>
            </button>

            {task.delivery_id && (
              <button
                type="button"
                className="ch-rail-link-row"
                onClick={() => nav.openDelivery(task.delivery_id!)}
              >
                <span className="ch-rail-link-left">
                  <IconRocket size={14} />
                  <span>关联交付进度</span>
                </span>
                <span className="ch-rail-link-right">
                  <span>{delivery?.release_id ? "已生成 Release" : "查看详情"}</span>
                  <IconArrowUpRight size={14} />
                </span>
              </button>
            )}
          </div>

          {showQuickNext && (
            <div className="ch-rail-quick-next">
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => setQuickFlow("test_only")}
              >
                <IconFileCheck size={12} />
                <span>拿当前代码去测试</span>
              </button>
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => setQuickFlow("release_only")}
              >
                <IconRocket size={12} />
                <span>拿当前代码去发布</span>
              </button>
            </div>
          )}
        </section>

        {/* 5. 上下文与用量卡 */}
        <section className="ch-rail-card" aria-label="上下文与用量">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <IconZap size={14} />
              <span>上下文与用量</span>
            </h2>
            <span className="ch-mono" style={{ fontSize: 11, color: "var(--text-secondary)", whiteSpace: "nowrap" }}>
              {ctxReading}
            </span>
          </div>

          <div
            className="ch-ctx-track"
            role="progressbar"
            aria-label="当前会话上下文占用比例"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={ctxPct}
          >
            <div
              className={`ch-ctx-fill ${ctxBarClass}`.trim()}
              style={{ width: `${Math.min(100, Math.max(0, ctxPct))}%` }}
            />
          </div>

          <div className="ch-rail-metric-grid">
            <div className="ch-rail-metric-box" title={cumulativeTooltip}>
              <span className="ch-rail-metric-label">会话累计消耗</span>
              <span className="ch-rail-metric-value">{cumulativeTotalText}</span>
              {cumulativeBreakdown && (
                <span className="ch-rail-metric-sub">{cumulativeBreakdown}</span>
              )}
            </div>
            <div className="ch-rail-metric-box" title={cumulativeCacheSub || undefined}>
              <span className="ch-rail-metric-label">累计缓存命中</span>
              <span className="ch-rail-metric-value">{cumulativeCacheRateText}</span>
              {cumulativeCacheSub && (
                <span className="ch-rail-metric-sub">{cumulativeCacheSub}</span>
              )}
            </div>
            <div className="ch-rail-metric-box">
              <span className="ch-rail-metric-label">最新生成速度</span>
              <span className="ch-rail-metric-value">
                {effectiveMetrics.live === true && (
                  <span className="ch-ws-dot active pulse" style={{ width: 6, height: 6 }} aria-hidden="true" />
                )}
                <span>{tpsText}</span>
              </span>
            </div>
            <div className="ch-rail-metric-box">
              <span className="ch-rail-metric-label">并发子 Agent</span>
              <span className="ch-rail-metric-value">
                {activeSubagentCount > 0 && (
                  <span className="ch-ws-dot subagent pulse" style={{ width: 6, height: 6 }} aria-hidden="true" />
                )}
                <IconBot size={13} />
                <span>{activeSubagentCount} / {subagentTotal}</span>
              </span>
            </div>
          </div>
        </section>

        {/* 6. 预算与费用卡 */}
        <section className="ch-rail-card" aria-label="预算与费用">
          <div className="ch-rail-card-head">
            <h2 className="ch-rail-card-title">
              <span>预算与费用</span>
            </h2>
            <span className="ch-mono" style={{ fontSize: 12, color: "var(--text-secondary)" }}>
              剩 {remainingText} / {budgetLimitStr} {budgetCurrency}
            </span>
          </div>

          <div
            className="ch-budget-dual-track"
            role="progressbar"
            aria-label="预算使用占比"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(knownPct + reservedPct)}
          >
            <div className="ch-budget-dual-known" style={{ width: `${knownPct}%` }} />
            <div className="ch-budget-dual-reserved" style={{ width: `${reservedPct}%` }} />
          </div>

          <div className="ch-budget-rows">
            <div className="ch-budget-row">
              <span className="ch-budget-row-label">
                <span className="ch-budget-swatch known" aria-hidden="true" />
                <span>计算费用</span>
              </span>
              <span className="ch-mono">
                {agent?.budget.known_calculated_cost != null
                  ? `${agent.budget.known_calculated_cost} ${budgetCurrency}`
                  : "待核对"}
              </span>
            </div>

            <div className="ch-budget-row">
              <span className="ch-budget-row-label">
                <span className="ch-budget-swatch reserved" aria-hidden="true" />
                <span>待核对预留</span>
              </span>
              <span className="ch-mono">
                {agent
                  ? `${agent.budget.unknown_reserved_cost} ${budgetCurrency}${
                    agent.budget.unknown_request_count > 0 ? `（${agent.budget.unknown_request_count} 笔）` : ""
                  }`
                  : "0"}
              </span>
            </div>

            <div className="ch-budget-row">
              <span className="ch-budget-row-label">外部账单</span>
              <span className="ch-mono">
                {agent?.budget.known_billed_cost != null
                  ? `${agent.budget.known_billed_cost} ${budgetCurrency}`
                  : "待核对"}
              </span>
            </div>
          </div>
        </section>

        {/* 专家运维区：底层 Run 列表、逐次请求、专员与 Runner 资源 */}
        {isExpert && (
          <ExpertRunInspector
            hub={hub}
            task={task}
            agent={agent}
            activeSessionId={activeSession?.session_id ?? ""}
            nav={nav}
            onRefreshAgent={onRefreshAgent}
          />
        )}
      </div>

      <QuickFlowModal
        open={quickFlow !== null}
        kind={quickFlow ?? "test_only"}
        hub={hub}
        nav={nav}
        initialSourceRevisionId={quickSourceRevisionId}
        onClose={() => setQuickFlow(null)}
      />
    </>
  );

  if (isOverlay) {
    return (
      <>
        <div
          className={`ch-ws-overlay-backdrop${isTopOverlay ? " is-top-overlay" : ""}`}
          aria-hidden="true"
          onMouseDown={backdrop.onMouseDown}
          onMouseUp={backdrop.onMouseUp}
        />
        <aside
          ref={railRef}
          tabIndex={-1}
          className={`ch-ws-rail is-overlay${isTopOverlay ? " is-top-overlay" : ""}`}
          aria-label="任务检查器"
        >
          {content}
        </aside>
      </>
    );
  }

  return (
    <ResizablePane
      as="aside"
      className="ch-ws-rail"
      ariaLabel="任务检查器"
      storageKey="cloudhelm-inspector-width"
      defaultWidth={300}
      minWidth={260}
      maxWidth={380}
      side="left"
    >
      {content}
    </ResizablePane>
  );
}
