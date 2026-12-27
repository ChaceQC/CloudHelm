import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AgentSummary } from "../hub-contract.generated";
import { taskPath } from "../api";
import { workItemName } from "../lib/format";
import type { AppNavigation, TaskDiffIntent, TaskTab } from "../lib/navigation";
import { TASK_ATTENTION_LABELS, TASK_STAGE_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useUxMode } from "../lib/uxMode";
import type {
  GitPushConfigView,
  Json,
  ReleasePage,
  RepositoryListView,
  Task,
  VerificationListView,
} from "../types";
import type { Hub } from "../useHub";
import { AgentRunLiveStream } from "./AgentRunLiveStream";
import { CompletionReportView } from "./CompletionReportView";
import { ConfirmDialog } from "./ConfirmDialog";
import { DeliveryProgress, type DeliveryProgressView } from "./DeliveryProgress";
import { IconAlert, IconArrowUpRight, IconFileCheck, IconPlay } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { ActionButton, Callout, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const shortBranch = (ref?: string | null) => {
  if (!ref) return "main";
  return ref.startsWith("refs/heads/") ? ref.slice("refs/heads/".length) : ref;
};

const PIPELINE_STEPS = [
  { key: "start", num: "1", label: "启动", title: "查看开发与启动状态" },
  { key: "dev", num: "2", label: "开发", title: "前往开发与会话" },
  { key: "verify", num: "3", label: "验收", title: "前往验收与测试" },
  { key: "merge", num: "4", label: "合入完成", title: "前往合入与资源" },
  { key: "release", num: "5", label: "准备发布", title: "前往发布与环境" },
] as const;

type StepState = "done" | "active" | "pending" | "warn";

function computeSteps(task: Task, hasRelease: boolean): StepState[] {
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const activeStep = (() => {
    switch (stage) {
      case "starting":
      case "planning":
        return 0;
      case "developing":
      case "composing":
        return 1;
      case "verifying":
        return 2;
      case "merging":
      case "completing":
        return 3;
      case "preparing_release":
        return 4;
      case "done":
        return 5;
      default: {
        if (task.state === "completed") return 4;
        if (task.attention?.kind === "human_test") return 3;
        if (task.attention?.kind === "merge_conflict" || task.attention?.kind === "rework_limit") return 2;
        if (task.work_items.some(w => w.state === "submitted" || w.state === "accepted")) return 2;
        return 1;
      }
    }
  })();

  return PIPELINE_STEPS.map((step, idx) => {
    if (step.key === "release" && task.delivery_id && stage === "done" && !hasRelease) return "pending";
    if (stage === "done" && task.state === "completed") return "done";
    if (stage === "needs_attention") {
      if (idx < activeStep) return "done";
      if (idx === activeStep) return "warn";
      return "pending";
    }
    if (idx < activeStep) return "done";
    if (idx === activeStep) return "active";
    return "pending";
  });
}

function CollapsibleGoalBox({ goal }: { goal: string }) {
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const boxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setExpanded(false);
  }, [goal]);

  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const measure = () => {
      if (expanded) return;
      const isOver = el.scrollHeight - el.clientHeight > 2;
      setOverflowing(isOver);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [goal, expanded]);

  return (
    <div className="ch-goal-box-wrap">
      <div
        ref={boxRef}
        className={`ch-goal-box ${!expanded ? "ch-goal-box-clamped" : ""}`}
      >
        {goal}
      </div>
      {(overflowing || expanded) && (
        <div className="ch-goal-toggle-row">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-ghost"
            onClick={() => setExpanded(prev => !prev)}
          >
            {expanded ? "收起" : "展开全文"}
          </button>
        </div>
      )}
    </div>
  );
}

export function TaskAutoSummary({
  hub,
  task,
  agent,
  diffIntent,
  nav,
  onSwitchTab,
  onResume,
  onOpenTakeover,
  onOpenDiff,
  canOpenDiff,
}: {
  hub: Hub;
  task: Task;
  agent: AgentSummary | undefined;
  diffIntent?: TaskDiffIntent | null;
  nav: AppNavigation;
  onSwitchTab: (tab: TaskTab) => void;
  onResume: () => void;
  onOpenTakeover?: () => void;
  onOpenDiff?: (workItemId?: string) => void;
  canOpenDiff?: boolean;
}) {
  const { isExpert } = useUxMode();
  const [confirmPushOpen, setConfirmPushOpen] = useState(false);
  const [pushNotice, setPushNotice] = useState("");
  const handledDiffNonce = useRef<number>(0);
  const pushAction = useCommandAction(hub);
  const projectId = hub.project?.project_id ?? "";
  const pushLockKey = projectId ? `git-push:${projectId}` : undefined;
  const livePushPending = pushAction.pendingConflict
    ? hub.pending.find(item => item.idempotency_key === pushAction.pendingConflict!.idempotency_key) ?? null
    : null;

  const pushTargetQuery = useScopedQuery<{
    repositoryId: string | null;
    remoteUrl: string | null;
    sourceBranch: string;
    remoteBranch: string;
    projectRevision?: number;
  }>({
    hub,
    enabled: confirmPushOpen && Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${task.task_id}\0git-push-target`,
    deps: [hub.domainRevs.mergeQueue, hub.domainRevs.project, confirmPushOpen],
    fetcher: async isCurrent => {
      const repos = await hub.query<RepositoryListView>(
        `/api/projects/${encodeURIComponent(projectId)}/repositories`,
        isCurrent,
      ).catch(() => null);
      const targetSourceId = task.declaration.source_ref.object_id;
      const repo = repos?.items.find(item => item.repository_id === targetSourceId || item.source.source_id === targetSourceId)
        ?? repos?.items[0]
        ?? null;
      const cfg = repo
        ? await hub.query<GitPushConfigView>(
            `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(repo.repository_id)}/push-config`,
            isCurrent,
          ).catch(() => null)
        : null;
      const remoteUrl = cfg?.repository_url || repo?.repository_url || null;
      const registeredBranch = shortBranch(repo?.target_branch);
      const sourceBranch = shortBranch(task.declaration.target_branch ?? registeredBranch);
      const remoteBranch = sourceBranch === registeredBranch && cfg?.remote_branch
        ? shortBranch(cfg.remote_branch) : sourceBranch;
      return {
        repositoryId: repo?.repository_id ?? null,
        remoteUrl,
        sourceBranch,
        remoteBranch,
        projectRevision: cfg?.project_revision,
      };
    },
  });
  const pushTargetInfo = pushTargetQuery.data ?? null;
  const pushTargetLoading = pushTargetQuery.loading && !pushTargetInfo;
  const pushingRemote = pushAction.isRunning("push");

  const handleQuickPushRemote = async () => {
    const project = hub.project;
    const repoId = pushTargetInfo?.repositoryId;
    if (!project || !repoId || pushingRemote) return;
    setPushNotice("");
    const expectedProjectRevision = Math.max(project.revision, pushTargetInfo?.projectRevision ?? 0);
    const outcome = await pushAction.run(
      `/api/projects/${encodeURIComponent(project.project_id)}/repositories/${encodeURIComponent(repoId)}/pushes`,
      { expected_project_revision: expectedProjectRevision, delivery_id: task.delivery_id, source_branch: task.declaration.target_branch },
      "POST",
      { actionKey: "push", lockKey: pushLockKey },
    );
    if (outcome.ok) {
      setPushNotice("已提交推送任务，可在「设置 → 代码仓库 → 推送到远端」查看实时状态。");
      setConfirmPushOpen(false);
    }
  };

  const canReadResource = hub.availableActions.includes("resource.read");
  const canRead = canReadResource && hub.availableActions.includes("operation.query");

  const verificationsQuery = useScopedQuery<VerificationListView>({
    hub,
    route: `${taskPath(task.task_id)}/verifications`,
    enabled: canRead && task.state !== "draft",
    resetKey: `${hub.generation ?? ""}\0${task.task_id}`,
    deps: [task.version, hub.domainRevs.tasks],
  });
  const reports = verificationsQuery.data?.items ?? [];

  const deliveryQuery = useScopedQuery<DeliveryProgressView>({
    hub,
    route: task.delivery_id && canRead
      ? `/api/projects/${encodeURIComponent(task.project_id)}/deliveries/${encodeURIComponent(task.delivery_id)}`
      : undefined,
    deps: [task.version, hub.domainRevs.tasks, hub.domainRevs.mergeQueue, hub.domainRevs.deliveries, hub.domainRevs.deployments, hub.domainRevs.incidents],
  });
  const delivery = canRead && deliveryQuery.data?.delivery_id === task.delivery_id ? deliveryQuery.data : undefined;
  const releasesQuery = useScopedQuery<ReleasePage>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/releases?limit=50`,
    enabled: !task.delivery_id && task.state === "completed" && canReadResource,
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0${task.task_id}`,
    deps: [hub.domainRevs.tasks, hub.domainRevs.releases],
  });
  const releaseId = task.delivery_id
    ? delivery?.release_id
    : task.state === "completed" && canReadResource
      ? (releasesQuery.data?.items ?? []).find(rel => rel.task_id === task.task_id)?.object_id
      : null;
  const taskHasRelease = Boolean(releaseId);

  const materializedItems = useMemo(
    () => (agent?.work_items ?? []).filter(item => !!item.materialization_operation_id),
    [agent],
  );

  useEffect(() => {
    setConfirmPushOpen(false);
    setPushNotice("");
    pushAction.clearError();
  }, [task.task_id, pushAction.clearError]);

  useEffect(() => {
    if (!diffIntent || diffIntent.taskId !== task.task_id || !canRead) return;
    if (handledDiffNonce.current === diffIntent.nonce) return;
    const integration = task.work_items.find(item => item.assignment?.key === "integration");
    const targetItem = materializedItems.find(item => item.work_item_id === integration?.work_item_id)
      ?? materializedItems[0];
    if (!targetItem) return;
    handledDiffNonce.current = diffIntent.nonce;
    if (onOpenDiff) {
      onOpenDiff(targetItem.work_item_id);
    } else {
      nav.openDrawer({
        kind: "diff",
        taskId: task.task_id,
        workItemId: targetItem.work_item_id,
        title: `${task.declaration.title} · 代码改动`,
      });
    }
  }, [diffIntent, task.task_id, task.declaration.title, task.work_items, canRead, materializedItems, nav, onOpenDiff]);

  const stepStates = computeSteps(task, taskHasRelease);
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const releaseStatus = (() => {
    if (task.delivery_id && !canRead) return "无权查看交付进度";
    if (task.delivery_id && !delivery) return deliveryQuery.error ? "读取失败" : "正在读取…";
    if (delivery?.release_id) return "已生成 Release";
    if (delivery?.policy.release === "manual" && delivery.current?.kind !== "release_check") return "需手动发布";
    if (delivery?.current?.kind === "git_push") return "等待推送成功";
    if (delivery?.policy.release === "after_push" && task.state !== "completed") return "推送成功后发布";
    if (task.state !== "completed") return "合入后自动打包";
    if (stage === "preparing_release") return "正在打包 Release";
    if (stage === "needs_attention") return "打包待处理";
    return taskHasRelease ? "已打包，可上线" : "未生成 Release";
  })();
  const requiredItems = task.work_items.filter(item => item.required && !item.assignment?.transferred_to);
  const doneItems = requiredItems.filter(item => item.state === "submitted" || item.state === "accepted").length;
  const latestReport = reports[0];
  const cancellation = task.cancellation as Json | null;
  const needsHumanTest = task.attention?.kind === "human_test";

  const activeRun = useMemo(() => {
    if (!agent) return null;
    for (const session of agent.sessions) {
      const live = session.runs.find(r => r.state === "running" || r.state === "queued");
      if (live) return { session, run: live };
    }
    return null;
  }, [agent]);

  const latestSummaries = useMemo(() => {
    if (!agent) return [];
    const lines: { label: string; text: string; createdAt: string }[] = [];
    for (const session of agent.sessions) {
      const run = session.runs[0];
      if (!run?.handoff_summary) continue;
      const work = task.work_items.find(w => w.work_item_id === session.work_item_id);
      const label = session.policy?.role === "coordinator"
        ? "协调拆分"
        : work?.assignment ? workItemName(work.assignment.key) : "开发进展";
      lines.push({ label, text: run.handoff_summary, createdAt: run.created_at });
    }
    return lines.sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt)).slice(0, 3);
  }, [agent, task.work_items]);

  const costText = (() => {
    const cap = `${task.declaration.budget.amount} ${task.declaration.budget.currency}`;
    if (!agent) return `上限 ${cap}`;
    const used = agent.budget.known_calculated_cost ?? "0";
    return `${used} / ${cap}`;
  })();

  const attention = task.attention;
  const isCompletedReleaseAttention = task.state === "completed" && Boolean(attention);
  const isVerificationFailureAttention = Boolean(
    attention
    && task.state !== "completed"
    && (
      attention.code === "final_build_failed"
      || attention.code === "project_descriptor_required"
      || attention.code === "workspace_project_descriptor_invalid"
      || attention.code === "build_dockerfile_missing"
      || attention.code === "build_context_path_invalid"
      || attention.code === "build_dockerfile_path_invalid"
      || attention.code === "service_count_out_of_bounds"
      || attention.code === "undeclared_controlled_variable"
      || attention.code.startsWith("compose_")
      || attention.code.startsWith("verification_")
    ),
  );
  const resumeDisabledReason = hub.whyCannot("task.command")
    ?? (task.state === "paused" && task.input_status !== "valid"
      ? "先确认人工交还的改动，再继续任务" : undefined);

  const openReleaseTarget = () => {
    if (taskHasRelease) nav.openDeploy();
    else nav.openDeploy(undefined, "releases");
  };

  const handleStepClick = (stepKey: (typeof PIPELINE_STEPS)[number]["key"]) => {
    if (stepKey === "start" || stepKey === "dev") {
      onSwitchTab("agent");
    } else if (stepKey === "verify") {
      onSwitchTab(needsHumanTest ? "human_test" : "verification");
    } else if (stepKey === "merge") {
      onSwitchTab("merge_resources");
    } else if (stepKey === "release") {
      if (task.state === "completed") openReleaseTarget();
      else onSwitchTab("merge_resources");
    }
  };

  const attentionTitle = (() => {
    if (!attention) return "";
    if (isCompletedReleaseAttention) return "代码任务已完成，当前卡在发布验证阶段";
    if (isVerificationFailureAttention) return "构建或自动验收未通过";
    return TASK_ATTENTION_LABELS[attention.kind] ?? "需要处理";
  })();

  const renderAttentionAction = () => {
    if (!attention) return null;
    if (isCompletedReleaseAttention) {
      return (
        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            onClick={() => nav.openDeploy(undefined, "releases")}
          >
            前往版本库重新验证并打包
          </button>
          {delivery?.release_check?.object_id && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openOperation({
                kind: "release_check",
                operationId: delivery.release_check!.object_id!,
                autoQuery: true,
              })}
            >
              查看发布验证记录
            </button>
          )}
          {attention.kind === "operation_unknown" && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openOperation()}>
              核对操作状态
            </button>
          )}
        </div>
      );
    }
    if (isVerificationFailureAttention) {
      return (
        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            onClick={() => onSwitchTab("verification")}
          >
            前往验收与测试排查
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => nav.openMergeQueue(undefined, task.task_id)}
          >
            前往合并队列
          </button>
        </div>
      );
    }
    switch (attention.kind) {
      case "paused":
        return (
          <div className="ch-btn-group">
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!!resumeDisabledReason}
              disabledReason={resumeDisabledReason}
              onClick={onResume}
            >
              <IconPlay size={11} />
              <span>继续推进</span>
            </ActionButton>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("agent")}>
              开发与会话
            </button>
          </div>
        );
      case "human_test":
        return (
          <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onSwitchTab("human_test")}>
            前往人工测试
          </button>
        );
      case "human_handoff":
        return (
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            onClick={() => (onOpenTakeover ? onOpenTakeover() : onSwitchTab("agent"))}
          >
            打开人工接管
          </button>
        );
      case "human_decision":
        return (
          <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onSwitchTab("agent")}>
            {attention.code === "interface_proposal_escalated" ? "前往处理接口提案" : "前往开发与会话确认"}
          </button>
        );
      case "merge_conflict":
        return (
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            onClick={() => nav.openMergeQueue(undefined, task.task_id)}
          >
            前往合并队列
          </button>
        );
      case "operation_unknown":
        return (
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openOperation()}>
            核对操作状态
          </button>
        );
      case "budget_exhausted":
        return (
          <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onSwitchTab("agent")}>
            查看费用与会话
          </button>
        );
      default:
        return (
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("agent")}>
            前往开发与会话处理
          </button>
        );
    }
  };

  const retryPendingPush = () => {
    if (!livePushPending) return;
    void hub.retry(livePushPending).then(outcome => {
      if (outcome.ok) pushAction.clearError();
      else if (outcome.error) pushAction.setError(outcome.error);
    });
  };

  const showCompletionCard = task.state === "completed" || Boolean(task.completion_report_id);

  return (
    <>
      <section className="ch-auto-progress-bar" aria-label="任务进度">
        <div className="ch-workflow-steps">
          {PIPELINE_STEPS.map((step, idx) => (
            <span key={step.key} className="ch-inline-row ch-gap-xs">
              <button
                type="button"
                className={`ch-step-pill ch-step-pill-btn ${stepStates[idx]}`}
                title={step.title}
                onClick={() => handleStepClick(step.key)}
              >
                <span className="ch-step-pill-num">{step.num}</span>
                <span>{step.label}</span>
              </button>
              {idx < PIPELINE_STEPS.length - 1 && <span className="ch-step-sep" aria-hidden="true">→</span>}
            </span>
          ))}
        </div>
        <span className="ch-muted">
          当前：<strong>{task.delivery_id && task.state === "completed" ? (isCompletedReleaseAttention ? "开发已完成 · 发布验证待处理" : "开发已完成") : TASK_STAGE_LABELS[stage] ?? stage}</strong>
        </span>
      </section>

      {cancellation && (
        <Callout tone="warn" title="正在取消任务，等待后台操作停止">
          <KeyValueGrid
            items={[
              { label: "取消原因", value: String(cancellation.cancel_reason ?? "—") },
              { label: "提交时间", value: <TimeText value={cancellation.cancel_requested_at as string | undefined} /> },
            ]}
          />
        </Callout>
      )}

      {attention && (
        <Callout
          tone={attention.kind === "failed" || (isCompletedReleaseAttention && delivery?.release_check?.state === "failed") ? "danger" : "warn"}
          title={attentionTitle}
          action={renderAttentionAction()}
        >
          <div className="ch-stack-xs">
            <div className="ch-row ch-row-wrap">
              <span>{attention.summary}</span>
              {isExpert && <span className="ch-code-tag">{attention.code}</span>}
            </div>
            <div className="ch-secondary">下一步：{attention.next_action}</div>
          </div>
        </Callout>
      )}

      {diffIntent?.taskId === task.task_id && agent && materializedItems.length === 0 && (
        <Callout tone="warn">这个任务还没有可查看改动的工作区。</Callout>
      )}

      <CollapsibleGoalBox goal={task.declaration.goal} />

      {task.declaration.target_branch && (
        <KeyValueGrid items={[
          { label: "开发起点", value: <code title={task.declaration.source_ref.revision}>{task.declaration.source_ref.revision.slice(0, 12)}</code> },
          { label: "源码目录", value: task.declaration.source_prefix || "根目录" },
          { label: "合入分支", value: shortBranch(task.declaration.target_branch) },
        ]} />
      )}

      <div className="ch-stat-strip">
        <button
          type="button"
          className="ch-stat-tile ch-stat-tile-btn"
          title="前往开发与会话查看预算详情"
          onClick={() => onSwitchTab("agent")}
        >
          <span className="ch-stat-tile-head">
            <span className="ch-stat-label">费用 / 预算</span>
            <IconArrowUpRight size={12} className="ch-stat-tile-arrow" />
          </span>
          <span className="ch-stat-value ch-mono">{costText}</span>
        </button>

        <button
          type="button"
          className="ch-stat-tile ch-stat-tile-btn"
          title="前往开发与会话查看进度"
          onClick={() => onSwitchTab("agent")}
        >
          <span className="ch-stat-tile-head">
            <span className="ch-stat-label">开发进度</span>
            <IconArrowUpRight size={12} className="ch-stat-tile-arrow" />
          </span>
          <span className="ch-stat-value">
            {requiredItems.length > 0 ? `${doneItems} / ${requiredItems.length} 项已完成` : "初始化中"}
          </span>
        </button>

        <button
          type="button"
          className="ch-stat-tile ch-stat-tile-btn"
          title="前往验收与测试查看报告"
          onClick={() => onSwitchTab(needsHumanTest ? "human_test" : "verification")}
        >
          <span className="ch-stat-tile-head">
            <span className="ch-stat-label">正式验收</span>
            <IconArrowUpRight size={12} className="ch-stat-tile-arrow" />
          </span>
          <span className="ch-stat-value">
            {latestReport ? (
              latestReport.result === "passed"
                ? <span style={{ color: "var(--success-fg)" }}>通过 {latestReport.passed_count} 项</span>
                : <span style={{ color: "var(--danger-fg)" }}>未通过 {latestReport.failed_count} 项</span>
            ) : "等待验收"}
          </span>
        </button>

        <button
          type="button"
          className="ch-stat-tile ch-stat-tile-btn"
          title={task.state === "completed" ? (taskHasRelease ? "前往发布与环境" : "前往版本库查看并打包版本") : "前往合入与资源"}
          onClick={() => (task.state === "completed" ? openReleaseTarget() : onSwitchTab("merge_resources"))}
        >
          <span className="ch-stat-tile-head">
            <span className="ch-stat-label">发布准备</span>
            <IconArrowUpRight size={12} className="ch-stat-tile-arrow" />
          </span>
          <span className="ch-stat-value">{releaseStatus}</span>
        </button>
      </div>

      {task.delivery_id && canRead && (deliveryQuery.error || deliveryQuery.refreshError) && (
        <ErrorNotice
          code={deliveryQuery.error || deliveryQuery.refreshError}
          prefix={delivery ? "交付进度刷新失败，仍显示上次结果" : "读取交付进度失败"}
          tone={delivery ? "warn" : "danger"}
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={deliveryQuery.reload}>重试</button>}
        />
      )}
      {delivery && <DeliveryProgress hub={hub} delivery={delivery} nav={nav} onRefresh={deliveryQuery.reload} />}

      {showCompletionCard && (
        <CompletionReportView
          hub={hub}
          task={task}
          agent={agent}
          latestReport={latestReport}
          taskHasRelease={taskHasRelease}
          releaseId={releaseId}
          canPushRemote={hub.can("project.manage", pushLockKey)}
          pushingRemote={pushingRemote}
          pushNotice={pushNotice}
          pushError={!confirmPushOpen ? pushAction.error : undefined}
          livePushPending={livePushPending}
          onOpenPushConfirm={() => {
            pushAction.clearError();
            setConfirmPushOpen(true);
          }}
          onRetryPendingPush={retryPendingPush}
          onOpenDiff={onOpenDiff ? () => onOpenDiff() : undefined}
          canOpenDiff={canOpenDiff}
          nav={nav}
        />
      )}

      {activeRun && (
        <section className="ch-card">
          <div className="ch-section-head">
            <div className="ch-row">
              <h3 className="ch-section-title">实时输出</h3>
              <StatusBadge value={activeRun.run.state} domain="run" label={activeRun.run.state === "running" ? "运行中" : "排队中"} />
            </div>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("agent")}>
              切到开发与会话
            </button>
          </div>
          <AgentRunLiveStream
            generation={hub.generation}
            taskId={task.task_id}
            runId={activeRun.run.run_id}
            runState={activeRun.run.state}
            nav={nav}
            onTerminal={() => { void hub.refresh(); }}
          />
        </section>
      )}

      {latestSummaries.length > 0 && (
        <section className="ch-card">
          <div className="ch-section-head">
            <h3 className="ch-section-title">最新进展</h3>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("agent")}>
              全部会话
            </button>
          </div>
          <div className="ch-stack-sm">
            {latestSummaries.map((entry, idx) => (
              <div className="ch-card-subtle" key={`${entry.label}-${idx}`}>
                <div className="ch-row-between">
                  <strong>{entry.label}</strong>
                  <TimeText value={entry.createdAt} />
                </div>
                <MarkdownView content={entry.text} />
              </div>
            ))}
          </div>
        </section>
      )}

      {latestReport && !showCompletionCard && (
        <section className="ch-card">
          <div className="ch-section-head">
            <div className="ch-row">
              <IconFileCheck size={15} />
              <h3 className="ch-section-title">最近一次正式验收</h3>
              <StatusBadge
                value={latestReport.result}
                label={latestReport.result === "passed" ? `通过 ${latestReport.passed_count} 项` : `失败 ${latestReport.failed_count} 项`}
              />
            </div>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("verification")}>
              前往验收与测试
            </button>
          </div>
          <div className="ch-inbox-meta-row">
            <span>验收时间 <TimeText value={latestReport.observed_at} /></span>
            <span>状态：{latestReport.usable ? "有效" : "待更新"}</span>
            {reports.length > 1 && <span>共 {reports.length} 份报告</span>}
          </div>
        </section>
      )}

      {!attention && task.blockers.length > 0 && task.state !== "completed" && (
        <div className="ch-muted ch-row-between">
          <span className="ch-inline-row ch-gap-xs">
            <IconAlert size={13} />
            <span>还有 {task.blockers.length} 项待满足条件</span>
          </span>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSwitchTab("merge_resources")}>
            查看合入与资源
          </button>
        </div>
      )}

      <ConfirmDialog
        open={confirmPushOpen}
        title="确认推送到远端仓库？"
        confirmLabel="确认推送"
        danger
        busy={pushingRemote}
        confirmDisabled={pushTargetLoading || !pushTargetInfo?.repositoryId}
        confirmDisabledReason={pushTargetLoading ? "正在读取远端仓库与分支配置" : "当前项目尚未登记代码仓库"}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              {task.delivery_id ? "将推送本次交付的合入提交。" : "将推送目标分支的最新提交。"}请核对分支和远端地址。
            </p>
            {pushTargetLoading ? (
              <p className="ch-muted" style={{ margin: 0 }}>正在读取项目远端地址与目标分支…</p>
            ) : (
              <KeyValueGrid
                items={[
                  {
                    label: "目标分支",
                    value: pushTargetInfo
                      ? (
                        pushTargetInfo.sourceBranch === pushTargetInfo.remoteBranch
                          ? <span className="ch-code-inline">{pushTargetInfo.remoteBranch}</span>
                          : (
                            <span className="ch-code-inline">
                              {pushTargetInfo.sourceBranch} → {pushTargetInfo.remoteBranch}
                            </span>
                          )
                      )
                      : shortBranch(task.declaration.target_branch),
                  },
                  {
                    label: "远端地址",
                    value: pushTargetInfo?.remoteUrl
                      ? <span className="ch-mono" style={{ wordBreak: "break-all" }}>{pushTargetInfo.remoteUrl}</span>
                      : "未配置（请先在「设置 → 代码仓库」填写远端地址与写入凭据）",
                  },
                ]}
              />
            )}
            {pushAction.error && (
              <ErrorNotice
                code={pushAction.error}
                prefix="推送失败"
                action={livePushPending ? (
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    disabled={hub.isBusy(`retry:${livePushPending.idempotency_key}`)}
                    onClick={retryPendingPush}
                  >
                    {hub.isBusy(`retry:${livePushPending.idempotency_key}`) ? "核对中…" : "核对结果"}
                  </button>
                ) : undefined}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!pushingRemote) {
            pushAction.clearError();
            setConfirmPushOpen(false);
          }
        }}
        onConfirm={() => void handleQuickPushRemote()}
      />
    </>
  );
}
