import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "./agent-contract.generated";
import { AgentRunDetailView, AgentWaitCard, AgentWorkItemCard } from "./AgentFacts";
import { AgentSessionModal } from "./AgentSessionModal";
import { codeOf, sessionChanged, taskPath } from "./api";
import { AgentRunLiveStream } from "./components/AgentRunLiveStream";
import { AgentSpecialistAndRework } from "./components/AgentSpecialistAndRework";
import { CompositionPanel } from "./components/CompositionPanel";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { DiffViewer } from "./components/DiffViewer";
import {
  IconChevronDown, IconChevronRight, IconClose, IconCode, IconCpu,
  IconEye, IconFolder, IconPlay, IconPlus, IconRefresh, IconSliders, IconTrash,
} from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, SegmentedControl, StatusBadge, TimeText } from "./components/Primitives";
import { RequirementRevision } from "./components/RequirementRevision";
import { WorkItemProgress } from "./components/WorkItemProgress";
import { WorkPlanPanel } from "./components/WorkPlanPanel";
import { AgentMessages } from "./components/AgentMessages";
import { WorkspaceControlDrawer } from "./components/WorkspaceControlDrawer";
import { parseNumberSafe } from "./lib/format";
import { reasoningEffortLabel, serviceTierLabel } from "./lib/modelOptions";
import { buildOperationJump, type AppNavigation } from "./lib/navigation";
import { explainCode, ROLE_LABELS, statusInfo } from "./lib/status";
import type { AgentDiff, Task } from "./types";
import type { Hub } from "./useHub";

type QueryScope = {
  generation: Hub["generation"];
  projectId: string | null;
  permissionRevision: number | null;
  taskId: string;
};
type QueryResult<T> = { scope: QueryScope; route: string; loading: boolean; value?: T; error?: string };

function RunProgress({ run }: { run: AgentRunDetail }) {
  const results = run.tool_timeline.filter(event => event.kind === "return");
  const check = results.find(event => [
    "workspace.check", "workspace.run_test", "workspace.run_lint", "workspace.http_probe",
  ].includes(event.tool_name));
  const candidate = results.find(event => event.tool_name === "workspace.submit_candidate"
    || event.operation_id?.startsWith("workspace-candidate-"));
  const build = results.find(event => event.tool_name.startsWith("build.") || event.operation_id?.startsWith("build-operation-"));
  const verification = results.find(event => ["verification.finalize", "verification.result"].includes(event.tool_name));
  const labels: Record<string, string> = {
    check_passed: "通过", operation_succeeded: "已完成", operation_failed: "失败",
    operation_accepted: "已提交，待确认", operation_running: "进行中", operation_result_registered: "已登记回执",
    tool_result_unknown: "待核对", tool_request_rejected: "请求被拒绝", tool_result_recorded: "已记录",
    verification_passed: "通过", verification_failed: "未通过", verification_unusable: "报告暂不可用",
  };
  const outcome = (summary?: string | null) => summary
    ? labels[summary] ?? explainCode(summary).title
    : run.truncated ? "可见记录中未找到" : "本轮无结果";
  const stages = [
    ["AI 本轮", run.reason_code === "agent_workspace_preparing" ? "已提交准备，未调用模型"
      : run.state === "succeeded" ? "本轮结束" : statusInfo(run.state).label],
    ["最近一次自测", outcome(check?.summary)],
    ["保存候选", run.reason_code === "agent_candidate_ready" && run.evidence_refs.length
      ? "已保存" : outcome(candidate?.summary)],
    ["构建", outcome(build?.summary)],
    ["正式验收", verification ? outcome(verification.summary)
      : run.verification_report_id ? "已关联报告，查看结论" : outcome()],
  ];
  return (
    <dl className="ch-kv-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(116px, 1fr))" }}>
      {stages.map(([label, value]) => (
        <div className="ch-kv-item" key={label}><dt>{label}</dt><dd>{value}</dd></div>
      ))}
    </dl>
  );
}

function useAgentQuery<T>(scope: QueryScope, query: Hub["query"]) {
  const currentScope = useRef<QueryScope | null>(null);
  const sequence = useRef(0);
  const [result, setResult] = useState<QueryResult<T> | null>(null);
  useLayoutEffect(() => {
    currentScope.current = scope;
    return () => { currentScope.current = null; };
  }, [scope]);

  const load = (route: string) => {
    const req = ++sequence.current;
    const isCurrent = () => currentScope.current === scope && sequence.current === req;
    setResult(prev => ({
      scope,
      route,
      loading: true,
      value: prev?.scope === scope && prev.route === route ? prev.value : undefined,
    }));
    void query<T>(route, isCurrent).then(value => {
      if (isCurrent()) setResult({ scope, route, loading: false, value });
    }, reason => {
      if (isCurrent()) {
        setResult({ scope, route, loading: false, error: sessionChanged(reason) ? undefined : codeOf(reason) });
      }
    });
  };
  const close = () => { ++sequence.current; setResult(null); };
  return { load, close, current: result?.scope === scope ? result : null };
}

export function useAgentProgress(hub: Hub, task: Task | undefined, visible: boolean) {
  const { snapshot, generation } = hub;
  const taskId = task?.task_id ?? "";
  const projectId = snapshot?.project.project_id ?? null;
  const permissionRevision = snapshot?.project.permission_revision ?? null;
  const scope = useMemo(
    () => ({ generation, projectId, permissionRevision, taskId }),
    [generation, projectId, permissionRevision, taskId],
  );
  const canRead = !!snapshot?.available_actions.includes("operation.query")
    && snapshot.available_actions.includes("resource.read");
  const canQuery = !!generation && canRead && visible && !!taskId;
  const summary = useAgentQuery<AgentSummary>(scope, hub.query);
  const summaryRoute = `${taskPath(taskId)}/agent-summary`;
  const lastSeenEvent = useRef(hub.events[0]?.cursor ?? 0);
  const currentAgent = summary.current?.value;
  useEffect(() => {
    if (canQuery) summary.load(summaryRoute);
  }, [scope, canQuery, task?.version, task?.control_revision, task?.input_validity_revision]);

  useEffect(() => {
    const after = lastSeenEvent.current;
    lastSeenEvent.current = hub.events[0]?.cursor ?? 0;
    const freshEvents = hub.events.filter(event => event.cursor > after);
    if (!canQuery || freshEvents.length === 0) return;
    const newRunEvents = freshEvents.filter(event => event.aggregate_kind === "agent_run");
    const taskQueuedForMe = freshEvents.some(
      event => event.aggregate_kind === "task"
        && event.aggregate_id === taskId
        && (event.event_type === "task.agent_run_queued" || event.event_type === "task.agent_session_deleted"),
    );
    const knownRunIds = new Set(currentAgent?.sessions.flatMap(s => s.runs.map(r => r.run_id)) ?? []);
    const hasPendingWaits = (currentAgent?.waits.length ?? 0) > 0;
    const runEventRelevant = newRunEvents.some(
      event => knownRunIds.has(event.aggregate_id)
        || (hasPendingWaits && event.aggregate_id.startsWith("agent-cont-")),
    );
    const workspaceChanged = freshEvents.some(event => event.aggregate_kind === "workspace"
      && currentAgent?.work_items.some(item => item.workspace_id === event.aggregate_id));
    if (workspaceChanged || taskQueuedForMe || (newRunEvents.length > 0 && (knownRunIds.size === 0 || runEventRelevant))) {
      summary.load(summaryRoute);
    }
  }, [hub.events]);

  return { scope, canRead, canQuery, summary, summaryRoute };
}

export type AgentTarget = { itemId: string; workspace: boolean };

export function AgentPanel({ hub, task, nav, progress, initialTarget }: {
  hub: Hub; task: Task; nav: AppNavigation; progress: ReturnType<typeof useAgentProgress>;
  initialTarget: AgentTarget | null;
}) {
  const { generation, snapshot } = hub;
  const taskId = task.task_id;
  const { scope, canRead, canQuery, summary, summaryRoute } = progress;
  const [selectedId, setSelectedId] = useState(initialTarget?.itemId ?? null);
  const lastDetailCursor = useRef(hub.events[0]?.cursor ?? 0);
  const detail = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const coordination = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const diff = useAgentQuery<AgentDiff>(scope, hub.query);
  const sourceDiff = useAgentQuery<AgentDiff>(scope, hub.query);
  const [launchOpen, setLaunchOpen] = useState(false);
  const [subTab, setSubTab] = useState<"sessions" | "specialist" | "workspace">(initialTarget?.workspace ? "workspace" : "sessions");
  const [specialistResume, setSpecialistResume] = useState<{ role: "reviewer" | "verifier"; sessionId: string } | null>(null);
  const [replySessionId, setReplySessionId] = useState<string | null>(null);
  const [replyMessage, setReplyMessage] = useState("");
  const [cancelTarget, setCancelTarget] = useState<{ runId: string } | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<{ sessionId: string; version: number; runIds: string[] } | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);

  const route = taskPath(taskId);
  const runRoute = `${route}/agent-runs`;
  const currentAgent = canQuery ? summary.current?.value : undefined;
  const coordinatorRun = currentAgent?.sessions
    .flatMap(session => session.policy?.role === "coordinator" ? session.runs : [])
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];
  const coordinatorRoute = coordinatorRun?.state === "succeeded"
    ? `${runRoute}/${encodeURIComponent(coordinatorRun.run_id)}` : undefined;
  const coordinating = coordinatorRun?.state === "queued" || coordinatorRun?.state === "running";
  const currentDiff = diff.current?.value;
  const currency = task.declaration.budget.currency;
  const version = {
    expected_version: task.version,
    expected_control_revision: task.control_revision,
    expected_input_validity_revision: task.input_validity_revision,
  };

  const coordinateDisabledReason = hub.whyCannot("task.command")
    ?? (currency !== "USD" && currency !== "CNY" ? `当前不支持 ${currency} 预算币种的 Task`
      : task.state !== "active" ? `当前任务为「${statusInfo(task.state).label}」，需处于进行中状态`
        : task.input_status !== "valid" ? `当前输入状态为「${statusInfo(task.input_status).label}」，需确认有效后继续`
          : task.ordinary_progress_closed || task.cancellation ? "当前任务已关闭普通推进或已请求取消"
            : !currentAgent ? "正在加载 Agent 状态" : undefined);
  const advanceDisabledReason = coordinateDisabledReason ?? hub.whyCannot("workspace.write");
  const canAdvance = !advanceDisabledReason;
  const launchItems = currentAgent?.work_items.filter(item => {
    const work = task.work_items.find(entry => entry.work_item_id === item.work_item_id);
    return work && !["cancelled", "accepted", "failed"].includes(work.state) && !work.assignment?.transferred_to
      && (!item.handoff_state || item.handoff_state === "agent_owned")
      && work.assignment?.key !== "integration" && !work.waiting_for.length
      && !(coordinating && coordinatorRun.work_item_id === item.work_item_id)
      && work.blocked_reason !== "work_item_dependencies_pending" && item.blocked_reason !== "work_item_dependencies_pending";
  }) ?? [];
  const newItems = launchItems.filter(item => {
    const assignment = task.work_items.find(work => work.work_item_id === item.work_item_id)?.assignment;
    return (!selectedId || selectedId === item.work_item_id) && !(assignment && item.owner_session_id);
  });
  const canLaunch = canAdvance && newItems.length > 0;

  useEffect(() => {
    if (canQuery && coordinatorRoute) coordination.load(coordinatorRoute);
  }, [scope, canQuery, coordinatorRoute]);

  useEffect(() => {
    if (!canLaunch) setLaunchOpen(false);
  }, [canLaunch]);

  useEffect(() => {
    const opened = detail.current?.route;
    if (canQuery && opened && hub.events.some(event => event.cursor > lastDetailCursor.current
      && event.aggregate_kind === "agent_run" && `${runRoute}/${encodeURIComponent(event.aggregate_id)}` === opened)) {
      detail.load(opened);
    }
    lastDetailCursor.current = hub.events[0]?.cursor ?? 0;
  }, [hub.events]);

  const sessionResumeState = (session: AgentSummary["sessions"][number]) => {
    const waiting = currentAgent?.waits.some(w => session.runs.some(r => r.run_id === w.from_run_id)) ?? false;
    const active = ["queued", "running"].includes(session.state)
      || session.runs.some(r => ["queued", "running"].includes(r.state));
    const terminal = ["completed", "failed", "cancelled"].includes(session.state);
    const nonDeveloper = !!session.policy && session.policy.role !== "developer";
    const ok = launchItems.some(item => item.work_item_id === session.work_item_id)
      && !!session.policy && !nonDeveloper && !terminal && !active && !waiting;
    const specialistResumable = !!session.work_item_id
      && (session.policy?.role === "reviewer" || session.policy?.role === "verifier")
      && !terminal && !active && !waiting;
    return { waiting, active, terminal, nonDeveloper, ok, specialistResumable };
  };

  // Identify latest resumable developer session for quick first-screen continue action
  const resumableSession = useMemo(() => {
    if (!currentAgent || (!selectedId && task.work_items.length > 1)) return null;
    return currentAgent.sessions.find(session => (!selectedId || session.work_item_id === selectedId)
      && sessionResumeState(session).ok
      && !currentAgent.work_items.some(item => item.work_item_id === session.work_item_id
        && (item.blocked_reason === "rework_needs_decision" || item.state === "submitted"))) ?? null;
  }, [currentAgent, task.work_items, selectedId]);

  // Budget bar calculation: separates calculated/billed vs unknown reserved while matching backend admission total
  const budgetCap = parseNumberSafe(task.declaration.budget.amount);
  const knownCost = parseNumberSafe(currentAgent?.budget.known_calculated_cost);
  const knownBilled = parseNumberSafe(currentAgent?.budget.known_billed_cost);
  const unknownReserved = parseNumberSafe(currentAgent?.budget.unknown_reserved_cost);
  const effectiveBudgetCost = parseNumberSafe(currentAgent?.budget.effective_budget_cost);
  const conservativeKnown = Math.max(knownCost, effectiveBudgetCost - unknownReserved);
  const knownPct = budgetCap > 0 ? Math.min(100, (conservativeKnown / budgetCap) * 100) : 0;
  const unknownPct = budgetCap > 0 ? Math.min(100 - knownPct, (unknownReserved / budgetCap) * 100) : 0;

  const canCancelRun = hub.can("task.command")
    && task.state === "active"
    && task.input_status === "valid"
    && !task.ordinary_progress_closed
    && !task.cancellation;

  const confirmCancelRun = async () => {
    if (!cancelTarget) return;
    setCancelling(true);
    const body: Record<string, unknown> = { ...version };
    if (cancelReason.trim()) body.reason = cancelReason.trim();
    const outcome = await hub.command(`${runRoute}/${encodeURIComponent(cancelTarget.runId)}/cancel`, body);
    setCancelling(false);
    if (outcome.ok) {
      const targetPath = `${runRoute}/${encodeURIComponent(cancelTarget.runId)}`;
      setCancelTarget(null);
      setCancelReason("");
      summary.load(summaryRoute);
      if (detail.current?.route === targetPath) detail.load(targetPath);
    }
  };

  const confirmDeleteSession = async () => {
    if (!deleteTarget) return;
    setDeletingSession(true);
    const outcome = await hub.command(
      `${route}/agent-sessions/${encodeURIComponent(deleteTarget.sessionId)}/delete`,
      {
        ...version,
        expected_session_version: deleteTarget.version,
      },
    );
    setDeletingSession(false);
    if (outcome.ok) {
      if (replySessionId === deleteTarget.sessionId) {
        setReplySessionId(null);
        setReplyMessage("");
      }
      const openedRoute = detail.current?.route;
      if (openedRoute && deleteTarget.runIds.some(rid => `${runRoute}/${encodeURIComponent(rid)}` === openedRoute)) {
        detail.close();
      }
      setDeleteTarget(null);
      summary.load(summaryRoute);
    }
  };

  const selected = currentAgent?.work_items.find(item => item.work_item_id === selectedId);
  const sessions = currentAgent?.sessions.filter(session => session.work_item_id === selectedId) ?? [];
  const waits = currentAgent?.waits.filter(wait => sessions.some(session =>
    session.runs.some(run => run.run_id === wait.from_run_id))) ?? [];
  const workspaceItems = currentAgent?.work_items.filter(item => item.workspace_id) ?? [];
  const workspaceItem = selected ?? (workspaceItems.length === 1 ? workspaceItems[0] : null);
  const selectItem = (id: string | null, workspace = false) => {
    setSelectedId(id);
    setSubTab(workspace ? "workspace" : "sessions");
    detail.close();
    diff.close();
    setReplySessionId(null);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      {currentAgent && <WorkItemProgress task={task} agent={currentAgent} selectedId={selectedId}
        onSelect={selectItem} onWorkspace={id => {
          const item = workspaceItems.find(entry => entry.workspace_id === id);
          if (item) selectItem(item.work_item_id, true);
        }} />}
      <div className="ch-budget-card">
        <div className="ch-budget-top">
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <strong style={{ fontSize: 14 }}>任务预算与开发操作</strong>
            <span className="ch-muted">
              {task.work_items.length > 1 && !selected ? "点「查看详情」选择工作项，再启动或继续对应会话。" : "首次开发先准备工作区。代码就绪后才调用模型。"}
            </span>
          </div>
          <div className="ch-btn-group">
            {resumableSession && resumableSession.work_item_id && (
              <ActionButton
                variant="primary"
                disabled={!canAdvance}
                disabledReason={advanceDisabledReason}
                onClick={() => {
                  void hub.command(runRoute, {
                    ...version,
                    work_item_id: resumableSession.work_item_id,
                    session_id: resumableSession.session_id,
                    expected_session_version: resumableSession.version,
                  });
                }}
              >
                <IconPlay size={12} />
                <span>继续推进</span>
              </ActionButton>
            )}
            <ActionButton
              variant={resumableSession ? "default" : "primary"}
              disabled={!canLaunch}
              disabledReason={advanceDisabledReason ?? (coordinating && task.work_items.length === 1
                ? "请等待协调 Agent 完成本轮分工建议" : "请继续已有会话，或选择一个可启动的工作项")}
              onClick={() => setLaunchOpen(true)}
            >
              <IconPlus size={13} />
              <span>启动新 Session</span>
            </ActionButton>
            <ActionButton onClick={() => nav.goPage("models")}>
              <IconSliders size={13} />
              <span>模型配置</span>
            </ActionButton>
            <ActionButton
              disabled={!canQuery || summary.current?.loading}
              disabledReason={!canRead ? "缺少 operation.query 或 resource.read 权限" : undefined}
              onClick={() => {
                summary.load(summaryRoute);
                if (detail.current?.route) detail.load(detail.current.route);
                if (coordinatorRoute) coordination.load(coordinatorRoute);
              }}
            >
              <IconRefresh size={13} />
              <span>{summary.current?.loading ? "查询中…" : "刷新状态"}</span>
            </ActionButton>
          </div>
        </div>

        <div className="ch-budget-bar" aria-label="Task 预算使用与预留分布">
          <div className="ch-budget-seg-known" style={{ width: `${knownPct}%` }} />
          <div className="ch-budget-seg-unknown" style={{ width: `${unknownPct}%` }} />
        </div>

        <div className="ch-budget-legend">
          <span>
            <span className="ch-legend-dot" style={{ background: "var(--accent)" }} />
            已知计算费用（含协调）：
            <strong className="ch-mono">
              {currentAgent
                ? currentAgent.budget.known_calculated_cost === null
                  ? "暂无已知金额"
                  : `${currentAgent.budget.known_calculated_cost} ${currentAgent.budget.currency}`
                : "—"}
            </strong>
          </span>
          {currentAgent?.budget.known_billed_cost != null && (
            <span>
              已核对账单金额：
              <strong className="ch-mono">
                {currentAgent.budget.known_billed_cost} {currentAgent.budget.currency}
              </strong>
              {knownBilled > knownCost && (
                <span className="ch-muted">（按预算预扣较高值计入 {currentAgent.budget.effective_budget_cost} {currentAgent.budget.currency}）</span>
              )}
            </span>
          )}
          <span>
            <span className="ch-legend-dot" style={{ background: "var(--warn-dot)" }} />
            {unknownReserved > 0 ? "未知费用请求预留：" : "待核对费用请求："}
            <strong className="ch-mono">
              {currentAgent
                ? unknownReserved > 0
                  ? `${currentAgent.budget.unknown_reserved_cost} ${currentAgent.budget.currency}（${currentAgent.budget.unknown_request_count} 笔）`
                  : `${currentAgent.budget.unknown_request_count} 笔`
                : "—"}
            </strong>
          </span>
          <span style={{ marginLeft: "auto" }}>
            Task 预算上限：<strong className="ch-mono">{task.declaration.budget.amount} {currency}</strong>
            {currentAgent?.truncated && (
              <span className="ch-muted" style={{ marginLeft: 6 }}>（仅展示部分会话，费用按整个任务统计）</span>
            )}
          </span>
        </div>
      </div>

      {/* Notices */}
      {!canRead && <Callout tone="warn">当前会话缺少 `operation.query` 或 `resource.read` 权限，不能读取 Agent 状态。</Callout>}
      {canRead && !snapshot?.available_actions.includes("workspace.write") && (
        <Callout tone="info">保存分工、启动或继续开发需要项目工作区写入权限 (`workspace.write`)。</Callout>
      )}
      {currency !== "USD" && currency !== "CNY" && (
        <Callout tone="warn">当前模型与计费仅支持 USD/CNY 预算的 Task，当前任务币种为 {currency}。</Callout>
      )}
      {summary.current?.error && <ErrorNotice code={summary.current.error} prefix="Agent 状态查询失败" />}
      {currentAgent?.truncated && (
        <Callout tone="warn">Agent 摘要已截断，部分工作项、Session、Run 或等待可能未全部列出。</Callout>
      )}

      {/* Sub-view switcher */}
      <div>
        <SegmentedControl
          value={subTab}
          onChange={setSubTab}
          ariaLabel="Agent 子功能切换"
          options={[
            { value: "sessions", label: "分工与开发", icon: <IconCpu size={13} /> },
            { value: "specialist", label: "审查 / 验证与返工", icon: <IconEye size={13} /> },
            { value: "workspace", label: "工作区接管与开发环境", icon: <IconFolder size={13} /> },
          ]}
        />
      </div>

      {subTab === "sessions" && !selected && task.work_items.some(item => item.assignment) && (
        <RequirementRevision
          key={`${taskId}:${task.input_validity_revision}`}
          task={task}
          disabledReason={hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write")
            ?? hub.whyCannot("project.manage") ?? hub.whyCannot("fact.archive")
            ?? (task.input_status !== "valid" ? "请先核对任务当前的输入" : undefined)}
          onInspect={id => nav.openOperation(buildOperationJump(id, { taskId }))}
          onSave={change => hub.command(`${route}/work-plan/revise`, { ...version, ...change })}
        />
      )}

      {subTab === "sessions" && !selected && (
        <WorkPlanPanel
          key={taskId}
          task={task}
          agent={currentAgent}
          coordinator={{
            run: coordinatorRun,
            result: coordination.current?.route === coordinatorRoute ? coordination.current : null,
            disabledReason: coordinating ? "请等待协调 Agent 完成本轮建议" : coordinateDisabledReason,
            onStart: async workItemId => {
              const outcome = await hub.command(runRoute, { ...version, work_item_id: workItemId, role: "coordinator" });
              if (outcome.ok) summary.load(summaryRoute);
              return outcome;
            },
          }}
          disabledReason={advanceDisabledReason}
          onSave={plan => hub.command(`${route}/work-plan`, { ...version, plan })}
          onExpand={plan => hub.command(`${route}/work-plan/expand`, { ...version, plan })}
          onConsolidate={decision => hub.command(`${route}/work-plan/consolidate`, { ...version, ...decision })}
          onTransfer={transfer => hub.command(`${route}/work-plan/transfer`, { ...version, ...transfer })}
        />
      )}

      {subTab === "sessions" && !selected && (
        <>
          <CompositionPanel
            key={taskId}
            task={task}
            disabledReason={hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write")
              ?? hub.whyCannot("candidate.submit") ?? hub.whyCannot("operation.query")}
            onSave={candidate_ids => hub.command(`${route}/work-plan/compose`, { ...version, candidate_ids })}
            onRefresh={() => void hub.refresh()}
            onInspect={canQuery && !sourceDiff.current?.loading
              ? id => sourceDiff.load(`${route}/agent-diff/${encodeURIComponent(id)}`) : undefined}
          />
          {sourceDiff.current?.loading && <span role="status">正在读取工作区当前差异…</span>}
          {sourceDiff.current?.error && <ErrorNotice code={sourceDiff.current.error} prefix="工作区差异查询失败" />}
          {sourceDiff.current?.value && <DiffViewer key={sourceDiff.current.route} diff={sourceDiff.current.value} onClose={sourceDiff.close} />}
        </>
      )}

      {subTab === "sessions" && currentAgent && selected && <AgentMessages agent={currentAgent} workItemId={selected.work_item_id} />}
      {subTab === "sessions" && currentAgent && waits.length > 0 && (
        <section className="ch-section">
          <div className="ch-section-head">
            <h3 className="ch-section-title">正在等待的回复和操作 ({waits.length})</h3>
          </div>
          <div className="ch-blocker-list">
            {waits.map(wait => {
              const session = currentAgent.sessions.find(s => s.runs.some(run => run.run_id === wait.from_run_id));
              const item = currentAgent.work_items.find(w => w.work_item_id === session?.work_item_id);
              return <AgentWaitCard key={wait.wait_condition_id} wait={wait} taskId={taskId}
                workspaceId={item?.workspace_id ?? undefined} nav={nav} />;
            })}
          </div>
        </section>
      )}

      {/* Sessions & Runs */}
      {subTab === "sessions" && currentAgent && selected && (
        <section className="ch-section">
          <div className="ch-section-head">
            <h3 className="ch-section-title">
              <IconCpu size={15} />
              <span>本项会话 ({sessions.length})</span>
            </h3>
            <span className="ch-muted">展开单条 Run 按需加载工具时间线与模型请求明细</span>
          </div>

          {sessions.length === 0 ? (
            <EmptyState
              icon={<IconCpu size={18} />}
              title="本项还没有会话"
              description={newItems.length ? "确认下方工作项能力后，点击「启动新 Session」开始首轮开发。"
                : "当前没有可启动的开发工作项。请查看工作项状态和依赖。"}
            />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {sessions.map(session => {
                const { policy, work_item_id: workItemId } = session;
                const item = currentAgent.work_items.find(w => w.work_item_id === workItemId);
                const decisionRequired = item?.blocked_reason === "rework_needs_decision";
                const workspaceId = item?.workspace_id;
                const prepared = item?.materialization_operation_id;
                const preparing = currentAgent.waits.find(wait => wait.operation_id.startsWith("workspace-materialize-")
                  && session.runs.some(run => run.run_id === wait.from_run_id));
                const latest = session.runs[0];
                const failedPreparation = workspaceId && !prepared && !preparing && latest?.state === "failed";
                const {
                  waiting, active, terminal, nonDeveloper, ok: canResumeThis, specialistResumable,
                } = sessionResumeState(session);
                const continueReason = advanceDisabledReason
                  ?? (!policy ? "该 Session 无运行配置"
                    : nonDeveloper ? `请前往「审查 / 验证与返工」标签继续 ${ROLE_LABELS[policy.role] ?? policy.role} Session`
                      : terminal ? `该 Session 已结束（${statusInfo(session.state).label}），不可再继续`
                        : active ? "该 Session 当前已有排队或运行中的 Run"
                          : waiting ? "仍有未完成的等待条件，等待结束后会由服务端自动继续"
                            : !canResumeThis ? "请先查看分工中仍在等待的工作项" : undefined);

                return (
                  <div className="ch-card" key={session.session_id}>
                    <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <IdChip value={session.session_id} label="Session" />
                          <StatusBadge value={session.state} />
                          <span className="ch-muted ch-tabular">v{session.version}</span>
                          {workItemId && <IdChip value={workItemId} label="工作项" />}
                        </div>
                        {policy && (
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span className="ch-code-tag">{ROLE_LABELS[policy.role] ?? policy.role}</span>
                            <span className="ch-code-inline">{policy.model_name}</span>
                            <span className="ch-muted" style={{ fontSize: 11 }}>
                              {policy.api_protocol === "openai_chat_completions" ? "Chat 兼容" : "Responses"}
                              {policy.reasoning_effort ? ` · 推理 ${reasoningEffortLabel(policy.reasoning_effort)}` : ""}
                              {policy.service_tier ? ` · 档位 ${serviceTierLabel(policy.service_tier)}` : ""}
                              {` · 输出上限 ${policy.max_output_tokens.toLocaleString()} tok`}
                            </span>
                          </div>
                        )}
                      </div>

                      <div className="ch-btn-group">
                        {workItemId && policy?.role !== "coordinator" && (
                          <>
                            {specialistResumable && (policy?.role === "reviewer" || policy?.role === "verifier") ? (
                              <ActionButton
                                size="sm"
                                variant="primary"
                                disabled={!canCancelRun}
                                disabledReason={hub.whyCannot("task.command") ?? "当前 Task 不可继续"}
                                onClick={() => {
                                  setSpecialistResume({ role: policy.role as "reviewer" | "verifier", sessionId: session.session_id });
                                  setSubTab("specialist");
                                }}
                              >
                                <IconPlay size={11} />
                                <span>前往继续{ROLE_LABELS[policy.role] ?? policy.role}</span>
                              </ActionButton>
                            ) : (
                              <>
                                <ActionButton
                                  size="sm"
                                  variant="primary"
                                  disabled={!canAdvance || !canResumeThis || decisionRequired}
                                  disabledReason={decisionRequired ? "请先补充处理意见" : continueReason}
                                  onClick={() => {
                                    void hub.command(runRoute, {
                                      ...version,
                                      work_item_id: workItemId,
                                      session_id: session.session_id,
                                      expected_session_version: session.version,
                                    });
                                  }}
                                >
                                  <IconPlay size={11} />
                                  <span>按原配置继续</span>
                                </ActionButton>
                                <ActionButton
                                  size="sm"
                                  disabled={!canAdvance || !canResumeThis}
                                  disabledReason={continueReason}
                                  onClick={() => {
                                    const next = replySessionId === session.session_id ? null : session.session_id;
                                    setReplySessionId(next);
                                    setReplyMessage("");
                                  }}
                                >
                                  <span>{replySessionId === session.session_id ? "收起回复" : "补充意见并继续"}</span>
                                </ActionButton>
                              </>
                            )}
                            <ActionButton
                              size="sm"
                              disabled={!canQuery || diff.current?.loading || !prepared}
                              disabledReason={!prepared ? "工作区代码就绪后才能查看差异" : undefined}
                              onClick={() => diff.load(`${route}/agent-diff/${encodeURIComponent(workItemId)}`)}
                            >
                              <IconCode size={12} />
                              <span>{diff.current?.loading ? "查询差异中…" : "工作区 Diff"}</span>
                            </ActionButton>
                          </>
                        )}
                        <ActionButton
                          size="sm"
                          variant="danger"
                          disabled={!hub.can("task.command") || active || waiting || deletingSession}
                          disabledReason={
                            hub.whyCannot("task.command")
                            ?? (active ? "该 Session 有排队或运行中的 Run，请先取消或等待结束" : undefined)
                            ?? (waiting ? "该 Session 还有正在等待的后台操作，请等待返回后再删" : undefined)
                          }
                          onClick={() => setDeleteTarget({
                            sessionId: session.session_id,
                            version: session.version,
                            runIds: session.runs.map(r => r.run_id),
                          })}
                        >
                          <IconTrash size={11} />
                          <span>删除</span>
                        </ActionButton>
                      </div>
                    </div>

                    {policy?.role === "developer" && workspaceId && (
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <IdChip value={workspaceId} label="工作区" />
                        <StatusBadge
                          value={prepared ? "ready" : preparing ? "preparing" : failedPreparation ? "failed" : "pending"}
                          label={prepared ? "代码已就绪" : preparing ? "正在准备代码" : failedPreparation ? "准备未完成" : "等待准备代码"}
                        />
                        {prepared && (
                          <IdChip value={prepared} label="准备操作"
                            onClick={() => nav.openOperation(buildOperationJump(prepared, { workspaceId }))}
                            jumpTitle="查询工作区准备回执" />
                        )}
                        {failedPreparation && latest.reason_code && <ErrorNotice code={latest.reason_code} prefix="未能开始开发" />}
                      </div>
                    )}

                    {workItemId && replySessionId === session.session_id && canResumeThis && (
                      <form
                        className="ch-card-subtle"
                        style={{ display: "flex", flexDirection: "column", gap: 8 }}
                        onSubmit={e => {
                          e.preventDefault();
                          const trimmed = replyMessage.trim();
                          if (!trimmed) return;
                          void hub.command(runRoute, {
                            ...version,
                            work_item_id: workItemId,
                            session_id: session.session_id,
                            expected_session_version: session.version,
                            human_message: trimmed,
                          }).then(outcome => {
                            if (outcome.ok) {
                              setReplyMessage("");
                              setReplySessionId(null);
                              summary.load(summaryRoute);
                            }
                          });
                        }}
                      >
                        <label className="ch-field">
                          <span className="ch-field-label">给当前会话补充处理意见（最多 4096 字）</span>
                          <textarea
                            className="ch-textarea"
                            rows={2}
                            maxLength={4096}
                            placeholder="请先确认空搜索词会返回全部便签，再按已确认的接口继续。"
                            value={replyMessage}
                            onChange={e => setReplyMessage(e.target.value)}
                            required
                          />
                        </label>
                        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                          <button type="button" className="ch-btn ch-btn-sm" onClick={() => setReplySessionId(null)}>取消</button>
                          <ActionButton type="submit" size="sm" variant="primary" disabled={!canAdvance || !replyMessage.trim()}>
                            <IconPlay size={11} />
                            <span>发送并继续推进</span>
                          </ActionButton>
                        </div>
                      </form>
                    )}

                    {waiting && (
                      <Callout tone="warn">
                        {preparing
                          ? prepared ? "代码已就绪，仍在等待服务端恢复本次会话。"
                            : "正在等待原准备操作的回执。确认代码就绪后会自动开始开发，无需重复提交。"
                          : "服务端收到回复或操作结果后，会检查任务状态、权限和预算再继续。"}
                      </Callout>
                    )}

                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {session.runs.map(run => {
                        const path = `${runRoute}/${encodeURIComponent(run.run_id)}`;
                        const opened = detail.current?.route === path;
                        const isLiveRun = run.state === "queued" || run.state === "running";
                        return (
                          <div className="ch-run-row" key={run.run_id}>
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              <button
                                type="button"
                                className="ch-run-row-head"
                                style={{ flex: 1 }}
                                aria-expanded={opened}
                                onClick={() => { if (opened) detail.close(); else detail.load(path); }}
                              >
                                <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0, textAlign: "left" }}>
                                  <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0, flexWrap: "wrap" }}>
                                    {opened ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
                                    <IdChip value={run.run_id} label="Run" />
                                    {run.state === "succeeded" ? (
                                      <span className="ch-status neutral" title={run.state}>
                                        {run.reason_code === "agent_workspace_preparing" ? "已提交代码准备" : "本轮结束"}
                                      </span>
                                    ) : <StatusBadge value={run.state} />}
                                    {run.state === "running" && run.request_count > 0 && (
                                      <span className="ch-code-tag" style={{ color: "var(--accent)" }}>流式运行中 · 展开查看</span>
                                    )}
                                    {run.reason_code && run.reason_code !== "agent_workspace_preparing" && (
                                      <span className="ch-code-tag" title={run.reason_code}>{explainCode(run.reason_code).title}</span>
                                    )}
                                  </div>
                                  {run.handoff_summary && (
                                    <span
                                      className="ch-muted"
                                      style={{ fontSize: 12, paddingLeft: 21, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                                      title={run.handoff_summary}
                                    >
                                      {run.handoff_summary}
                                    </span>
                                  )}
                                </div>
                                <div style={{ display: "flex", alignItems: "center", gap: 12, fontSize: 12, color: "var(--text-muted)", flexShrink: 0 }}>
                                  <span className="ch-mono">{run.request_count} 次请求</span>
                                  {parseNumberSafe(run.reserved_cost) > 0 && (
                                    <span className="ch-mono">预留 {run.reserved_cost} {currency}</span>
                                  )}
                                  <TimeText value={run.created_at} />
                                </div>
                              </button>
                              {isLiveRun && (
                                <ActionButton
                                  size="sm"
                                  variant="danger"
                                  style={{ marginRight: 8, flexShrink: 0 }}
                                  disabled={!canCancelRun}
                                  disabledReason={hub.whyCannot("task.command") ?? "当前 Task 不允许取消该 Run"}
                                  onClick={() => { setCancelTarget({ runId: run.run_id }); setCancelReason(""); }}
                                >
                                  <IconClose size={11} />
                                  <span>取消本轮</span>
                                </ActionButton>
                              )}
                            </div>

                            {opened && (
                              <div className="ch-run-row-body">
                                <AgentRunLiveStream
                                  generation={generation}
                                  taskId={taskId}
                                  runId={run.run_id}
                                  runState={run.state}
                                  nav={nav}
                                  onTerminal={() => {
                                    if (canQuery) {
                                      summary.load(summaryRoute);
                                      detail.load(path);
                                    }
                                  }}
                                />
                                {detail.current?.loading && !detail.current?.value && (
                                  <p className="ch-muted">正在查询该轮工具时间线与模型请求…</p>
                                )}
                                {detail.current?.error && <ErrorNotice code={detail.current.error} prefix="Run 详情查询失败" />}
                                {detail.current?.value && (
                                  <>
                                    {policy?.role !== "coordinator" && <RunProgress run={detail.current.value} />}
                                    <AgentRunDetailView run={detail.current.value} currency={currency} nav={nav} hub={hub} task={task} />
                                  </>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* Workspace Diff Viewer */}
      {subTab === "sessions" && diff.current?.error && <ErrorNotice code={diff.current.error} prefix="工作区差异查询失败" />}
      {subTab === "sessions" && currentDiff && <DiffViewer diff={currentDiff} onClose={diff.close} />}

      {subTab === "sessions" && selected && (
        <details className="ch-disclosure">
          <summary>查看本项支持的操作和前置条件<IconChevronDown size={14} /></summary>
          <AgentWorkItemCard item={selected} />
        </details>
      )}

      {/* Specialist Reviewer / Verifier & Rework Queue */}
      {subTab === "specialist" && currentAgent && (
        <AgentSpecialistAndRework
          hub={hub}
          task={task}
          nav={nav}
          agent={currentAgent}
          version={version}
          currency={currency}
          initialResumeTarget={specialistResume}
          onClearResumeTarget={() => setSpecialistResume(null)}
          onRunQueued={() => {
            setSpecialistResume(null);
            summary.load(summaryRoute);
            setSubTab("sessions");
          }}
        />
      )}

      {/* Workspace Handoff & Development Environment */}
      {subTab === "workspace" && (workspaceItem ? (
        <WorkspaceControlDrawer key={workspaceItem.workspace_id} hub={hub} task={task} nav={nav}
          version={version} item={workspaceItem} onRefresh={() => summary.load(summaryRoute)} />
      ) : (
        <Callout tone="info">{workspaceItems.length ? "请在上方选择要接手的工作项。" : "开发会话准备好工作区后，就可以在这里接手。"}</Callout>
      ))}

      <ConfirmDialog
        open={Boolean(cancelTarget)}
        title="确认取消当前 Agent Run？"
        description={(
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <p style={{ margin: 0 }}>
              该操作仅取消 Run <span className="ch-code-inline">{cancelTarget?.runId}</span>，<strong>不会取消整个 Task</strong>。排队中的 Run 会立即中断；运行中的 Run 会发出取消请求，待 Worker 停止并保存已完成的历史与计费记录后变为 <code>interrupted</code>，随后释放并发锁。已发出的异步长操作需在「操作状态查询」核对实际结果。
            </p>
            <label className="ch-field">
              <span className="ch-field-label">取消说明（可选，≤ 256 字）</span>
              <input
                className="ch-input"
                maxLength={256}
                placeholder="例如：方向偏离，先补充操作说明后继续"
                value={cancelReason}
                onChange={e => setCancelReason(e.target.value)}
              />
            </label>
          </div>
        )}
        confirmLabel="确认中断该 Run"
        busy={cancelling}
        onConfirm={() => void confirmCancelRun()}
        onCancel={() => { if (!cancelling) setCancelTarget(null); }}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除该 Agent Session？"
        description={(
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将删除 Session <span className="ch-code-inline">{deleteTarget?.sessionId}</span>（含 {deleteTarget?.runIds.length ?? 0} 条 Run 记录）。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>
              删除后会从当前任务的 Session 列表中移除，并解除工作项占用（不会删除工作区代码，也不会删掉已产生的审计日志）。如果该 Session 还有排队/运行中的 Run 或未返回的后台操作，服务端会拒绝删除。
            </p>
          </div>
        )}
        confirmLabel="确认删除 Session"
        busy={deletingSession}
        onConfirm={() => void confirmDeleteSession()}
        onCancel={() => { if (!deletingSession) setDeleteTarget(null); }}
      />

      {launchOpen && currentAgent && (
        <AgentSessionModal
          hub={hub}
          projectId={task.project_id}
          runRoute={runRoute}
          version={version}
          currency={currency}
          workItems={newItems}
          canAdvance={canAdvance}
          advanceDisabledReason={advanceDisabledReason}
          onOpenModels={() => { setLaunchOpen(false); nav.goPage("models"); }}
          onClose={() => setLaunchOpen(false)}
        />
      )}
    </div>
  );
}
