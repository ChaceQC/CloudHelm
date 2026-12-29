import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { AgentToolIoView, TaskAgentSessionSummary } from "../../types";
import type { Hub } from "../../useHub";
import { IconAlert, IconArrowDown, IconInfo, IconRefresh } from "../Icons";
import { ErrorNotice } from "../Primitives";
import { AssistantTextBlock, ThinkingBlock, UserMessageBlock } from "./FeedMessageBlocks";
import {
  extractOperationIdFromToolItem,
  formatDurationMs,
  isQueryableAsyncOperationId,
  isSessionActiveState,
} from "./sessionFormatters";
import type { ConversationFeedItem, SessionThreadState } from "./sessionStreamReducer";
import { SubagentCard } from "./SubagentCard";
import { groupFeedItems, ToolActivityGroup } from "./ToolActivityGroup";
import { ToolCallCard, ToolCallThreadContext } from "./ToolCallCard";
import type { SessionStreamConnection } from "./useAgentSessionThread";

export interface AgentThreadFeedProps {
  state: SessionThreadState;
  hub?: Hub;
  loading?: boolean;
  timelineError?: string;
  streamConnection?: SessionStreamConnection;
  streamErrorCode?: string | null;
  sessions?: readonly TaskAgentSessionSummary[];
  inlineCards?: ReactNode;
  loadToolIo?: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  getCachedToolIo?: (toolCallId: string) => AgentToolIoView | undefined;
  onOpenSession?: (sessionId: string) => void;
  onContinueSession?: (sessionId: string) => void;
  onStopSubagent?: (sessionId: string) => Promise<void> | void;
  stoppingSessionIds?: ReadonlySet<string>;
  canStopSubagent?: boolean;
  onOpenOperation?: (operationId: string) => void;
  onReloadTimeline?: () => void;
  onReconnect?: () => void;
}

const STICKY_THRESHOLD_PX = 64;

export function AgentThreadFeed({
  state,
  hub,
  loading = false,
  timelineError = "",
  streamConnection = "idle",
  streamErrorCode = null,
  sessions = [],
  inlineCards,
  loadToolIo,
  getCachedToolIo,
  onOpenSession,
  onContinueSession,
  onStopSubagent,
  stoppingSessionIds,
  canStopSubagent = true,
  onOpenOperation,
  onReloadTimeline,
  onReconnect,
}: AgentThreadFeedProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const scrollMemoryRef = useRef<Map<string, number>>(new Map());
  const prevSessionIdRef = useRef(state.sessionId);
  const prevItemsSigRef = useRef("");
  const pinnedRef = useRef(true);

  const [pinnedToBottom, setPinnedToBottom] = useState(true);
  const [hasUnread, setHasUnread] = useState(false);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, boolean>>({});

  const sessionMap = useMemo(
    () => new Map(sessions.map(item => [item.session_id, item])),
    [sessions],
  );

  // 切换会话时记住原轨道滚动位置，切回时恢复
  useEffect(() => {
    const el = scrollRef.current;
    const prevId = prevSessionIdRef.current;
    if (prevId && prevId !== state.sessionId && el) {
      scrollMemoryRef.current.set(prevId, el.scrollTop);
    }
    prevSessionIdRef.current = state.sessionId;
    setThinkingOverrides({});
    setHasUnread(false);

    if (!el) return;
    const saved = state.sessionId ? scrollMemoryRef.current.get(state.sessionId) : undefined;
    if (saved !== undefined) {
      el.scrollTop = saved;
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= STICKY_THRESHOLD_PX;
      pinnedRef.current = atBottom;
      setPinnedToBottom(atBottom);
    } else {
      el.scrollTop = el.scrollHeight;
      pinnedRef.current = true;
      setPinnedToBottom(true);
    }
  }, [state.sessionId]);

  const lastItem = state.items[state.items.length - 1];
  const lastTextLen = lastItem && (lastItem.kind === "assistant_text" || lastItem.kind === "thinking")
    ? lastItem.text.length
    : 0;
  const contentSig = `${state.sessionId}:${state.items.length}:${lastTextLen}:${state.statusHint ?? ""}`;

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const changed = prevItemsSigRef.current !== contentSig;
    prevItemsSigRef.current = contentSig;
    if (!changed) return;

    if (pinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    } else if (state.items.length > 0) {
      setHasUnread(true);
    }
  }, [contentSig, state.items.length]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (state.sessionId) scrollMemoryRef.current.set(state.sessionId, el.scrollTop);
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= STICKY_THRESHOLD_PX;
    pinnedRef.current = atBottom;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
    if (atBottom) setHasUnread(false);
  }, [state.sessionId]);

  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    pinnedRef.current = true;
    setPinnedToBottom(true);
    setHasUnread(false);
  }, []);

  const groupedEntries = useMemo(() => groupFeedItems(state.items), [state.items]);

  const waitingOpOwnerByOpId = useMemo(() => {
    const owners = new Map<string, { toolCallId: string; priority: number }>();
    for (const item of state.items) {
      if (item.kind !== "tool_call") continue;
      const isWaiting = item.toolStatus === "streaming"
        || item.toolStatus === "executing"
        || item.toolStatus === "deferred";
      if (!isWaiting) continue;
      const opId = extractOperationIdFromToolItem(item, getCachedToolIo?.(item.toolCallId));
      if (!isQueryableAsyncOperationId(opId)) continue;
      const isAwait = item.toolName === "await_operation" || item.action === "await_operation";
      const priority = isAwait && item.toolStatus !== "deferred"
        ? 3
        : item.toolStatus !== "deferred"
          ? 2
          : isAwait
            ? 1
            : 0;
      const existing = owners.get(opId);
      if (!existing || priority > existing.priority) {
        owners.set(opId, { toolCallId: item.toolCallId, priority });
      }
    }
    const result = new Map<string, string>();
    for (const [opId, entry] of owners) {
      result.set(opId, entry.toolCallId);
    }
    return result;
  }, [state.items, getCachedToolIo]);

  const toolCallThreadContext = useMemo(
    () => ({ hub, waitingOpOwnerByOpId }),
    [hub, waitingOpOwnerByOpId],
  );

  const toggleThinking = useCallback((key: string, next: boolean) => {
    setThinkingOverrides(prev => ({ ...prev, [key]: next }));
  }, []);

  const renderItem = (item: ConversationFeedItem) => {
    switch (item.kind) {
      case "user_message":
      case "steer_message":
        return <UserMessageBlock key={item.key} item={item} />;
      case "thinking":
        return (
          <ThinkingBlock
            key={item.key}
            item={item}
            manualOpen={thinkingOverrides[item.key]}
            onToggle={toggleThinking}
          />
        );
      case "assistant_text":
        return <AssistantTextBlock key={item.key} item={item} />;
      case "tool_call":
        return (
          <ToolCallCard
            key={item.key}
            item={item}
            hub={hub}
            loadToolIo={loadToolIo}
            cachedIo={getCachedToolIo?.(item.toolCallId)}
            onSelectSubagent={onOpenSession}
            onOpenOperation={onOpenOperation}
          />
        );
      case "subagent_event":
        return (
          <SubagentCard
            key={item.key}
            item={item}
            sessionSummary={sessionMap.get(item.childSessionId)}
            onOpenSession={id => onOpenSession?.(id)}
            onContinueSession={id => onContinueSession?.(id)}
            onStopSession={onStopSubagent}
            stopping={stoppingSessionIds?.has(item.childSessionId)}
            canStop={canStopSubagent}
          />
        );
      case "system_notice":
        return (
          <div key={item.key} className="ch-system-notice">
            <IconInfo size={14} />
            <span>{item.text || item.code || "系统通知"}</span>
            {item.detail && <span className="ch-muted">· {item.detail}</span>}
          </div>
        );
      case "status_card":
        return (
          <section key={item.key} className="ch-status-card">
            <div className="ch-status-card-head">
              <span>{item.title}</span>
              {item.state && <span className="ch-code-tag">{item.state}</span>}
            </div>
            {item.summary && <div className="ch-status-card-body">{item.summary}</div>}
            {item.nextAction && <div className="ch-muted">建议操作：{item.nextAction}</div>}
          </section>
        );
      default:
        return null;
    }
  };

  const showReconnectBanner = streamConnection === "reconnecting" || streamConnection === "error";
  const showRevokedBanner = streamConnection === "revoked";
  const showBanners = showReconnectBanner || showRevokedBanner || state.streamTruncated || Boolean(state.retryNotice);

  return (
    <ToolCallThreadContext.Provider value={toolCallThreadContext}>
    <div className="ch-feed-shell">
      {showBanners && (
        <div className="ch-feed-banners">
          {showRevokedBanner && (
            <div className="ch-feed-banner danger" role="alert">
              <div className="ch-feed-banner-main">
                <IconAlert size={14} />
                <span>权限或登录状态已变更，实时会话流已停止。</span>
              </div>
            </div>
          )}

          {showReconnectBanner && (
            <div className="ch-feed-banner warn" role="status">
              <div className="ch-feed-banner-main">
                <IconAlert size={14} />
                <span>
                  {streamConnection === "reconnecting"
                    ? "实时连接暂时中断，正在自动重连，已有对话内容已保留。"
                    : `实时流连接异常（${streamErrorCode ?? "unknown"}），可重新连接。`}
                </span>
              </div>
              {onReconnect && (
                <button type="button" className="ch-btn ch-btn-xs" onClick={onReconnect}>
                  <IconRefresh size={14} />
                  <span>立即重连</span>
                </button>
              )}
            </div>
          )}

          {state.streamTruncated && (
            <div className="ch-feed-banner info" role="status">
              <div className="ch-feed-banner-main">
                <IconInfo size={14} />
                <span>本轮实时流事件过多已达上限，已切换至时间线归档。</span>
              </div>
              {onReloadTimeline && (
                <button type="button" className="ch-btn ch-btn-xs" onClick={onReloadTimeline}>
                  <IconRefresh size={14} />
                  <span>重新加载完整时间线</span>
                </button>
              )}
            </div>
          )}

          {state.retryNotice && (
            <div className="ch-feed-banner warn" role="status">
              <div className="ch-feed-banner-main">
                <IconRefresh size={14} />
                <span>
                  {state.retryNotice.reasonLabel}，正在进行第 {state.retryNotice.attempt}/{state.retryNotice.maxAttempts} 次重试
                  {state.retryNotice.delayMs > 0 ? `（等待 ${formatDurationMs(state.retryNotice.delayMs)}）` : ""}
                </span>
              </div>
            </div>
          )}
        </div>
      )}

      <div
        ref={scrollRef}
        className="ch-feed-scroll"
        role="log"
        aria-live="polite"
        aria-relevant="additions"
        aria-label="会话对话记录"
        onScroll={handleScroll}
      >
        {loading && state.items.length === 0 ? (
          <div className="ch-conv-skeleton" aria-label="正在加载会话时间线">
            <div className="ch-conv-skeleton-group">
              <div className="ch-conv-skeleton-line w-40" />
              <div className="ch-conv-skeleton-line w-75" />
            </div>
            <div className="ch-conv-skeleton-group">
              <div className="ch-conv-skeleton-line w-92" />
              <div className="ch-conv-skeleton-line w-75" />
              <div className="ch-conv-skeleton-line w-60" />
            </div>
            <div className="ch-conv-skeleton-group">
              <div className="ch-conv-skeleton-line w-40" />
              <div className="ch-conv-skeleton-line w-92" />
            </div>
          </div>
        ) : timelineError && state.items.length === 0 ? (
          <div className="ch-feed-column">
            <ErrorNotice
              code={timelineError}
              prefix="读取会话时间线失败"
              action={onReloadTimeline ? (
                <button type="button" className="ch-btn ch-btn-sm" onClick={onReloadTimeline}>
                  <IconRefresh size={14} />
                  <span>重试</span>
                </button>
              ) : undefined}
            />
          </div>
        ) : state.items.length === 0 && !inlineCards ? (
          <div className="ch-feed-column">
            <div className="ch-system-notice">
              <IconInfo size={14} />
              <span>
                {isSessionActiveState(state.sessionState)
                  ? "会话已启动，正在等待 Agent 输出…"
                  : "暂无对话记录，可在下方输入指令开始交流。"}
              </span>
            </div>
          </div>
        ) : (
          <>
            {groupedEntries.map(entry => (
              entry.kind === "activity_group" ? (
                <ToolActivityGroup
                  key={entry.key}
                  groupKey={entry.key}
                  items={entry.items}
                  hasFollowingContent={entry.hasFollowingContent}
                  thinkingOverrides={thinkingOverrides}
                  onToggleThinking={toggleThinking}
                  loadToolIo={loadToolIo}
                  getCachedToolIo={getCachedToolIo}
                  onSelectSubagent={onOpenSession}
                  onOpenOperation={onOpenOperation}
                />
              ) : renderItem(entry.item)
            ))}
            {state.statusHint && (
              <div className="ch-system-notice" role="status">
                <span className="ch-conv-dot info ch-conv-dot-pulse" aria-hidden="true" />
                <span>{state.statusHint}</span>
              </div>
            )}
            {inlineCards && <div className="ch-inline-cards-slot">{inlineCards}</div>}
          </>
        )}
      </div>

      {!pinnedToBottom && (
        <div className="ch-scroll-bottom-wrap">
          <button type="button" className="ch-scroll-bottom-btn" onClick={scrollToBottom}>
            {hasUnread && <span className="ch-conv-dot info" aria-hidden="true" />}
            <IconArrowDown size={14} />
            <span>回到底部</span>
          </button>
        </div>
      )}
    </div>
    </ToolCallThreadContext.Provider>
  );
}
