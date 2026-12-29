import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, HubError, sessionChanged } from "../../api";
import {
  purgeSessionConvCache,
  putConvCacheToolIo,
  putConvCacheTurns,
  readConvCacheBefore,
  readConvCacheTail,
  readConvCacheToolIo,
} from "../../hub/convCache";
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
  hydrateStateFromCachedTail,
  prependTimelineItems,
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
  taskTerminal?: boolean;
  onSubagentHint?: () => void;
  onRefreshSummary?: () => void;
  enabled?: boolean;
}

export interface UseAgentSessionThreadResult {
  state: SessionThreadState;
  loading: boolean;
  loadingOlder: boolean;
  timelineError: string;
  olderError: string;
  streamConnection: SessionStreamConnection;
  streamErrorCode: string | null;
  reloadTimeline: () => Promise<void>;
  loadOlderTimeline: () => Promise<void>;
  loadToolIo: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  getCachedToolIo: (toolCallId: string) => AgentToolIoView | undefined;
  reconnectNow: () => void;
}

const TIMELINE_PAGE_LIMIT = 50;
const MAX_INCREMENTAL_PAGES = 64;

function isSessionAccessLostError(reason: unknown): boolean {
  return reason instanceof HubError && (reason.status === 403 || reason.status === 404);
}

export function useAgentSessionThread({
  hub,
  taskId,
  sessionId,
  sessionSummary,
  streamMode = "auto",
  taskTerminal = false,
  onSubagentHint,
  onRefreshSummary,
  enabled = true,
}: UseAgentSessionThreadParams): UseAgentSessionThreadResult {
  const [state, setState] = useState<SessionThreadState>(() => buildInitialThreadState(sessionSummary, sessionId));
  const [loading, setLoading] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [timelineError, setTimelineError] = useState("");
  const [olderError, setOlderError] = useState("");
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
  const initialLoadedRef = useRef(false);
  const loadingOlderRef = useRef(false);
  const lastTasksRevRef = useRef(hub.domainRevs.tasks);
  const toolIoCacheRef = useRef<Map<string, AgentToolIoView>>(new Map());
  const toolIoInflightRef = useRef<Map<string, Promise<AgentToolIoView>>>(new Map());
  const reconnectNowRef = useRef<() => void>(() => {});
  const scopeKey = `${hub.generation ?? ""}\0${hub.scopeEpoch}\0${taskId}\0${sessionId}`;
  const lastScopeKeyRef = useRef(scopeKey);

  const currentProjectId = () => hubRef.current.project?.project_id ?? hubRef.current.selectedProjectId ?? "";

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

  const fetchTailPageFromHub = useCallback(async (isCurrent: () => boolean) => {
    const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/timeline?tail=true&limit=${TIMELINE_PAGE_LIMIT}`;
    return hubRef.current.query<AgentSessionTimelinePage>(route, isCurrent);
  }, [taskId, sessionId]);

  const persistTailPage = useCallback((page: AgentSessionTimelinePage) => {
    const projectId = currentProjectId();
    if (!projectId) return;
    const firstSeq = page.items[0]?.turn_seq ?? null;
    const lastSeq = page.items[page.items.length - 1]?.turn_seq ?? null;
    void putConvCacheTurns({
      projectId,
      taskId,
      sessionId,
      items: page.items,
      rangeStart: firstSeq,
      rangeEnd: lastSeq,
      reachedStart: !page.has_older,
      streamCursor: typeof page.stream_cursor === "number" ? page.stream_cursor : null,
    });
  }, [taskId, sessionId]);

  const loadInitialTail = useCallback(async (opts?: { skipCache?: boolean }) => {
    if (!enabled || !taskId || !sessionId || !hubRef.current.generation) return;
    const reqSeq = ++timelineReqSeqRef.current;
    const isCurrent = () => timelineReqSeqRef.current === reqSeq && lastScopeKeyRef.current === scopeKey;
    const projectId = currentProjectId();

    cancelPendingRaf();
    pendingFramesRef.current = [];
    setOlderError("");
    setTimelineError("");

    let hydratedFromCache = false;
    let cachedLatestTurnSeq = 0;

    if (!opts?.skipCache && projectId) {
      const cached = await readConvCacheTail(projectId, taskId, sessionId, TIMELINE_PAGE_LIMIT);
      if (!isCurrent()) return;
      if (cached.items.length > 0) {
        hydratedFromCache = true;
        cachedLatestTurnSeq = cached.latest_turn_seq ?? cached.items[cached.items.length - 1].turn_seq;
        setLoading(false);
        commitState(() => hydrateStateFromCachedTail(buildInitialThreadState(summaryRef.current, sessionId), cached));
      }
    }

    if (!hydratedFromCache) {
      setLoading(true);
      commitState(() => buildInitialThreadState(summaryRef.current, sessionId));
    }

    let accessLost = false;
    try {
      if (hydratedFromCache) {
        const incRoute = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/timeline?after=${cachedLatestTurnSeq}&limit=${TIMELINE_PAGE_LIMIT}`;
        const incPage = await hubRef.current.query<AgentSessionTimelinePage>(incRoute, isCurrent);
        if (!isCurrent()) return;

        if (!incPage.has_more) {
          flushBufferedFrames();
          commitState(prev => applyTimelineItems(prev, incPage));
          const firstNew = incPage.items[0]?.turn_seq ?? null;
          const lastNew = incPage.items[incPage.items.length - 1]?.turn_seq ?? null;
          if (projectId) {
            void putConvCacheTurns({
              projectId,
              taskId,
              sessionId,
              items: incPage.items,
              rangeStart: firstNew !== null ? Math.min(firstNew, cachedLatestTurnSeq + 1) : null,
              rangeEnd: lastNew,
              reachedStart: false,
              streamCursor: typeof incPage.stream_cursor === "number" ? incPage.stream_cursor : null,
            });
          }
        } else {
          // 离线新增超过一页，直接切换到最新 50 条窗口
          const tailPage = await fetchTailPageFromHub(isCurrent);
          if (!isCurrent()) return;
          flushBufferedFrames();
          commitState(prev => applyTimelineItems(prev, tailPage, { replaceWindow: true }));
          persistTailPage(tailPage);
        }
      } else {
        const tailPage = await fetchTailPageFromHub(isCurrent);
        if (!isCurrent()) return;
        commitState(prev => applyTimelineItems(prev, tailPage, { replaceWindow: true }));
        persistTailPage(tailPage);
      }
      if (isCurrent()) setTimelineError("");
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      if (isSessionAccessLostError(reason)) {
        accessLost = true;
        void purgeSessionConvCache(sessionId);
        commitState(() => buildInitialThreadState(summaryRef.current, sessionId));
        setTimelineError(codeOf(reason));
      } else if (!hydratedFromCache) {
        setTimelineError(codeOf(reason));
      }
    } finally {
      if (isCurrent()) {
        setLoading(false);
        initialLoadedRef.current = true;
        if (!accessLost) {
          setStreamGenerationTick(n => n + 1);
        }
      }
    }
  }, [
    enabled,
    taskId,
    sessionId,
    scopeKey,
    cancelPendingRaf,
    commitState,
    flushBufferedFrames,
    fetchTailPageFromHub,
    persistTailPage,
  ]);

  const loadIncrementalTimeline = useCallback(async () => {
    if (!enabled || !taskId || !sessionId || !hubRef.current.generation) return;
    const activeScope = scopeKey;
    const isCurrent = () => lastScopeKeyRef.current === activeScope;
    const projectId = currentProjectId();

    let cursor = stateRef.current.lastTurnSeq;
    let pagesFetched = 0;
    try {
      while (pagesFetched < MAX_INCREMENTAL_PAGES) {
        const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/timeline?after=${cursor}&limit=${TIMELINE_PAGE_LIMIT}`;
        const page = await hubRef.current.query<AgentSessionTimelinePage>(route, isCurrent);
        if (!isCurrent()) return;
        // 合并前先 flush rAF 缓冲帧，避免流草稿与归档时间线交错产生重复
        flushBufferedFrames();
        const prevLast = stateRef.current.lastTurnSeq;
        commitState(prev => applyTimelineItems(prev, page));
        pagesFetched += 1;

        if (projectId && (page.items.length > 0 || typeof page.stream_cursor === "number")) {
          const firstSeq = page.items[0]?.turn_seq ?? null;
          const lastSeq = page.items[page.items.length - 1]?.turn_seq ?? null;
          void putConvCacheTurns({
            projectId,
            taskId,
            sessionId,
            items: page.items,
            rangeStart: firstSeq !== null
              ? (prevLast > 0 ? Math.min(firstSeq, prevLast + 1) : firstSeq)
              : null,
            rangeEnd: lastSeq,
            reachedStart: prevLast === 0 && !page.has_older && firstSeq !== null,
            streamCursor: typeof page.stream_cursor === "number" ? page.stream_cursor : null,
          });
        }

        if (!page.has_more || page.next_cursor == null || page.next_cursor <= cursor) break;
        cursor = page.next_cursor;
      }
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      if (isSessionAccessLostError(reason)) {
        void purgeSessionConvCache(sessionId);
      }
    }
  }, [enabled, taskId, sessionId, scopeKey, flushBufferedFrames, commitState]);

  const reloadTimeline = useCallback(async () => {
    await loadInitialTail({ skipCache: true });
  }, [loadInitialTail]);

  const loadOlderTimeline = useCallback(async () => {
    if (!enabled || !taskId || !sessionId || !hubRef.current.generation) return;
    if (loadingOlderRef.current) return;
    const current = stateRef.current;
    if (!current.hasOlder || current.earliestTurnSeq === null) return;
    if (current.earliestTurnSeq <= 1) {
      commitState(prev => (prev.hasOlder ? { ...prev, hasOlder: false } : prev));
      return;
    }

    const activeScope = scopeKey;
    const isCurrent = () => lastScopeKeyRef.current === activeScope;
    const beforeTurnSeq = current.earliestTurnSeq;
    const projectId = currentProjectId();

    loadingOlderRef.current = true;
    setLoadingOlder(true);
    setOlderError("");

    try {
      if (projectId) {
        const cached = await readConvCacheBefore(
          projectId,
          taskId,
          sessionId,
          beforeTurnSeq,
          TIMELINE_PAGE_LIMIT,
        );
        if (!isCurrent()) return;
        if (cached.hit_complete) {
          commitState(prev => prependTimelineItems(prev, cached.items, {
            hasOlder: cached.has_older_cached || !cached.reached_start,
            earliestTurnSeq: cached.earliest_turn_seq,
          }));
          return;
        }
      }

      const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/timeline?before=${beforeTurnSeq}&limit=${TIMELINE_PAGE_LIMIT}`;
      const page = await hubRef.current.query<AgentSessionTimelinePage>(route, isCurrent);
      if (!isCurrent()) return;

      const firstSeq = page.items[0]?.turn_seq ?? null;
      const lastSeq = page.items[page.items.length - 1]?.turn_seq ?? null;

      if (projectId) {
        void putConvCacheTurns({
          projectId,
          taskId,
          sessionId,
          items: page.items,
          rangeStart: firstSeq,
          rangeEnd: lastSeq !== null ? Math.max(lastSeq, beforeTurnSeq - 1) : null,
          reachedStart: !page.has_older,
          streamCursor: typeof page.stream_cursor === "number" ? page.stream_cursor : null,
        });
      }

      commitState(prev => prependTimelineItems(prev, page.items, {
        hasOlder: Boolean(page.has_older),
        earliestTurnSeq: firstSeq,
      }));
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      if (isSessionAccessLostError(reason)) {
        void purgeSessionConvCache(sessionId);
      }
      setOlderError(codeOf(reason));
    } finally {
      if (isCurrent()) {
        loadingOlderRef.current = false;
        setLoadingOlder(false);
      }
    }
  }, [enabled, taskId, sessionId, scopeKey, commitState]);

  useEffect(() => {
    lastScopeKeyRef.current = scopeKey;
    lastTasksRevRef.current = hub.domainRevs.tasks;
    initialLoadedRef.current = false;
    loadingOlderRef.current = false;
    cancelPendingRaf();
    pendingFramesRef.current = [];
    toolIoCacheRef.current.clear();
    toolIoInflightRef.current.clear();
    setLoadingOlder(false);
    setOlderError("");
    setStreamGenerationTick(0);

    if (!enabled || !taskId || !sessionId || !hub.generation) {
      commitState(() => buildInitialThreadState(summaryRef.current, sessionId));
      setLoading(false);
      setTimelineError("");
      setStreamConnection("idle");
      setStreamErrorCode(null);
      return;
    }

    void loadInitialTail();
  }, [scopeKey, enabled, taskId, sessionId, hub.generation, cancelPendingRaf, commitState, loadInitialTail]);

  useEffect(() => {
    if (lastTasksRevRef.current === hub.domainRevs.tasks) return;
    lastTasksRevRef.current = hub.domainRevs.tasks;
    if (!enabled || !taskId || !sessionId || !hub.generation || !initialLoadedRef.current) return;
    void loadIncrementalTimeline();
  }, [hub.domainRevs.tasks, enabled, taskId, sessionId, hub.generation, loadIncrementalTimeline]);

  useEffect(() => {
    const generation = hub.generation;
    if (!enabled || !taskId || !sessionId || !generation || streamGenerationTick === 0) return;

    // 终态任务不建立无意义的 SSE 长连接
    if (taskTerminal) {
      setStreamConnection("done");
      setStreamErrorCode(null);
      reconnectNowRef.current = () => { void loadIncrementalTimeline(); };
      return;
    }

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
    taskTerminal,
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
    const projectId = currentProjectId();
    const route = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(toolCallId)}`;

    const req = (async () => {
      if (!options?.force && projectId) {
        const diskCached = await readConvCacheToolIo(projectId, taskId, sessionId, toolCallId);
        if (diskCached) {
          if (lastScopeKeyRef.current === activeScope) {
            toolIoCacheRef.current.set(toolCallId, diskCached);
          }
          return diskCached;
        }
      }
      try {
        const data = await hubRef.current.query<AgentToolIoView>(
          route,
          () => lastScopeKeyRef.current === activeScope,
        );
        if (lastScopeKeyRef.current === activeScope) {
          toolIoCacheRef.current.set(toolCallId, data);
        }
        if (projectId) {
          void putConvCacheToolIo(projectId, taskId, sessionId, toolCallId, data);
        }
        return data;
      } catch (reason) {
        if (isSessionAccessLostError(reason)) {
          void purgeSessionConvCache(sessionId);
        }
        throw reason;
      }
    })().finally(() => {
      toolIoInflightRef.current.delete(toolCallId);
    });

    toolIoInflightRef.current.set(toolCallId, req);
    return req;
  }, [taskId, sessionId, scopeKey]);

  const reconnectNow = useCallback(() => reconnectNowRef.current(), []);

  return {
    state,
    loading,
    loadingOlder,
    timelineError,
    olderError,
    streamConnection,
    streamErrorCode,
    reloadTimeline,
    loadOlderTimeline,
    loadToolIo,
    getCachedToolIo,
    reconnectNow,
  };
}
