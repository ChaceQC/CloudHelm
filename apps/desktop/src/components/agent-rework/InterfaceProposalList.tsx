import { useState } from "react";
import { workItemName } from "../../lib/format";
import { useUxMode } from "../../lib/uxMode";
import type {
  InterfaceChangeDecision,
  InterfaceChangeProposalView,
  PendingCommand,
  Task,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconCheckCircle, IconRefresh } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "../Primitives";

const PROPOSAL_STATE_META: Record<InterfaceChangeProposalView["state"], { badge: string; label: string }> = {
  open: { badge: "info", label: "待复核" },
  reviewing: { badge: "info", label: "协调复核中" },
  escalated: { badge: "warn", label: "待人工处理" },
  approved: { badge: "approved", label: "已批准" },
  rejected: { badge: "failed", label: "已驳回" },
  superseded: { badge: "superseded", label: "已替代" },
};

const EFFECT_LABELS: Record<string, string> = {
  modify: "需修改代码",
  recheck: "需重新核对",
  unchanged: "无需改动",
};

function currentTaskContract(task: Task): string {
  for (const item of task.work_items) {
    if (item.assignment?.contract?.trim()) return item.assignment.contract.trim();
  }
  return "";
}

export function InterfaceProposalList({
  hub,
  task,
  canQuery,
  canResolveState,
  proposals,
  pendingCount,
  loading,
  error,
  refreshError,
  onReload,
  isResolvingProposal,
  proposalError,
  proposalPending,
  onRetryProposalPending,
  onResolveProposal,
}: {
  hub: Hub;
  task: Task;
  canQuery: boolean;
  canResolveState: boolean;
  proposals: InterfaceChangeProposalView[];
  pendingCount: number;
  loading: boolean;
  error: string;
  refreshError: string;
  onReload: () => void;
  isResolvingProposal: (proposalId: string) => boolean;
  proposalError: string;
  proposalPending: PendingCommand | null;
  onRetryProposalPending: () => void;
  onResolveProposal: (proposalId: string, decision: InterfaceChangeDecision) => Promise<boolean>;
}) {
  const { isExpert } = useUxMode();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<"approved" | "rejected">("approved");
  const [updatedContract, setUpdatedContract] = useState("");
  const [includePathRequests, setIncludePathRequests] = useState(true);
  const [summary, setSummary] = useState("");
  const [nextAction, setNextAction] = useState("");

  const resolveDisabledReason = hub.whyCannot("task.command")
    ?? hub.whyCannot("workspace.write")
    ?? (!canResolveState ? "当前任务状态不支持处理接口变更提案（需进行中或已暂停且输入有效）" : undefined);

  const openEditor = (proposal: InterfaceChangeProposalView) => {
    if (editingId === proposal.proposal_id) {
      setEditingId(null);
      return;
    }
    const baseContract = currentTaskContract(task);
    const draftedContract = proposal.decision?.updated_contract
      ?? (baseContract
        ? `${baseContract}\n\n${proposal.proposed_contract_delta}`
        : proposal.proposed_contract_delta);
    setEditingId(proposal.proposal_id);
    setOutcome("approved");
    setUpdatedContract(draftedContract);
    setIncludePathRequests(true);
    setSummary(proposal.decision?.summary ?? `同意「${proposal.title}」接口调整`);
    setNextAction(proposal.decision?.next_action ?? "按更新后的共同约定继续开发并同步相关工作项。");
  };

  const handleSubmitDecision = async (proposal: InterfaceChangeProposalView) => {
    const cleanSummary = summary.trim();
    const cleanNext = nextAction.trim();
    const cleanContract = updatedContract.trim();
    if (!cleanSummary || !cleanNext) return;
    if (outcome === "approved" && !cleanContract) return;
    const grants = outcome === "approved" && includePathRequests
      ? (proposal.decision?.path_grants.length
        ? proposal.decision.path_grants
        : proposal.requested_writable_globs.length > 0
          ? [{ work_item_key: proposal.proposer_key, globs: proposal.requested_writable_globs }]
          : [])
      : [];
    const transfers = outcome === "approved" && includePathRequests
      ? (proposal.decision?.path_transfers.length ? proposal.decision.path_transfers : proposal.requested_path_transfers)
      : [];
    const decision: InterfaceChangeDecision = {
      proposal_id: proposal.proposal_id,
      outcome,
      updated_contract: outcome === "approved" ? cleanContract : null,
      path_grants: grants,
      path_transfers: transfers,
      work_item_effects: outcome === "approved" ? (proposal.decision?.work_item_effects ?? []) : [],
      summary: cleanSummary,
      next_action: cleanNext,
    };
    const ok = await onResolveProposal(proposal.proposal_id, decision);
    if (ok) setEditingId(null);
  };

  const retryBusy = proposalPending ? hub.isBusy(`retry:${proposalPending.idempotency_key}`) : false;

  return (
    <section className="ch-card">
      <div className="ch-row-between ch-row-wrap">
        <div className="ch-row ch-row-wrap">
          <h3 className="ch-section-title">多 Agent 接口变更提案 ({proposals.length})</h3>
          {pendingCount > 0 && <StatusBadge value="waiting_user" label={`${pendingCount} 项待处理`} />}
        </div>
        <ActionButton size="sm" disabled={!canQuery || loading} onClick={onReload}>
          <IconRefresh size={12} />
          <span>{loading ? "刷新中…" : "刷新提案"}</span>
        </ActionButton>
      </div>

      {error && <ErrorNotice code={error} prefix="读取接口变更提案失败" />}
      {!error && refreshError && (
        <ErrorNotice code={refreshError} prefix="后台刷新接口变更提案失败（仍显示上次结果）" tone="warn" />
      )}
      {proposalError && (
        <ErrorNotice
          code={proposalError}
          prefix="处理接口变更提案失败"
          action={proposalPending ? (
            <button type="button" className="ch-btn ch-btn-sm" disabled={retryBusy} onClick={onRetryProposalPending}>
              {retryBusy ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}

      {proposals.length === 0 ? (
        <EmptyState
          icon={<IconCheckCircle size={17} />}
          title="暂无接口变更提案"
          description="多 Agent 并行开发过程中，若某方需要调整共同接口约定或跨目录写入权限，提案会出现在这里供审核。"
        />
      ) : (
        <div className="ch-stack-sm">
          {proposals.map(proposal => {
            const stateMeta = PROPOSAL_STATE_META[proposal.state];
            const canDecide = proposal.state === "open" || proposal.state === "reviewing" || proposal.state === "escalated";
            const isEditing = editingId === proposal.proposal_id;
            const submitting = isResolvingProposal(proposal.proposal_id);
            const hasPathRequests = proposal.requested_writable_globs.length > 0 || proposal.requested_path_transfers.length > 0;

            return (
              <div key={proposal.proposal_id} className="ch-card-subtle ch-stack-sm">
                <div className="ch-row-between ch-row-wrap">
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    <StatusBadge value={stateMeta.badge} label={stateMeta.label} />
                    {proposal.breaking_change && <StatusBadge value="blocking" label="破坏性变更" />}
                    <strong>{proposal.title}</strong>
                    <span className="ch-code-tag">发起方：{workItemName(proposal.proposer_key)}</span>
                    {proposal.affected_keys.length > 0 && (
                      <span className="ch-muted">
                        影响：{proposal.affected_keys.map(workItemName).join("、")}
                      </span>
                    )}
                  </div>
                  <div className="ch-row">
                    <TimeText value={proposal.updated_at} />
                    {canDecide && (
                      <ActionButton
                        size="sm"
                        variant={proposal.state === "escalated" ? "primary" : "default"}
                        disabled={Boolean(resolveDisabledReason)}
                        disabledReason={resolveDisabledReason}
                        onClick={() => openEditor(proposal)}
                      >
                        <span>{isEditing ? "收起处理表单" : "人工处理"}</span>
                      </ActionButton>
                    )}
                  </div>
                </div>

                <div className="ch-stack-xs">
                  <span className="ch-muted">变更理由</span>
                  <MarkdownView content={proposal.rationale} />
                </div>

                <div className="ch-stack-xs">
                  <span className="ch-muted">提议修改的接口约定</span>
                  <pre className="ch-tool-output-pre">{proposal.proposed_contract_delta}</pre>
                </div>

                {hasPathRequests && (
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    {proposal.requested_writable_globs.map(glob => (
                      <span key={glob} className="ch-code-tag">申请可写：{glob}</span>
                    ))}
                    {proposal.requested_path_transfers.map((tr, idx) => (
                      <span key={`${tr.from_key}-${tr.to_key}-${idx}`} className="ch-code-tag">
                        目录移交：{workItemName(tr.from_key)} → {workItemName(tr.to_key)}（{tr.pattern}）
                      </span>
                    ))}
                  </div>
                )}

                {proposal.decision && (
                  <div className="ch-card ch-stack-xs">
                    <div className="ch-row ch-row-wrap">
                      <strong>处理记录</strong>
                      <StatusBadge value={proposal.decision.outcome === "approved" ? "approved" : proposal.decision.outcome === "rejected" ? "failed" : "waiting_user"} />
                    </div>
                    <MarkdownView content={proposal.decision.summary} />
                    <span className="ch-muted">下一步：{proposal.decision.next_action}</span>
                    {proposal.decision.work_item_effects.length > 0 && (
                      <div className="ch-row ch-row-wrap ch-gap-xs">
                        {proposal.decision.work_item_effects.map(eff => (
                          <span key={eff.key} className="ch-code-tag">
                            {workItemName(eff.key)}：{EFFECT_LABELS[eff.effect] ?? eff.effect}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {isExpert && (
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    <IdChip value={proposal.proposal_id} label="提案" />
                    <span className="ch-muted">分工 v{proposal.base_plan_revision} · 约定 v{proposal.base_contract_revision}</span>
                    {proposal.coordinator_run_id && <IdChip value={proposal.coordinator_run_id} label="协调 Run" />}
                  </div>
                )}

                {isEditing && (
                  <div className="ch-stack-sm" style={{ paddingTop: 8, borderTop: "1px solid var(--border-subtle)" }}>
                    <div className="ch-btn-group">
                      <button
                        type="button"
                        className={`ch-btn ch-btn-sm ${outcome === "approved" ? "ch-btn-primary" : ""}`}
                        onClick={() => {
                          setOutcome("approved");
                          if (!summary.trim() || summary.startsWith("驳回")) setSummary(`同意「${proposal.title}」接口调整`);
                          if (!nextAction.trim() || nextAction.includes("原有约定")) setNextAction("按更新后的共同约定继续开发并同步相关工作项。");
                        }}
                      >
                        批准并更新约定
                      </button>
                      <button
                        type="button"
                        className={`ch-btn ch-btn-sm ${outcome === "rejected" ? "ch-btn-danger" : ""}`}
                        onClick={() => {
                          setOutcome("rejected");
                          if (!summary.trim() || summary.startsWith("同意")) setSummary(`驳回「${proposal.title}」提案`);
                          if (!nextAction.trim() || nextAction.includes("更新后")) setNextAction("维持原有共同约定，请发起方按既有接口实现。");
                        }}
                      >
                        驳回提案
                      </button>
                    </div>

                    {outcome === "approved" && (
                      <>
                        <label className="ch-field">
                          <span className="ch-field-label">更新后的共同接口约定（必填）</span>
                          <textarea
                            className="ch-textarea ch-input-mono"
                            rows={5}
                            disabled={submitting}
                            value={updatedContract}
                            onChange={e => setUpdatedContract(e.target.value)}
                            maxLength={8192}
                            placeholder="填写批准后生效的完整共同接口约定"
                          />
                        </label>
                        {hasPathRequests && (
                          <label className="ch-check">
                            <input type="checkbox" checked={includePathRequests} disabled={submitting} onChange={e => setIncludePathRequests(e.target.checked)} />
                            <span>同步批准提案中申请的可写目录与目录移交</span>
                          </label>
                        )}
                      </>
                    )}

                    <div className="ch-form-row">
                      <label className="ch-field">
                        <span className="ch-field-label">{outcome === "approved" ? "批准说明（必填）" : "驳回理由（必填）"}</span>
                        <input className="ch-input" disabled={submitting} value={summary} onChange={e => setSummary(e.target.value)} maxLength={1024} />
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">后续行动指引（必填）</span>
                        <input className="ch-input" disabled={submitting} value={nextAction} onChange={e => setNextAction(e.target.value)} maxLength={512} />
                      </label>
                    </div>

                    <div className="ch-row-end">
                      <button type="button" className="ch-btn ch-btn-sm" disabled={submitting} onClick={() => setEditingId(null)}>
                        取消
                      </button>
                      <ActionButton
                        size="sm"
                        variant={outcome === "approved" ? "primary" : "danger"}
                        disabled={submitting || !summary.trim() || !nextAction.trim() || (outcome === "approved" && !updatedContract.trim())}
                        onClick={() => void handleSubmitDecision(proposal)}
                      >
                        <span>{submitting ? "提交中…" : outcome === "approved" ? "确认批准" : "确认驳回"}</span>
                      </ActionButton>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
