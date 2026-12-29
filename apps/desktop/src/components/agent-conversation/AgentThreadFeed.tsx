import { useCallback, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { AgentToolIoView, TaskAgentSessionSummary } from "../../types";
import type { Hub } from "../../useHub";
import { IconAlert, IconArrowDown, IconInfo, IconRefresh } from "../Icons";
import type { MarkdownFileContext } from "../MarkdownView";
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
  loadingOlder?: boolean;
  timelineError?: string;
  olderError?: string;
  streamConnection?: SessionStreamConnection;
  streamErrorCode?: string | null;
  sessions?: readonly TaskAgentSessionSummary[];
  inlineCards?: ReactNode;
  fileContext?: MarkdownFileContext;
  loadToolIo?: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  getCachedToolIo?: (toolCallId: string) => AgentToolIoView | undefined;
  onOpenSession?: (sessionId: string) => void;
  onContinueSession?: (sessionId: string) => void;
  onStopSubagent?: (sessionId: string) => Promise<void> | void;
  stoppingSessionIds?: ReadonlySet<string>;
  canStopSubagent?: boolean;
  onOpenOperation?: (operationId: string) => void;
  onReloadTimeline?: () => void;
  onLoadOlder?: () => void;
  onReconnect?: () => void;
}

interface ScrollMemoryEntry {
  pinnedToBottom: boolean;
  distanceFromBottom: number;
}

interface PrependAnchorSnapshot {
  feedKey: string;
  offsetTop: number;
  scrollHeight: number;
  scrollTop: number;
}

const STICKY_THRESHOLD_PX = 64;
const LOAD_OLDER_THRESHOLD_PX = 160;

export function AgentThreadFeed({
  state,
  hub,
  loading = false,
  loadingOlder = false,
  timelineError = "",
  olderError = "",
  streamConnection = "idle",
  streamErrorCode = null,
  sessions = [],
  inlineCards,
  fileContext,
  loadToolIo,
  getCachedToolIo,
  onOpenSession,
  onContinueSession,
  onStopSubagent,
  stoppingSessionIds,
  canStopSubagent = true,
  onOpenOperation,
  onReloadTimeline,
  onLoadOlder,
  onReconnect,
}: AgentThreadFeedProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const scrollMemoryRef = useRef<Map<string, ScrollMemoryEntry>>(new Map());
  const prevSessionIdRef = useRef(state.sessionId);
  const prevTailSigRef = useRef("");
  const prevPrependSeqRef = useRef(state.prependSeq);
  const prevScrollTopRef = useRef(0);
  const pinnedRef = useRef(true);
  const initialScrollSettledRef = useRef(false);
  const anchorSnapshotRef = useRef<PrependAnchorSnapshot | null>(null);

  const [pinnedToBottom, setPinnedToBottom] = useState(true);
  const [hasUnread, setHasUnread] = useState(false);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, boolean>>({});
  const [groupExpandedOverrides, setGroupExpandedOverrides] = useState<Record<string, boolean>>({});
  const [toolExpandedOverrides, setToolExpandedOverrides] = useState<Record<string, boolean>>({});

  const sessionMap = useMemo(
    () => new Map(sessions.map(item => [item.session_id, item])),
    [sessions],
  );

  const capturePrependAnchor = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const nodes = Array.from(el.querySelectorAll<HTMLElement>("[data-feed-key]"));
    if (nodes.length === 0) {
      anchorSnapshotRef.current = null;
      return;
    }
    const containerRect = el.getBoundingClientRect();
    // 避开第 0 项可能与前置旧消息合并的边界，优先选第 1 个及之后首个在视口内的稳定节点
    let chosen: HTMLElement | undefined;
    const startIdx = nodes.length > 1 ? 1 : 0;
    for (let i = startIdx; i < nodes.length; i += 1) {
      const rect = nodes[i].getBoundingClientRect();
      if (rect.bottom > containerRect.top) {
        chosen = nodes[i];
        break;
      }
    }
    if (!chosen) chosen = nodes[startIdx] ?? nodes[0];
    const feedKey = chosen.dataset.feedKey;
    if (!feedKey) {
      anchorSnapshotRef.current = null;
      return;
    }
    anchorSnapshotRef.current = {
      feedKey,
      offsetTop: chosen.getBoundingClientRect().top - containerRect.top,
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
    };
  }, []);

  const triggerLoadOlder = useCallback(() => {
    if (!onLoadOlder || loadingOlder || !state.hasOlder) return;
    capturePrependAnchor();
    onLoadOlder();
  }, [onLoadOlder, loadingOlder, state.hasOlder, capturePrependAnchor]);

  const restoreOrPinScroll = useCallback((el: HTMLDivElement, sessionId: string) => {
    const saved = sessionId ? scrollMemoryRef.current.get(sessionId) : undefined;
    if (saved && !saved.pinnedToBottom) {
      el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight - saved.distanceFromBottom);
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= STICKY_THRESHOLD_PX;
      pinnedRef.current = atBottom;
      setPinnedToBottom(atBottom);
    } else {
      el.scrollTop = el.scrollHeight;
      pinnedRef.current = true;
      setPinnedToBottom(true);
    }
    prevScrollTopRef.current = el.scrollTop;
  }, []);

  // 切换会话时记住原轨道距底偏移与吸底状态，并复位新会话的锚点与折叠状态
  useLayoutEffect(() => {
    const el = scrollRef.current;
    const prevId = prevSessionIdRef.current;
    if (prevId && prevId !== state.sessionId && el) {
      const distanceFromBottom = Math.max(0, el.scrollHeight - el.scrollTop - el.clientHeight);
      scrollMemoryRef.current.set(prevId, {
        pinnedToBottom: pinnedRef.current,
        distanceFromBottom,
      });
    }
    prevSessionIdRef.current = state.sessionId;
    prevPrependSeqRef.current = state.prependSeq;
    prevTailSigRef.current = "";
    anchorSnapshotRef.current = null;
    initialScrollSettledRef.current = false;
    setThinkingOverrides({});
    setGroupExpandedOverrides({});
    setToolExpandedOverrides({});
    setHasUnread(false);

    if (el && state.items.length > 0) {
      restoreOrPinScroll(el, state.sessionId);
      initialScrollSettledRef.current = true;
    }
  }, [state.sessionId, restoreOrPinScroll]);

  // 顶部前置插入旧消息后，同步补偿 scrollTop 实现 0 像素跳动
  useLayoutEffect(() => {
    if (state.prependSeq === prevPrependSeqRef.current) return;
    prevPrependSeqRef.current = state.prependSeq;
    const el = scrollRef.current;
    const snap = anchorSnapshotRef.current;
    anchorSnapshotRef.current = null;
    if (!el || !snap) return;

    const nodes = Array.from(el.querySelectorAll<HTMLElement>("[data-feed-key]"));
    const anchorNode = nodes.find(node => node.dataset.feedKey === snap.feedKey);
    const containerRect = el.getBoundingClientRect();
    const nodeRect = anchorNode?.getBoundingClientRect();

    if (anchorNode && nodeRect && (containerRect.height > 0 || nodeRect.height > 0 || nodeRect.top !== 0)) {
      const currentOffset = nodeRect.top - containerRect.top;
      const delta = currentOffset - snap.offsetTop;
      if (delta !== 0) el.scrollTop += delta;
    } else {
      const heightDelta = el.scrollHeight - snap.scrollHeight;
      if (heightDelta > 0) el.scrollTop = snap.scrollTop + heightDelta;
    }

    prevScrollTopRef.current = el.scrollTop;
    const distanceFromBottom = Math.max(0, el.scrollHeight - el.scrollTop - el.clientHeight);
    const atBottom = distanceFromBottom <= STICKY_THRESHOLD_PX;
    pinnedRef.current = atBottom;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
    if (state.sessionId) {
      scrollMemoryRef.current.set(state.sessionId, { pinnedToBottom: atBottom, distanceFromBottom });
    }
  }, [state.prependSeq, state.sessionId]);

  // 仅追踪末尾条目与状态提示：顶部插入旧消息不改变 tailSig，绝不误吸底或误亮红点
  const lastItem = state.items[state.items.length - 1];
  const lastTextLen = lastItem && (lastItem.kind === "assistant_text" || lastItem.kind === "thinking")
    ? lastItem.text.length
    : 0;
  const lastToolStatus = lastItem?.kind === "tool_call" ? lastItem.toolStatus : "";
  const tailSig = `${state.sessionId}:${lastItem?.key ?? ""}:${lastItem?.kind ?? ""}:${lastTextLen}:${lastToolStatus}:${state.statusHint ?? ""}`;

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;

    // 首次进入会话且首屏消息首次到达：同步滚底后再放行向上自动加载
    if (!initialScrollSettledRef.current && state.items.length > 0) {
      restoreOrPinScroll(el, state.sessionId);
      prevTailSigRef.current = tailSig;
      initialScrollSettledRef.current = true;
      return;
    }

    const hadPrev = prevTailSigRef.current !== "";
    const changed = prevTailSigRef.current !== tailSig;
    prevTailSigRef.current = tailSig;
    if (!changed) return;

    if (pinnedRef.current) {
      el.scrollTop = el.scrollHeight;
      prevScrollTopRef.current = el.scrollTop;
    } else if (hadPrev && state.items.length > 0) {
      setHasUnread(true);
    }
  }, [tailSig, state.items.length, state.sessionId, restoreOrPinScroll]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distanceFromBottom = Math.max(0, el.scrollHeight - el.scrollTop - el.clientHeight);
    const atBottom = distanceFromBottom <= STICKY_THRESHOLD_PX;
    const prevTop = prevScrollTopRef.current;
    prevScrollTopRef.current = el.scrollTop;

    if (state.sessionId) {
      scrollMemoryRef.current.set(state.sessionId, { pinnedToBottom: atBottom, distanceFromBottom });
    }
    pinnedRef.current = atBottom;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
    if (atBottom) setHasUnread(false);

    if (
      initialScrollSettledRef.current
      && state.hasOlder
      && !loadingOlder
      && !olderError
      && onLoadOlder
      && el.scrollTop <= LOAD_OLDER_THRESHOLD_PX
      && (!atBottom || prevTop > el.scrollTop)
    ) {
      triggerLoadOlder();
    }
  }, [state.sessionId, state.hasOlder, loadingOlder, olderError, onLoadOlder, triggerLoadOlder]);

  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
      prevScrollTopRef.current = el.scrollTop;
    }
    pinnedRef.current = true;
    setPinnedToBottom(true);
    setHasUnread(false);
    if (state.sessionId) {
      scrollMemoryRef.current.set(state.sessionId, { pinnedToBottom: true, distanceFromBottom: 0 });
    }
  }, [state.sessionId]);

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

  const toggleGroupExpanded = useCallback((groupKey: string, next: boolean) => {
    setGroupExpandedOverrides(prev => ({ ...prev, [groupKey]: next }));
  }, []);

  const toggleToolExpanded = useCallback((key: string, next: boolean) => {
    setToolExpandedOverrides(prev => ({ ...prev, [key]: next }));
  }, []);

  const renderItem = (item: ConversationFeedItem) => {
    switch (item.kind) {
      case "user_message":
      case "steer_message":
        return <UserMessageBlock key={item.key} item={item} fileContext={fileContext} />;
      case "thinking":
        return (
          <ThinkingBlock
            key={item.key}
            item={item}
            manualOpen={thinkingOverrides[item.key]}
            onToggle={toggleThinking}
            fileContext={fileContext}
          />
        );
      case "assistant_text":
        return <AssistantTextBlock key={item.key} item={item} fileContext={fileContext} />;
      case "tool_call":
        return (
          <ToolCallCard
            key={item.key}
            item={item}
            hub={hub}
            expandedOverride={toolExpandedOverrides[item.key]}
            onToggleExpanded={toggleToolExpanded}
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
          <div key={item.key} data-feed-key={item.key} className="ch-system-notice">
            <IconInfo size={14} />
            <span>{item.text || item.code || "系统通知"}</span>
            {item.detail && <span className="ch-muted">· {item.detail}</span>}
          </div>
        );
      case "status_card":
        return (
          <section key={item.key} data-feed-key={item.key} className="ch-status-card">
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
  const showHistoryBar = Boolean(onLoadOlder && (state.hasOlder || loadingOlder || olderError));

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
            {showHistoryBar && (
              <div className="ch-feed-history-bar" role="status" aria-live="polite">
                {loadingOlder ? (
                  <span className="ch-feed-history-hint">正在加载更早消息…</span>
                ) : olderError ? (
                  <div className="ch-feed-history-error">
                    <IconAlert size={14} />
                    <span>加载更早消息失败（{olderError}）</span>
                    <button
                      type="button"
                      className="ch-btn ch-btn-xs"
                      onClick={triggerLoadOlder}
                    >
                      <IconRefresh size={14} />
                      <span>重试</span>
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="ch-feed-history-btn"
                    onClick={triggerLoadOlder}
                  >
                    <span>加载更早消息</span>
                  </button>
                )}
              </div>
            )}

            {groupedEntries.map(entry => (
              entry.kind === "activity_group" ? (
                <ToolActivityGroup
                  key={entry.key}
                  groupKey={entry.key}
                  items={entry.items}
                  hasFollowingContent={entry.hasFollowingContent}
                  manualExpanded={groupExpandedOverrides[entry.key]}
                  onToggleExpanded={toggleGroupExpanded}
                  toolExpandedOverrides={toolExpandedOverrides}
                  onToggleToolExpanded={toggleToolExpanded}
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
