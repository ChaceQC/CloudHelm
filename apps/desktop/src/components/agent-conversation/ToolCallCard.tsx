import { useCallback, useEffect, useId, useState } from "react";
import { codeOf } from "../../api";
import { useUxMode } from "../../lib/uxMode";
import type { AgentToolIoView, ToolDisplayKind } from "../../types";
import {
  IconAlert,
  IconArrowUpRight,
  IconBot,
  IconCheck,
  IconChevronRight,
  IconClose,
  IconCode,
  IconFileCode,
  IconRefresh,
  IconSearch,
  IconTerminal,
  IconWrench,
} from "../Icons";
import { describeToolAction, formatDurationMs } from "./sessionFormatters";
import type { ToolCallFeedItem } from "./sessionStreamReducer";
import {
  CodeToolView,
  DiffToolView,
  JsonToolView,
  SearchToolView,
  SubagentToolView,
  TerminalToolView,
} from "./toolRenderers";

export interface ToolCallCardProps {
  item: ToolCallFeedItem;
  loadToolIo?: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  cachedIo?: AgentToolIoView;
  onSelectSubagent?: (childSessionId: string) => void;
  onOpenOperation?: (operationId: string) => void;
  defaultExpanded?: boolean;
  compact?: boolean;
}

const WIDE_KINDS = new Set<ToolDisplayKind>(["diff", "terminal", "code", "search"]);

function DisplayKindIcon({ kind }: { kind: ToolDisplayKind }) {
  if (kind === "diff") return <IconFileCode size={14} />;
  if (kind === "terminal") return <IconTerminal size={14} />;
  if (kind === "code") return <IconCode size={14} />;
  if (kind === "search") return <IconSearch size={14} />;
  if (kind === "subagent") return <IconBot size={14} />;
  return <IconWrench size={14} />;
}

function summarizeArgInline(item: ToolCallFeedItem): string {
  const raw = item.argumentsSummary ?? item.summary ?? "";
  if (!raw) return "";
  const firstLine = raw.split(/\r?\n/)[0]?.trim() ?? "";
  if (firstLine === "agent_operation_waiting") return "等待异步操作完成";
  if (firstLine === "agent_subagent_waiting") return "等待子 Agent 完成";
  const pathMatch = /(?:^|\s)path=([^\s]+)/.exec(firstLine);
  if (pathMatch) return pathMatch[1];
  const argvMatch = /(?:^|\s)argv=(.+)$/.exec(firstLine);
  if (argvMatch) return argvMatch[1];
  const queryMatch = /(?:^|\s)query=(.+)$/.exec(firstLine);
  if (queryMatch) return queryMatch[1];
  return firstLine;
}

export function ToolCallCard({
  item,
  loadToolIo,
  cachedIo,
  onSelectSubagent,
  onOpenOperation,
  defaultExpanded = false,
  compact = false,
}: ToolCallCardProps) {
  const { isExpert } = useUxMode();
  const bodyId = useId();
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [io, setIo] = useState<AgentToolIoView | null>(cachedIo ?? null);
  const [loadingIo, setLoadingIo] = useState(false);
  const [ioError, setIoError] = useState("");

  useEffect(() => {
    if (cachedIo) setIo(cachedIo);
  }, [cachedIo]);

  const fetchFullIo = useCallback(async (force = false) => {
    if (!loadToolIo || !item.toolCallId) return;
    setLoadingIo(true);
    setIoError("");
    try {
      const data = await loadToolIo(item.toolCallId, { force });
      setIo(data);
    } catch (reason) {
      setIoError(codeOf(reason));
    } finally {
      setLoadingIo(false);
    }
  }, [loadToolIo, item.toolCallId]);

  useEffect(() => {
    if (!expanded || !item.hasFullIo || io || loadingIo || ioError || !loadToolIo) return;
    void fetchFullIo(false);
  }, [expanded, item.hasFullIo, io, loadingIo, ioError, loadToolIo, fetchFullIo]);

  const displayKind = io?.display_kind ?? item.displayKind;
  const isWide = !compact && expanded && WIDE_KINDS.has(displayKind);
  const isRunning = item.toolStatus === "streaming" || item.toolStatus === "executing";
  const effectiveOk = io?.ok ?? item.ok;
  const effectiveDuration = io?.duration_ms ?? item.durationMs;
  const isFailed = !isRunning && effectiveOk === false;
  const actionLabel = describeToolAction(item.toolName, item.action);
  const argPreview = summarizeArgInline(item);
  const isTruncated = Boolean(io?.truncated || item.truncated);

  const renderState = () => {
    if (isRunning) {
      return (
        <span className="ch-tool-state running">
          <span className="ch-conv-dot info ch-conv-dot-pulse" aria-hidden="true" />
          <span>{item.toolStatus === "streaming" ? "生成参数" : "执行中"}</span>
        </span>
      );
    }
    if (item.toolStatus === "retry") {
      return (
        <span className="ch-tool-state warn">
          <IconAlert size={14} />
          <span>重试</span>
        </span>
      );
    }
    if (item.toolStatus === "deferred") {
      return (
        <span className="ch-tool-state neutral">
          <span>等待结果</span>
        </span>
      );
    }
    if (effectiveOk === false) {
      return (
        <span className="ch-tool-state fail">
          <IconClose size={14} />
          <span>失败</span>
        </span>
      );
    }
    return (
      <span className="ch-tool-state ok" aria-label="已完成">
        <IconCheck size={14} />
      </span>
    );
  };

  const renderBody = () => {
    if (displayKind === "diff") return <DiffToolView item={item} io={io} />;
    if (displayKind === "terminal") return <TerminalToolView item={item} io={io} />;
    if (displayKind === "code") return <CodeToolView item={item} io={io} />;
    if (displayKind === "search") return <SearchToolView item={item} io={io} />;
    if (displayKind === "subagent") {
      return <SubagentToolView item={item} io={io} onSelectSubagent={onSelectSubagent} />;
    }
    return <JsonToolView item={item} io={io} />;
  };

  return (
    <div
      className={`ch-tool-card${compact ? " is-compact" : ""}${expanded ? " is-expanded" : ""}${isWide ? " is-wide" : ""}${isFailed ? " is-failed" : ""}`}
    >
      <button
        type="button"
        className="ch-tool-head"
        aria-expanded={expanded}
        aria-controls={bodyId}
        onClick={() => setExpanded(prev => !prev)}
      >
        <span className="ch-tool-head-left">
          {!compact && <IconChevronRight size={14} className={`ch-tool-chevron${expanded ? " open" : ""}`} />}
          <span className={`ch-tool-kind-icon${displayKind === "terminal" ? " is-terminal" : ""}`}>
            <DisplayKindIcon kind={displayKind} />
          </span>
          <span className="ch-tool-action-label">{actionLabel}</span>
          {argPreview && (
            <span className="ch-tool-arg-preview" title={argPreview}>
              {argPreview}
            </span>
          )}
        </span>
        <span className="ch-tool-head-right">
          {renderState()}
          {effectiveDuration !== null && (
            <span className="ch-tool-duration">{formatDurationMs(effectiveDuration)}</span>
          )}
          {compact && <IconChevronRight size={14} className={`ch-tool-chevron${expanded ? " open" : ""}`} />}
        </span>
      </button>

      {expanded && (
        <div id={bodyId} className="ch-tool-body">
          {loadingIo && (
            <div className="ch-tool-loading" aria-label="正在加载完整内容">
              <div className="ch-tool-skeleton-bar" style={{ width: "65%" }} />
              <div className="ch-tool-skeleton-bar" style={{ width: "88%" }} />
            </div>
          )}

          {ioError && (
            <div className="ch-feed-banner warn">
              <span>加载完整内容失败（{ioError}），当前展示脱敏预览。</span>
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => void fetchFullIo(true)}
              >
                <IconRefresh size={14} />
                <span>重试</span>
              </button>
            </div>
          )}

          {renderBody()}

          {isTruncated && (
            <div className="ch-tool-truncated-note">
              <IconAlert size={14} />
              <span>内容超过单侧 62 KiB（63488 字节）上限，已展示脱敏后的主要部分。</span>
            </div>
          )}

          {isExpert && (
            <div className="ch-tool-expert-foot">
              <span>tool_call_id: {item.toolCallId}</span>
              <span>action: {item.action ?? item.toolName}</span>
              {item.operationId && (
                onOpenOperation ? (
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs ch-btn-ghost"
                    onClick={() => onOpenOperation(item.operationId!)}
                  >
                    <span>operation: {item.operationId}</span>
                    <IconArrowUpRight size={14} />
                  </button>
                ) : (
                  <span>operation_id: {item.operationId}</span>
                )
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
