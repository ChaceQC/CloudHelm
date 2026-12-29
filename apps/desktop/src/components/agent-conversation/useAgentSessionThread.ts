import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../../api";
import type {
  AgentSessionStreamFrame,
  AgentSessionTimelinePage,
  AgentToolIoView,
  TaskAgentSessionSummary,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  connectSessionStream,
  type SessionStreamConnection,
  type SessionStreamMode,
} from "./sessionStreamClient";
import {
  applyStreamFrame,
  applyStreamStatus,
  applyTimelineItems,
  buildInitialThreadState,
  syncSessionSummary,
  type SessionThreadState,
} from "./sessionStreamReducer";

export type { SessionStreamConnection, SessionStreamMode } from "./sessionStreamClient";

export interface UseAgentSessionThreadParams {
  hub: Hub;
  taskId: string;
  sessionId: string;
  sessionSummary?: TaskAgentSessionSummary | null;
  streamMode?: SessionStreamMode;
  onSubagentHint?: () => void;
  onRefreshSummary?: () => void;
  enabled?: boolean;
}

export interface UseAgentSessionThreadResult {
  state: SessionThreadState;
  loading: boolean;
  timelineError: string;
  streamConnection: SessionStreamConnection;
  streamErrorCode: string | null;
  reloadTimeline: () => Promise<void>;
  loadToolIo: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  getCachedToolIo: (toolCallId: string) => AgentToolIoView | undefined;
  reconnectNow: () => void;
}

const TIMELINE_PAGE_LIMIT = 100;
const MAX_TIMELINE_PAGES = 64;

export function useAgentSessionThread({
  hub,
  taskId,
  sessionId,
  sessionSummary,
  streamMode = "auto",
  onSubagentHint,
  onRefreshSummary,
  enabled = true,
}: UseAgentSessionThreadParams): UseAgentSessionThreadResult {
  const [state, setState] = useState<SessionThreadState>(() => buildInitialThreadState(sessionSummary, sessionId));
  const [loading, setLoading] = useState(false);
  const [timelineError, setTimelineError] = useState("");
  const [streamConnection, setStreamConnection] = useState<SessionStreamConnection>("idle");
  const [streamErrorCode, setStreamErrorCode] = useState<string | null>(null);
  const [streamGenerationTick, setStreamGenerationTick] = useState(0);

  const hubRef = useRef(hub);
  hubRef.current = hub;
  const summaryRef = useRef(sessionSummary);
  summaryRef.current = sessionSummary;
  const onSubagentHintRef = useRef(onSubagentHint);
  onSubagentHintRef.current = onSubagentHint;
  const onRefreshSummaryRef = useRef(onRefreshSummary);
  onRefreshSummaryRef.current = onRefreshSummary;

  const stateRef = useRef(state);
  stateRef.current = state;

  const pendingFramesRef = useRef<AgentSessionStreamFrame[]>([]);
  const rafIdRef = useRef<number | null>(null);
  const timelineReqSeqRef = useRef(0);
  const toolIoCacheRef = useRef<Map<string, AgentToolIoView>>(new Map());
  const toolIoInflightRef = useRef<Map<string, Promise<AgentToolIoView>>>(new Map());
  const reconnectNowRef = useRef<() => void>(() => {});
  const scopeKey = `${hub.generation ?? ""}\0${hub.scopeEpoch}\0${taskId}\0${sessionId}`;
  const lastScopeKeyRef = useRef(scopeKey);

  const cancelPendingRaf = useCallback(() => {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const commitState = useCallback((updater: (prev: SessionThreadState) => SessionThreadState) => {
    const next = updater(stateRef.current);
    if (next === stateRef.current) return next;
    stateRef.current = next;
    setState(next);
    return next;
  }, []);

  const flushBufferedFrames = useCallback(() => {
    cancelPendingRaf();
    if (pendingFramesRef.current.length === 0) return;
    const batch = pendingFramesRef.current;
    pendingFramesRef.current = [];
    commitState(prev => {
      let current = prev;
      for (const frame of batch) current = applyStreamFrame(current, frame);
      return current;
    });
  }, [cancelPendingRaf, commitState]);

  const scheduleFrameFlush = useCallback(() => {
    if (rafIdRef.current !== null) return;
    rafIdRef.current = requestAnimationFrame(() => {
      rafIdRef.current = null;
      flushBufferedFrames();
    });
  }, [flushBufferedFrames]);

  useEffect(() => {
    if (!sessionSummary || sessionSummary.session_id !== sessionId) return;
    commitState(prev => syncSessionSummary(prev, sessionSummary));
  }, [sessionId, sessionSummary, commitState]);

  const fetchTimelinePages = useCallback(async (fromCursor: number, resetFirst: boolean) => {
    if (!enabled || !taskId || !sessionId || !hubRef.current.generation) return;
    const reqSeq = ++timelineReqSeqRef.current;
    const isCurrent = () => timelineReqSeqRef.current === reqSeq && lastScopeKeyRef.current === scopeKey;

    if (resetFirst) {
      cancelPendingRaf();
      pendingFramesRef.current = [];
      setLoading(true);
      setTimelineError("");
      commitState(() => buildInitialThreadState(summaryRef.current, sessionId));
    }

    let cursor = fromCursor;
    let pagesFetched = 0;
    try {
      while (pagesFetched < MAX_TIMELINE_PAGES) {
        const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/timeline?after=${cursor}&limit=${TIMELINE_PAGE_LIMIT}`;
        const page = await hubRef.current.query<AgentSessionTimelinePage>(route, isCurrent);
        if (!isCurrent()) return;
        commitState(prev => applyTimelineItems(prev, page));
        pagesFetched += 1;
        if (!page.has_more || page.next_cursor == null || page.next_cursor <= cursor) break;
        cursor = page.next_cursor;
      }
      if (isCurrent()) setTimelineError("");
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      if (resetFirst) setTimelineError(codeOf(reason));
    } finally {
      if (isCurrent() && resetFirst) setLoading(false);
    }
  }, [enabled, taskId, sessionId, scopeKey, cancelPendingRaf, commitState]);

  const loadIncrementalTimeline = useCallback(async () => {
    await fetchTimelinePages(stateRef.current.lastTurnSeq, false);
  }, [fetchTimelinePages]);

  const reloadTimeline = useCallback(async () => {
    await fetchTimelinePages(0, true);
    setStreamGenerationTick(n => n + 1);
  }, [fetchTimelinePages]);

  useEffect(() => {
    lastScopeKeyRef.current = scopeKey;
    cancelPendingRaf();
    pendingFramesRef.current = [];
    toolIoCacheRef.current.clear();
    toolIoInflightRef.current.clear();

    if (!enabled || !taskId || !sessionId || !hub.generation) {
      commitState(() => buildInitialThreadState(summaryRef.current, sessionId));
      setLoading(false);
      setTimelineError("");
      setStreamConnection("idle");
      setStreamErrorCode(null);
      return;
    }

    void fetchTimelinePages(0, true).then(() => {
      if (lastScopeKeyRef.current === scopeKey) {
        setStreamGenerationTick(n => n + 1);
      }
    });
  }, [scopeKey, enabled, taskId, sessionId, hub.generation, cancelPendingRaf, commitState, fetchTimelinePages]);

  useEffect(() => {
    if (!enabled || !taskId || !sessionId || !hub.generation || hub.domainRevs.tasks === 0) return;
    void loadIncrementalTimeline();
  }, [hub.domainRevs.tasks, enabled, taskId, sessionId, hub.generation, loadIncrementalTimeline]);

  useEffect(() => {
    const generation = hub.generation;
    if (!enabled || !taskId || !sessionId || !generation || streamGenerationTick === 0) return;

    const handle = connectSessionStream({
      generation,
      taskId,
      sessionId,
      streamMode,
      getState: () => stateRef.current,
      onBufferedFrame: frame => {
        pendingFramesRef.current.push(frame);
        scheduleFrameFlush();
      },
      onImmediateFrame: frame => {
        commitState(prev => applyStreamFrame(prev, frame));
      },
      onFlushBuffer: flushBufferedFrames,
      onStatus: status => commitState(prev => applyStreamStatus(prev, status)),
      onDone: status => {
        if (status) commitState(prev => applyStreamStatus(prev, status));
      },
      onSubagentHint: () => onSubagentHintRef.current?.(),
      onIncrementalTimeline: () => void loadIncrementalTimeline(),
      onReloadTimeline: () => void reloadTimeline(),
      onRefreshSummary: () => onRefreshSummaryRef.current?.(),
      onConnectionChange: setStreamConnection,
      onErrorCodeChange: setStreamErrorCode,
    });

    reconnectNowRef.current = handle.reconnectNow;
    return () => {
      cancelPendingRaf();
      pendingFramesRef.current = [];
      handle.dispose();
    };
  }, [
    enabled,
    hub.generation,
    taskId,
    sessionId,
    streamMode,
    streamGenerationTick,
    cancelPendingRaf,
    flushBufferedFrames,
    scheduleFrameFlush,
    commitState,
    loadIncrementalTimeline,
    reloadTimeline,
  ]);

  const getCachedToolIo = useCallback(
    (toolCallId: string) => toolIoCacheRef.current.get(toolCallId),
    [],
  );

  const loadToolIo = useCallback(async (
    toolCallId: string,
    options?: { force?: boolean },
  ): Promise<AgentToolIoView> => {
    if (!options?.force) {
      const cached = toolIoCacheRef.current.get(toolCallId);
      if (cached) return cached;
      const inflight = toolIoInflightRef.current.get(toolCallId);
      if (inflight) return inflight;
    }

    const activeScope = scopeKey;
    const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(toolCallId)}`;
    const req = hubRef.current.query<AgentToolIoView>(route, () => lastScopeKeyRef.current === activeScope)
      .then(data => {
        if (lastScopeKeyRef.current === activeScope) {
          toolIoCacheRef.current.set(toolCallId, data);
        }
        return data;
      })
      .finally(() => {
        toolIoInflightRef.current.delete(toolCallId);
      });

    toolIoInflightRef.current.set(toolCallId, req);
    return req;
  }, [taskId, sessionId, scopeKey]);

  const reconnectNow = useCallback(() => reconnectNowRef.current(), []);

  return {
    state,
    loading,
    timelineError,
    streamConnection,
    streamErrorCode,
    reloadTimeline,
    loadToolIo,
    getCachedToolIo,
    reconnectNow,
  };
}
