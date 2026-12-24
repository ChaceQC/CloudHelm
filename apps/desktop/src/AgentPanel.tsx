import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "./agent-contract.generated";
import { AgentSessionModal } from "./AgentSessionModal";
import { codeOf, sessionChanged, taskPath } from "./api";
import { AgentBudgetBar } from "./components/AgentBudgetBar";
import { AgentPlanningTab } from "./components/AgentPlanningTab";
import { AgentReplyModal, type AgentReplyTarget } from "./components/AgentReplyModal";
import { AgentSessionsSplit, type SessionResumeInfo } from "./components/AgentSessionsSplit";
import { AgentSpecialistAndRework } from "./components/AgentSpecialistAndRework";
import { ConfirmDialog } from "./components/ConfirmDialog";
import {
  IconChevronDown, IconCpu, IconEye, IconFolder, IconGitMerge,
} from "./components/Icons";
import { Callout, ErrorNotice, SegmentedControl } from "./components/Primitives";
import { WorkspaceControlDrawer } from "./components/WorkspaceControlDrawer";
import { shortenId, workItemName } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { statusInfo } from "./lib/status";
import type { Task } from "./types";
import type { Hub } from "./useHub";

type QueryScope = {
  generation: Hub["generation"];
  projectId: string | null;
  permissionRevision: number | null;
  taskId: string;
};
type QueryResult<T> = { scope: QueryScope; route: string; loading: boolean; value?: T; error?: string };

function useAgentQuery<T>(scope: QueryScope, query: Hub["query"]) {
  const currentScope = useRef<QueryScope | null>(null);
  const sequence = useRef(0);
  const [result, setResult] = useState<QueryResult<T> | null>(null);
  useLayoutEffect(() => {
    currentScope.current = scope;
    return () => { currentScope.current = null; };
  }, [scope]);

  const load = useCallback((route: string) => {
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
  }, [scope, query]);

  const close = useCallback(() => { ++sequence.current; setResult(null); }, []);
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
type SubTab = "sessions" | "planning" | "specialist" | "workspace";

export function AgentPanel({ hub, task, nav, progress, initialTarget }: {
  hub: Hub; task: Task; nav: AppNavigation; progress: ReturnType<typeof useAgentProgress>;
  initialTarget: AgentTarget | null;
}) {
  const { snapshot } = hub;
  const taskId = task.task_id;
  const { scope, canRead, canQuery, summary, summaryRoute } = progress;
  const [selectedWorkItemId, setSelectedWorkItemId] = useState<string | null>(initialTarget?.itemId ?? null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const lastDetailCursor = useRef(hub.events[0]?.cursor ?? 0);
  const detail = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const coordination = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const [launchOpen, setLaunchOpen] = useState(false);
  const [subTab, setSubTab] = useState<SubTab>(initialTarget?.workspace ? "workspace" : "sessions");
  const [specialistResume, setSpecialistResume] = useState<{ role: "reviewer" | "verifier"; sessionId: string } | null>(null);
  const [replyTarget, setReplyTarget] = useState<AgentReplyTarget | null>(null);
  const [replySubmitting, setReplySubmitting] = useState(false);
  const [cancelTarget, setCancelTarget] = useState<{ runId: string } | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<{ sessionId: string; version: number; runIds: string[] } | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);

  const route = taskPath(taskId);
  const runRoute = `${route}/agent-runs`;
  const currentAgent = canQuery ? summary.current?.value : undefined;
  const isMultiMode = task.collaboration_mode === "multi" || task.work_items.length > 1;

  const coordinatorRun = currentAgent?.sessions
    .flatMap(session => session.policy?.role === "coordinator" ? session.runs : [])
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];
  const coordinatorRoute = coordinatorRun?.state === "succeeded"
    ? `${runRoute}/${encodeURIComponent(coordinatorRun.run_id)}` : undefined;
  const coordinating = coordinatorRun?.state === "queued" || coordinatorRun?.state === "running";
  const currency = task.declaration.budget.currency;
  const version = {
    expected_version: task.version,
    expected_control_revision: task.control_revision,
    expected_input_validity_revision: task.input_validity_revision,
  };

  const coordinateDisabledReason = hub.whyCannot("task.command")
    ?? (currency !== "USD" && currency !== "CNY" ? `不支持 ${currency} 预算币种`
      : task.state !== "active" ? `任务当前为「${statusInfo(task.state).label}」，需处于进行中`
        : task.input_status !== "valid" ? `输入状态为「${statusInfo(task.input_status).label}」，需先确认有效`
          : task.ordinary_progress_closed || task.cancellation ? "任务已结束或正在取消"
            : !currentAgent ? "正在加载 Agent 状态" : undefined);
  const advanceDisabledReason = coordinateDisabledReason ?? hub.whyCannot("workspace.write");
  const canAdvance = !advanceDisabledReason;

  const launchItems = useMemo(() => currentAgent?.work_items.filter(item => {
    const work = task.work_items.find(entry => entry.work_item_id === item.work_item_id);
    return work && !["cancelled", "accepted", "failed"].includes(work.state) && !work.assignment?.transferred_to
      && (!item.handoff_state || item.handoff_state === "agent_owned")
      && work.assignment?.key !== "integration" && !work.waiting_for.length
      && !(coordinating && coordinatorRun.work_item_id === item.work_item_id)
      && work.blocked_reason !== "work_item_dependencies_pending" && item.blocked_reason !== "work_item_dependencies_pending";
  }) ?? [], [currentAgent, task.work_items, coordinating, coordinatorRun]);

  const newItems = useMemo(() => launchItems.filter(item => {
    const assignment = task.work_items.find(work => work.work_item_id === item.work_item_id)?.assignment;
    return (!selectedWorkItemId || selectedWorkItemId === item.work_item_id) && !(assignment && item.owner_session_id);
  }), [launchItems, task.work_items, selectedWorkItemId]);
  const canLaunch = canAdvance && newItems.length > 0;

  useEffect(() => {
    if (canQuery && coordinatorRoute) coordination.load(coordinatorRoute);
  }, [scope, canQuery, coordinatorRoute]);

  useEffect(() => {
    if (!canLaunch) setLaunchOpen(false);
  }, [canLaunch]);

  const selectRun = useCallback((runId: string) => {
    setSelectedRunId(runId);
    if (canQuery) detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
  }, [canQuery, detail, runRoute]);

  useEffect(() => {
    const opened = detail.current?.route;
    if (canQuery && opened && hub.events.some(event => event.cursor > lastDetailCursor.current
      && event.aggregate_kind === "agent_run" && `${runRoute}/${encodeURIComponent(event.aggregate_id)}` === opened)) {
      detail.load(opened);
    }
    lastDetailCursor.current = hub.events[0]?.cursor ?? 0;
  }, [hub.events]);

  const sessionResumeState = useCallback((session: AgentSummary["sessions"][number]): SessionResumeInfo => {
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
  }, [currentAgent?.waits, launchItems]);

  const resumableSession = useMemo(() => {
    if (!currentAgent) return null;
    return currentAgent.sessions.find(session =>
      (!selectedWorkItemId || session.work_item_id === selectedWorkItemId)
      && sessionResumeState(session).ok
      && !currentAgent.work_items.some(item => item.work_item_id === session.work_item_id
        && (item.blocked_reason === "rework_needs_decision" || item.state === "submitted")),
    ) ?? null;
  }, [currentAgent, selectedWorkItemId, sessionResumeState]);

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
      { ...version, expected_session_version: deleteTarget.version },
    );
    setDeletingSession(false);
    if (outcome.ok) {
      if (replyTarget?.sessionId === deleteTarget.sessionId) setReplyTarget(null);
      if (selectedRunId && deleteTarget.runIds.includes(selectedRunId)) {
        setSelectedRunId(null);
        detail.close();
      }
      setDeleteTarget(null);
      summary.load(summaryRoute);
    }
  };

  // Merge non-blocking notices into a single collapsible strip
  const notices: string[] = [];
  if (!canRead) notices.push("当前账号没有读取 Agent 状态的权限。");
  if (canRead && !snapshot?.available_actions.includes("workspace.write")) {
    notices.push("当前账号没有工作区写入权限，只能查看，无法启动或修改分工。");
  }
  if (currency !== "USD" && currency !== "CNY") {
    notices.push(`当前计费仅支持 USD/CNY，本任务币种为 ${currency}。`);
  }
  if (currentAgent?.truncated) {
    notices.push("会话列表较长，部分旧记录未完整列出。");
  }

  const workspaceItems = currentAgent?.work_items.filter(item => item.workspace_id) ?? [];
  const workspaceItem = workspaceItems.find(item => item.work_item_id === selectedWorkItemId)
    ?? workspaceItems[0]
    ?? null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <AgentBudgetBar
        task={task}
        agent={currentAgent}
        resumable={Boolean(resumableSession?.work_item_id)}
        canAdvance={canAdvance}
        advanceDisabledReason={advanceDisabledReason}
        canLaunch={canLaunch}
        launchDisabledReason={advanceDisabledReason ?? (coordinating && task.work_items.length === 1
          ? "协调 Agent 正在拆分方案" : "请继续已有会话，或选择可启动的工作项")}
        canQuery={canQuery}
        loading={Boolean(summary.current?.loading)}
        refreshDisabledReason={!canRead ? "没有读取状态权限" : undefined}
        onContinue={() => {
          if (!resumableSession?.work_item_id) return;
          void hub.command(runRoute, {
            ...version,
            work_item_id: resumableSession.work_item_id,
            session_id: resumableSession.session_id,
            expected_session_version: resumableSession.version,
          }).then(outcome => {
            if (outcome.ok) {
              setSelectedRunId(null);
              summary.load(summaryRoute);
            }
          });
        }}
        onLaunch={() => setLaunchOpen(true)}
        onOpenModels={() => nav.openSettings("models")}
        onRefresh={() => {
          summary.load(summaryRoute);
          if (detail.current?.route) detail.load(detail.current.route);
          if (coordinatorRoute) coordination.load(coordinatorRoute);
        }}
      />

      {summary.current?.error && <ErrorNotice code={summary.current.error} prefix="读取 Agent 状态失败" />}

      {notices.length > 0 && (
        <details className="ch-agent-notice-bar">
          <summary>
            <span>提示 ({notices.length})：{notices[0]}</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack">
            {notices.map(msg => <div key={msg} className="ch-muted">{msg}</div>)}
          </div>
        </details>
      )}

      <div>
        <SegmentedControl
          value={subTab}
          onChange={setSubTab}
          ariaLabel="Agent 开发分区"
          options={[
            { value: "sessions", label: "会话与运行", icon: <IconCpu size={13} /> },
            {
              value: "planning",
              label: isMultiMode ? "规划与组合" : "规划与组合（单开发可选）",
              icon: <IconGitMerge size={13} />,
            },
            { value: "specialist", label: "审查与返工", icon: <IconEye size={13} /> },
            { value: "workspace", label: "工作区接管", icon: <IconFolder size={13} /> },
          ]}
        />
      </div>

      {subTab === "sessions" && currentAgent && (
        <AgentSessionsSplit
          hub={hub}
          task={task}
          agent={currentAgent}
          nav={nav}
          selectedWorkItemId={selectedWorkItemId}
          onSelectWorkItem={id => {
            setSelectedWorkItemId(id);
            setSelectedRunId(null);
            detail.close();
          }}
          selectedRunId={selectedRunId}
          onSelectRun={selectRun}
          runDetail={detail.current && selectedRunId && detail.current.route === `${runRoute}/${encodeURIComponent(selectedRunId)}`
            ? detail.current : null}
          canQuery={canQuery}
          canAdvance={canAdvance}
          advanceDisabledReason={advanceDisabledReason}
          canCancelRun={canCancelRun}
          deletingSession={deletingSession}
          hasLaunchableItems={newItems.length > 0}
          getResumeState={sessionResumeState}
          onContinueSession={session => {
            if (!session.work_item_id) return;
            void hub.command(runRoute, {
              ...version,
              work_item_id: session.work_item_id,
              session_id: session.session_id,
              expected_session_version: session.version,
            }).then(outcome => {
              if (outcome.ok) {
                setSelectedRunId(null);
                summary.load(summaryRoute);
              }
            });
          }}
          onOpenReply={setReplyTarget}
          onResumeSpecialist={(role, sessionId) => {
            setSpecialistResume({ role, sessionId });
            setSubTab("specialist");
          }}
          onCancelRun={runId => { setCancelTarget({ runId }); setCancelReason(""); }}
          onDeleteSession={session => setDeleteTarget({
            sessionId: session.session_id,
            version: session.version,
            runIds: session.runs.map(r => r.run_id),
          })}
          onRunTerminal={runId => {
            if (!canQuery) return;
            summary.load(summaryRoute);
            detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
          }}
        />
      )}

      {subTab === "planning" && (
        <AgentPlanningTab
          hub={hub}
          task={task}
          agent={currentAgent}
          nav={nav}
          route={route}
          runRoute={runRoute}
          version={version}
          isMultiMode={isMultiMode}
          selectedWorkItemId={selectedWorkItemId}
          canQuery={canQuery}
          coordinatorRun={coordinatorRun}
          coordinatorResult={coordination.current?.route === coordinatorRoute ? coordination.current : null}
          coordinating={coordinating}
          coordinateDisabledReason={coordinateDisabledReason}
          advanceDisabledReason={advanceDisabledReason}
          onSelectWorkItem={id => {
            setSelectedWorkItemId(id);
            if (id) setSubTab("sessions");
          }}
          onOpenWorkspace={wsId => {
            const item = workspaceItems.find(entry => entry.workspace_id === wsId);
            if (item) {
              setSelectedWorkItemId(item.work_item_id);
              setSubTab("workspace");
            }
          }}
          onReloadSummary={() => summary.load(summaryRoute)}
        />
      )}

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

      {subTab === "workspace" && (
        <div className="ch-form-stack">
          {workspaceItems.length > 1 && (
            <div className="ch-filter-chips" role="tablist" aria-label="选择工作区">
              {workspaceItems.map(item => {
                const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
                return (
                  <button
                    key={item.work_item_id}
                    type="button"
                    className={`ch-filter-chip ${workspaceItem?.work_item_id === item.work_item_id ? "active" : ""}`}
                    onClick={() => setSelectedWorkItemId(item.work_item_id)}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          )}
          {workspaceItem ? (
            <WorkspaceControlDrawer
              key={workspaceItem.workspace_id}
              hub={hub}
              task={task}
              nav={nav}
              version={version}
              item={workspaceItem}
              onRefresh={() => summary.load(summaryRoute)}
            />
          ) : (
            <Callout tone="info">开发会话准备好工作区后，就可以在这里接管编辑。</Callout>
          )}
        </div>
      )}

      <AgentReplyModal
        target={replyTarget}
        busy={replySubmitting}
        disabled={!canAdvance}
        onClose={() => setReplyTarget(null)}
        onSubmit={async msg => {
          if (!replyTarget) return false;
          setReplySubmitting(true);
          const outcome = await hub.command(runRoute, {
            ...version,
            work_item_id: replyTarget.workItemId,
            session_id: replyTarget.sessionId,
            expected_session_version: replyTarget.version,
            human_message: msg,
          });
          setReplySubmitting(false);
          if (outcome.ok) {
            setSelectedRunId(null);
            summary.load(summaryRoute);
          }
          return outcome.ok;
        }}
      />

      <ConfirmDialog
        open={Boolean(cancelTarget)}
        title="确认取消本轮运行？"
        description={(
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定停止 Run <span className="ch-code-inline">{cancelTarget?.runId}</span>？
            </p>
            <label className="ch-field">
              <span className="ch-field-label">说明（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                placeholder="例如：方向偏了，先补充说明再继续"
                value={cancelReason}
                onChange={e => setCancelReason(e.target.value)}
              />
            </label>
          </div>
        )}
        confirmLabel="确认取消"
        busy={cancelling}
        onConfirm={() => void confirmCancelRun()}
        onCancel={() => { if (!cancelling) setCancelTarget(null); }}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除这个会话？"
        description={(
          <p style={{ margin: 0 }}>
            将删除会话 <span className="ch-code-inline">{deleteTarget?.sessionId}</span>（含 {deleteTarget?.runIds.length ?? 0} 条运行记录），工作区代码会保留。
          </p>
        )}
        confirmLabel="确认删除"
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
          onOpenModels={() => { setLaunchOpen(false); nav.openSettings("models"); }}
          onClose={() => setLaunchOpen(false)}
        />
      )}
    </div>
  );
}
