import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "./agent-contract.generated";
import { AgentSessionModal } from "./AgentSessionModal";
import { codeOf, sessionChanged, taskPath } from "./api";
import { AgentBudgetBar } from "./components/AgentBudgetBar";
import { AgentPlanningTab, type PlanningSection } from "./components/AgentPlanningTab";
import { AgentReplyModal, type AgentReplyTarget } from "./components/AgentReplyModal";
import { AgentSessionsSplit, type SessionResumeInfo } from "./components/AgentSessionsSplit";
import { AgentSpecialistAndRework } from "./components/AgentSpecialistAndRework";
import { ConfirmDialog } from "./components/ConfirmDialog";
import {
  IconChevronDown, IconCpu, IconEye, IconGitMerge, IconSliders, IconTasks,
} from "./components/Icons";
import { ModalShell } from "./components/ModalShell";
import { ErrorNotice, SegmentedControl } from "./components/Primitives";
import { shortenId, workItemName } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { statusInfo } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import "./styles/task-agent.css";
import type { CommandReceipt, Task } from "./types";
import type { Hub } from "./useHub";

function extractCreatedRunInfo(receipt?: CommandReceipt): { runId?: string; sessionId?: string } {
  const raw = receipt?.result;
  if (!raw || typeof raw !== "object") return {};
  const record = raw as Record<string, unknown>;
  const nestedRun = (record.run ?? record.agent_run) as Record<string, unknown> | undefined;
  const nestedSession = (record.session ?? record.agent_session) as Record<string, unknown> | undefined;
  const runId = typeof record.run_id === "string" && record.run_id
    ? record.run_id
    : typeof nestedRun?.run_id === "string" && nestedRun.run_id
      ? nestedRun.run_id
      : undefined;
  const sessionId = typeof record.session_id === "string" && record.session_id
    ? record.session_id
    : typeof nestedSession?.session_id === "string" && nestedSession.session_id
      ? nestedSession.session_id
      : undefined;
  return { runId, sessionId };
}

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
  const { project, availableActions, generation } = hub;
  const taskId = task?.task_id ?? "";
  const projectId = project?.project_id ?? null;
  const permissionRevision = hub.overview?.permission_revision ?? project?.permission_revision ?? null;
  const scope = useMemo(
    () => ({ generation, projectId, permissionRevision, taskId }),
    [generation, projectId, permissionRevision, taskId],
  );
  const canRead = availableActions.includes("operation.query")
    && availableActions.includes("resource.read");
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

type ViewTab = "sessions" | "specialist";

const PLANNING_MODAL_TITLES: Record<PlanningSection, string> = {
  work_plan: "调整分工与工作项规划",
  requirement: "变更需求与接口约定",
  composition: "组合候选与联调",
  all: "需求变更与多 Agent 协作",
};

export function AgentPanel({ hub, task, nav, progress, onOpenTakeover }: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  progress: ReturnType<typeof useAgentProgress>;
  onOpenTakeover?: (workItemId?: string) => void;
}) {
  const { availableActions } = hub;
  const taskId = task.task_id;
  const { scope, canRead, canQuery, summary, summaryRoute } = progress;
  const [selectedWorkItemId, setSelectedWorkItemId] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [followPending, setFollowPending] = useState(false);
  const followNextActiveRunRef = useRef(false);
  const pendingRunIdRef = useRef<string | null>(null);
  const pendingSessionIdRef = useRef<string | null>(null);
  const baselineRunIdsRef = useRef<Set<string>>(new Set());
  const handledCommandKeysRef = useRef<Set<string>>(new Set());
  const lastFeedbackSeqRef = useRef<number>(hub.lastFeedback?.seq ?? 0);
  const lastDetailCursor = useRef(hub.events[0]?.cursor ?? 0);
  const detail = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const coordination = useAgentQuery<AgentRunDetail>(scope, hub.query);
  const [launchOpen, setLaunchOpen] = useState(false);
  const [viewTab, setViewTab] = useState<ViewTab>("sessions");
  const [planningModal, setPlanningModal] = useState<PlanningSection | null>(null);
  const [specialistResume, setSpecialistResume] = useState<{ role: "reviewer" | "verifier"; sessionId: string } | null>(null);
  const [replyTarget, setReplyTarget] = useState<AgentReplyTarget | null>(null);
  const [submittedRepliesByRunId, setSubmittedRepliesByRunId] = useState<Record<string, string>>({});
  const [cancelTarget, setCancelTarget] = useState<{ runId: string } | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<{ sessionId: string; version: number; runIds: string[] } | null>(null);

  const runAction = useCommandAction(hub);
  const cancelRunAction = useCommandAction(hub);
  const deleteSessionAction = useCommandAction(hub);

  const route = taskPath(taskId);
  const runRoute = `${route}/agent-runs`;
  const currentAgent = canQuery ? summary.current?.value : undefined;
  const currentAgentRef = useRef<AgentSummary | undefined>(currentAgent);
  currentAgentRef.current = currentAgent;
  const isMultiMode = task.collaboration_mode === "multi" || task.work_items.length > 1;

  useEffect(() => {
    setSelectedWorkItemId(null);
    setSelectedRunId(null);
    setSelectedSessionId(null);
    setFollowPending(false);
    setPlanningModal(null);
    followNextActiveRunRef.current = false;
    pendingRunIdRef.current = null;
    pendingSessionIdRef.current = null;
    baselineRunIdsRef.current = new Set();
    runAction.clearError();
    cancelRunAction.clearError();
    deleteSessionAction.clearError();
    setCancelTarget(null);
    setCancelReason("");
    setDeleteTarget(null);
    setReplyTarget(null);
    setSubmittedRepliesByRunId({});
  }, [taskId, runAction.clearError, cancelRunAction.clearError, deleteSessionAction.clearError]);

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
  const canCoordinate = !coordinateDisabledReason;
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

  const selectRunManual = useCallback((runId: string, sessionId?: string) => {
    followNextActiveRunRef.current = false;
    pendingRunIdRef.current = null;
    pendingSessionIdRef.current = null;
    setFollowPending(false);
    setSelectedRunId(runId);
    if (sessionId) setSelectedSessionId(sessionId);
    if (canQuery) detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
  }, [canQuery, detail, runRoute]);

  const autoSelectRun = useCallback((runId: string, sessionId?: string) => {
    if (followNextActiveRunRef.current) return;
    setSelectedRunId(runId);
    if (sessionId) setSelectedSessionId(sessionId);
    if (canQuery) detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
  }, [canQuery, detail, runRoute]);

  const followCreatedRun = useCallback((
    receipt?: CommandReceipt,
    fallbackWorkItemId?: string,
    fallbackSessionId?: string,
  ) => {
    const { runId, sessionId } = extractCreatedRunInfo(receipt);
    const resolvedSessionId = sessionId ?? fallbackSessionId;
    if (receipt?.idempotency_key) {
      if (handledCommandKeysRef.current.has(receipt.idempotency_key)) {
        if (followNextActiveRunRef.current) {
          if (resolvedSessionId && !pendingSessionIdRef.current) {
            pendingSessionIdRef.current = resolvedSessionId;
            setSelectedSessionId(resolvedSessionId);
          }
          if (fallbackWorkItemId && selectedWorkItemId && selectedWorkItemId !== fallbackWorkItemId) {
            setSelectedWorkItemId(fallbackWorkItemId);
          }
        }
        return;
      }
      handledCommandKeysRef.current.add(receipt.idempotency_key);
      if (handledCommandKeysRef.current.size > 64) {
        const first = handledCommandKeysRef.current.values().next().value;
        if (first) handledCommandKeysRef.current.delete(first);
      }
    }
    baselineRunIdsRef.current = new Set(
      currentAgentRef.current?.sessions.flatMap(s => s.runs.map(r => r.run_id)) ?? [],
    );
    followNextActiveRunRef.current = true;
    pendingRunIdRef.current = runId ?? null;
    pendingSessionIdRef.current = resolvedSessionId ?? null;
    setFollowPending(true);
    if (resolvedSessionId) setSelectedSessionId(resolvedSessionId);
    if (fallbackWorkItemId && selectedWorkItemId && selectedWorkItemId !== fallbackWorkItemId) {
      setSelectedWorkItemId(fallbackWorkItemId);
    }
    if (runId) {
      setSelectedRunId(runId);
      if (canQuery) detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
    }
    if (canQuery) summary.load(summaryRoute);
  }, [canQuery, detail, runRoute, selectedWorkItemId, summary, summaryRoute]);

  useEffect(() => {
    const fb = hub.lastFeedback;
    if (!fb || fb.seq <= lastFeedbackSeqRef.current) return;
    lastFeedbackSeqRef.current = fb.seq;
    if (fb.method !== "POST" || fb.receipt.status >= 400) return;
    const isMyRunRoute = fb.route === runRoute
      || fb.route === `${route}/review-runs`
      || fb.route === `${route}/verification-runs`;
    if (!isMyRunRoute) return;
    followCreatedRun(fb.receipt);
  }, [hub.lastFeedback, runRoute, route, followCreatedRun]);

  useEffect(() => {
    if (!currentAgent || !followNextActiveRunRef.current) return;
    const targetRunId = pendingRunIdRef.current;
    const targetSessionId = pendingSessionIdRef.current;

    if (targetRunId) {
      const matchedSession = currentAgent.sessions.find(s =>
        s.runs.some(r => r.run_id === targetRunId),
      );
      if (matchedSession) {
        setSelectedSessionId(matchedSession.session_id);
        if (selectedWorkItemId && matchedSession.work_item_id && matchedSession.work_item_id !== selectedWorkItemId) {
          setSelectedWorkItemId(matchedSession.work_item_id);
        }
        setSelectedRunId(targetRunId);
        const expectedRoute = `${runRoute}/${encodeURIComponent(targetRunId)}`;
        if (canQuery && detail.current?.route !== expectedRoute) {
          detail.load(expectedRoute);
        }
        followNextActiveRunRef.current = false;
        pendingRunIdRef.current = null;
        pendingSessionIdRef.current = null;
        setFollowPending(false);
      }
      return;
    }

    const candidateSessions = targetSessionId
      ? currentAgent.sessions.filter(s => s.session_id === targetSessionId)
      : currentAgent.sessions;
    const freshRuns = candidateSessions.flatMap(session =>
      session.runs
        .filter(run => !baselineRunIdsRef.current.has(run.run_id))
        .map(run => ({ session, run })),
    );
    const activeRuns = candidateSessions.flatMap(session =>
      session.runs
        .filter(run => run.state === "running" || run.state === "queued")
        .map(run => ({ session, run })),
    );
    const picked = freshRuns.find(x => x.run.state === "running" || x.run.state === "queued")
      ?? freshRuns[0]
      ?? activeRuns[0];
    if (picked) {
      setSelectedSessionId(picked.session.session_id);
      if (selectedWorkItemId && picked.session.work_item_id && picked.session.work_item_id !== selectedWorkItemId) {
        setSelectedWorkItemId(picked.session.work_item_id);
      }
      setSelectedRunId(picked.run.run_id);
      if (canQuery) detail.load(`${runRoute}/${encodeURIComponent(picked.run.run_id)}`);
      followNextActiveRunRef.current = false;
      pendingSessionIdRef.current = null;
      setFollowPending(false);
    }
  }, [currentAgent, canQuery, runRoute, selectedWorkItemId]);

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
    const role = session.policy?.role;
    const isCoordinator = role === "coordinator";
    const nonDeveloper = !!session.policy && role !== "developer" && !isCoordinator;

    let coordinatorOk = false;
    let reason: string | undefined;
    if (isCoordinator && session.work_item_id) {
      const work = task.work_items.find(w => w.work_item_id === session.work_item_id);
      const summaryItem = currentAgent?.work_items.find(w => w.work_item_id === session.work_item_id);
      const ownerSessionId = work?.owner_session_id ?? summaryItem?.owner_session_id ?? null;
      const workItemActive = currentAgent?.sessions.some(other =>
        other.work_item_id === session.work_item_id
        && other.runs.some(r => r.state === "queued" || r.state === "running"),
      ) ?? false;
      const workItemWaiting = currentAgent?.waits.some(w =>
        currentAgent.sessions.some(other =>
          other.work_item_id === session.work_item_id
          && other.runs.some(r => r.run_id === w.from_run_id),
        ),
      ) ?? false;
      if (!work) {
        reason = "未找到关联的工作项";
      } else if (work.assignment && work.assignment.key !== "integration") {
        reason = "分工已更新，请到分工规划重新发起协调";
      } else if (work.assignment && work.state !== "blocked") {
        reason = "仅在集成工作项等待开发交付时可继续协调";
      } else if (!work.assignment && !["pending", "ready", "running", "submitted"].includes(work.state)) {
        reason = "关联工作项当前不可继续协调";
      } else if (ownerSessionId !== null && ownerSessionId !== session.session_id) {
        reason = "该工作项已由开发会话负责，请到分工规划重新发起协调";
      } else if (workItemActive) {
        reason = "该工作项已有运行中的轮次";
      } else if (workItemWaiting) {
        reason = "该工作项有等待中的后台操作";
      } else {
        coordinatorOk = true;
      }
    }

    const ok = !!session.work_item_id && !!session.policy && !terminal && !active && !waiting
      && (isCoordinator ? coordinatorOk : (!nonDeveloper && launchItems.some(item => item.work_item_id === session.work_item_id)));
    const specialistResumable = !!session.work_item_id
      && (role === "reviewer" || role === "verifier")
      && !terminal && !active && !waiting;
    return { waiting, active, terminal, nonDeveloper, ok, specialistResumable, reason };
  }, [currentAgent, launchItems, task.work_items]);

  const resumableSession = useMemo(() => {
    if (!currentAgent) return null;
    const latestRunOf = (session: AgentSummary["sessions"][number]) =>
      [...session.runs].sort((a, b) =>
        (Date.parse(b.created_at) - Date.parse(a.created_at)) || b.run_id.localeCompare(a.run_id),
      )[0];
    const candidates = currentAgent.sessions.filter(session => {
      if (selectedWorkItemId && session.work_item_id !== selectedWorkItemId) return false;
      if (!sessionResumeState(session).ok) return false;
      if (session.policy?.role === "coordinator") {
        const latestRun = latestRunOf(session);
        if (!latestRun) return false;
        const alreadyProducedOutput = latestRun.state === "succeeded"
          && (latestRun.reason_code === "agent_plan_ready"
            || latestRun.reason_code === "agent_rework_suggested"
            || latestRun.reason_code === "agent_proposal_decided");
        return !alreadyProducedOutput;
      }
      return !currentAgent.work_items.some(item => item.work_item_id === session.work_item_id
        && (item.blocked_reason === "rework_needs_decision" || item.state === "submitted"));
    });
    if (candidates.length === 0) return null;
    if (selectedSessionId) {
      const selected = candidates.find(session => session.session_id === selectedSessionId);
      if (selected) return selected;
    }
    const developer = candidates.find(session => session.policy?.role === "developer");
    if (developer) return developer;
    const failedCoordinator = candidates.find(session =>
      session.policy?.role === "coordinator"
      && session.runs.some(run => run.state === "failed" || run.state === "interrupted"),
    );
    return failedCoordinator ?? candidates[0];
  }, [currentAgent, selectedWorkItemId, selectedSessionId, sessionResumeState]);

  const resumableLabel = useMemo(() => {
    if (!resumableSession?.work_item_id) return undefined;
    const work = task.work_items.find(w => w.work_item_id === resumableSession.work_item_id);
    if (resumableSession.policy?.role === "coordinator") {
      return work?.assignment?.key ? `协调 · ${workItemName(work.assignment.key)}` : "协调规划";
    }
    if (work?.assignment?.key) return workItemName(work.assignment.key);
    return isMultiMode ? shortenId(resumableSession.work_item_id, 6, 4) : "单人开发";
  }, [resumableSession, task.work_items, isMultiMode]);

  const canCancelRun = hub.can("task.command")
    && task.state === "active"
    && task.input_status === "valid"
    && !task.ordinary_progress_closed
    && !task.cancellation;

  const cancelling = cancelRunAction.running;
  const deletingSession = deleteSessionAction.running;
  const replySubmitting = Boolean(replyTarget && runAction.isRunning(`reply:${replyTarget.sessionId}`));

  const renderPendingRetry = (action: ReturnType<typeof useCommandAction>) => {
    const pending = action.pendingConflict
      ? hub.pending.find(item => item.idempotency_key === action.pendingConflict!.idempotency_key) ?? null
      : null;
    if (!pending) return undefined;
    const retryBusy = hub.isBusy(`retry:${pending.idempotency_key}`);
    return (
      <button
        type="button"
        className="ch-btn ch-btn-sm"
        disabled={retryBusy}
        onClick={() => {
          void hub.retry(pending).then(outcome => {
            if (outcome.ok) action.clearError();
            else if (outcome.error) action.setError(outcome.error);
          });
        }}
      >
        {retryBusy ? "核对中…" : "核对结果"}
      </button>
    );
  };

  const continueSession = async (session: AgentSummary["sessions"][number]) => {
    if (!session.work_item_id) return;
    const actionKey = `continue:${session.session_id}`;
    if (runAction.isRunning(actionKey)) return;
    const outcome = await runAction.run(runRoute, {
      ...version,
      work_item_id: session.work_item_id,
      role: session.policy?.role ?? "developer",
      session_id: session.session_id,
      expected_session_version: session.version,
    }, "POST", {
      actionKey,
      lockKey: `agent-run:${session.session_id}`,
    });
    if (outcome.ok) {
      followCreatedRun(outcome.receipt, session.work_item_id, session.session_id);
    }
  };

  const confirmCancelRun = async () => {
    if (!cancelTarget || cancelling) return;
    const targetRunId = cancelTarget.runId;
    const body: Record<string, unknown> = { ...version };
    if (cancelReason.trim()) body.reason = cancelReason.trim();
    const outcome = await cancelRunAction.run(
      `${runRoute}/${encodeURIComponent(targetRunId)}/cancel`,
      body,
      "POST",
      {
        actionKey: `cancel:${targetRunId}`,
        lockKey: `agent-run-cancel:${targetRunId}`,
      },
    );
    if (outcome.ok) {
      const targetPath = `${runRoute}/${encodeURIComponent(targetRunId)}`;
      setCancelTarget(null);
      setCancelReason("");
      summary.load(summaryRoute);
      if (detail.current?.route === targetPath) detail.load(targetPath);
    }
  };

  const confirmDeleteSession = async () => {
    if (!deleteTarget || deletingSession) return;
    const target = deleteTarget;
    const outcome = await deleteSessionAction.run(
      `${route}/agent-sessions/${encodeURIComponent(target.sessionId)}/delete`,
      { ...version, expected_session_version: target.version },
      "POST",
      {
        actionKey: `delete:${target.sessionId}`,
        lockKey: `agent-session-delete:${target.sessionId}`,
      },
    );
    if (outcome.ok) {
      if (replyTarget?.sessionId === target.sessionId) setReplyTarget(null);
      if (selectedSessionId === target.sessionId) setSelectedSessionId(null);
      if (selectedRunId && target.runIds.includes(selectedRunId)) {
        followNextActiveRunRef.current = false;
        pendingRunIdRef.current = null;
        pendingSessionIdRef.current = null;
        setFollowPending(false);
        setSelectedRunId(null);
        detail.close();
      }
      setDeleteTarget(null);
      summary.load(summaryRoute);
    }
  };

  const handleSelectWorkItem = useCallback((id: string | null) => {
    followNextActiveRunRef.current = false;
    pendingRunIdRef.current = null;
    pendingSessionIdRef.current = null;
    setFollowPending(false);
    setSelectedWorkItemId(id);
    setSelectedSessionId(null);
    setSelectedRunId(null);
    detail.close();
  }, [detail]);

  const notices: string[] = [];
  if (!canRead) notices.push("当前账号没有读取 Agent 状态的权限。");
  if (canRead && !availableActions.includes("workspace.write")) {
    notices.push("当前账号没有工作区写入权限，只能查看，无法启动或修改分工。");
  }
  if (currency !== "USD" && currency !== "CNY") {
    notices.push(`当前计费仅支持 USD/CNY，本任务币种为 ${currency}。`);
  }
  if (currentAgent?.truncated) {
    notices.push("会话列表较长，部分旧记录未完整列出。");
  }

  const workspaceItems = currentAgent?.work_items.filter(item => item.workspace_id) ?? [];
  const topContinuing = Boolean(resumableSession && runAction.isRunning(`continue:${resumableSession.session_id}`));
  const resumableIsCoordinator = resumableSession?.policy?.role === "coordinator";
  const topCanContinue = resumableIsCoordinator ? canCoordinate : canAdvance;
  const topContinueDisabledReason = topContinuing
    ? "正在提交继续推进请求…"
    : (resumableIsCoordinator ? coordinateDisabledReason : advanceDisabledReason);
  const replyIsCoordinator = replyTarget?.role === "coordinator";

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <AgentBudgetBar
        task={task}
        agent={currentAgent}
        resumable={Boolean(resumableSession?.work_item_id)}
        resumableLabel={resumableLabel}
        canAdvance={topCanContinue && !topContinuing}
        advanceDisabledReason={topContinueDisabledReason}
        canLaunch={canLaunch}
        launchDisabledReason={advanceDisabledReason ?? (coordinating && task.work_items.length === 1
          ? "协调 Agent 正在拆分方案" : "请继续已有会话，或选择可启动的工作项")}
        canQuery={canQuery}
        loading={Boolean(summary.current?.loading)}
        refreshDisabledReason={!canRead ? "没有读取状态权限" : undefined}
        onContinue={() => {
          if (resumableSession) void continueSession(resumableSession);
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
      {runAction.error && (
        <ErrorNotice
          code={runAction.error}
          prefix="推进 Agent 会话失败"
          action={renderPendingRetry(runAction)}
        />
      )}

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

      <div className="ch-agent-toolbar-bar">
        <SegmentedControl
          value={viewTab}
          onChange={setViewTab}
          ariaLabel="开发视图切换"
          options={[
            { value: "sessions", label: "会话与运行", icon: <IconCpu size={13} /> },
            { value: "specialist", label: "审查与返工", icon: <IconEye size={13} /> },
          ]}
        />

        {!isMultiMode && (
          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPlanningModal("requirement")}
            >
              <IconTasks size={12} />
              <span>需求变更</span>
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPlanningModal("work_plan")}
            >
              <IconSliders size={12} />
              <span>拆分为多 Agent</span>
            </button>
          </div>
        )}
      </div>

      {isMultiMode && viewTab === "sessions" && currentAgent && (
        <div className="ch-agent-workitem-strip">
          <div className="ch-filter-chips" role="tablist" aria-label="按工作项筛选会话">
            <button
              type="button"
              role="tab"
              aria-selected={selectedWorkItemId === null}
              className={`ch-filter-chip ${selectedWorkItemId === null ? "active" : ""}`}
              onClick={() => handleSelectWorkItem(null)}
            >
              全部 ({currentAgent.sessions.length})
            </button>
            {currentAgent.work_items.map(item => {
              const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
              const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
              const count = currentAgent.sessions.filter(s => s.work_item_id === item.work_item_id).length;
              return (
                <button
                  key={item.work_item_id}
                  type="button"
                  role="tab"
                  aria-selected={selectedWorkItemId === item.work_item_id}
                  className={`ch-filter-chip ${selectedWorkItemId === item.work_item_id ? "active" : ""}`}
                  onClick={() => handleSelectWorkItem(item.work_item_id)}
                >
                  {label} ({count})
                </button>
              );
            })}
          </div>

          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPlanningModal("work_plan")}
            >
              <IconSliders size={12} />
              <span>调整分工</span>
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPlanningModal("requirement")}
            >
              <IconTasks size={12} />
              <span>需求变更</span>
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPlanningModal("composition")}
            >
              <IconGitMerge size={12} />
              <span>代码组合</span>
            </button>
          </div>
        </div>
      )}

      {viewTab === "sessions" && currentAgent && (
        <AgentSessionsSplit
          hub={hub}
          task={task}
          agent={currentAgent}
          nav={nav}
          selectedWorkItemId={selectedWorkItemId}
          selectedSessionId={selectedSessionId}
          selectedRunId={selectedRunId}
          followPending={followPending}
          onSelectRun={selectRunManual}
          onAutoSelectRun={autoSelectRun}
          runDetail={detail.current && selectedRunId && detail.current.route === `${runRoute}/${encodeURIComponent(selectedRunId)}`
            ? detail.current : null}
          canQuery={canQuery}
          canAdvance={canAdvance}
          advanceDisabledReason={advanceDisabledReason}
          canCoordinate={canCoordinate}
          coordinateDisabledReason={coordinateDisabledReason}
          canCancelRun={canCancelRun}
          deletingSession={deletingSession}
          isContinuingSession={sessionId => runAction.isRunning(`continue:${sessionId}`) || runAction.isRunning(`reply:${sessionId}`)}
          isCancellingRun={runId => cancelRunAction.isRunning(`cancel:${runId}`)}
          isDeletingSession={sessionId => deleteSessionAction.isRunning(`delete:${sessionId}`)}
          hasLaunchableItems={newItems.length > 0}
          submittedRepliesByRunId={submittedRepliesByRunId}
          getResumeState={sessionResumeState}
          onContinueSession={session => { void continueSession(session); }}
          onOpenReply={setReplyTarget}
          onResumeSpecialist={(role, sessionId) => {
            setSpecialistResume({ role, sessionId });
            setViewTab("specialist");
          }}
          onCancelRun={runId => {
            cancelRunAction.clearError();
            setCancelTarget({ runId });
            setCancelReason("");
          }}
          onDeleteSession={session => {
            deleteSessionAction.clearError();
            setDeleteTarget({
              sessionId: session.session_id,
              version: session.version,
              runIds: session.runs.map(r => r.run_id),
            });
          }}
          onRunTerminal={runId => {
            if (!canQuery) return;
            summary.load(summaryRoute);
            detail.load(`${runRoute}/${encodeURIComponent(runId)}`);
          }}
        />
      )}

      {viewTab === "specialist" && currentAgent && (
        <AgentSpecialistAndRework
          hub={hub}
          task={task}
          nav={nav}
          agent={currentAgent}
          version={version}
          currency={currency}
          initialResumeTarget={specialistResume}
          onClearResumeTarget={() => setSpecialistResume(null)}
          onRunQueued={receipt => {
            setSpecialistResume(null);
            followCreatedRun(receipt);
            setViewTab("sessions");
          }}
        />
      )}

      <ModalShell
        open={planningModal !== null}
        title={planningModal ? PLANNING_MODAL_TITLES[planningModal] : ""}
        size="xl"
        closeOnBackdrop
        onClose={() => setPlanningModal(null)}
      >
        {planningModal && (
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
            section={planningModal}
            onSelectWorkItem={id => {
              handleSelectWorkItem(id);
              if (id) setPlanningModal(null);
            }}
            onOpenWorkspace={wsId => {
              const item = workspaceItems.find(entry => entry.workspace_id === wsId);
              if (item) {
                setPlanningModal(null);
                onOpenTakeover?.(item.work_item_id);
              }
            }}
            onCoordinatorStarted={(receipt, workItemId, sessionId) => {
              followCreatedRun(receipt, workItemId, sessionId);
            }}
            onReloadSummary={() => summary.load(summaryRoute)}
          />
        )}
      </ModalShell>

      <AgentReplyModal
        target={replyTarget}
        busy={replySubmitting}
        disabled={replyIsCoordinator ? !canCoordinate : !canAdvance}
        disabledReason={replyIsCoordinator ? coordinateDisabledReason : advanceDisabledReason}
        onClose={() => setReplyTarget(null)}
        onSubmit={async msg => {
          if (!replyTarget) return false;
          const target = replyTarget;
          const outcome = await runAction.run(runRoute, {
            ...version,
            work_item_id: target.workItemId,
            role: target.role ?? "developer",
            session_id: target.sessionId,
            expected_session_version: target.version,
            human_message: msg,
          }, "POST", {
            actionKey: `reply:${target.sessionId}`,
            lockKey: `agent-run:${target.sessionId}`,
            suppressErrorToast: false,
          });
          if (outcome.ok) {
            const { runId } = extractCreatedRunInfo(outcome.receipt);
            if (runId) {
              setSubmittedRepliesByRunId(prev => ({ ...prev, [runId]: msg }));
            }
            followCreatedRun(outcome.receipt, target.workItemId, target.sessionId);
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
                disabled={cancelling}
                placeholder="例如：方向偏了，先补充说明再继续"
                value={cancelReason}
                onChange={e => setCancelReason(e.target.value)}
              />
            </label>
            {cancelRunAction.error && (
              <ErrorNotice
                code={cancelRunAction.error}
                prefix="取消本轮运行失败"
                action={renderPendingRetry(cancelRunAction)}
              />
            )}
          </div>
        )}
        confirmLabel="确认取消"
        busy={cancelling}
        onConfirm={() => void confirmCancelRun()}
        onCancel={() => {
          if (!cancelling) {
            cancelRunAction.clearError();
            setCancelTarget(null);
          }
        }}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除这个会话？"
        description={(
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              将删除会话 <span className="ch-code-inline">{deleteTarget?.sessionId}</span>（含 {deleteTarget?.runIds.length ?? 0} 条运行记录），工作区代码会保留。
            </p>
            {deleteSessionAction.error && (
              <ErrorNotice
                code={deleteSessionAction.error}
                prefix="删除会话失败"
                action={renderPendingRetry(deleteSessionAction)}
              />
            )}
          </div>
        )}
        confirmLabel="确认删除"
        busy={deletingSession}
        onConfirm={() => void confirmDeleteSession()}
        onCancel={() => {
          if (!deletingSession) {
            deleteSessionAction.clearError();
            setDeleteTarget(null);
          }
        }}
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
