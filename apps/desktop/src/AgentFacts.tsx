import { useMemo, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "./hub-contract.generated";
import { IconCheck, IconChevronDown, IconInfo } from "./components/Icons";
import { MarkdownView } from "./components/MarkdownView";
import { MergeEnqueueModal } from "./components/MergeEnqueueModal";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { parseNumberSafe } from "./lib/format";
import { serviceTierLabel } from "./lib/modelOptions";
import type { AppNavigation } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import { explainCode, RUN_OUTCOME_LABELS } from "./lib/status";
import { useTaskMergeQueue } from "./lib/useTaskMergeQueue";
import type { Task } from "./types";
import type { Hub } from "./useHub";

const formatRef = (ref: AgentRunDetail["input_set_ref"]) => `${ref.kind} · ${ref.object_id} (r${ref.revision})`;
const gateLabels = { none: "无门槛", start: "启动要求", completion: "完成条件" };
const toolLabels = { call: "调用", return: "返回", retry: "重试" };
const unknownAmount = "金额待核对";

function formatTokenCount(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  return n.toLocaleString("zh-CN");
}

function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) {
    const sec = ms / 1000;
    return `${sec < 10 ? sec.toFixed(1) : Math.round(sec)} s`;
  }
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return seconds > 0 ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
}

export function AgentWorkItemCard({ item }: { item: AgentSummary["work_items"][number] }) {
  const { capabilities } = item;
  const entries = [
    ["managed_source", "受管源码", "可用"],
    ["build", "构建支持", "已登记"],
    ["formal_preview", "正式预览", "可用"],
    ["human_test", "人工测试", "可用"],
  ] as const;

  const mutablePaths = capabilities.build_candidate_mutable_paths ?? [];
  const declaredSuites = capabilities.declared_test_suites ?? [];
  const declaredLints = capabilities.declared_lint_targets ?? [];
  const hasDescriptorMeta = Boolean(
    capabilities.project_descriptor_kind || declaredSuites.length > 0 || declaredLints.length > 0,
  );
  const hasEvidence = capabilities.prerequisites.length > 0
    || entries.some(([k]) => {
      const c = capabilities[k];
      return !!c.evidence_refs?.length || !!c.runner_evidence_ref || !!c.policy_ref;
    });

  return (
    <div className="ch-card-subtle">
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>{item.goal}</strong>
            <StatusBadge value={item.state} />
            {item.required && <span className="ch-code-tag">必需工作项</span>}
            {capabilities.project_descriptor_kind && (
              <span className="ch-code-tag">工程描述：{capabilities.project_descriptor_kind}</span>
            )}
            {capabilities.human_test_skip_allowed != null && (
              <span className="ch-code-tag">
                人测跳过：{capabilities.human_test_skip_allowed ? "允许" : "不允许"}
              </span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <IdChip value={item.work_item_id} label="工作项" />
            <span className="ch-muted">r{item.revision}</span>
            {item.owner_session_id && <IdChip value={item.owner_session_id} label="所属 Session" />}
          </div>
        </div>
      </div>

      {hasDescriptorMeta && (declaredSuites.length > 0 || declaredLints.length > 0) && (
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
          {declaredSuites.length > 0 && (
            <>
              <span className="ch-muted">声明测试套件：</span>
              {declaredSuites.map(suite => <span className="ch-code-inline" key={`suite:${suite}`}>{suite}</span>)}
            </>
          )}
          {declaredLints.length > 0 && (
            <>
              <span className="ch-muted" style={{ marginLeft: declaredSuites.length > 0 ? 6 : 0 }}>Lint 目标：</span>
              {declaredLints.map(target => <span className="ch-code-inline" key={`lint:${target}`}>{target}</span>)}
            </>
          )}
        </div>
      )}

      {item.blocked_reason && (
        <Callout tone="warn" title={`阻塞原因：${explainCode(item.blocked_reason).title}`}>
          {explainCode(item.blocked_reason).title !== item.blocked_reason && (
            <span className="ch-code-tag">{item.blocked_reason}</span>
          )}
        </Callout>
      )}

      {/* 4-column Capability Matrix */}
      <div className="ch-cap-matrix">
        {entries.map(([key, title, okText]) => {
          const cap = capabilities[key];
          return (
            <div className={`ch-cap-cell ${cap.available ? "available" : ""}`} key={key}>
              <div className="ch-cap-head">
                <span>{title}</span>
                <span className={`ch-status ${cap.available ? "success" : "neutral"}`} style={{ height: 19, padding: "0 6px" }}>
                  {cap.available ? <IconCheck size={10} /> : <IconInfo size={10} />}
                  <span>{cap.available ? okText : "不可用"}</span>
                </span>
              </div>
              <span className="ch-code-tag" style={{ alignSelf: "flex-start" }}>
                {gateLabels[cap.gate_phase ?? "none"]}
              </span>
              <span className="ch-cap-reason">{cap.reason}</span>
            </div>
          );
        })}
      </div>

      {mutablePaths.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>允许候选修改的文件清单 ({mutablePaths.length} 项)</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <p className="ch-muted">构建时会检查改动是否在下列路径内。已有分工时，只能写入分给当前工作项的文件。</p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {mutablePaths.map(path => <span className="ch-code-inline" key={path}>{path}</span>)}
            </div>
          </div>
        </details>
      )}

      {hasEvidence && (
        <details className="ch-disclosure">
          <summary>
            <span>查看前置证据与能力策略引用</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {entries.map(([key, title]) => {
              const cap = capabilities[key];
              if (!cap.evidence_refs?.length && !cap.runner_evidence_ref && !cap.policy_ref) return null;
              return (
                <div key={key} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <strong style={{ fontSize: 12 }}>{title}</strong>
                  <KeyValueGrid
                    items={[
                      ...(cap.evidence_refs?.length ? [{ label: "登记证据", value: cap.evidence_refs.map(formatRef).join("；") }] : []),
                      ...(cap.runner_evidence_ref ? [{ label: "Runner 能力证据", value: <IdChip value={cap.runner_evidence_ref} /> }] : []),
                      ...(cap.policy_ref ? [{ label: "策略引用", value: formatRef(cap.policy_ref) }] : []),
                    ]}
                  />
                </div>
              );
            })}
            {capabilities.prerequisites.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <strong style={{ fontSize: 12 }}>声明的前置证据 ({capabilities.prerequisites.length})</strong>
                {capabilities.prerequisites.map(pre => (
                  <div key={`${formatRef(pre.subject_ref)}:${formatRef(pre.evidence_ref)}`} className="ch-muted">
                    {pre.kind} · {formatRef(pre.subject_ref)} → {formatRef(pre.evidence_ref)}
                  </div>
                ))}
              </div>
            )}
          </div>
        </details>
      )}
    </div>
  );
}

export function AgentWaitCard({
  wait,
  taskId,
  workspaceId,
  nav,
}: {
  wait: AgentSummary["waits"][number];
  taskId: string;
  workspaceId?: string;
  nav: AppNavigation;
}) {
  const preparingFiles = wait.operation_id.startsWith("workspace-materialize-");
  const message = wait.operation_id.startsWith("msg-");
  const blocked = wait.state === "waiting" ? wait.resume_blocked_reason : null;
  const reason = blocked ? explainCode(blocked) : null;
  const waitingForBuild = !blocked && wait.state === "waiting" && wait.operation_id.startsWith("build-operation-");
  const model = blocked?.startsWith("agent_model_") || blocked === "model_pricing_unavailable"
    || blocked === "agent_budget_currency_unsupported";
  const permission = blocked && ["permission_denied", "permission_revision_changed", "identity_not_current"].includes(blocked);
  return (
    <div className="ch-blocker-card">
      <div style={{ display: "flex", flexDirection: "column", gap: 5, minWidth: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>
            {blocked ? "结果已返回，会话暂时无法继续" : wait.state !== "waiting" ? "等待已结束"
              : message ? "等待开发会话回复" : preparingFiles ? "等待准备工作区代码" : waitingForBuild ? "等待构建结果" : "等待外部操作完成"}
          </strong>
          <StatusBadge value={blocked ? "blocked" : wait.state} />
          {wait.required_for_completion && <span className="ch-code-tag">完成任务必需</span>}
        </div>
        {reason && (
          <div className="ch-btn-group">
            <span title={blocked ?? undefined}>{reason.title}</span>
            {reason.hint && <span className="ch-muted">{reason.hint}</span>}
            {model || permission ? (
              <button className="ch-btn ch-btn-sm" onClick={() => nav.openSettings(model ? "models" : "members")}>
                {model ? "模型配置" : "成员权限"}
              </button>
            ) : (
              <button className="ch-btn ch-btn-sm" onClick={() => nav.openTask(taskId, "overview")}>查看任务</button>
            )}
          </div>
        )}
        {!blocked && message && wait.timed_out_at && wait.state === "waiting" && (
          <span className="ch-muted">等待已超时，请查看原问题和收件方进度，必要时补充说明。</span>
        )}
        {waitingForBuild && (
          <span className="ch-muted">队列繁忙时会自动排队，点击构建操作 ID 查看进度。</span>
        )}
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <IdChip value={wait.wait_condition_id} label="等待" />
          <IdChip value={wait.from_run_id} label="来源 Run" />
          <IdChip value={wait.tool_call_id} label="工具调用" />
          {wait.continuation_run_id && <IdChip value={wait.continuation_run_id} label="后续 Run" />}
        </div>
      </div>
      <div style={{ flexShrink: 0 }}>
        <IdChip
          value={wait.operation_id}
          label={message ? "原问题" : preparingFiles ? "准备操作" : waitingForBuild ? "构建操作" : "操作 ID"}
          onClick={message ? () => document.getElementById(wait.operation_id)?.focus()
            : () => nav.openOperation(buildOperationJump(wait.operation_id, { taskId, workspaceId }))}
          jumpTitle={message ? "查看原问题" : "前往操作状态查询核对该等待操作"}
        />
      </div>
    </div>
  );
}

export function AgentRunDetailView({
  hub,
  task,
  run,
  currency,
  nav,
  embeddedInFeed = false,
  fallbackModelName,
  workItem,
}: {
  hub: Hub;
  task: Task;
  run: AgentRunDetail;
  currency: string;
  nav: AppNavigation;
  embeddedInFeed?: boolean;
  fallbackModelName?: string | null;
  workItem?: AgentSummary["work_items"][number] | null;
}) {
  const [enqueue, setEnqueue] = useState(false);
  const candidateOp = !embeddedInFeed ? run.handoff?.candidate_operation_id : undefined;
  const { view, error } = useTaskMergeQueue(hub, candidateOp ? task : undefined);
  const candidate = view?.candidates.find(item => item.freeze_operation_id === candidateOp
    && item.binding.work_item_id === run.work_item_id);
  const entry = view?.entries.find(item => item.candidate.freeze_operation_id === candidateOp
    && item.candidate.binding.work_item_id === run.work_item_id && item.state !== "withdrawn");
  const workspaceId = candidate?.binding.workspace_id ?? entry?.candidate.binding.workspace_id ?? run.workspace_id ?? undefined;
  const jumpToOperation = (id: string) => nav.openOperation(buildOperationJump(id, { taskId: run.task_id, workspaceId }));

  // 仅在独立模式（非对话流嵌入）下保留工具时间线渲染
  const groupedCalls = useMemo(() => {
    if (embeddedInFeed) return [];
    const map = new Map<string, {
      tool_call_id: string;
      tool_name: string;
      call_run_id: string;
      events: AgentRunDetail["tool_timeline"];
    }>();
    for (const ev of run.tool_timeline) {
      let group = map.get(ev.tool_call_id);
      if (!group) {
        group = { tool_call_id: ev.tool_call_id, tool_name: ev.tool_name, call_run_id: ev.call_run_id, events: [] };
        map.set(ev.tool_call_id, group);
      }
      group.events.push(ev);
    }
    return [...map.values()];
  }, [embeddedInFeed, run.tool_timeline]);

  const hasReserved = run.requests.some(req => parseNumberSafe(req.reserved_cost) > 0);
  const hasTechnicalLinks = run.operation_ids.length > 0 || run.evidence_refs.length > 0 || Boolean(run.verification_report_id);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {run.truncated && (
        <Callout tone="warn">本轮详情已截断，仅显示服务端返回范围内的工具事件与模型请求。</Callout>
      )}

      {!embeddedInFeed && run.handoff && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 12 }}>Agent 汇报与交接说明</strong>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <span className="ch-code-tag" title={run.handoff.reason}>
                {explainCode(run.handoff.reason).title}
              </span>
              {run.handoff.tool_calls != null && (
                <span className="ch-code-tag">工具调用 {run.handoff.tool_calls} 次</span>
              )}
              {run.handoff.repeated_feedback_calls != null && run.handoff.repeated_feedback_calls > 0 && (
                <span className="ch-code-tag">
                  重复反馈 {run.handoff.repeated_feedback_calls}
                  {run.handoff.max_no_progress_calls != null ? ` / ${run.handoff.max_no_progress_calls}` : ""}
                </span>
              )}
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div>
              <div className="ch-muted" style={{ fontSize: 12, marginBottom: 4 }}>结论摘要</div>
              <MarkdownView content={run.handoff.summary} />
            </div>
            <div>
              <div className="ch-muted" style={{ fontSize: 12, marginBottom: 4 }}>建议下一步</div>
              <MarkdownView content={run.handoff.next_action} />
            </div>
          </div>

          {(run.handoff.candidate_operation_id || run.handoff.report_id) && (
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              {candidateOp && (
                <IdChip
                  value={candidateOp}
                  label="候选操作"
                  onClick={() => jumpToOperation(candidateOp)}
                  jumpTitle="前往操作状态查询查看候选版本生成记录"
                />
              )}
              {run.handoff.report_id && (
                <IdChip
                  value={run.handoff.report_id}
                  label="验证报告"
                  onClick={() => nav.openVerification(run.task_id, run.handoff!.report_id!)}
                  jumpTitle="跳转到验证报告详情"
                />
              )}
            </div>
          )}

          {candidateOp && (
            <div className="ch-btn-group">
              {error && <ErrorNotice code={error} prefix="读取候选失败" />}
              {!view && !error && <span className="ch-muted">正在核对工作区保存的候选…</span>}
              {(candidate || entry) && <IdChip value={candidate?.candidate_id ?? entry?.candidate.candidate_id} label="原始候选" />}
              {entry ? (
                <>
                  <StatusBadge value={entry.state} />
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openMergeQueue(entry.entry_id, task.task_id)}>
                    查看合入记录
                  </button>
                </>
              ) : candidate ? (
                <ActionButton size="sm" variant="primary" disabled={!hub.can("candidate.submit")}
                  disabledReason={hub.whyCannot("candidate.submit")} onClick={() => setEnqueue(true)}>
                  加入合并队列
                </ActionButton>
              ) : view && <span className="ch-muted">当前没有与这次操作匹配的有效候选，请核对候选操作和最新工作区。</span>}
            </div>
          )}

          {run.handoff.findings && run.handoff.findings.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <strong style={{ fontSize: 12 }}>审查发现 ({run.handoff.findings.length})</strong>
              {run.handoff.findings.map((finding, idx) => (
                <div
                  key={`${finding.path}:${finding.line}:${idx}`}
                  style={{
                    padding: "8px 10px",
                    borderRadius: "var(--radius-sm)",
                    border: "1px solid var(--border-subtle)",
                    background: "var(--bg-surface)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 4,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <StatusBadge value={finding.severity} />
                    <span className="ch-code-inline">{finding.path}:{finding.line}</span>
                    <strong style={{ fontSize: 12 }}>{finding.title}</strong>
                  </div>
                  <MarkdownView content={finding.reason} />
                </div>
              ))}
            </div>
          )}

          {run.handoff.uncovered && run.handoff.uncovered.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <strong style={{ fontSize: 12 }}>未覆盖说明 ({run.handoff.uncovered.length})</strong>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: "var(--text-secondary)", display: "flex", flexDirection: "column", gap: 4 }}>
                {run.handoff.uncovered.map((item, idx) => (
                  <li key={idx}><MarkdownView content={item} /></li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {!embeddedInFeed && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="ch-section-head">
            <strong style={{ fontSize: 12 }}>工具调用时间线 ({groupedCalls.length} 次调用 / {run.tool_timeline.length} 条记录)</strong>
          </div>
          {groupedCalls.length === 0 ? (
            <p className="ch-muted">本轮无工具调用事件。</p>
          ) : (
            <div className="ch-timeline">
              {groupedCalls.map(group => {
                const lastKind = group.events.at(-1)?.kind ?? "call";
                const opId = group.events.find(e => e.operation_id)?.operation_id ?? null;
                return (
                  <div className="ch-timeline-item" key={group.tool_call_id}>
                    <span className={`ch-timeline-dot ${lastKind}`} />
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span className="ch-code-inline" style={{ fontWeight: 600 }}>{group.tool_name}</span>
                        {group.events.map((ev, i) => (
                          <span key={i} className="ch-code-tag">{toolLabels[ev.kind]}</span>
                        ))}
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <IdChip value={group.tool_call_id} label="Call" />
                        {opId && (
                          <IdChip
                            value={opId}
                            label="Op"
                            onClick={() => jumpToOperation(opId)}
                            jumpTitle="前往操作状态查询核对该工具操作"
                          />
                        )}
                      </div>
                    </div>
                    {group.events.filter(ev => ev.summary).map((ev, i) => (
                      <div key={i} style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.45 }}>
                        <span className="ch-muted">[{toolLabels[ev.kind]}] </span>
                        {explainCode(ev.summary!).title}
                        {explainCode(ev.summary!).title !== ev.summary && (
                          <> <span className="ch-code-tag">{ev.summary}</span></>
                        )}
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* 精简 5 列模型请求表 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <strong style={{ fontSize: 12 }}>模型请求 ({run.requests.length})</strong>
        {run.requests.length === 0 ? (
          <p className="ch-muted">本轮无模型请求记录。</p>
        ) : (
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>模型名</th>
                  <th className="num">输入 / 输出 Token</th>
                  <th className="num">耗时</th>
                  <th className="num">费用</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {run.requests.map(req => {
                  const modelName = req.model_name ?? fallbackModelName ?? null;
                  const hasTokens = req.input_tokens != null || req.output_tokens != null;
                  const cached = req.cached_input_tokens ?? 0;
                  const cachePct = cached > 0 && req.input_tokens && req.input_tokens > 0
                    ? Math.round((cached / req.input_tokens) * 100)
                    : null;
                  return (
                    <tr key={req.request_record_id}>
                      <td>
                        {modelName
                          ? <span className="ch-code-inline">{modelName}</span>
                          : <span className="ch-muted">—</span>}
                      </td>
                      <td className="num">
                        {hasTokens ? (
                          <div className="ch-req-tokens">
                            <span className="ch-mono">
                              {formatTokenCount(req.input_tokens)} / {formatTokenCount(req.output_tokens)}
                            </span>
                            {cached > 0 && (
                              <span className="ch-req-cache-hint">
                                缓存命中 {formatTokenCount(cached)}{cachePct != null ? ` (${cachePct}%)` : ""}
                              </span>
                            )}
                          </div>
                        ) : <span className="ch-muted">—</span>}
                      </td>
                      <td className="num ch-mono">
                        {req.latency_ms != null ? formatDurationMs(req.latency_ms) : <span className="ch-muted">—</span>}
                      </td>
                      <td className="num">
                        <div className="ch-req-tokens">
                          {req.calculated_cost === null
                            ? <span style={{ color: "var(--warn-fg)" }}>{unknownAmount}</span>
                            : <span className="ch-mono">{req.calculated_cost} {currency}</span>}
                          {req.billed_amount !== null && (
                            <span className="ch-req-cache-hint">
                              账单 {req.billed_amount} {req.billed_currency ?? ""}
                            </span>
                          )}
                        </div>
                      </td>
                      <td><StatusBadge value={req.state} /></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {run.waits.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <strong style={{ fontSize: 12 }}>本轮产生的等待 ({run.waits.length})</strong>
          {run.waits.map(wait => (
            <AgentWaitCard
              key={wait.wait_condition_id}
              wait={wait}
              taskId={run.task_id}
              workspaceId={workspaceId}
              nav={nav}
            />
          ))}
        </div>
      )}

      {/* 费用与技术明细（默认折叠） */}
      <details className="ch-disclosure">
        <summary>
          <span>费用与技术明细</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <KeyValueGrid
            items={[
              { label: "推进结果", value: run.outcome ? (RUN_OUTCOME_LABELS[run.outcome] ?? run.outcome) : "—" },
              {
                label: "结果原因码",
                value: run.reason_code ? (
                  <span title={run.reason_code}>
                    {explainCode(run.reason_code).title}
                    {explainCode(run.reason_code).title !== run.reason_code && (
                      <> <span className="ch-code-tag">{run.reason_code}</span></>
                    )}
                  </span>
                ) : "—",
              },
              { label: "工具协议", value: <span className="ch-code-inline">{run.tool_protocol_revision}</span> },
              { label: "模型请求次数", value: <span className="ch-mono">{run.request_count}</span> },
              ...(parseNumberSafe(run.reserved_cost) > 0
                ? [{ label: "本轮预留金额", value: <span className="ch-mono">{run.reserved_cost} {currency}</span> }]
                : []),
              { label: "创建时间", value: <TimeText value={run.created_at} /> },
              { label: "开始时间", value: <TimeText value={run.started_at} /> },
              ...(run.deadline_at ? [{ label: "截止时间", value: <TimeText value={run.deadline_at} mode="countdown" /> }] : []),
              { label: "输入集", value: <span className="ch-code-inline">{formatRef(run.input_set_ref)}</span> },
            ]}
          />

          {run.requests.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <strong style={{ fontSize: 12 }}>请求记录与对账字段 ({run.requests.length})</strong>
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead>
                    <tr>
                      <th>请求记录</th>
                      <th>实测档位</th>
                      {hasReserved && <th className="num">预留金额</th>}
                      <th className="num">账单金额</th>
                      <th>观察与核对</th>
                      <th>记录时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {run.requests.map(req => (
                      <tr key={req.request_record_id}>
                        <td><IdChip value={req.request_record_id} /></td>
                        <td>
                          {req.service_tier
                            ? <span className="ch-code-tag">{serviceTierLabel(req.service_tier)}</span>
                            : <span className="ch-muted">—</span>}
                        </td>
                        {hasReserved && <td className="num ch-mono">{req.reserved_cost} {currency}</td>}
                        <td className="num">
                          {req.billed_amount === null
                            ? <span className="ch-muted">{unknownAmount}</span>
                            : `${req.billed_amount} ${req.billed_currency ?? "（币种待核对）"}`}
                        </td>
                        <td>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            {req.observation_revision != null && <span className="ch-code-tag">r{req.observation_revision}</span>}
                            {req.reconciliation_evidence_ref
                              ? <IdChip value={req.reconciliation_evidence_ref} />
                              : <span className="ch-muted">—</span>}
                          </div>
                        </td>
                        <td>{req.created_at ? <TimeText value={req.created_at} /> : <span className="ch-muted">—</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {hasTechnicalLinks && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <strong style={{ fontSize: 12 }}>关联操作与证据</strong>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {run.operation_ids.map(opId => (
                  <IdChip
                    key={opId}
                    value={opId}
                    label="Op"
                    onClick={() => jumpToOperation(opId)}
                    jumpTitle="前往操作状态查询"
                  />
                ))}
                {run.verification_report_id && (
                  <IdChip
                    value={run.verification_report_id}
                    label="验证报告"
                    onClick={() => nav.openVerification(run.task_id, run.verification_report_id!)}
                    jumpTitle="跳转到验证报告标签查看正式验收结果"
                  />
                )}
                {run.evidence_refs.map(ref => (
                  <span className="ch-code-inline" key={`${ref.kind}:${ref.object_id}:${ref.revision}`}>{formatRef(ref)}</span>
                ))}
              </div>
            </div>
          )}

          {workItem && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <strong style={{ fontSize: 12 }}>工作项能力矩阵与前置条件</strong>
              <AgentWorkItemCard item={workItem} />
            </div>
          )}
        </div>
      </details>

      {enqueue && candidate && (
        <MergeEnqueueModal
          hub={hub}
          tasks={[task]}
          initialTaskId={task.task_id}
          initialCandidateId={candidate.candidate_id}
          close={() => setEnqueue(false)}
          onSuccess={id => nav.openMergeQueue(id, task.task_id)}
        />
      )}
    </div>
  );
}
