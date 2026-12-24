import { useEffect, useMemo } from "react";
import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { AgentRunDetailView, AgentWaitCard, AgentWorkItemCard } from "../AgentFacts";
import { parseNumberSafe, shortenId, workItemName } from "../lib/format";
import { apiProtocolShortLabel, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import { explainCode, ROLE_LABELS, statusInfo } from "../lib/status";
import type { Task } from "../types";
import type { Hub } from "../useHub";
import type { AgentReplyTarget } from "./AgentReplyModal";
import { AgentMessages } from "./AgentMessages";
import { AgentRunLiveStream } from "./AgentRunLiveStream";
import {
  IconChevronDown, IconClose, IconCode, IconCpu, IconPlay, IconRefresh, IconTrash,
} from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export interface SessionResumeInfo {
  waiting: boolean;
  active: boolean;
  terminal: boolean;
  nonDeveloper: boolean;
  ok: boolean;
  specialistResumable: boolean;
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
      : run.state === "succeeded" ? "本轮结束" : statusInfo(run.state).label],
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
  onSelectWorkItem,
  selectedRunId,
  onSelectRun,
  runDetail,
  canQuery,
  canAdvance,
  advanceDisabledReason,
  canCancelRun,
  deletingSession,
  hasLaunchableItems,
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
  onSelectWorkItem: (id: string | null) => void;
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  runDetail: { loading: boolean; value?: AgentRunDetail; error?: string } | null;
  canQuery: boolean;
  canAdvance: boolean;
  advanceDisabledReason?: string;
  canCancelRun: boolean;
  deletingSession: boolean;
  hasLaunchableItems: boolean;
  getResumeState: (session: AgentSummary["sessions"][number]) => SessionResumeInfo;
  onContinueSession: (session: AgentSummary["sessions"][number]) => void;
  onOpenReply: (target: AgentReplyTarget) => void;
  onResumeSpecialist: (role: "reviewer" | "verifier", sessionId: string) => void;
  onCancelRun: (runId: string) => void;
  onDeleteSession: (session: AgentSummary["sessions"][number]) => void;
  onRunTerminal: (runId: string) => void;
}) {
  const currency = task.declaration.budget.currency;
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

  // Auto-select running/queued run or latest run when current selection is empty or out of view
  useEffect(() => {
    if (allRuns.length === 0) return;
    if (selectedRunId && allRuns.some(item => item.run.run_id === selectedRunId)) return;
    const live = allRuns.find(item => item.run.state === "running" || item.run.state === "queued");
    onSelectRun((live ?? allRuns[0]).run.run_id);
  }, [allRuns, selectedRunId, onSelectRun]);

  const activeEntry = allRuns.find(item => item.run.run_id === selectedRunId) ?? null;
  const selectedWorkItem = selectedWorkItemId
    ? agent.work_items.find(w => w.work_item_id === selectedWorkItemId) ?? null
    : agent.work_items.length === 1 ? agent.work_items[0] : null;

  return (
    <div className="ch-form-stack">
      {agent.work_items.length > 1 && (
        <div className="ch-filter-chips" role="tablist" aria-label="按工作项筛选会话">
          <button
            type="button"
            className={`ch-filter-chip ${selectedWorkItemId === null ? "active" : ""}`}
            onClick={() => onSelectWorkItem(null)}
          >
            全部 ({agent.sessions.length})
          </button>
          {agent.work_items.map(item => {
            const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
            const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
            const count = agent.sessions.filter(s => s.work_item_id === item.work_item_id).length;
            return (
              <button
                key={item.work_item_id}
                type="button"
                className={`ch-filter-chip ${selectedWorkItemId === item.work_item_id ? "active" : ""}`}
                onClick={() => onSelectWorkItem(item.work_item_id)}
              >
                {label} ({count})
              </button>
            );
          })}
        </div>
      )}

      {visibleWaits.length > 0 && (
        <details className="ch-disclosure" open>
          <summary>
            <span>等待中的操作与回复 ({visibleWaits.length})</span>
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

      {visibleSessions.length === 0 ? (
        <EmptyState
          icon={<IconCpu size={18} />}
          title="还没有开发会话"
          description={hasLaunchableItems ? "点击上方「新建会话」开始首轮开发。" : "当前没有可启动的工作项，请查看工作项状态或依赖。"}
        />
      ) : (
        <div className="ch-agent-split">
          <div className="ch-agent-left">
            {visibleSessions.map(session => {
              const { policy, work_item_id: workItemId } = session;
              const item = agent.work_items.find(w => w.work_item_id === workItemId);
              const decisionRequired = item?.blocked_reason === "rework_needs_decision";
              const prepared = item?.materialization_operation_id;
              const {
                waiting, active, terminal, nonDeveloper, ok: canResumeThis, specialistResumable,
              } = getResumeState(session);
              const continueReason = advanceDisabledReason
                ?? (!policy ? "没有运行配置"
                  : nonDeveloper ? `请到「审查与返工」继续 ${ROLE_LABELS[policy.role] ?? policy.role}`
                    : terminal ? `会话已结束（${statusInfo(session.state).label}）`
                      : active ? "已有运行中的轮次"
                        : waiting ? "等待外部操作完成后会自动继续"
                          : !canResumeThis ? "当前工作项暂不可启动" : undefined);

              return (
                <div className="ch-agent-session-card" key={session.session_id}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, flexWrap: "wrap" }}>
                      {policy && <span className="ch-code-tag">{ROLE_LABELS[policy.role] ?? policy.role}</span>}
                      <StatusBadge value={session.state} />
                      <span className="ch-muted ch-mono" style={{ fontSize: 11 }}>
                        {shortenId(session.session_id, 6, 4)} · v{session.version}
                      </span>
                    </div>

                    <ActionButton
                      size="sm"
                      variant="ghost"
                      className="ch-btn-icon"
                      aria-label="删除会话"
                      title="删除会话"
                      disabled={!hub.can("task.command") || active || waiting || deletingSession}
                      disabledReason={
                        hub.whyCannot("task.command")
                        ?? (active ? "有运行中的轮次，不能删除" : undefined)
                        ?? (waiting ? "有等待中的后台操作，请稍后再删" : undefined)
                      }
                      onClick={() => onDeleteSession(session)}
                    >
                      <IconTrash size={12} />
                    </ActionButton>
                  </div>

                  {policy && (
                    <div className="ch-muted" style={{ fontSize: 11, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <span className="ch-code-inline">{policy.model_name}</span>
                      {prepared && item?.workspace_id && (
                        <button
                          type="button"
                          className="ch-id-chip-jump"
                          style={{ fontSize: 11 }}
                          onClick={() => nav.openOperation(buildOperationJump(prepared, { workspaceId: item.workspace_id! }))}
                        >
                          工作区已就绪
                        </button>
                      )}
                    </div>
                  )}

                  {workItemId && policy?.role !== "coordinator" && (
                    <div className="ch-btn-group">
                      {specialistResumable && (policy?.role === "reviewer" || policy?.role === "verifier") ? (
                        <ActionButton
                          size="sm"
                          variant="primary"
                          disabled={!canCancelRun}
                          disabledReason={hub.whyCannot("task.command") ?? "当前任务不可继续"}
                          onClick={() => onResumeSpecialist(policy.role as "reviewer" | "verifier", session.session_id)}
                        >
                          <IconPlay size={11} />
                          <span>继续{ROLE_LABELS[policy.role] ?? policy.role}</span>
                        </ActionButton>
                      ) : (
                        <>
                          <ActionButton
                            size="sm"
                            variant="primary"
                            disabled={!canAdvance || !canResumeThis || decisionRequired}
                            disabledReason={decisionRequired ? "请先补充意见" : continueReason}
                            onClick={() => onContinueSession(session)}
                          >
                            <IconPlay size={11} />
                            <span>继续</span>
                          </ActionButton>
                          <ActionButton
                            size="sm"
                            disabled={!canAdvance || !canResumeThis}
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
                      {prepared && (
                        <ActionButton
                          size="sm"
                          disabled={!canQuery}
                          onClick={() => nav.openDrawer({ kind: "diff", taskId: task.task_id, workItemId, title: "工作区代码改动" })}
                        >
                          <IconCode size={11} />
                          <span>Diff</span>
                        </ActionButton>
                      )}
                    </div>
                  )}

                  <div className="ch-agent-run-list">
                    {session.runs.map(run => {
                      const selected = run.run_id === selectedRunId;
                      return (
                        <button
                          key={run.run_id}
                          type="button"
                          className={`ch-agent-run-item ${selected ? "selected" : ""}`}
                          aria-pressed={selected}
                          onClick={() => onSelectRun(run.run_id)}
                        >
                          <div className="ch-agent-run-item-top">
                            <span className="ch-mono" style={{ fontWeight: 600 }}>{shortenId(run.run_id, 8, 6)}</span>
                            {run.state === "succeeded" ? (
                              <span className="ch-status neutral" style={{ height: 18 }}>
                                {run.reason_code === "agent_workspace_preparing" ? "准备代码" : "已结束"}
                              </span>
                            ) : <StatusBadge value={run.state} />}
                          </div>
                          {run.handoff_summary && (
                            <div
                              className="ch-muted"
                              style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                              title={run.handoff_summary}
                            >
                              {run.handoff_summary}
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
            {!activeEntry ? (
              <EmptyState icon={<IconCpu size={18} />} title="选择左侧一条运行记录" description="选中后在这里查看实时输出、工具调用和模型请求明细。" />
            ) : (
              <>
                <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <IdChip value={activeEntry.run.run_id} label="Run" />
                    <StatusBadge value={activeEntry.run.state} />
                    {activeEntry.run.reason_code && activeEntry.run.reason_code !== "agent_workspace_preparing" && (
                      <span className="ch-code-tag">{explainCode(activeEntry.run.reason_code).title}</span>
                    )}
                    {parseNumberSafe(activeEntry.run.reserved_cost) > 0 && (
                      <span className="ch-muted ch-mono" style={{ fontSize: 11 }}>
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
                    {(activeEntry.run.state === "queued" || activeEntry.run.state === "running") && (
                      <ActionButton
                        size="sm"
                        variant="danger"
                        disabled={!canCancelRun}
                        disabledReason={hub.whyCannot("task.command") ?? "当前任务不允许取消本轮"}
                        onClick={() => onCancelRun(activeEntry.run.run_id)}
                      >
                        <IconClose size={11} />
                        <span>取消本轮</span>
                      </ActionButton>
                    )}
                  </div>
                </div>

                {activeEntry.session.policy && (
                  <div className="ch-muted" style={{ fontSize: 11, display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <span>{ROLE_LABELS[activeEntry.session.policy.role] ?? activeEntry.session.policy.role}</span>
                    <span>·</span>
                    <span className="ch-mono">{activeEntry.session.policy.model_name}</span>
                    <span>·</span>
                    <span>{apiProtocolShortLabel(activeEntry.session.policy.api_protocol)}</span>
                    {activeEntry.session.policy.reasoning_effort && (
                      <><span>·</span><span>推理 {reasoningEffortLabel(activeEntry.session.policy.reasoning_effort)}</span></>
                    )}
                    {activeEntry.session.policy.service_tier && (
                      <><span>·</span><span>档位 {serviceTierLabel(activeEntry.session.policy.service_tier)}</span></>
                    )}
                  </div>
                )}

                <AgentRunLiveStream
                  generation={hub.generation}
                  taskId={task.task_id}
                  runId={activeEntry.run.run_id}
                  runState={activeEntry.run.state}
                  nav={nav}
                  onTerminal={() => onRunTerminal(activeEntry.run.run_id)}
                  onRefresh={() => onRunTerminal(activeEntry.run.run_id)}
                />

                {runDetail?.loading && !runDetail.value && (
                  <p className="ch-muted" style={{ margin: 0 }}>正在加载工具调用与模型请求明细…</p>
                )}
                {runDetail?.error && <ErrorNotice code={runDetail.error} prefix="读取运行明细失败" />}
                {runDetail?.value && (
                  <>
                    {activeEntry.session.policy?.role !== "coordinator" && <RunProgress run={runDetail.value} />}
                    <AgentRunDetailView run={runDetail.value} currency={currency} nav={nav} hub={hub} task={task} />
                  </>
                )}
              </>
            )}
          </div>
        </div>
      )}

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
    </div>
  );
}
