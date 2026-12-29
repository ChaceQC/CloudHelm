import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { AgentToolIoView } from "../../types";
import { IconBrain, IconChevronRight, IconHammer } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import type {
  ConversationFeedItem,
  ThinkingFeedItem,
  ToolCallFeedItem,
} from "./sessionStreamReducer";
import { ToolCallCard } from "./ToolCallCard";

export type ActivityItem = ToolCallFeedItem | ThinkingFeedItem;

export type GroupedFeedEntry =
  | { kind: "single"; item: ConversationFeedItem }
  | { kind: "activity_group"; key: string; items: ActivityItem[]; hasFollowingContent: boolean };

type ToolBucket = "edit" | "read" | "command" | "search" | "subagent" | "other";

function classifyTool(item: ToolCallFeedItem): ToolBucket {
  const name = (item.toolName || "").toLowerCase();
  const action = (item.action || "").toLowerCase();
  if (
    item.displayKind === "diff"
    || name.includes("apply_patch")
    || name.includes("create_file")
    || name.includes("delete_file")
    || name.includes("edit")
    || name.includes("write")
  ) {
    return "edit";
  }
  if (
    item.displayKind === "terminal"
    || name.includes("exec")
    || name.includes("run_test")
    || name.includes("run_lint")
    || action.includes("exec")
  ) {
    return "command";
  }
  if (
    item.displayKind === "code"
    || name.includes("read_file")
    || action.includes("read_file")
  ) {
    return "read";
  }
  if (
    item.displayKind === "search"
    || name.includes("search")
    || name.includes("list_files")
    || name.includes("grep")
  ) {
    return "search";
  }
  if (item.displayKind === "subagent" || name.startsWith("agent_")) {
    return "subagent";
  }
  return "other";
}

function joinSummaryParts(parts: string[]): string {
  if (parts.length === 0) return "";
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return `${parts[0]} 和 ${parts[1]}`;
  return `${parts.slice(0, -1).join("，")} 和 ${parts[parts.length - 1]}`;
}

export function formatActivitySummary(items: readonly ActivityItem[]): {
  label: string;
  runningCount: number;
  failedCount: number;
  toolCount: number;
  thinkingCount: number;
} {
  const counts: Record<ToolBucket, number> = {
    edit: 0,
    read: 0,
    command: 0,
    search: 0,
    subagent: 0,
    other: 0,
  };
  let runningCount = 0;
  let failedCount = 0;
  let toolCount = 0;
  let thinkingCount = 0;

  for (const item of items) {
    if (item.kind === "thinking") {
      thinkingCount += 1;
      if (item.streaming) runningCount += 1;
      continue;
    }
    toolCount += 1;
    counts[classifyTool(item)] += 1;
    if (item.toolStatus === "streaming" || item.toolStatus === "executing") {
      runningCount += 1;
    } else if (item.ok === false) {
      failedCount += 1;
    }
  }

  const parts: string[] = [];
  if (counts.edit > 0) parts.push(`已更改 ${counts.edit} 个文件`);
  if (counts.command > 0) parts.push(`已运行 ${counts.command} 条命令`);
  if (counts.read > 0) parts.push(`已读取 ${counts.read} 个文件`);
  if (counts.search > 0) parts.push(`已检索 ${counts.search} 次`);
  if (counts.subagent > 0) parts.push(`已调度 ${counts.subagent} 次子 Agent`);
  if (counts.other > 0) parts.push(`已执行 ${counts.other} 项其他操作`);

  const base = joinSummaryParts(parts) || `已执行 ${toolCount} 项操作`;
  const label = runningCount > 0 ? `正在执行 · ${base}` : base;
  return { label, runningCount, failedCount, toolCount, thinkingCount };
}

/** 将连续的工具调用与中间思考过程归组，减少大量工具调用对对话流的垂直挤占。 */
export function groupFeedItems(items: readonly ConversationFeedItem[]): GroupedFeedEntry[] {
  const result: GroupedFeedEntry[] = [];
  let i = 0;
  while (i < items.length) {
    const current = items[i];
    if (current.kind !== "tool_call" && current.kind !== "thinking") {
      result.push({ kind: "single", item: current });
      i += 1;
      continue;
    }

    const buffer: ActivityItem[] = [];
    let toolCount = 0;
    let j = i;
    while (j < items.length && (items[j].kind === "tool_call" || items[j].kind === "thinking")) {
      const entry = items[j] as ActivityItem;
      if (entry.kind === "tool_call") toolCount += 1;
      buffer.push(entry);
      j += 1;
    }

    // 至少 2 个步骤且包含工具调用时归入汇总组；单个孤立工具或孤立思考保留单卡展示
    if (buffer.length >= 2 && toolCount >= 1) {
      const hasFollowingContent = j < items.length;
      const groupKey = hasFollowingContent
        ? `group-end:${buffer[buffer.length - 1].key}`
        : `group-open:${buffer[0].key}`;
      result.push({
        kind: "activity_group",
        key: groupKey,
        items: buffer,
        hasFollowingContent,
      });
    } else {
      for (const entry of buffer) {
        result.push({ kind: "single", item: entry });
      }
    }
    i = j;
  }
  return result;
}

function summarizeThinkingLine(text: string): string {
  const singleLine = text.replace(/\s+/g, " ").trim();
  if (!singleLine) return "思考过程";
  return singleLine.length > 96 ? `${singleLine.slice(0, 96)}…` : singleLine;
}

function CompactThinkingRow({
  item,
  manualOpen,
  onToggle,
}: {
  item: ThinkingFeedItem;
  manualOpen: boolean | undefined;
  onToggle: (key: string, next: boolean) => void;
}) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const isOpen = manualOpen !== undefined ? manualOpen : item.streaming;
  const preview = item.streaming ? "正在思考…" : summarizeThinkingLine(item.text);

  useEffect(() => {
    if (item.streaming && isOpen && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [item.streaming, isOpen, item.text.length]);

  return (
    <div className={`ch-activity-thinking${isOpen ? " is-open" : ""}`}>
      <button
        type="button"
        className="ch-activity-row-btn"
        aria-expanded={isOpen}
        onClick={() => onToggle(item.key, !isOpen)}
      >
        <span className="ch-activity-row-icon">
          <IconBrain size={14} />
        </span>
        <span className="ch-activity-row-text">{preview}</span>
        <span className="ch-activity-row-right">
          {item.streaming && <span className="ch-conv-dot info ch-conv-dot-pulse" aria-hidden="true" />}
          <IconChevronRight size={14} className={`ch-activity-row-chevron${isOpen ? " open" : ""}`} />
        </span>
      </button>
      {isOpen && (
        <div ref={bodyRef} className={`ch-activity-thinking-body${item.streaming ? " is-streaming" : ""}`}>
          <MarkdownView content={item.text} streaming={item.streaming} />
        </div>
      )}
    </div>
  );
}

export interface ToolActivityGroupProps {
  groupKey: string;
  items: readonly ActivityItem[];
  hasFollowingContent: boolean;
  manualExpanded?: boolean;
  onToggleExpanded?: (groupKey: string, next: boolean) => void;
  toolExpandedOverrides?: Readonly<Record<string, boolean>>;
  onToggleToolExpanded?: (key: string, next: boolean) => void;
  thinkingOverrides: Readonly<Record<string, boolean>>;
  onToggleThinking: (key: string, next: boolean) => void;
  loadToolIo?: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  getCachedToolIo?: (toolCallId: string) => AgentToolIoView | undefined;
  onSelectSubagent?: (childSessionId: string) => void;
  onOpenOperation?: (operationId: string) => void;
}

export function ToolActivityGroup({
  groupKey,
  items,
  hasFollowingContent,
  manualExpanded: controlledExpanded,
  onToggleExpanded,
  toolExpandedOverrides,
  onToggleToolExpanded,
  thinkingOverrides,
  onToggleThinking,
  loadToolIo,
  getCachedToolIo,
  onSelectSubagent,
  onOpenOperation,
}: ToolActivityGroupProps) {
  const listId = useId();
  const summary = useMemo(() => formatActivitySummary(items), [items]);
  const [localManualExpanded, setLocalManualExpanded] = useState<boolean | null>(null);

  // 兼容顶部边界处单卡升级为折叠组：若组内任一步骤此前被手动展开，则保持折叠组展开
  const hasManuallyOpenedChild = useMemo(
    () => items.some(item => (
      item.kind === "tool_call"
        ? toolExpandedOverrides?.[item.key] === true
        : thinkingOverrides[item.key] === true
    )),
    [items, toolExpandedOverrides, thinkingOverrides],
  );

  // 执行中或尚未出现后续正文且条数适中时默认展开；已结束的大段历史步骤默认收起，用户点击后以手动选择为准
  const defaultExpanded = summary.runningCount > 0 || (!hasFollowingContent && items.length <= 6) || hasManuallyOpenedChild;
  const effectiveManual = controlledExpanded !== undefined ? controlledExpanded : localManualExpanded;
  const expanded = effectiveManual !== null ? effectiveManual : defaultExpanded;

  const handleToggle = () => {
    const next = !expanded;
    if (onToggleExpanded) onToggleExpanded(groupKey, next);
    else setLocalManualExpanded(next);
  };

  return (
    <section
      data-feed-key={groupKey}
      className={`ch-activity-group${expanded ? " is-expanded" : ""}${summary.failedCount > 0 ? " has-failed" : ""}`}
      aria-label="工具执行汇总"
    >
      <button
        type="button"
        className="ch-activity-summary"
        aria-expanded={expanded}
        aria-controls={listId}
        onClick={handleToggle}
      >
        <span className="ch-activity-summary-left">
          <span className="ch-activity-summary-icon">
            {summary.runningCount > 0
              ? <span className="ch-conv-dot info ch-conv-dot-pulse" aria-hidden="true" />
              : <IconHammer size={14} />}
          </span>
          <span className="ch-activity-summary-text">{summary.label}</span>
          {summary.failedCount > 0 && (
            <span className="ch-activity-fail-pill">{summary.failedCount} 项失败</span>
          )}
        </span>
        <span className="ch-activity-summary-right">
          <span className="ch-activity-toggle-hint">{expanded ? "隐藏明细" : `展开 ${items.length} 步`}</span>
          <IconChevronRight size={14} className={`ch-activity-chevron${expanded ? " open" : ""}`} />
        </span>
      </button>

      {expanded && (
        <div id={listId} className="ch-activity-list">
          {items.map(item => (
            item.kind === "thinking" ? (
              <CompactThinkingRow
                key={item.key}
                item={item}
                manualOpen={thinkingOverrides[item.key]}
                onToggle={onToggleThinking}
              />
            ) : (
              <ToolCallCard
                key={item.key}
                item={item}
                compact
                expandedOverride={toolExpandedOverrides?.[item.key]}
                onToggleExpanded={onToggleToolExpanded}
                loadToolIo={loadToolIo}
                cachedIo={getCachedToolIo?.(item.toolCallId)}
                onSelectSubagent={onSelectSubagent}
                onOpenOperation={onOpenOperation}
              />
            )
          ))}
        </div>
      )}
    </section>
  );
}
