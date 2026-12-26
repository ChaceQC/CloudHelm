import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  codeOf, HubError, objectPath, postRead as apiPostRead, read, request,
  sessionChanged, submitSecret as apiSubmitSecret,
} from "./api";
import { ACTION_META } from "./lib/status";
import {
  applyEffectsToDomainRevs, applyRouteDomainBumps, bumpAllDomainRevs,
  collectEventEffects, createEmptyEffects, diffChangedBindings,
  INITIAL_DOMAIN_REVS, isDeleteEvent, type DomainRevs, type PendingEventEffects,
} from "./lib/syncDomains";
import type {
  Batch, CommandReceipt, Connected, Connection, HubRequest, Identity,
  PendingCommand, Project, ProjectEnvironmentRef, ProjectInbox,
  ProjectOverview, ProjectOverviewCounts, Reply, StackHealthView,
  SyncEvent, SyncNotice,
} from "./types";

export type { DomainRevs };

interface AckEntry { key: string; generation: string; epoch: number; kind: "receipt" | "rejection" }
export interface ReceiptEntry { receipt: CommandReceipt; route: string; method?: string; recordedAt: string }
export interface CommandFeedback {
  receipt: CommandReceipt;
  route: string;
  method: string;
  suppressErrorToast?: boolean;
  seq: number;
}
export interface CommandOptions {
  lockKey?: string;
  suppressErrorToast?: boolean;
}
export interface CommandOutcome { ok: boolean; receipt?: CommandReceipt; error?: string }

interface SyncScope {
  projectId: string;
  streamId: string;
  permissionRevision: number;
  consumedCursor: number;
  subscriptionId: string;
  live: boolean;
  runVersions: Map<string, number>;
}

const EVENT_LIMIT = 100;
const RECEIPT_HISTORY_LIMIT = 20;
const EVENT_DEBOUNCE_MS = 220;
const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 15000];
const EMPTY_ENVIRONMENTS: ProjectEnvironmentRef[] = [];
const EMPTY_ACTIONS: string[] = [];
const EMPTY_DELETED_SET: ReadonlySet<string> = new Set();

function isBatchData(data: SyncNotice["data"]): data is Batch {
  return Boolean(data && typeof data === "object" && "events" in data && "stream_id" in data);
}

function noticeCode(data: SyncNotice["data"]): string {
  if (data && typeof data === "object" && "code" in data && typeof data.code === "string") {
    return data.code;
  }
  return "";
}

function safeInvoke(command: string, args?: Record<string, unknown>) {
  try {
    void invoke(command, args).catch(() => {});
  } catch {
    // 非 Tauri 或浏览器环境下忽略原生通道清理
  }
}

function isProjectScopedRoute(route: string, projectId: string): boolean {
  if (!projectId) return false;
  const encoded = encodeURIComponent(projectId);
  return (
    route.startsWith(`/api/projects/${encoded}/`)
    || route === `/api/projects/${encoded}`
    || route.startsWith("/api/tasks/")
    || route.startsWith("/api/merge-queue/")
    || route.startsWith("/api/workspaces/")
  );
}

export function useHub() {
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsNextCursor, setProjectsNextCursor] = useState<string | null>(null);
  const [loadingMoreProjects, setLoadingMoreProjects] = useState(false);
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [inbox, setInbox] = useState<ProjectInbox | null>(null);
  const [inboxError, setInboxError] = useState("");
  const [connection, setConnection] = useState<Connection>("disconnected");
  const [projectAccessDenied, setProjectAccessDenied] = useState(false);
  const [projectAccessError, setProjectAccessError] = useState("");
  const [error, setError] = useState("");
  const [events, setEvents] = useState<SyncEvent[]>([]);
  const [lastFeedback, setLastFeedback] = useState<CommandFeedback | null>(null);
  const [ackQueue, setAckQueue] = useState<AckEntry[]>([]);
  const [receiptHistory, setReceiptHistory] = useState<ReceiptEntry[]>([]);
  const [pending, setPending] = useState<PendingCommand[]>([]);
  const [stackHealth, setStackHealth] = useState<StackHealthView | null>(null);
  const [inFlightKeys, setInFlightKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [domainRevs, setDomainRevs] = useState<DomainRevs>(INITIAL_DOMAIN_REVS);
  const [deletedObjects, setDeletedObjects] = useState<Record<string, ReadonlySet<string>>>({});
  const [deletedObjectVersions, setDeletedObjectVersions] = useState<Record<string, Record<string, number>>>({});
  const [scopeEpoch, setScopeEpoch] = useState(0);
  const [renderedGeneration, setRenderedGeneration] = useState<string | null>(null);
  const [previewRevision, setPreviewRevision] = useState(0);

  const projectRef = useRef("");
  const revisionRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const epochRef = useRef(0);
  const projectsReqSeqRef = useRef(0);
  const activeGenRef = useRef<string | null>(null);
  const inFlightRef = useRef(new Set<string>());
  const feedbackSeqRef = useRef(0);
  const hubTimeOriginRef = useRef<number | null>(null);
  const overviewRef = useRef<ProjectOverview | null>(null);
  overviewRef.current = overview;
  const inboxRef = useRef<ProjectInbox | null>(null);
  inboxRef.current = inbox;
  const pendingRef = useRef<PendingCommand[]>([]);
  pendingRef.current = pending;

  const transitionsRef = useRef<Promise<void>>(Promise.resolve());
  const subscriptionsRef = useRef<Promise<void>>(Promise.resolve());
  const overviewFlightsRef = useRef(new Map<string, { trailingRevision?: number; trailingManual?: boolean; trailingForceResub?: boolean }>());
  const inboxFlightsRef = useRef(new Map<string, { trailingRevision?: number }>());
  const scopeRef = useRef<SyncScope | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const reconnectAttemptRef = useRef(0);
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const lastPermissionRecheckAtRef = useRef(0);
  const pendingEffectsRef = useRef<PendingEventEffects>(createEmptyEffects());
  const previewEpochRef = useRef(0);
  const receiverRef = useRef<(notice: SyncNotice) => void>(() => {});

  const matches = (generation: string, expected: number) =>
    activeGenRef.current === generation && epochRef.current === expected;

  const now = useCallback(
    () => (hubTimeOriginRef.current === null ? Date.now() : hubTimeOriginRef.current + performance.now()),
    [],
  );

  const syncClock = (capturedAt: string, sentAt: number) => {
    const capturedMs = Date.parse(capturedAt);
    if (!Number.isFinite(capturedMs)) throw new HubError("api_schema_not_supported");
    hubTimeOriginRef.current = capturedMs - (sentAt + performance.now()) / 2;
  };

  const unsubscribeStream = useCallback((subscriptionId?: string | null) => {
    safeInvoke("hub_unsubscribe", { subscriptionId: subscriptionId ?? null });
  }, []);

  const closePreviews = useCallback(() => {
    ++previewEpochRef.current;
    safeInvoke("preview_close_all");
    setPreviewRevision(previewEpochRef.current);
  }, []);

  const clearInFlight = () => {
    inFlightRef.current.clear();
    setInFlightKeys(new Set());
  };

  const bumpScopeEpoch = () => {
    ++scopeEpochRef.current;
    setScopeEpoch(scopeEpochRef.current);
  };

  const clearProjectCache = (options?: { keepFeedback?: boolean }) => {
    ++revisionRef.current;
    bumpScopeEpoch();
    clearTimeout(reconnectTimerRef.current);
    clearTimeout(flushTimerRef.current);
    reconnectAttemptRef.current = 0;
    pendingEffectsRef.current = createEmptyEffects();
    const prevSubId = scopeRef.current?.subscriptionId ?? null;
    scopeRef.current = null;
    hubTimeOriginRef.current = null;
    unsubscribeStream(prevSubId);
    safeInvoke("hub_unsubscribe_agent_run", { subscriptionId: null });
    safeInvoke("hub_unsubscribe_service_logs", { subscriptionId: null });
    safeInvoke("deployed_app_close_all");
    closePreviews();
    setOverview(null);
    setInbox(null);
    setInboxError("");
    setEvents([]);
    setDeletedObjects({});
    setDeletedObjectVersions({});
    setDomainRevs(INITIAL_DOMAIN_REVS);
    if (!options?.keepFeedback) {
      setLastFeedback(null);
      setAckQueue([]);
      setReceiptHistory([]);
    }
  };

  const revokeWholeSession = () => {
    ++epochRef.current;
    ++projectsReqSeqRef.current;
    activeGenRef.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    projectRef.current = "";
    setSelectedProjectId("");
    clearProjectCache();
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setConnection("revoked");
  };

  const recordDeleted = useCallback((entries: Array<{ kind: string; id: string; version: number }>) => {
    if (entries.length === 0) return;
    setDeletedObjects(prev => {
      const next = { ...prev };
      for (const entry of entries) {
        const currentSet = next[entry.kind];
        const copy = new Set(currentSet ?? []);
        copy.add(entry.id);
        next[entry.kind] = copy;
      }
      return next;
    });
    setDeletedObjectVersions(prev => {
      const next = { ...prev };
      for (const entry of entries) {
        const map = { ...(next[entry.kind] ?? {}) };
        map[entry.id] = Math.max(map[entry.id] ?? 0, entry.version);
        next[entry.kind] = map;
      }
      return next;
    });
  }, []);

  const transition = (forget: boolean) => {
    const next = transitionsRef.current.then(() => invoke<string>("hub_transition", { forget }));
    transitionsRef.current = next.then(() => {}, () => {});
    return next;
  };

  const loadPending = async (generation: string, expected: number) => {
    const original = await invoke<HubRequest[]>("hub_pending", { generation });
    if (!matches(generation, expected)) throw new HubError("session_changed");
    const commands = original.map(item => ({ ...item, generation }));
    setPending(commands);
    return commands;
  };

  const scheduleReconnect = (generation: string, mode: "resubscribe" | "overview") => {
    const expected = epochRef.current;
    const id = projectRef.current;
    if (!id || !matches(generation, expected)) return;
    setConnection("offline");
    clearTimeout(reconnectTimerRef.current);
    const delay = RECONNECT_DELAYS_MS[Math.min(reconnectAttemptRef.current, RECONNECT_DELAYS_MS.length - 1)];
    reconnectAttemptRef.current += 1;
    reconnectTimerRef.current = setTimeout(() => {
      if (!matches(generation, expected) || projectRef.current !== id) return;
      const currentScope = scopeRef.current;
      if (mode === "resubscribe" && currentScope && currentScope.projectId === id) {
        subscribe(currentScope, generation);
      } else {
        void refresh(id, generation);
      }
    }, delay);
  };

  const subscribe = (value: SyncScope, generation: string) => {
    subscriptionsRef.current = subscriptionsRef.current.then(async () => {
      if (scopeRef.current !== value || value.subscriptionId) return;
      const id = crypto.randomUUID();
      value.subscriptionId = id;
      await invoke("hub_subscribe", {
        projectId: value.projectId,
        streamId: value.streamId,
        after: value.consumedCursor,
        permissionRevision: value.permissionRevision,
        subscriptionId: id,
        generation,
      }).catch(reason => {
        if (scopeRef.current !== value || value.subscriptionId !== id) return;
        value.subscriptionId = "";
        value.live = false;
        setError(codeOf(reason));
        scheduleReconnect(generation, "resubscribe");
      });
    });
  };

  const refreshInbox = async (id = projectRef.current, generation = renderedGeneration) => {
    const expected = epochRef.current;
    if (!id || id !== projectRef.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = inboxFlightsRef.current.get(key);
    if (inFlight) {
      inFlight.trailingRevision = revisionRef.current;
      return;
    }
    const flight: { trailingRevision?: number } = {};
    inboxFlightsRef.current.set(key, flight);
    const sequence = revisionRef.current;
    const selected = () => matches(generation, expected) && id === projectRef.current;
    const applies = () => selected() && sequence === revisionRef.current;
    try {
      const sentAt = performance.now();
      const next = await read<ProjectInbox>(generation, objectPath(id, "inbox", "").replace(/\/$/, ""));
      if (!applies()) return;
      syncClock(next.captured_at, sentAt);
      setInbox(next);
      setInboxError("");
    } catch (reason) {
      if (!applies()) return;
      if (reason instanceof HubError && reason.status === 401) {
        revokeWholeSession();
        return;
      }
      if (reason instanceof HubError && reason.status === 403) {
        void rebuildProjectAfterPermissionChange(id, generation);
        return;
      }
      setInboxError(codeOf(reason));
    } finally {
      inboxFlightsRef.current.delete(key);
      if (flight.trailingRevision === revisionRef.current && selected()) {
        void refreshInbox(id, generation);
      }
    }
  };

  const refresh = async (
    id = projectRef.current,
    generation = renderedGeneration,
    options?: { manual?: boolean; forceResubscribe?: boolean; silent?: boolean },
  ) => {
    const expected = epochRef.current;
    if (!id || id !== projectRef.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = overviewFlightsRef.current.get(key);
    if (inFlight) {
      inFlight.trailingRevision = revisionRef.current;
      if (options?.manual) inFlight.trailingManual = true;
      if (options?.forceResubscribe) inFlight.trailingForceResub = true;
      return;
    }
    const flight: { trailingRevision?: number; trailingManual?: boolean; trailingForceResub?: boolean } = {};
    overviewFlightsRef.current.set(key, flight);
    const sequence = revisionRef.current;
    const selected = () => matches(generation, expected) && id === projectRef.current;
    const applies = () => selected() && sequence === revisionRef.current;

    clearTimeout(reconnectTimerRef.current);
    if (!options?.silent && !scopeRef.current?.live && !overviewRef.current) {
      setConnection("syncing");
    }

    try {
      const sentAt = performance.now();
      const next = await read<ProjectOverview>(generation, objectPath(id, "overview", "").replace(/\/$/, ""));
      if (!applies()) return;
      if (next.schema_revision && next.schema_revision !== "overview-r1") {
        clearProjectCache();
        setConnection("incompatible");
        return;
      }
      if (next.project.project_id !== id) {
        clearProjectCache();
        setConnection("incompatible");
        return;
      }

      const previousScope = scopeRef.current;
      const previousOverview = overviewRef.current;
      const permissionChanged = Boolean(
        previousScope && next.permission_revision !== previousScope.permissionRevision,
      );
      const streamChanged = Boolean(
        previousScope && next.stream_id !== previousScope.streamId,
      );

      if (permissionChanged) {
        // 权限修订变化：立即断开旧流并清空旧范围缓存，按新权限重建。
        unsubscribeStream(previousScope?.subscriptionId ?? null);
        scopeRef.current = null;
        bumpScopeEpoch();
        setInbox(null);
        setInboxError("");
        setEvents([]);
        setDeletedObjects({});
        setDeletedObjectVersions({});
      } else if (streamChanged || options?.forceResubscribe) {
        unsubscribeStream(previousScope?.subscriptionId ?? null);
        scopeRef.current = null;
      }

      syncClock(next.captured_at, sentAt);
      reconnectAttemptRef.current = 0;
      setProjectAccessDenied(false);
      setProjectAccessError("");

      const value = (scopeRef.current ??= {
        projectId: id,
        streamId: next.stream_id,
        permissionRevision: next.permission_revision,
        consumedCursor: next.cursor,
        subscriptionId: "",
        live: false,
        runVersions: new Map(),
      });
      if (next.cursor > value.consumedCursor) {
        value.consumedCursor = next.cursor;
      }

      const nextEnvs = next.environments ?? [];
      const changedBindings = previousOverview && previousOverview.project.project_id === id
        ? diffChangedBindings(previousOverview.environments ?? [], nextEnvs)
        : [];

      setOverview(next);
      setError("");
      setProjects(previous => previous.map(item =>
        item.project_id === next.project.project_id ? next.project : item,
      ));

      if (options?.manual || permissionChanged || streamChanged || options?.forceResubscribe) {
        setDomainRevs(prev => bumpAllDomainRevs(prev, nextEnvs.map(env => env.binding_id)));
      } else if (changedBindings.length > 0) {
        setDomainRevs(prev => {
          const environmentById = { ...prev.environmentById };
          for (const bid of changedBindings) {
            environmentById[bid] = (environmentById[bid] ?? 0) + 1;
          }
          return { ...prev, environments: prev.environments + 1, environmentById };
        });
      }

      if (!options?.silent || options?.manual || permissionChanged || streamChanged || !inboxRef.current) {
        void refreshInbox(id, generation);
      }
      if (value.live) setConnection("live");
      if (!value.subscriptionId) subscribe(value, generation);
    } catch (reason) {
      if (!applies()) return;
      if (reason instanceof HubError && reason.status === 401) {
        revokeWholeSession();
        return;
      }
      if (reason instanceof HubError && reason.status === 403) {
        clearProjectCache({ keepFeedback: true });
        setProjectAccessDenied(true);
        setProjectAccessError("当前账号无权查看该项目");
        setError("");
        setConnection("forbidden");
        return;
      }
      const code = codeOf(reason);
      setError(code);
      if (code === "api_schema_not_supported") {
        clearProjectCache();
        setConnection("incompatible");
        return;
      }
      scheduleReconnect(generation, "overview");
    } finally {
      overviewFlightsRef.current.delete(key);
      if (flight.trailingRevision === revisionRef.current && selected()) {
        void refresh(id, generation, {
          manual: flight.trailingManual,
          forceResubscribe: flight.trailingForceResub,
        });
      }
    }
  };

  const rebuildProjectAfterPermissionChange = async (
    id = projectRef.current,
    generation = activeGenRef.current,
  ) => {
    const expected = epochRef.current;
    if (!id || !generation || !matches(generation, expected) || projectRef.current !== id) return;
    // 1. 立刻断开旧订阅；2. 清空本项目本地缓存并递增 scopeEpoch；3. 按当前身份重新拉取 /overview。
    clearProjectCache({ keepFeedback: true });
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setConnection("syncing");
    await refresh(id, generation, { forceResubscribe: true });
  };

  const scheduleEffectsFlush = (projectId: string, generation: string) => {
    clearTimeout(flushTimerRef.current);
    flushTimerRef.current = setTimeout(() => {
      if (activeGenRef.current !== generation || projectRef.current !== projectId) return;
      const effects = pendingEffectsRef.current;
      pendingEffectsRef.current = createEmptyEffects();
      setDomainRevs(prev => applyEffectsToDomainRevs(prev, effects));
      if (effects.overview) {
        void refresh(projectId, generation, { silent: true });
      }
      if (effects.inbox) {
        void refreshInbox(projectId, generation);
      }
    }, EVENT_DEBOUNCE_MS);
  };

  const recheckProjectPermission = (
    id = projectRef.current,
    generation = activeGenRef.current,
  ) => {
    const expected = epochRef.current;
    if (!id || !generation || !matches(generation, expected) || projectRef.current !== id) return;
    const currentMs = Date.now();
    if (currentMs - lastPermissionRecheckAtRef.current < 1500) return;
    lastPermissionRecheckAtRef.current = currentMs;
    void refresh(id, generation, { silent: true });
  };

  const handleAuthError = (reason: unknown, route?: string): boolean => {
    if (!(reason instanceof HubError)) return false;
    if (reason.status === 401) {
      revokeWholeSession();
      return true;
    }
    if (reason.status === 403) {
      const id = projectRef.current;
      const generation = activeGenRef.current;
      if (reason.code === "access_revoked" || reason.code === "authorization_changed") {
        if (id && generation) {
          void rebuildProjectAfterPermissionChange(id, generation);
        }
        return true;
      }
      if (id && generation && (!route || isProjectScopedRoute(route, id))) {
        recheckProjectPermission(id, generation);
        return true;
      }
    }
    return false;
  };

  receiverRef.current = notice => {
    const value = scopeRef.current;
    const generation = activeGenRef.current;
    if (!value || notice.subscription_id !== value.subscriptionId || !generation) return;

    if (notice.kind === "batch") {
      const batch = isBatchData(notice.data) ? notice.data : null;
      if (
        !batch
        || batch.schema_revision !== "sync-r1"
        || batch.stream_id !== value.streamId
        || !Number.isSafeInteger(batch.cursor)
        || batch.cursor < value.consumedCursor
        || !Array.isArray(batch.events)
        || batch.events.length > 32
        || batch.events.some((e, i) =>
          e.project_id !== value.projectId
          || e.cursor !== value.consumedCursor + i + 1
          || !Number.isSafeInteger(e.aggregate_version)
          || e.aggregate_version < 0)
        || batch.cursor !== (batch.events.at(-1)?.cursor ?? value.consumedCursor)
      ) {
        // 序号断层或流标识不一致：断开旧流，重拉 /overview 和游标再重建订阅。
        unsubscribeStream(value.subscriptionId);
        scopeRef.current = null;
        void refresh(value.projectId, generation, { forceResubscribe: true });
        return;
      }

      // 先完整处理本批全部事件，全部完成后再推进 consumedCursor。
      if (batch.events.some(
        event => event.event_type === "preview.revocation_requested"
          || event.event_type === "preview.stop_requested",
      )) {
        closePreviews();
      }

      const deletedBatch: Array<{ kind: string; id: string; version: number }> = [];
      const recent: SyncEvent[] = [];
      for (const event of batch.events) {
        if (event.aggregate_kind === "agent_run") {
          if ((value.runVersions.get(event.aggregate_id) ?? -1) >= event.aggregate_version) {
            continue;
          }
          value.runVersions.delete(event.aggregate_id);
          value.runVersions.set(event.aggregate_id, event.aggregate_version);
          if (value.runVersions.size > EVENT_LIMIT) {
            value.runVersions.delete(value.runVersions.keys().next().value!);
          }
        }
        if (isDeleteEvent(event)) {
          deletedBatch.push({
            kind: event.aggregate_kind,
            id: event.aggregate_id,
            version: event.aggregate_version,
          });
        }
        recent.push(event);
      }

      if (deletedBatch.length > 0) {
        recordDeleted(deletedBatch);
      }
      if (recent.length > 0) {
        const reversed = [...recent].reverse();
        setEvents(previous => [...reversed, ...previous].slice(0, EVENT_LIMIT));
        collectEventEffects(pendingEffectsRef.current, batch.events, overviewRef.current?.environments ?? EMPTY_ENVIRONMENTS);
        scheduleEffectsFlush(value.projectId, generation);
      }

      // 本批所有事件处理完成后再推进游标。
      value.consumedCursor = batch.cursor;
      value.live = true;
      reconnectAttemptRef.current = 0;
      setConnection("live");
      return;
    }

    if (notice.kind === "access_revoked") {
      void rebuildProjectAfterPermissionChange(value.projectId, generation);
      return;
    }

    if (notice.kind === "incompatible") {
      clearProjectCache();
      setConnection("incompatible");
      return;
    }

    if (notice.kind === "reset") {
      const code = noticeCode(notice.data);
      if (code === "authorization_changed") {
        void rebuildProjectAfterPermissionChange(value.projectId, generation);
      } else {
        unsubscribeStream(value.subscriptionId);
        scopeRef.current = null;
        void refresh(value.projectId, generation, { forceResubscribe: true });
      }
      return;
    }

    if (notice.kind === "not_found") {
      clearProjectCache({ keepFeedback: true });
      setProjectAccessDenied(true);
      setProjectAccessError("找不到该项目或当前账号无权查看");
      setConnection("forbidden");
      return;
    }

    value.subscriptionId = "";
    if (notice.kind === "end") {
      // 服务端 25s 有限期正常结束，立即按原游标无感续订。
      subscribe(value, generation);
    } else {
      // 短时网络抖动（offline / unavailable）：优先按原游标退避续订。
      value.live = false;
      scheduleReconnect(generation, "resubscribe");
    }
  };

  useEffect(() => {
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    void listen<SyncNotice>("hub-sync", e => receiverRef.current(e.payload)).then(stop => {
      if (cancelled) stop();
      else unlisten = stop;
    }).catch(() => setError("请使用 Windows Desktop 原生程序连接 Hub"));
    return () => {
      cancelled = true;
      unlisten?.();
      clearTimeout(reconnectTimerRef.current);
      clearTimeout(flushTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (ackQueue.length === 0) return;
    const batch = ackQueue;
    setAckQueue([]);
    for (const item of batch) {
      if (!matches(item.generation, item.epoch)) continue;
      void invoke("hub_ack", { generation: item.generation, key: item.key }).then(() => {
        if (matches(item.generation, item.epoch)) {
          setPending(previous => previous.filter(p => p.idempotency_key !== item.key));
        }
      }).catch(reason => {
        if (matches(item.generation, item.epoch)) {
          setError(codeOf(reason) + (item.kind === "rejection" ? " · 拒绝记录保留在本机" : " · 结果记录保留在本机"));
        }
      });
    }
  }, [ackQueue]);

  const refreshStackHealth = async (generation = renderedGeneration) => {
    const expected = epochRef.current;
    if (!generation || !matches(generation, expected)) return null;
    try {
      const value = await read<StackHealthView>(generation, "/api/health/stack");
      if (!matches(generation, expected)) return null;
      setStackHealth(value);
      return value;
    } catch (reason) {
      if (matches(generation, expected)) handleAuthError(reason);
      return null;
    }
  };

  useEffect(() => {
    if (!renderedGeneration || !identity) return;
    const id = setInterval(() => { void refreshStackHealth(renderedGeneration); }, 30_000);
    return () => clearInterval(id);
  }, [renderedGeneration, identity]);

  const reloadProjects = async (selectId?: string, generation = renderedGeneration) => {
    const expected = epochRef.current;
    if (!generation || !matches(generation, expected)) return;
    const reqSeq = ++projectsReqSeqRef.current;
    const page = await read<{ items: Project[]; next_cursor: string | null }>(generation, "/api/projects?limit=50");
    if (!matches(generation, expected) || projectsReqSeqRef.current !== reqSeq) return;
    setProjects(page.items);
    setProjectsNextCursor(page.next_cursor);
    if (selectId) selectProject(selectId, generation);
    else if (!projectRef.current && page.items[0]) selectProject(page.items[0].project_id, generation);
  };

  const selectProject = (id: string, generation = renderedGeneration) => {
    if (!id || !generation || generation !== activeGenRef.current) return;
    if (id !== projectRef.current) {
      if (projectRef.current) clearProjectCache();
      projectRef.current = id;
      setSelectedProjectId(id);
    }
    setProjectAccessDenied(false);
    setProjectAccessError("");
    void refresh(id, generation);
  };

  const connect = async (baseUrl: string, importCredential: boolean, devLoopback: boolean) => {
    const expected = ++epochRef.current;
    const reqSeq = ++projectsReqSeqRef.current;
    activeGenRef.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    projectRef.current = "";
    setSelectedProjectId("");
    clearProjectCache();
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setIdentity(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setError("");
    setConnection("connecting");
    try {
      const generation = await transition(false);
      if (epochRef.current !== expected) return;
      const connected = await invoke<Connected>("hub_connect", { generation, baseUrl, importCredential, devLoopback });
      if (epochRef.current !== expected || connected.generation !== generation) return;
      activeGenRef.current = generation;
      setRenderedGeneration(generation);
      setIdentity(connected.identity);
      await loadPending(generation, expected);
      void refreshStackHealth(generation);
      const page = await read<{ items: Project[]; next_cursor: string | null }>(generation, "/api/projects?limit=50");
      if (!matches(generation, expected) || projectsReqSeqRef.current !== reqSeq) return;
      setProjects(page.items);
      setProjectsNextCursor(page.next_cursor);
      if (page.items[0]) selectProject(page.items[0].project_id, generation);
      else setConnection("live");
    } catch (reason) {
      if (epochRef.current !== expected) return;
      setError(codeOf(reason));
      if (!handleAuthError(reason)) setConnection("disconnected");
    }
  };

  const loadMoreProjects = async () => {
    const generation = renderedGeneration;
    const expected = epochRef.current;
    const cursor = projectsNextCursor;
    if (!generation || !cursor || loadingMoreProjects || !matches(generation, expected)) return;
    const reqSeq = ++projectsReqSeqRef.current;
    setLoadingMoreProjects(true);
    try {
      const page = await read<{ items: Project[]; next_cursor: string | null }>(
        generation,
        `/api/projects?after=${encodeURIComponent(cursor)}&limit=50`,
      );
      if (!matches(generation, expected) || projectsReqSeqRef.current !== reqSeq) return;
      setProjects(previous => {
        const seen = new Set(previous.map(item => item.project_id));
        return [...previous, ...page.items.filter(item => !seen.has(item.project_id))];
      });
      setProjectsNextCursor(page.next_cursor);
    } catch (reason) {
      if (matches(generation, expected) && projectsReqSeqRef.current === reqSeq && !handleAuthError(reason)) {
        setError(codeOf(reason));
      }
    } finally {
      if (matches(generation, expected) && projectsReqSeqRef.current === reqSeq) {
        setLoadingMoreProjects(false);
      }
    }
  };

  const disconnect = async (forget = false) => {
    const expected = ++epochRef.current;
    ++projectsReqSeqRef.current;
    activeGenRef.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    projectRef.current = "";
    setSelectedProjectId("");
    clearProjectCache();
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setIdentity(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setConnection("disconnected");
    try { await transition(forget); }
    catch (reason) { if (epochRef.current === expected) setError(codeOf(reason)); }
  };

  const openPreview = async (environmentId: string, expected: number) => {
    const generation = renderedGeneration;
    if (!generation || generation !== activeGenRef.current || !scopeRef.current || previewEpochRef.current !== expected) {
      throw new HubError("session_changed");
    }
    const label = await invoke<string>("preview_open", { generation, environmentId }).catch(reason => {
      throw previewEpochRef.current === expected ? reason : new HubError("session_changed");
    });
    if (previewEpochRef.current !== expected) {
      await invoke("preview_close", { label }).catch(() => {});
      throw new HubError("session_changed");
    }
  };

  const query = async <T,>(route: string, isCurrent?: () => boolean): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epochRef.current;
    const expectedScopeEpoch = scopeEpochRef.current;
    if (!generation) throw new HubError("session_changed");
    const requestProject = projectRef.current;
    const matchesQuery = () =>
      matches(generation, expected)
      && scopeEpochRef.current === expectedScopeEpoch
      && projectRef.current === requestProject
      && (!isCurrent || isCurrent());
    if (!matchesQuery()) throw new HubError("session_changed");
    try {
      const value = await read<T>(generation, route);
      if (!matchesQuery()) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (!matchesQuery()) throw new HubError("session_changed");
      if (!sessionChanged(reason) && (handleAuthError(reason, route) || !isCurrent)) {
        if (!(reason instanceof HubError && reason.status === 403)) {
          setError(codeOf(reason));
        }
      }
      throw reason;
    }
  };

  const execute = async (
    cmd: HubRequest,
    retry = false,
    owner = renderedGeneration,
    lockKey = `${cmd.method}:${cmd.route}`,
    suppressErrorToast = false,
  ): Promise<CommandOutcome> => {
    const generation = owner;
    const expected = epochRef.current;
    const key = cmd.idempotency_key;
    if (!generation || !matches(generation, expected) || !key) {
      return { ok: false, error: "session_changed" };
    }
    if (inFlightRef.current.has(lockKey)) {
      return { ok: false, error: "当前操作正在提交，请稍候" };
    }

    inFlightRef.current.add(lockKey);
    setInFlightKeys(new Set(inFlightRef.current));
    setError("");
    setPending(previous => previous.some(item => item.idempotency_key === key)
      ? previous : [...previous, { ...cmd, generation }]);

    try {
      const result = retry ? await invoke<Reply>("hub_retry", { generation, key }) : await request(generation, cmd);
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      try { await loadPending(generation, expected); }
      catch (reason) {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
        setError(codeOf(reason) + " · 无法读取待确认操作日志");
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };

      if ("rejection" in result) {
        const { rejection } = result;
        if (rejection.status === 401) {
          revokeWholeSession();
          return { ok: false, error: rejection.code };
        }
        if (rejection.status === 403 && (rejection.code === "access_revoked" || rejection.code === "authorization_changed")) {
          void rebuildProjectAfterPermissionChange(projectRef.current, generation);
          return { ok: false, error: rejection.code };
        }
        const synthesized: CommandReceipt = {
          command_id: "",
          idempotency_key: rejection.idempotency_key,
          status: rejection.status,
          result: rejection.result,
        };
        setAckQueue(prev => [...prev, { key: rejection.idempotency_key, generation, epoch: expected, kind: "rejection" }]);
        setLastFeedback({
          receipt: synthesized,
          route: cmd.route,
          method: cmd.method,
          suppressErrorToast,
          seq: ++feedbackSeqRef.current,
        });
        setReceiptHistory(previous => [
          {
            receipt: synthesized,
            route: cmd.route,
            method: cmd.method,
            recordedAt: new Date(now()).toISOString(),
          },
          ...previous.filter(item => item.receipt.idempotency_key !== rejection.idempotency_key),
        ].slice(0, RECEIPT_HISTORY_LIMIT));
        return { ok: false, receipt: synthesized, error: rejection.code };
      }

      if (!result.receipt) {
        const code = String(result.body.code ?? "command_unconfirmed");
        if (!handleAuthError(new HubError(code, result.status), cmd.route)) {
          setError(`${code} · 操作结果待确认`);
        }
        return { ok: false, error: code };
      }

      const confirmed = result.receipt;
      setAckQueue(prev => [...prev, { key: confirmed.idempotency_key, generation, epoch: expected, kind: "receipt" }]);
      setLastFeedback({
        receipt: confirmed,
        route: cmd.route,
        method: cmd.method,
        suppressErrorToast,
        seq: ++feedbackSeqRef.current,
      });
      setReceiptHistory(previous => [
        { receipt: confirmed, route: cmd.route, method: cmd.method, recordedAt: new Date(now()).toISOString() },
        ...previous.filter(item => item.receipt.idempotency_key !== confirmed.idempotency_key),
      ].slice(0, RECEIPT_HISTORY_LIMIT));

      const body = (confirmed.result.task as Record<string, unknown> | undefined) ?? confirmed.result;
      const rejected = confirmed.status >= 400;
      if (!rejected) {
        const deletedTaskMatch = /^\/api\/tasks\/([^/]+)\/delete$/.exec(cmd.route.split("?")[0]);
        if (deletedTaskMatch) {
          recordDeleted([{ kind: "task", id: decodeURIComponent(deletedTaskMatch[1]), version: Number.MAX_SAFE_INTEGER }]);
        }
        setDomainRevs(prev => applyRouteDomainBumps(prev, cmd.route));
        if (projectRef.current) {
          void refresh(projectRef.current, generation, { silent: true });
          void refreshInbox(projectRef.current, generation);
        }
      }
      return {
        ok: !rejected,
        receipt: confirmed,
        error: rejected ? String(body?.code ?? `HTTP ${confirmed.status}`) : undefined,
      };
    } catch (reason) {
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      let unresolved: boolean | undefined;
      try {
        const commands = await loadPending(generation, expected);
        unresolved = commands.some(item => item.idempotency_key === key);
      } catch {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      const message = codeOf(reason) + (unresolved === undefined ? " · 无法读取待确认操作日志"
        : unresolved ? " · 操作结果待确认" : "");
      setError(message);
      return { ok: false, error: codeOf(reason) };
    } finally {
      inFlightRef.current.delete(lockKey);
      if (matches(generation, expected)) {
        setInFlightKeys(new Set(inFlightRef.current));
      }
    }
  };

  const command = (
    route: string,
    body: Record<string, unknown>,
    method: "POST" | "PATCH" = "POST",
    options?: CommandOptions,
  ): Promise<CommandOutcome> => {
    if (!renderedGeneration || renderedGeneration !== activeGenRef.current) {
      return Promise.resolve({ ok: false, error: "session_changed" });
    }
    if (connection !== "live") {
      return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
    }
    const lockKey = options?.lockKey ?? `${method}:${route}`;
    if (inFlightRef.current.has(lockKey)) {
      return Promise.resolve({ ok: false, error: "当前操作正在提交，请稍候" });
    }
    if (pendingRef.current.some(p => p.route === route && p.method === method)) {
      const msg = "该操作有上次未确认的请求，请先核对结果";
      if (!options?.suppressErrorToast) setError(msg);
      return Promise.resolve({ ok: false, error: msg });
    }
    return execute(
      { method, route, body, idempotency_key: crypto.randomUUID() },
      false,
      renderedGeneration,
      lockKey,
      Boolean(options?.suppressErrorToast),
    );
  };

  const postRead = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epochRef.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    try {
      const value = await apiPostRead<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) handleAuthError(reason, route);
      throw reason;
    }
  };

  const submitSecret = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epochRef.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    if (connection !== "live") throw new HubError("需保持实时连接状态才能写入");
    try {
      const result = await apiSubmitSecret<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      setDomainRevs(prev => applyRouteDomainBumps(prev, route));
      return result;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) {
        handleAuthError(reason, route);
      }
      throw reason;
    }
  };

  const subscribeServiceLogs = async (params: {
    projectId: string;
    bindingId: string;
    service: string;
    tail: number;
    subscriptionId: string;
  }) => {
    const generation = renderedGeneration;
    if (!generation || generation !== activeGenRef.current) throw new HubError("session_changed");
    return invoke<string>("hub_subscribe_service_logs", {
      generation,
      projectId: params.projectId,
      bindingId: params.bindingId,
      service: params.service,
      tail: params.tail,
      subscriptionId: params.subscriptionId,
    });
  };

  const unsubscribeServiceLogs = (subscriptionId?: string) => {
    safeInvoke("hub_unsubscribe_service_logs", { subscriptionId: subscriptionId ?? null });
  };

  const isBusy = useCallback(
    (lockKey?: string) => (lockKey ? inFlightKeys.has(lockKey) : inFlightKeys.size > 0),
    [inFlightKeys],
  );

  const availableActions: readonly string[] = overview?.available_actions ?? EMPTY_ACTIONS;
  const environments = overview?.environments ?? EMPTY_ENVIRONMENTS;
  const counts: ProjectOverviewCounts | null = overview?.counts ?? null;

  const deletedIdsOf = useCallback(
    (kind: string): ReadonlySet<string> => deletedObjects[kind] ?? EMPTY_DELETED_SET,
    [deletedObjects],
  );

  const whyCannot = (action?: string, lockKey?: string): string | undefined => {
    if (projectAccessDenied) return projectAccessError || "当前账号无权查看该项目";
    if (connection !== "live") return "需保持实时连接状态才能写入";
    if (lockKey && inFlightKeys.has(lockKey)) return "当前操作正在提交，请等待响应";
    if (!overview) return "尚未加载项目概览";
    if (action && !availableActions.includes(action)) {
      const label = ACTION_META[action]?.label ?? action;
      return `当前账号没有「${label}」权限`;
    }
    return undefined;
  };

  return {
    identity,
    projects,
    projectsNextCursor,
    loadingMoreProjects,
    loadMoreProjects,
    reloadProjects,
    selectedProjectId,
    overview,
    project: overview?.project ?? null,
    environments,
    counts,
    availableActions,
    inbox,
    inboxError,
    connection,
    projectAccessDenied,
    projectAccessError,
    error,
    events,
    previewRevision,
    domainRevs,
    deletedObjects,
    deletedObjectVersions,
    deletedIdsOf,
    scopeEpoch,
    now,
    stackHealth,
    refreshStackHealth,
    receipt: lastFeedback?.receipt ?? null,
    lastFeedback,
    receiptHistory,
    pending,
    inFlightKeys,
    isBusy,
    connect,
    disconnect,
    selectProject,
    refresh,
    refreshInbox,
    query,
    postRead,
    command,
    submitSecret,
    openPreview,
    closePreviews,
    subscribeServiceLogs,
    unsubscribeServiceLogs,
    unsubscribeStream,
    generation: renderedGeneration,
    clearError: () => setError(""),
    retry: (original: PendingCommand): Promise<CommandOutcome> => {
      if (connection !== "live") return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
      return execute(original, true, original.generation, `retry:${original.idempotency_key}`);
    },
    writable: connection === "live" && !projectAccessDenied,
    connectedLive: connection === "live",
    can: (action: string, lockKey?: string) =>
      connection === "live"
      && !projectAccessDenied
      && (!lockKey || !inFlightKeys.has(lockKey))
      && availableActions.includes(action),
    whyCannot,
  };
}

export type Hub = ReturnType<typeof useHub>;
