import { useEffect, useRef, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { parseNumberSafe } from "../lib/format";
import type { Task } from "../types";
import { IconChevronDown, IconPlay, IconPlus, IconRefresh, IconSliders } from "./Icons";
import { ActionButton, KeyValueGrid } from "./Primitives";

export function AgentBudgetBar({
  task,
  agent,
  resumable,
  resumableLabel,
  canAdvance,
  advanceDisabledReason,
  canLaunch,
  launchDisabledReason,
  canQuery,
  loading,
  refreshDisabledReason,
  onContinue,
  onLaunch,
  onOpenModels,
  onRefresh,
}: {
  task: Task;
  agent: AgentSummary | undefined;
  resumable: boolean;
  resumableLabel?: string;
  canAdvance: boolean;
  advanceDisabledReason?: string;
  canLaunch: boolean;
  launchDisabledReason?: string;
  canQuery: boolean;
  loading: boolean;
  refreshDisabledReason?: string;
  onContinue: () => void;
  onLaunch: () => void;
  onOpenModels: () => void;
  onRefresh: () => void;
}) {
  const [popoverOpen, setPopoverOpen] = useState(false);
  const stripRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!popoverOpen) return;
    const onPointer = (e: MouseEvent) => {
      if (stripRef.current && !stripRef.current.contains(e.target as Node)) setPopoverOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPopoverOpen(false);
    };
    window.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [popoverOpen]);

  const currency = task.declaration.budget.currency;
  const budgetCap = parseNumberSafe(task.declaration.budget.amount);
  const knownCost = parseNumberSafe(agent?.budget.known_calculated_cost);
  const knownBilled = parseNumberSafe(agent?.budget.known_billed_cost);
  const unknownReserved = parseNumberSafe(agent?.budget.unknown_reserved_cost);
  const effectiveBudgetCost = parseNumberSafe(agent?.budget.effective_budget_cost);
  const conservativeKnown = Math.max(knownCost, effectiveBudgetCost - unknownReserved);
  const knownPct = budgetCap > 0 ? Math.min(100, (conservativeKnown / budgetCap) * 100) : 0;
  const unknownPct = budgetCap > 0 ? Math.min(100 - knownPct, (unknownReserved / budgetCap) * 100) : 0;

  const usedLabel = !agent
    ? `上限 ${task.declaration.budget.amount} ${currency}`
    : `${agent.budget.known_calculated_cost ?? "0"} / ${task.declaration.budget.amount} ${currency}`;
  const continueText = resumableLabel ? `继续推进 · ${resumableLabel}` : "继续推进";

  return (
    <div className="ch-budget-strip" ref={stripRef}>
      <button
        type="button"
        className="ch-budget-summary-btn"
        aria-expanded={popoverOpen}
        onClick={() => setPopoverOpen(v => !v)}
        title="点击查看费用与预算图例"
      >
        <div className="ch-budget-mini-bar" aria-hidden="true">
          <div className="ch-budget-seg-known" style={{ width: `${knownPct}%` }} />
          <div className="ch-budget-seg-unknown" style={{ width: `${unknownPct}%` }} />
        </div>
        <span className="ch-mono" style={{ fontWeight: 600 }}>{usedLabel}</span>
        {agent && agent.budget.unknown_request_count > 0 && (
          <span className="ch-status warn" style={{ height: 19 }}>
            {agent.budget.unknown_request_count} 笔待核对
          </span>
        )}
        <IconChevronDown size={13} style={{ color: "var(--text-muted)", flexShrink: 0 }} />
      </button>

      <div className="ch-btn-group">
        {resumable && (
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!canAdvance}
            disabledReason={advanceDisabledReason}
            title={resumableLabel ? `继续推进工作项「${resumableLabel}」` : "继续推进当前会话"}
            onClick={onContinue}
          >
            <IconPlay size={12} />
            <span>{continueText}</span>
          </ActionButton>
        )}
        <ActionButton
          size="sm"
          variant={resumable ? "default" : "primary"}
          disabled={!canLaunch}
          disabledReason={launchDisabledReason}
          onClick={onLaunch}
        >
          <IconPlus size={12} />
          <span>新建会话</span>
        </ActionButton>
        <button
          type="button"
          className="ch-btn ch-btn-sm ch-btn-icon"
          title="模型配置"
          aria-label="模型配置"
          onClick={onOpenModels}
        >
          <IconSliders size={13} />
        </button>
        <ActionButton
          size="sm"
          className="ch-btn-icon"
          aria-label="刷新 Agent 状态"
          title="刷新状态"
          disabled={!canQuery || loading}
          disabledReason={refreshDisabledReason}
          onClick={onRefresh}
        >
          <IconRefresh size={13} />
        </ActionButton>
      </div>

      {popoverOpen && (
        <div className="ch-budget-popover" role="dialog" aria-label="任务费用明细">
          <div className="ch-section-head">
            <strong style={{ fontSize: 13 }}>费用与预算明细</strong>
            <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>
              上限 {task.declaration.budget.amount} {currency}
            </span>
          </div>
          <div className="ch-budget-bar" aria-label="预算占用比例">
            <div className="ch-budget-seg-known" style={{ width: `${knownPct}%` }} />
            <div className="ch-budget-seg-unknown" style={{ width: `${unknownPct}%` }} />
          </div>
          <div className="ch-budget-legend">
            <span>
              <span className="ch-legend-dot" style={{ background: "var(--accent)" }} />
              蓝色：已确认计算费用
            </span>
            <span>
              <span className="ch-legend-dot" style={{ background: "var(--warn-dot)" }} />
              黄色：待核对预留额度
            </span>
            <span>
              <span className="ch-legend-dot" style={{ background: "var(--border-strong)" }} />
              灰色：剩余可用预算
            </span>
          </div>
          <KeyValueGrid
            items={[
              {
                label: "已知计算费用",
                value: agent
                  ? agent.budget.known_calculated_cost === null
                    ? "暂无"
                    : `${agent.budget.known_calculated_cost} ${agent.budget.currency}`
                  : "—",
              },
              {
                label: "已核对账单",
                value: agent?.budget.known_billed_cost != null
                  ? `${agent.budget.known_billed_cost} ${agent.budget.currency}`
                  : "未核对",
              },
              {
                label: "待核对费用预留",
                value: agent
                  ? unknownReserved > 0
                    ? `${agent.budget.unknown_reserved_cost} ${agent.budget.currency}（${agent.budget.unknown_request_count} 笔）`
                    : `${agent.budget.unknown_request_count} 笔`
                  : "—",
              },
              ...(knownBilled > knownCost && agent ? [{
                label: "有效占用总额",
                value: `${agent.budget.effective_budget_cost} ${agent.budget.currency}`,
              }] : []),
            ]}
          />
          {agent?.truncated && (
            <span className="ch-muted" style={{ fontSize: 12 }}>
              会话列表有截断，以上费用仍按整个任务统计。
            </span>
          )}
        </div>
      )}
    </div>
  );
}
