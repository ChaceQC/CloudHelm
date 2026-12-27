import { reasoningEffortLabel, serviceTierLabel } from "../../lib/modelOptions";
import { useUxMode } from "../../lib/uxMode";
import type { AgentRunStreamChunk } from "../../types";
import { IconRefresh } from "../Icons";
import { StatusBadge } from "../Primitives";
import type { StreamFilterKind } from "./streamReducer";
import type { RunStreamStats } from "./useAgentRunStream";

function formatCompactTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

export function RunToolbarAndStats({
  isActive,
  streamState,
  effectiveState,
  latestRequest,
  handoffStarted,
  stats,
  filterKind,
  onFilterChange,
  onReload,
}: {
  isActive: boolean;
  streamState: "connecting" | "streaming" | "done" | "error";
  effectiveState: string;
  latestRequest: AgentRunStreamChunk | null;
  handoffStarted: boolean;
  stats: RunStreamStats;
  filterKind: StreamFilterKind;
  onFilterChange: (next: StreamFilterKind) => void;
  onReload?: () => void;
}) {
  const { isExpert } = useUxMode();
  const totalTokens = stats.inputTokens + stats.outputTokens;
  const issueCount = stats.failedToolCount + stats.retryCount;
  const showFilterBar = stats.toolCount + stats.thinkingCount + stats.replyCount + issueCount >= 2;

  const filterItems: Array<{ key: StreamFilterKind; label: string; count?: number }> = [
    { key: "all", label: "全部" },
    ...(stats.replyCount > 0 ? [{ key: "reply" as const, label: "回复", count: stats.replyCount }] : []),
    ...(stats.toolCount > 0 ? [{ key: "tool" as const, label: "工具", count: stats.toolCount }] : []),
    ...(stats.thinkingCount > 0 ? [{ key: "thinking" as const, label: "思考", count: stats.thinkingCount }] : []),
    ...(issueCount > 0 ? [{ key: "issue" as const, label: "异常", count: issueCount }] : []),
  ];

  return (
    <div className="ch-stack-xs">
      <div className="ch-live-head">
        <div className="ch-row ch-row-wrap">
          <span className={`ch-live-dot ${isActive ? "active" : streamState === "error" ? "error" : "done"}`} />
          <strong className="ch-secondary">
            {isActive ? "对话与执行流（进行中）" : "对话与执行记录"}
          </strong>
          <StatusBadge value={effectiveState} label={effectiveState === "succeeded" ? "本轮结束" : undefined} />
          {latestRequest?.model_name && (
            <span className="ch-code-inline">{latestRequest.model_name}</span>
          )}
          {isExpert && latestRequest?.reasoning_effort && (
            <span className="ch-code-tag">
              推理：{reasoningEffortLabel(latestRequest.reasoning_effort)}
            </span>
          )}
          {isExpert && latestRequest?.service_tier && (
            <span className="ch-code-tag">
              档位：{serviceTierLabel(latestRequest.service_tier)}
            </span>
          )}
          {handoffStarted && isActive && (
            <span className="ch-code-tag">正在生成交接结论…</span>
          )}
        </div>

        <div className="ch-row ch-row-wrap">
          {stats.toolCount > 0 && (
            <span className="ch-muted">工具 {stats.toolCount} 次</span>
          )}
          {totalTokens > 0 && (
            <span
              className="ch-muted ch-mono"
              title={`输入 ${stats.inputTokens.toLocaleString()} / 输出 ${stats.outputTokens.toLocaleString()}${stats.cachedInputTokens > 0 ? ` / 缓存命中 ${stats.cachedInputTokens.toLocaleString()}` : ""}`}
            >
              Token {formatCompactTokens(totalTokens)}
            </span>
          )}
          {stats.costLabel && (
            <span className="ch-muted ch-mono">费用 {stats.costLabel}</span>
          )}
          {onReload && (
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-xs"
              onClick={onReload}
              title="重新读取本轮执行记录"
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          )}
        </div>
      </div>

      {showFilterBar && filterItems.length > 2 && (
        <div className="ch-preset-row" role="tablist" aria-label="筛选执行流内容">
          {filterItems.map(item => (
            <button
              key={item.key}
              type="button"
              role="tab"
              aria-selected={filterKind === item.key}
              className={`ch-preset-btn ${filterKind === item.key ? "active" : ""}`}
              onClick={() => onFilterChange(item.key)}
            >
              {item.count != null ? `${item.label} (${item.count})` : item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
