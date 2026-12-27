import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail } from "../../hub-contract.generated";
import type { AgentRunStreamChunk, AgentRunStreamNotice, AgentRunStreamStatus } from "../../types";
import {
  appendChunk,
  computeRunStreamStats,
  createAccumulator,
  isTerminalRunState,
  mergeLiveAndPersistedSegments,
  snapshotLive,
  type FeedSegment,
  type LiveSnapshot,
  type StreamAccumulator,
  type StreamFilterKind,
} from "./streamReducer";

export type { RunStreamStats } from "./streamReducer";

export function useAgentRunStream({
  generation,
  taskId,
  runId,
  runState,
  initialChunks,
  runDetail,
  onTerminal,
}: {
  generation: string | null;
  taskId: string;
  runId: string;
  runState: string;
  initialChunks?: AgentRunStreamChunk[];
  runDetail?: AgentRunDetail | null;
  onTerminal?: () => void;
}) {
  const accRef = useRef<StreamAccumulator | null>(null);
  if (accRef.current === null) accRef.current = createAccumulator(initialChunks);
  const [live, setLive] = useState<LiveSnapshot>(() => snapshotLive(accRef.current!));
  const [liveStatus, setLiveStatus] = useState<AgentRunStreamStatus | null>(null);
  const [streamState, setStreamState] = useState<"connecting" | "streaming" | "done" | "error">(
    isTerminalRunState(runState) ? "done" : "connecting",
  );
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [pinnedToBottom, setPinnedToBottom] = useState(true);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, boolean>>({});
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [filterKind, setFilterKind] = useState<StreamFilterKind>("all");

  const scopeKey = `${generation ?? ""}\0${taskId}\0${runId}`;
  const scopeKeyRef = useRef(scopeKey);
  const cursorRef = useRef(accRef.current.maxSeq);
  const subRef = useRef("");
  const doneNotifiedRef = useRef(isTerminalRunState(runState));
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const rafIdRef = useRef<number | null>(null);
  const dirtyRef = useRef(false);
  const thinkingUserToggledRef = useRef(false);
  const initialThinkingKeyRef = useRef<string | null>(null);
  const onTerminalRef = useRef(onTerminal);
  onTerminalRef.current = onTerminal;
  const scrollAreaRef = useRef<HTMLDivElement | null>(null);

  const cancelPendingRaf = () => {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  };

  useEffect(() => {
    if (scopeKeyRef.current === scopeKey) return;
    scopeKeyRef.current = scopeKey;
    cancelPendingRaf();
    dirtyRef.current = false;
    const nextAcc = createAccumulator(initialChunks);
    accRef.current = nextAcc;
    cursorRef.current = nextAcc.maxSeq;
    doneNotifiedRef.current = isTerminalRunState(runState);
    thinkingUserToggledRef.current = false;
    initialThinkingKeyRef.current = null;
    setLive(snapshotLive(nextAcc));
    setLiveStatus(null);
    setErrorCode(null);
    setPinnedToBottom(true);
    setThinkingOverrides({});
    setExpandedTools({});
    setFilterKind("all");
    setStreamState(isTerminalRunState(runState) ? "done" : "connecting");
  }, [scopeKey]);

  useEffect(() => {
    if (!generation) return;
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    let currentSubId = "";

    const flushLive = () => {
      cancelPendingRaf();
      dirtyRef.current = false;
      if (accRef.current) setLive(snapshotLive(accRef.current));
    };

    const scheduleFlush = () => {
      dirtyRef.current = true;
      if (rafIdRef.current !== null) return;
      rafIdRef.current = requestAnimationFrame(() => {
        rafIdRef.current = null;
        if (cancelled || !dirtyRef.current || !accRef.current) return;
        dirtyRef.current = false;
        setLive(snapshotLive(accRef.current));
      });
    };

    const startSubscription = () => {
      if (cancelled) return;
      const subscriptionId = crypto.randomUUID();
      currentSubId = subscriptionId;
      subRef.current = subscriptionId;
      void invoke("hub_subscribe_agent_run", {
        taskId,
        runId,
        after: cursorRef.current,
        subscriptionId,
        generation,
      }).catch(() => {
        if (cancelled || subRef.current !== subscriptionId) return;
        subRef.current = "";
        setStreamState("error");
        setErrorCode("stream_unavailable");
      });
    };

    const handleNotice = (notice: AgentRunStreamNotice) => {
      if (cancelled || notice.subscription_id !== subRef.current) return;
      if (notice.kind === "chunk") {
        const chunk = notice.data as AgentRunStreamChunk;
        if (!chunk || chunk.schema_revision !== "agent-stream-r1" || chunk.run_id !== runId) return;
        setStreamState(prev => (prev === "streaming" ? prev : "streaming"));
        setErrorCode(prev => (prev === null ? prev : null));
        if (accRef.current && appendChunk(accRef.current, chunk)) {
          cursorRef.current = Math.max(cursorRef.current, accRef.current.maxSeq);
          scheduleFlush();
        }
      } else if (notice.kind === "status") {
        const st = notice.data as AgentRunStreamStatus;
        if (!st || st.schema_revision !== "agent-stream-r1" || st.run_id !== runId) return;
        cursorRef.current = Math.max(cursorRef.current, st.cursor);
        if (dirtyRef.current) flushLive();
        setLiveStatus(st);
        setStreamState(isTerminalRunState(st.state) ? "done" : "streaming");
        setErrorCode(null);
      } else if (notice.kind === "done") {
        const st = notice.data as AgentRunStreamStatus;
        if (st && st.run_id === runId) {
          cursorRef.current = Math.max(cursorRef.current, st.cursor);
          setLiveStatus(st);
        }
        if (dirtyRef.current) flushLive();
        subRef.current = "";
        setStreamState("done");
        setErrorCode(null);
        if (!doneNotifiedRef.current) {
          doneNotifiedRef.current = true;
          onTerminalRef.current?.();
        }
      } else if (notice.kind === "end") {
        subRef.current = "";
        if (dirtyRef.current) flushLive();
        if (!doneNotifiedRef.current) startSubscription();
      } else {
        subRef.current = "";
        if (dirtyRef.current) flushLive();
        const code = typeof notice.data === "object" && notice.data !== null && "code" in notice.data
          ? String((notice.data as { code?: unknown }).code ?? notice.kind)
          : notice.kind;
        if ((notice.kind === "offline" || notice.kind === "unavailable") && !doneNotifiedRef.current) {
          clearTimeout(timerRef.current);
          timerRef.current = setTimeout(startSubscription, 1500);
        } else {
          setStreamState("error");
          setErrorCode(code);
        }
      }
    };

    void listen<AgentRunStreamNotice>("hub-agent-stream", e => handleNotice(e.payload)).then(stop => {
      if (cancelled) {
        stop();
        return;
      }
      unlisten = stop;
      startSubscription();
    }).catch(() => {
      if (!cancelled) setStreamState(isTerminalRunState(runState) ? "done" : "error");
    });

    return () => {
      cancelled = true;
      const subIdToCancel = currentSubId;
      currentSubId = "";
      subRef.current = "";
      clearTimeout(timerRef.current);
      cancelPendingRaf();
      dirtyRef.current = false;
      unlisten?.();
      if (subIdToCancel) {
        void invoke("hub_unsubscribe_agent_run", { subscriptionId: subIdToCancel }).catch(() => {});
      }
    };
  }, [generation, taskId, runId]);

  const effectiveState = liveStatus?.state ?? runState;
  const isActive = !isTerminalRunState(effectiveState) && streamState !== "done";

  const mergedSegments = useMemo<FeedSegment[]>(
    () => mergeLiveAndPersistedSegments(live.segments, runDetail),
    [live.segments, runDetail],
  );
  const visibleSegments = useMemo(
    () => mergedSegments.filter(seg => seg.kind !== "request" || (seg.requestSequence ?? 1) > 1),
    [mergedSegments],
  );
  const filteredSegments = useMemo(() => {
    if (filterKind === "all") return visibleSegments;
    return visibleSegments.filter(seg => {
      if (filterKind === "reply") return seg.kind === "text";
      if (filterKind === "tool") return seg.kind === "tool";
      if (filterKind === "thinking") return seg.kind === "thinking";
      return seg.kind === "retry" || (seg.kind === "tool" && seg.ok === false);
    });
  }, [visibleSegments, filterKind]);

  const latestThinkingKey = useMemo(() => {
    for (let i = mergedSegments.length - 1; i >= 0; i -= 1) {
      if (mergedSegments[i].kind === "thinking") return mergedSegments[i].key;
    }
    return null;
  }, [mergedSegments]);

  const latestTextKey = useMemo(() => {
    for (let i = mergedSegments.length - 1; i >= 0; i -= 1) {
      if (mergedSegments[i].kind === "text") return mergedSegments[i].key;
    }
    return null;
  }, [mergedSegments]);

  const stats = useMemo(
    () => computeRunStreamStats(mergedSegments, live.tokens, liveStatus?.request_count ?? 0, runDetail),
    [mergedSegments, live.tokens, liveStatus?.request_count, runDetail],
  );

  useEffect(() => {
    if (isActive && latestThinkingKey && !thinkingUserToggledRef.current && initialThinkingKeyRef.current === null) {
      initialThinkingKeyRef.current = latestThinkingKey;
      setThinkingOverrides(prev => ({ ...prev, [latestThinkingKey]: true }));
    }
  }, [isActive, latestThinkingKey]);

  useEffect(() => {
    const el = scrollAreaRef.current;
    if (!el || !pinnedToBottom) return;
    el.scrollTop = el.scrollHeight;
  }, [live.chunkCount, live.outputText.length, live.thinkingText.length, filteredSegments.length, pinnedToBottom]);

  const handleFeedScroll = () => {
    const el = scrollAreaRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 28;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
  };

  const scrollToBottom = () => {
    const el = scrollAreaRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    setPinnedToBottom(true);
  };

  const toggleThinking = (key: string) => {
    thinkingUserToggledRef.current = true;
    setThinkingOverrides(prev => ({ ...prev, [key]: !prev[key] }));
  };

  const toggleTool = (key: string) => {
    setExpandedTools(prev => ({ ...prev, [key]: !prev[key] }));
  };

  return {
    live,
    streamState,
    effectiveState,
    isActive,
    errorCode,
    mergedSegments,
    visibleSegments,
    filteredSegments,
    latestThinkingKey,
    latestTextKey,
    stats,
    filterKind,
    setFilterKind,
    pinnedToBottom,
    scrollAreaRef,
    handleFeedScroll,
    scrollToBottom,
    thinkingOverrides,
    toggleThinking,
    expandedTools,
    toggleTool,
  };
}
