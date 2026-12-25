import { useEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { AgentRunDetailView, AgentWaitCard, AgentWorkItemCard } from "../AgentFacts";
import { parseNumberSafe, shortenId } from "../lib/format";
import { apiProtocolShortLabel, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import { explainCode, ROLE_LABELS, statusInfo } from "../lib/status";
import type { Task } from "../types";
import type { Hub } from "../useHub";
import type { AgentReplyTarget } from "./AgentReplyModal";
import { AgentMessages } from "./AgentMessages";
import { AgentRunLiveStream, formatDurationMs } from "./AgentRunLiveStream";
import {
  IconChevronDown, IconClose, IconCode, IconCpu, IconMore, IconPlay, IconRefresh, IconTrash, IconWrench,
} from "./Icons";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

function stripMarkdownPreview(raw: string): string {
  return raw
    .replace(/```[\s\S]*?```/g, " [代码片段] ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^[#>*\-\d.\s]+/gm, "")
    .replace(/[*_~]+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

export interface SessionResumeInfo {
  waiting: boolean;
  active: boolean;
  terminal: boolean;
  nonDeveloper: boolean;
  ok: boolean;
  specialistResumable: boolean;
  reason?: string;
}

function RunProgress({ run }: { run: AgentRunDetail }) {
  const results = run.tool_timeline.filter(event => event.kind === "return");
  const check = results.find(event => [
    "workspace.run_test", "workspace.run_lint", "workspace.http_probe",
  ].includes(event.tool_name));
  const candidate = results.find(event => event.tool_name === "workspace.submit_candidate"
    || event.operation_id?.startsWith("workspace-candidate-"));
  const build = results.find(event => event.tool_name.startsWith("build.") || event.operation_id?.startsWith("build-operation-"));
  const verification = results.find(event => ["verification.finalize", "verification.result"].includes(event.tool_name));
  const labels: Record<string, string> = {
    check_passed: "通过", operation_succeeded: "已完成", operation_failed: "失败",
    operation_accepted: "已提交，待确认", operation_running: "进行中", operation_result_registered: "已记录结果",
    tool_result_unknown: "待核对", tool_request_rejected: "请求被拒绝", tool_result_recorded: "已记录",
    verification_passed: "通过", verification_failed: "未通过", verification_unusable: "报告暂不可用",
  };
  const outcome = (summary?: string | null) => summary
    ? labels[summary] ?? explainCode(summary).title
    : run.truncated ? "可见记录中未找到" : "本轮无结果";
  const stages = [
    ["AI 本轮", run.reason_code === "agent_workspace_preparing" ? "已提交准备，未调用模型"
      : run.state === "succeeded" ? "本轮结束" : statusInfo(run.state, "run").label],
    ["最近自测", outcome(check?.summary)],
    ["保存候选", run.reason_code === "agent_candidate_ready" && run.evidence_refs.length
      ? "已保存" : outcome(candidate?.summary)],
    ["构建", outcome(build?.summary)],
    ["正式验收", verification ? outcome(verification.summary)
      : run.verification_report_id ? "已关联报告" : outcome()],
  ];
  return (
    <dl className="ch-kv-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(112px, 1fr))" }}>
      {stages.map(([label, value]) => (
        <div className="ch-kv-item" key={label}><dt>{label}</dt><dd>{value}</dd></div>
      ))}
    </dl>
  );
}

export function AgentSessionsSplit({
  hub,
  task,
  agent,
  nav,
  selectedWorkItemId,
  selectedSessionId,
  selectedRunId,
  followPending = false,
  onSelectRun,
  onAutoSelectRun,
  runDetail,
  canQuery,
  canAdvance,
  advanceDisabledReason,
  canCoordinate,
  coordinateDisabledReason,
  canCancelRun,
  deletingSession,
  isContinuingSession,
  isCancellingRun,
  isDeletingSession,
  hasLaunchableItems,
  submittedRepliesByRunId,
  getResumeState,
  onContinueSession,
  onOpenReply,
  onResumeSpecialist,
  onCancelRun,
  onDeleteSession,
  onRunTerminal,
}: {
  hub: Hub;
  task: Task;
  agent: AgentSummary;
  nav: AppNavigation;
  selectedWorkItemId: string | null;
  onSelectWorkItem?: (id: string | null) => void;
  selectedSessionId?: string | null;
  selectedRunId: string | null;
  followPending?: boolean;
  onSelectRun: (runId: string, sessionId?: string) => void;
  onAutoSelectRun?: (runId: string, sessionId?: string) => void;
  runDetail: { loading: boolean; value?: AgentRunDetail; error?: string } | null;
  canQuery: boolean;
  canAdvance: boolean;
  advanceDisabledReason?: string;
  canCoordinate?: boolean;
  coordinateDisabledReason?: string;
  canCancelRun: boolean;
  deletingSession: boolean;
  isContinuingSession?: (sessionId: string) => boolean;
  isCancellingRun?: (runId: string) => boolean;
  isDeletingSession?: (sessionId: string) => boolean;
  hasLaunchableItems: boolean;
  submittedRepliesByRunId?: Record<string, string>;
  getResumeState: (session: AgentSummary["sessions"][number]) => SessionResumeInfo;
  onContinueSession: (session: AgentSummary["sessions"][number]) => void;
  onOpenReply: (target: AgentReplyTarget) => void;
  onResumeSpecialist: (role: "reviewer" | "verifier", sessionId: string) => void;
  onCancelRun: (runId: string) => void;
  onDeleteSession: (session: AgentSummary["sessions"][number]) => void;
  onRunTerminal: (runId: string) => void;
}) {
  const currency = task.declaration.budget.currency;
  const [openMenuSessionId, setOpenMenuSessionId] = useState<string | null>(null);
  const menuContainerRef = useRef<HTMLDivElement | null>(null);

  const visibleSessions = useMemo(
    () => selectedWorkItemId
      ? agent.sessions.filter(s => s.work_item_id === selectedWorkItemId)
      : agent.sessions,
    [agent.sessions, selectedWorkItemId],
  );

  const visibleWaits = useMemo(
    () => agent.waits.filter(wait =>
      visibleSessions.some(s => s.runs.some(r => r.run_id === wait.from_run_id)),
    ),
    [agent.waits, visibleSessions],
  );

  const allRuns = useMemo(
    () => visibleSessions.flatMap(session => session.runs.map(run => ({ session, run }))),
    [visibleSessions],
  );

  // 为每个会话内的轮次按创建时间升序分配「第 N 轮」序号，并兼容列表截断与工作区准备后的首轮开发
  const runMetaByRunId = useMemo(() => {
    const map = new Map<string, {
      roundNumber: number;
      previousRun: AgentSummary["sessions"][number]["runs"][number] | null;
      firstModelTurnAfterPrepare: boolean;
    }>();
    for (const session of agent.sessions) {
      const sorted = [...session.runs].sort((a, b) =>
        (Date.parse(a.created_at) - Date.parse(b.created_at)) || a.run_id.localeCompare(b.run_id),
      );
      const hasActiveRun = sorted.some(run => run.state === "running" || run.state === "queued");
      const totalRuns = Math.max(sorted.length, session.version + (hasActiveRun ? 1 : 0));
      const offset = Math.max(0, totalRuns - sorted.length);
      sorted.forEach((run, index) => {
        const roundNumber = offset + index + 1;
        const previousRun = index > 0 ? sorted[index - 1] : null;
        const hadEarlierModelTurn = offset > 0 || sorted.slice(0, index).some(
          prev => prev.request_count > 0 || prev.reason_code !== "agent_workspace_preparing",
        );
        const firstModelTurnAfterPrepare = index > 0
          && !hadEarlierModelTurn
          && previousRun?.reason_code === "agent_workspace_preparing";
        map.set(run.run_id, { roundNumber, previousRun, firstModelTurnAfterPrepare });
      });
    }
    return map;
  }, [agent.sessions]);

  // 仅当存在运行中的轮次时启动 1 秒计时器，驱动左侧耗时实时更新
  const hasLiveRun = useMemo(
    () => allRuns.some(({ run }) => (run.state === "running" || run.state === "queued") && !!run.started_at),
    [allRuns],
  );
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!hasLiveRun) return;
    setNowMs(Date.now());
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [hasLiveRun]);

  // 关闭 ... 菜单的外部点击与 Esc 监听
  useEffect(() => {
    if (!openMenuSessionId) return;
    const onPointerDown = (e: MouseEvent) => {
      if (menuContainerRef.current && !menuContainerRef.current.contains(e.target as Node)) {
        setOpenMenuSessionId(null);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpenMenuSessionId(null);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [openMenuSessionId]);

  // 仅当未等待新 Run 出现、且当前未选中有效 Run 时，默认选中活跃或最新 Run
  useEffect(() => {
    if (followPending || allRuns.length === 0) return;
    if (selectedRunId && allRuns.some(item => item.run.run_id === selectedRunId)) return;
    const live = allRuns.find(item => item.run.state === "running" || item.run.state === "queued");
    const target = live ?? allRuns[0];
    (onAutoSelectRun ?? onSelectRun)(target.run.run_id, target.session.session_id);
  }, [allRuns, selectedRunId, followPending, onAutoSelectRun, onSelectRun]);

  const activeEntry = allRuns.find(item => item.run.run_id === selectedRunId) ?? null;
  const selectedWorkItem = selectedWorkItemId
    ? agent.work_items.find(w => w.work_item_id === selectedWorkItemId) ?? null
    : agent.work_items.length === 1 ? agent.work_items[0] : null;
  const activeWorkItem = activeEntry?.session.work_item_id
    ? agent.work_items.find(w => w.work_item_id === activeEntry.session.work_item_id) ?? selectedWorkItem
    : selectedWorkItem;

  const activeRunLatencyTotal = useMemo(() => {
    const detail = runDetail?.value;
    if (!detail) return null;
    let sum = 0;
    let count = 0;
    for (const req of detail.requests) {
      if (req.latency_ms != null && Number.isFinite(req.latency_ms)) {
        sum += req.latency_ms;
        count += 1;
      }
    }
    return count > 0 ? sum : null;
  }, [runDetail?.value]);

  const getRunDurationLabel = (run: AgentSummary["sessions"][number]["runs"][number]): string | null => {
    if (runDetail?.value?.run_id === run.run_id && activeRunLatencyTotal != null) {
      return formatDurationMs(activeRunLatencyTotal);
    }
    if ((run.state === "running" || run.state === "queued") && run.started_at) {
      const started = Date.parse(run.started_at);
      if (Number.isFinite(started)) {
        return formatDurationMs(Math.max(0, nowMs - started));
      }
    }
    return null;
  };

  const goalForWorkItem = (workItemId?: string | null): string | null => {
    const taskItem = workItemId ? task.work_items.find(w => w.work_item_id === workItemId) : undefined;
    const summaryItem = workItemId ? agent.work_items.find(w => w.work_item_id === workItemId) : undefined;
    return taskItem?.goal || summaryItem?.goal || task.declaration.goal || null;
  };

  const activeWorkItemPrompt = useMemo(
    () => activeEntry ? goalForWorkItem(activeEntry.session.work_item_id) : null,
    [activeEntry, task.work_items, agent.work_items, task.declaration.goal],
  );

  const activeRunMeta = activeEntry ? runMetaByRunId.get(activeEntry.run.run_id) : undefined;
  const activeRoundNumber = activeEntry ? (activeRunMeta?.roundNumber ?? 1) : null;
  const activeRoleLabel = activeEntry?.session.policy
    ? (ROLE_LABELS[activeEntry.session.policy.role] ?? activeEntry.session.policy.role)
    : "开发";

  const pendingSession = !activeEntry && followPending && selectedSessionId
    ? agent.sessions.find(s => s.session_id === selectedSessionId) ?? null
    : null;
  const pendingLatestRun = useMemo(() => {
    if (!pendingSession || pendingSession.runs.length === 0) return null;
    return [...pendingSession.runs].sort((a, b) =>
      (Date.parse(b.created_at) - Date.parse(a.created_at)) || b.run_id.localeCompare(a.run_id),
    )[0] ?? null;
  }, [pendingSession]);
  const pendingRoundNumber = pendingSession
    ? Math.max(pendingSession.runs.length, pendingSession.version) + 1
    : 1;
  const pendingRoleLabel = pendingSession?.policy
    ? (ROLE_LABELS[pendingSession.policy.role] ?? pendingSession.policy.role)
    : "开发";

  const rightRunId = activeEntry?.run.run_id ?? (followPending ? selectedRunId : null);
  const effectivePolicy = activeEntry?.session.policy ?? pendingSession?.policy ?? null;
  const effectiveRoundNumber = activeEntry ? (activeRoundNumber ?? 1) : pendingRoundNumber;
  const effectiveRoleLabel = activeEntry ? activeRoleLabel : pendingRoleLabel;

  const effectivePromptMeta = useMemo(() => {
    const buildContinuationMeta = (
      roundNum: number,
      runId: string,
      prevRun: AgentSummary["sessions"][number]["runs"][number] | null,
      firstModelAfterPrepare: boolean,
      workItemId?: string | null,
    ): {
      kind: "prompt" | "continuation";
      heading: string;
      tag: string | null;
      text: string | null;
      previousSummary: string | null;
    } => {
      if (roundNum <= 1) {
        return {
          kind: "prompt",
          heading: "首轮任务指令",
          tag: null,
          text: workItemId !== undefined ? goalForWorkItem(workItemId) : (selectedWorkItem?.goal || task.declaration.goal || null),
          previousSummary: null,
        };
      }
      if (firstModelAfterPrepare) {
        return {
          kind: "prompt",
          heading: `第 ${roundNum} 轮 · 工作区已就绪，开始开发`,
          tag: "工作区已就绪",
          text: goalForWorkItem(workItemId),
          previousSummary: null,
        };
      }
      const isWaitContinuation = runId.startsWith("agent-cont-");
      const prevSummary = prevRun?.handoff_summary ? stripMarkdownPreview(prevRun.handoff_summary) : null;
      return {
        kind: "continuation",
        heading: `第 ${roundNum} 轮 · 续跑上下文`,
        tag: isWaitContinuation ? "等待完成后继续" : "沿用原会话",
        text: isWaitContinuation
          ? `等待的操作或回复已返回，从第 ${roundNum - 1} 轮已保存进度继续。`
          : `从第 ${roundNum - 1} 轮已保存进度继续，沿用原会话上下文。`,
        previousSummary: prevSummary || null,
      };
    };

    if (activeEntry) {
      return buildContinuationMeta(
        activeRoundNumber ?? 1,
        activeEntry.run.run_id,
        activeRunMeta?.previousRun ?? null,
        Boolean(activeRunMeta?.firstModelTurnAfterPrepare),
        activeEntry.session.work_item_id,
      );
    }
    if (rightRunId) {
      const pendingAfterPrepare = Boolean(
        pendingSession
        && pendingSession.version <= pendingSession.runs.length
        && pendingSession.runs.length > 0
        && pendingSession.runs.every(r => r.request_count === 0 && r.reason_code === "agent_workspace_preparing"),
      );
      return buildContinuationMeta(
        pendingRoundNumber,
        rightRunId,
        pendingLatestRun,
        pendingAfterPrepare,
        pendingSession?.work_item_id ?? selectedWorkItem?.work_item_id,
      );
    }
    return {
      kind: "prompt" as const,
      heading: "本轮指令 / 目标",
      tag: null,
      text: activeWorkItemPrompt,
      previousSummary: null,
    };
  }, [
    activeEntry, activeRoundNumber, activeRunMeta, activeWorkItemPrompt,
    rightRunId, pendingSession, pendingRoundNumber, pendingLatestRun,
    selectedWorkItem?.work_item_id, selectedWorkItem?.goal, task.work_items, agent.work_items, task.declaration.goal,
  ]);

  const roleCanCoordinate = canCoordinate ?? canAdvance;
  const roleCoordinateDisabledReason = coordinateDisabledReason ?? advanceDisabledReason;
  const showEmptySessions = visibleSessions.length === 0 && !(followPending && selectedRunId);

  return (
    <div className="ch-form-stack">
      {visibleWaits.length > 0 && (
        <details className="ch-disclosure" open>
          <summary>
            <span>操作结果与会话回复 ({visibleWaits.length})</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-blocker-list">
            {visibleWaits.map(wait => {
              const session = agent.sessions.find(s => s.runs.some(r => r.run_id === wait.from_run_id));
              const item = agent.work_items.find(w => w.work_item_id === session?.work_item_id);
              return (
                <AgentWaitCard
                  key={wait.wait_condition_id}
                  wait={wait}
                  taskId={task.task_id}
                  workspaceId={item?.workspace_id ?? undefined}
                  nav={nav}
                />
              );
            })}
          </div>
        </details>
      )}

      {selectedWorkItem && <AgentMessages agent={agent} workItemId={selectedWorkItem.work_item_id} />}

      {showEmptySessions ? (
        <>
          <EmptyState
            icon={<IconCpu size={18} />}
            title="还没有开发会话"
            description={hasLaunchableItems ? "点击上方「新建会话」开始首轮开发。" : "当前没有可启动的工作项，请查看工作项状态或依赖。"}
          />
          {selectedWorkItem && (
            <details className="ch-disclosure">
              <summary>
                <span>工作项能力与前置条件</span>
                <IconChevronDown size={13} />
              </summary>
              <div className="ch-disclosure-body">
                <AgentWorkItemCard item={selectedWorkItem} />
              </div>
            </details>
          )}
        </>
      ) : (
        <div className="ch-agent-split">
          <div className="ch-agent-left">
            {visibleSessions.length === 0 && followPending && selectedRunId && (
              <div className="ch-agent-session-card ch-session-card-selected">
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <StatusBadge value="queued" domain="run" label="排队中" />
                  <span className="ch-muted" style={{ fontSize: 12 }}>正在同步新会话…</span>
                </div>
              </div>
            )}
            {visibleSessions.map(session => {
              const { policy, work_item_id: workItemId } = session;
              const item = agent.work_items.find(w => w.work_item_id === workItemId);
              const isCoordinator = policy?.role === "coordinator";
              const isSpecialist = policy?.role === "reviewer" || policy?.role === "verifier";
              const decisionRequired = !isCoordinator && item?.blocked_reason === "rework_needs_decision";
              const prepared = item?.materialization_operation_id;
              const {
                waiting, active, terminal, nonDeveloper, ok: canResumeThis, specialistResumable, reason: resumeReason,
              } = getResumeState(session);
              const continuingThis = Boolean(isContinuingSession?.(session.session_id));
              const deletingThis = isDeletingSession ? isDeletingSession(session.session_id) : deletingSession;
              const isSelectedSession = selectedSessionId === session.session_id
                || (selectedRunId != null && session.runs.some(r => r.run_id === selectedRunId));
              const usePrimaryBtn = isSelectedSession || visibleSessions.length === 1;
              const roleLabel = policy ? (ROLE_LABELS[policy.role] ?? policy.role) : "开发";
              const roleCanContinue = isCoordinator ? roleCanCoordinate : canAdvance;
              const roleDisabledReason = isCoordinator ? roleCoordinateDisabledReason : advanceDisabledReason;
              const menuOpen = openMenuSessionId === session.session_id;
                const blocked = visibleWaits.find(w => w.resume_blocked_reason && session.runs.some(
                  r => r.run_id === w.from_run_id,
                ))?.resume_blocked_reason;
                const waitHint = blocked ? explainCode(blocked).title : "等待外部操作完成后会自动继续";
              const deleteDisabled = !hub.can("task.command", `agent-session-delete:${session.session_id}`)
                || active || waiting || deletingThis;
              const deleteDisabledReason = deletingThis ? "正在删除会话…"
                : hub.whyCannot("task.command", `agent-session-delete:${session.session_id}`)
                  ?? (active ? "有运行中的轮次，不能删除" : undefined)
                  ?? (waiting ? "有等待中的后台操作，请稍后再删" : undefined);

              const continueReason = continuingThis
                ? "正在提交继续请求…"
                : roleDisabledReason
                ?? (!policy ? "没有运行配置"
                  : nonDeveloper ? `请到「审查与返工」继续${roleLabel}`
                    : terminal ? `会话已结束（${statusInfo(session.state, "run").label}）`
                      : active ? "已有运行中的轮次"
                        : waiting ? waitHint
                          : !canResumeThis ? (resumeReason ?? "当前工作项暂不可启动") : undefined);

              const specialistDisabledReason = !canCancelRun
                ? (hub.whyCannot("task.command") ?? "当前任务不可继续")
                : terminal ? `会话已结束（${statusInfo(session.state, "run").label}）`
                  : active ? "已有运行中的轮次"
                    : waiting ? waitHint
                      : !specialistResumable ? "当前暂不可继续" : undefined;

              return (
                <div
                  className={`ch-agent-session-card ${isSelectedSession ? "ch-session-card-selected" : ""}`}
                  key={session.session_id}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, flexWrap: "wrap" }}>
                      {policy && <span className="ch-code-tag">{roleLabel}</span>}
                      <StatusBadge value={session.state} domain="run" />
                      <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>
                        {shortenId(session.session_id, 6, 4)}
                      </span>
                    </div>

                    <div
                      className="ch-session-more-wrap"
                      ref={menuOpen ? menuContainerRef : undefined}
                    >
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-ghost ch-btn-icon"
                        aria-label="更多会话操作"
                        aria-expanded={menuOpen}
                        title="更多操作"
                        onClick={() => setOpenMenuSessionId(prev => prev === session.session_id ? null : session.session_id)}
                      >
                        <IconMore size={14} />
                      </button>

                      {menuOpen && (
                        <div className="ch-menu-popover" role="menu">
                          {prepared && workItemId && (
                            <button
                              type="button"
                              role="menuitem"
                              className="ch-menu-item"
                              disabled={!canQuery}
                              onClick={() => {
                                setOpenMenuSessionId(null);
                                nav.openDrawer({
                                  kind: "diff",
                                  taskId: task.task_id,
                                  workItemId,
                                  title: `${task.declaration.title} · 代码改动`,
                                });
                              }}
                            >
                              <IconCode size={13} />
                              <span>查看代码改动 (Diff)</span>
                            </button>
                          )}
                          {prepared && item?.workspace_id && (
                            <button
                              type="button"
                              role="menuitem"
                              className="ch-menu-item"
                              onClick={() => {
                                setOpenMenuSessionId(null);
                                nav.openOperation(buildOperationJump(prepared, {
                                  taskId: task.task_id,
                                  workspaceId: item.workspace_id!,
                                }));
                              }}
                            >
                              <IconWrench size={13} />
                              <span>查看工作区准备</span>
                            </button>
                          )}
                          {prepared && <div className="ch-menu-sep" />}
                          <button
                            type="button"
                            role="menuitem"
                            className="ch-menu-item danger"
                            disabled={deleteDisabled}
                            title={deleteDisabledReason}
                            onClick={() => {
                              setOpenMenuSessionId(null);
                              onDeleteSession(session);
                            }}
                          >
                            <IconTrash size={13} />
                            <span>{deletingThis ? "正在删除…" : "删除会话"}</span>
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {policy && (
                    <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <span className="ch-code-inline">{policy.model_name}</span>
                      {prepared && (
                        <span style={{ color: "var(--success-fg)" }}>工作区已就绪</span>
                      )}
                    </div>
                  )}

                  {workItemId && (
                    <div className="ch-btn-group">
                      {isSpecialist ? (
                        <ActionButton
                          size="sm"
                          variant={usePrimaryBtn ? "primary" : "default"}
                          disabled={!canCancelRun || !specialistResumable}
                          disabledReason={specialistDisabledReason}
                          onClick={() => onResumeSpecialist(policy.role as "reviewer" | "verifier", session.session_id)}
                        >
                          <IconPlay size={11} />
                          <span>继续{roleLabel}</span>
                        </ActionButton>
                      ) : (
                        <>
                          <ActionButton
                            size="sm"
                            variant={usePrimaryBtn ? "primary" : "default"}
                            disabled={continuingThis || !roleCanContinue || !canResumeThis || decisionRequired}
                            disabledReason={decisionRequired ? "请先补充意见" : continueReason}
                            onClick={() => onContinueSession(session)}
                          >
                            <IconPlay size={11} />
                            <span>{continuingThis ? "提交中…" : "继续"}</span>
                          </ActionButton>
                          <ActionButton
                            size="sm"
                            disabled={continuingThis || !roleCanContinue || !canResumeThis}
                            disabledReason={continueReason}
                            onClick={() => onOpenReply({
                              sessionId: session.session_id,
                              workItemId,
                              version: session.version,
                              role: policy?.role,
                              modelName: policy?.model_name,
                            })}
                          >
                            补充意见
                          </ActionButton>
                        </>
                      )}
                    </div>
                  )}

                  <div className="ch-agent-run-list">
                    {session.runs.map(run => {
                      const selected = run.run_id === selectedRunId;
                      const roundNum = runMetaByRunId.get(run.run_id)?.roundNumber ?? 1;
                      const durationText = getRunDurationLabel(run);
                      const runTitle = `第 ${roundNum} 轮 · ${roleLabel}${durationText ? ` · ${durationText}` : ""}`;
                      const summaryPreview = run.handoff_summary ? stripMarkdownPreview(run.handoff_summary) : "";
                      return (
                        <button
                          key={run.run_id}
                          type="button"
                          className={`ch-agent-run-item ${selected ? "selected" : ""}`}
                          aria-pressed={selected}
                          onClick={() => onSelectRun(run.run_id, session.session_id)}
                        >
                          <div className="ch-agent-run-item-top">
                            <span className="ch-agent-run-item-title" title={`${runTitle} (${run.run_id})`}>
                              {runTitle}
                            </span>
                            {run.state === "succeeded" ? (
                              <span className="ch-status neutral" style={{ height: 18, flexShrink: 0 }}>
                                {run.reason_code === "agent_workspace_preparing" ? "准备代码" : "已结束"}
                              </span>
                            ) : <StatusBadge value={run.state} domain="run" />}
                          </div>
                          {summaryPreview && (
                            <div
                              className="ch-muted"
                              style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                              title={summaryPreview}
                            >
                              {summaryPreview}
                            </div>
                          )}
                          <div className="ch-agent-run-item-meta">
                            <span className="ch-mono">{run.request_count} 次请求</span>
                            <TimeText value={run.created_at} />
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="ch-agent-right">
            {!rightRunId ? (
              <EmptyState icon={<IconCpu size={18} />} title="选择左侧一条运行记录" description="选中后在这里查看对话流、工具执行记录和模型请求明细。" />
            ) : (
              <>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
                    {activeEntry ? (
                      <>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13 }}>
                            第 {activeRoundNumber} 轮 · {activeRoleLabel}
                          </strong>
                          <IdChip value={activeEntry.run.run_id} label="Run" />
                          <StatusBadge value={activeEntry.run.state} domain="run" />
                          {activeEntry.run.reason_code && activeEntry.run.reason_code !== "agent_workspace_preparing" && (
                            <span className="ch-code-tag">{explainCode(activeEntry.run.reason_code).title}</span>
                          )}
                          {parseNumberSafe(activeEntry.run.reserved_cost) > 0 && (
                            <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>
                              预留 {activeEntry.run.reserved_cost} {currency}
                            </span>
                          )}
                        </div>
                        <div className="ch-btn-group">
                          {canQuery && (
                            <button
                              type="button"
                              className="ch-btn ch-btn-sm"
                              disabled={!!runDetail?.loading}
                              onClick={() => onRunTerminal(activeEntry.run.run_id)}
                            >
                              <IconRefresh size={11} />
                              <span>{runDetail?.loading ? "刷新中…" : "刷新详情"}</span>
                            </button>
                          )}
                          {(activeEntry.run.state === "queued" || activeEntry.run.state === "running") && (() => {
                            const cancellingThis = Boolean(isCancellingRun?.(activeEntry.run.run_id));
                            return (
                              <ActionButton
                                size="sm"
                                variant="danger"
                                disabled={cancellingThis || !canCancelRun}
                                disabledReason={cancellingThis ? "正在取消本轮…" : hub.whyCannot("task.command") ?? "当前任务不允许取消本轮"}
                                onClick={() => onCancelRun(activeEntry.run.run_id)}
                              >
                                <IconClose size={11} />
                                <span>{cancellingThis ? "取消中…" : "取消本轮"}</span>
                              </ActionButton>
                            );
                          })()}
                        </div>
                      </>
                    ) : (
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <strong style={{ fontSize: 13 }}>
                          第 {effectiveRoundNumber} 轮 · {effectiveRoleLabel}
                        </strong>
                        <IdChip value={rightRunId} label="Run" />
                        <StatusBadge value="queued" domain="run" label="排队中" />
                        <span className="ch-muted" style={{ fontSize: 12 }}>
                          {effectiveRoundNumber > 1
                            ? `正在承接第 ${effectiveRoundNumber - 1} 轮进度…`
                            : "正在同步最新运行记录…"}
                        </span>
                      </div>
                    )}
                  </div>

                  {effectivePolicy && (
                    <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <span className="ch-mono">{effectivePolicy.model_name}</span>
                      <span>·</span>
                      <span>{apiProtocolShortLabel(effectivePolicy.api_protocol)}</span>
                      {effectivePolicy.reasoning_effort && (
                        <><span>·</span><span>推理 {reasoningEffortLabel(effectivePolicy.reasoning_effort)}</span></>
                      )}
                      {effectivePolicy.service_tier && (
                        <><span>·</span><span>档位 {serviceTierLabel(effectivePolicy.service_tier)}</span></>
                      )}
                    </div>
                  )}
                </div>

                <AgentRunLiveStream
                  key={rightRunId}
                  generation={hub.generation}
                  taskId={task.task_id}
                  runId={rightRunId}
                  runState={activeEntry?.run.state ?? "queued"}
                  roundNumber={effectiveRoundNumber}
                  promptHeading={effectivePromptMeta.heading}
                  promptTag={effectivePromptMeta.tag}
                  promptKind={effectivePromptMeta.kind}
                  promptText={effectivePromptMeta.text}
                  humanMessage={submittedRepliesByRunId?.[rightRunId] ?? null}
                  previousHandoffSummary={effectivePromptMeta.previousSummary}
                  nav={nav}
                  hub={hub}
                  task={task}
                  runDetail={runDetail?.value ?? null}
                  handoffSummaryFallback={activeEntry?.run.handoff_summary ?? null}
                  onTerminal={() => onRunTerminal(rightRunId)}
                  onRefresh={() => onRunTerminal(rightRunId)}
                />

                {activeEntry && runDetail?.loading && !runDetail.value && (
                  <p className="ch-muted" style={{ margin: 0 }}>正在加载模型请求与技术明细…</p>
                )}
                {activeEntry && runDetail?.error && <ErrorNotice code={runDetail.error} prefix="读取运行明细失败" />}
                {activeEntry && runDetail?.value && (
                  <>
                    {activeEntry.session.policy?.role !== "coordinator" && <RunProgress run={runDetail.value} />}
                    <AgentRunDetailView
                      run={runDetail.value}
                      currency={currency}
                      nav={nav}
                      hub={hub}
                      task={task}
                      embeddedInFeed
                      fallbackModelName={activeEntry.session.policy?.model_name}
                      workItem={activeWorkItem}
                    />
                  </>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
