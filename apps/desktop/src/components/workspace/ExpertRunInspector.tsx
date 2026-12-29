import { useMemo, useState } from "react";
import { AgentRunDetailView } from "../../AgentFacts";
import { taskPath } from "../../api";
import { shortenId } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import { buildOperationJump } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  Task,
  TaskAgentRunDetail,
  TaskAgentRunSummary,
  TaskAgentSummary,
} from "../../types";
import type { Hub } from "../../useHub";
import { AgentSpecialistAndRework } from "../AgentSpecialistAndRework";
import { formatDurationMs, formatTokenCount, getSessionKindLabel } from "../agent-conversation";
import { IconArrowUpRight, IconChevronDown, IconCpu, IconShield } from "../Icons";
import { ModalShell } from "../ModalShell";
import { ErrorNotice, IdChip, StatusBadge, TimeText } from "../Primitives";
import { TaskResources } from "../TaskResources";

export interface ExpertRunInspectorProps {
  hub: Hub;
  task: Task;
  agent?: TaskAgentSummary | null;
  activeSessionId: string;
  nav: AppNavigation;
  onRefreshAgent: () => void;
}

interface FlatRunItem {
  run: TaskAgentRunSummary;
  sessionId: string;
  sessionLabel: string;
}

export function ExpertRunInspector({
  hub,
  task,
  agent,
  activeSessionId,
  nav,
  onRefreshAgent,
}: ExpertRunInspectorProps) {
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState<"session" | "all">("session");
  const [selectedRunId, setSelectedRunId] = useState("");
  const [detailModalOpen, setDetailModalOpen] = useState(false);
  const [specialistModalOpen, setSpecialistModalOpen] = useState(false);

  const canQuery = hub.availableActions.includes("resource.read")
    && hub.availableActions.includes("operation.query");

  const runs = useMemo<FlatRunItem[]>(() => {
    if (!agent) return [];
    const list: FlatRunItem[] = [];
    for (const session of agent.sessions) {
      if (scope === "session" && activeSessionId && session.session_id !== activeSessionId) continue;
      const label = session.title?.trim() || getSessionKindLabel(session.session_kind);
      for (const run of session.runs) {
        list.push({ run, sessionId: session.session_id, sessionLabel: label });
      }
    }
    return list.sort((a, b) => Date.parse(b.run.created_at) - Date.parse(a.run.created_at));
  }, [agent, scope, activeSessionId]);

  const effectiveRunId = selectedRunId && runs.some(item => item.run.run_id === selectedRunId)
    ? selectedRunId
    : "";

  const runDetailQuery = useScopedQuery<TaskAgentRunDetail>({
    hub,
    route: effectiveRunId ? `${taskPath(task.task_id)}/agent-runs/${encodeURIComponent(effectiveRunId)}` : undefined,
    enabled: Boolean(open && canQuery && effectiveRunId),
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0${effectiveRunId}`,
    deps: [hub.domainRevs.tasks],
  });

  const runDetail = runDetailQuery.data ?? null;
  const currency = agent?.budget.currency ?? task.declaration.budget.currency;
  const versionGuard = {
    expected_version: Math.max(task.version, agent?.version ?? 0),
    expected_control_revision: Math.max(task.control_revision, agent?.control_revision ?? 0),
    expected_input_validity_revision: Math.max(task.input_validity_revision, agent?.input_validity_revision ?? 0),
  };

  const matchedWorkItem = runDetail
    ? agent?.work_items.find(w => w.work_item_id === runDetail.work_item_id) ?? null
    : null;

  return (
    <>
      <details
        className="ch-expert-inspector"
        open={open}
        onToggle={e => setOpen(e.currentTarget.open)}
      >
        <summary className="ch-expert-inspector-summary">
          <span className="ch-inline-row ch-gap-xs">
            <IconCpu size={14} />
            <span>专家运维明细（Run · 专员 · 资源）</span>
          </span>
          <IconChevronDown size={14} />
        </summary>

        {open && (
          <div className="ch-expert-inspector-body">
            {/* 底层 Run 列表与单次请求明细 */}
            <div className="ch-stack-sm">
              <div className="ch-row-between">
                <strong style={{ fontSize: 12 }}>底层执行 Run（{runs.length}）</strong>
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className={`ch-preset-btn${scope === "session" ? " active" : ""}`}
                    onClick={() => setScope("session")}
                  >
                    当前会话
                  </button>
                  <button
                    type="button"
                    className={`ch-preset-btn${scope === "all" ? " active" : ""}`}
                    onClick={() => setScope("all")}
                  >
                    全部会话
                  </button>
                </div>
              </div>

              {!canQuery ? (
                <p className="ch-muted">查看底层 Run 详情需要读取资源和查询操作权限。</p>
              ) : runs.length === 0 ? (
                <p className="ch-muted">当前范围还没有执行 Run 记录。</p>
              ) : (
                <div className="ch-expert-run-list">
                  {runs.map(({ run, sessionLabel }) => {
                    const active = effectiveRunId === run.run_id;
                    return (
                      <button
                        key={run.run_id}
                        type="button"
                        className={`ch-expert-run-btn${active ? " active" : ""}`}
                        aria-expanded={active}
                        onClick={() => setSelectedRunId(prev => (prev === run.run_id ? "" : run.run_id))}
                      >
                        <div className="ch-row-between">
                          <span className="ch-mono" style={{ fontSize: 12, fontWeight: 600 }}>
                            {shortenId(run.run_id, 10, 5)}
                          </span>
                          <StatusBadge value={run.state} domain="run" />
                        </div>
                        <div className="ch-row-between" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          <span className="ch-truncate">{sessionLabel} · {run.request_count} 次请求</span>
                          <TimeText value={run.created_at} relativeOnly />
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}

              {effectiveRunId && (
                <div className="ch-expert-run-detail">
                  <div className="ch-row-between">
                    <IdChip value={effectiveRunId} label="Run" />
                    {runDetail && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-xs"
                        onClick={() => setDetailModalOpen(true)}
                      >
                        <span>完整视图</span>
                        <IconArrowUpRight size={14} />
                      </button>
                    )}
                  </div>

                  {runDetailQuery.loading && !runDetail && (
                    <span className="ch-muted">正在查询该 Run 的模型请求与账单明细…</span>
                  )}
                  {runDetailQuery.error && (
                    <ErrorNotice
                      code={runDetailQuery.error}
                      prefix="读取 Run 详情失败"
                      action={<button type="button" className="ch-btn ch-btn-xs" onClick={runDetailQuery.reload}>重试</button>}
                    />
                  )}

                  {runDetail && (
                    <>
                      <div className="ch-stack-xs">
                        <span className="ch-muted" style={{ fontSize: 11 }}>
                          模型 HTTP 请求（{runDetail.requests.length}）
                        </span>
                        {runDetail.requests.length === 0 ? (
                          <span className="ch-muted">无模型请求记录。</span>
                        ) : (
                          runDetail.requests.map((req, idx) => (
                            <div key={req.request_record_id} className="ch-expert-req-card">
                              <div className="ch-expert-req-head">
                                <span className="ch-mono" style={{ fontWeight: 600 }}>
                                  #{idx + 1} {req.model_name ?? "未知模型"}
                                </span>
                                <StatusBadge value={req.state} />
                              </div>
                              <div className="ch-expert-req-grid">
                                <span className="ch-muted">
                                  耗时：<strong className="ch-mono">{formatDurationMs(req.latency_ms)}</strong>
                                </span>
                                <span className="ch-muted">
                                  Token：<strong className="ch-mono">
                                    {formatTokenCount(req.input_tokens)} / {formatTokenCount(req.output_tokens)}
                                  </strong>
                                </span>
                                <span className="ch-muted">
                                  缓存：<strong className="ch-mono">{formatTokenCount(req.cached_input_tokens)}</strong>
                                </span>
                                <span className="ch-muted">
                                  计算费用：<strong className="ch-mono">
                                    {req.calculated_cost !== null ? `${req.calculated_cost} ${currency}` : "待核对"}
                                  </strong>
                                </span>
                                <span className="ch-muted" style={{ gridColumn: "1 / -1" }}>
                                  外部账单：<strong className="ch-mono">
                                    {req.billed_amount !== null
                                      ? `${req.billed_amount} ${req.billed_currency ?? ""}`
                                      : "待核对"}
                                  </strong>
                                </span>
                              </div>
                            </div>
                          ))
                        )}
                      </div>

                      {runDetail.operation_ids.length > 0 && (
                        <div className="ch-stack-xs">
                          <span className="ch-muted" style={{ fontSize: 11 }}>
                            关联操作 ID（{runDetail.operation_ids.length}）
                          </span>
                          <div className="ch-btn-group">
                            {runDetail.operation_ids.map(opId => (
                              <IdChip
                                key={opId}
                                value={opId}
                                onClick={() => nav.openOperation(buildOperationJump(opId, {
                                  taskId: task.task_id,
                                  workspaceId: runDetail.workspace_id ?? undefined,
                                }))}
                                jumpTitle="打开操作核对抽屉"
                              />
                            ))}
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>

            {/* 专员审查与返工 */}
            {agent && (
              <div className="ch-stack-xs" style={{ paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
                <div className="ch-row-between">
                  <span className="ch-inline-row ch-gap-xs" style={{ fontSize: 12, fontWeight: 600 }}>
                    <IconShield size={14} />
                    <span>专员审查与返工</span>
                  </span>
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs"
                    onClick={() => setSpecialistModalOpen(true)}
                  >
                    <span>打开专员面板</span>
                    <IconArrowUpRight size={14} />
                  </button>
                </div>
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  查看返工问题、发起代码审查员或验收员专员会话。
                </span>
              </div>
            )}

            {/* Runner 物理资源预留 */}
            <TaskResources hub={hub} taskId={task.task_id} />
          </div>
        )}
      </details>

      {/* Run 完整明细弹窗 */}
      <ModalShell
        open={detailModalOpen && Boolean(runDetail)}
        size="xl"
        title={`执行 Run 详情 · ${effectiveRunId ? shortenId(effectiveRunId, 12, 6) : ""}`}
        closeOnBackdrop
        onClose={() => setDetailModalOpen(false)}
      >
        {runDetail && (
          <AgentRunDetailView
            hub={hub}
            task={task}
            run={runDetail}
            currency={currency}
            nav={nav}
            workItem={matchedWorkItem}
          />
        )}
      </ModalShell>

      {/* 专员审查与返工弹窗 */}
      <ModalShell
        open={specialistModalOpen && Boolean(agent)}
        size="xl"
        title="专员审查与返工问题"
        closeOnBackdrop
        onClose={() => setSpecialistModalOpen(false)}
      >
        {agent && (
          <AgentSpecialistAndRework
            hub={hub}
            task={task}
            nav={nav}
            agent={agent}
            version={versionGuard}
            currency={currency}
            onRunQueued={() => onRefreshAgent()}
          />
        )}
      </ModalShell>
    </>
  );
}
