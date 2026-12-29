import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, HubError, objectPath, read } from "../api";
import { invalidateQueryCache } from "../lib/queryCache";
import {
  applyEffectsToDomainRevs, bumpAllDomainRevs, createEmptyEffects,
  diffChangedBindings, INITIAL_DOMAIN_REVS, type DomainRevs, type PendingEventEffects,
} from "../lib/syncDomains";
import type { Connection, Project, ProjectInbox, ProjectOverview, SyncEvent } from "../types";
import { purgeProjectConvCache, purgeTaskConvCache } from "./convCache";
import { invalidateEffectsCache } from "./syncHelpers";
import {
  EVENT_DEBOUNCE_MS, isProjectScopedRoute, safeInvoke,
  type HubSharedRefs, type RefreshOptions,
} from "./types";
import { useHubStream } from "./useHubStream";

interface UseHubSyncParams {
  refs: HubSharedRefs;
  setError: (value: string) => void;
  setProjects: React.Dispatch<React.SetStateAction<Project[]>>;
  onResetFeedback: () => void;
  onRevokeSession: () => void;
}

export function shouldRefreshInboxAfterOverview(
  options: RefreshOptions | undefined,
  flags: { permissionChanged: boolean; streamChanged: boolean; hasInbox: boolean },
): boolean {
  if (options?.skipInbox === true) return false;
  if (options?.skipInbox === false) return true;
  return !options?.silent || Boolean(options?.manual) || flags.permissionChanged || flags.streamChanged || !flags.hasInbox;
}

export function pruneDeletedTasksFromInbox(
  current: ProjectInbox | null,
  deletedTaskIds: ReadonlySet<string>,
): ProjectInbox | null {
  if (!current || deletedTaskIds.size === 0) return current;
  const nextAttentions = (current.task_attentions ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const nextPipelines = (current.running_pipelines ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const nextHumanTests = (current.human_tests ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const removedActions = ((current.task_attentions?.length ?? 0) - nextAttentions.length)
    + ((current.human_tests?.length ?? 0) - nextHumanTests.length);
  if (
    removedActions === 0
    && nextPipelines.length === (current.running_pipelines?.length ?? 0)
  ) {
    return current;
  }
  return {
    ...current,
    task_attentions: nextAttentions,
    running_pipelines: nextPipelines,
    human_tests: nextHumanTests,
    action_required_count: Math.max(0, (current.action_required_count ?? 0) - removedActions),
  };
}

export function useHubSync({
  refs, setError, setProjects, onResetFeedback, onRevokeSession,
}: UseHubSyncParams) {
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [inbox, setInbox] = useState<ProjectInbox | null>(null);
  const [inboxError, setInboxError] = useState("");
  const [connection, setConnection] = useState<Connection>("disconnected");
  const [projectAccessDenied, setProjectAccessDenied] = useState(false);
  const [projectAccessError, setProjectAccessError] = useState("");
  const [events, setEvents] = useState<SyncEvent[]>([]);
  const [domainRevs, setDomainRevs] = useState<DomainRevs>(INITIAL_DOMAIN_REVS);
  const [deletedObjects, setDeletedObjects] = useState<Record<string, ReadonlySet<string>>>({});
  const [deletedObjectVersions, setDeletedObjectVersions] = useState<Record<string, Record<string, number>>>({});
  const [scopeEpoch, setScopeEpoch] = useState(0);
  const [previewRevision, setPreviewRevision] = useState(0);

  refs.overviewRef.current = overview;
  refs.inboxRef.current = inbox;

  const overviewFlightsRef = useRef(
    new Map<string, { trailingRevision?: number; trailingManual?: boolean; trailingForceResub?: boolean; trailingNeedInbox?: boolean }>(),
  );
  const inboxFlightsRef = useRef(new Map<string, { trailingRevision?: number }>());
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const lastPermissionRecheckAtRef = useRef(0);
  const pendingEffectsRef = useRef<PendingEventEffects>(createEmptyEffects());
  const pendingBatchCursorRef = useRef(0);
  const refreshRef = useRef<(id?: string, generation?: string | null, options?: RefreshOptions) => Promise<void>>(async () => {});
  const rebuildPermissionRef = useRef<(id?: string, generation?: string | null) => Promise<void>>(async () => {});
  const unsubscribeStreamRef = useRef<(subscriptionId?: string | null) => void>(() => {});
  const clearReconnectRef = useRef<() => void>(() => {});
  const resetReconnectRef = useRef<() => void>(() => {});

  const matches = (generation: string, expected: number) =>
    refs.activeGenRef.current === generation && refs.epochRef.current === expected;

  const syncClock = (capturedAt: string, sentAt: number) => {
    const capturedMs = Date.parse(capturedAt);
    if (!Number.isFinite(capturedMs)) throw new HubError("api_schema_not_supported");
    refs.hubTimeOriginRef.current = capturedMs - (sentAt + performance.now()) / 2;
  };

  const closePreviews = useCallback(() => {
    ++refs.previewEpochRef.current;
    safeInvoke("preview_close_all");
    setPreviewRevision(refs.previewEpochRef.current);
  }, [refs.previewEpochRef]);

  const clearProjectCache = useCallback((options?: { keepFeedback?: boolean }) => {
    ++refs.revisionRef.current;
    ++refs.scopeEpochRef.current;
    setScopeEpoch(refs.scopeEpochRef.current);
    invalidateQueryCache(refs.activeGenRef.current ?? undefined);
    clearReconnectRef.current();
    clearTimeout(flushTimerRef.current);
    resetReconnectRef.current();
    pendingEffectsRef.current = createEmptyEffects();
    pendingBatchCursorRef.current = 0;
    refs.lastOverviewCursorRef.current = 0;
    refs.lastInboxCursorRef.current = 0;
    const prevSubId = refs.scopeRef.current?.subscriptionId ?? null;
    refs.scopeRef.current = null;
    refs.hubTimeOriginRef.current = null;
    unsubscribeStreamRef.current(prevSubId);
    safeInvoke("hub_unsubscribe_agent_session", { subscriptionId: null });
    safeInvoke("hub_unsubscribe_service_logs", { subscriptionId: null });
    safeInvoke("deployed_app_close_all");
    closePreviews();
    setOverview(null); setInbox(null); setInboxError(""); setEvents([]);
    setDeletedObjects({}); setDeletedObjectVersions({}); setDomainRevs(INITIAL_DOMAIN_REVS);
    if (!options?.keepFeedback) onResetFeedback();
  }, [closePreviews, onResetFeedback, refs]);

  const recordDeleted = useCallback((entries: Array<{ kind: string; id: string; version: number }>) => {
    if (entries.length === 0) return;
    const deletedTaskIds = new Set<string>();
    for (const entry of entries) {
      if (entry.kind === "task") deletedTaskIds.add(entry.id);
    }
    setDeletedObjects(prev => {
      const next = { ...prev };
      for (const entry of entries) {
        const copy = new Set(next[entry.kind] ?? []);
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
    if (deletedTaskIds.size > 0) {
      setInbox(prev => pruneDeletedTasksFromInbox(prev, deletedTaskIds));
      for (const taskId of deletedTaskIds) {
        void purgeTaskConvCache(taskId);
      }
    }
  }, []);

  const scheduleEffectsFlush = useCallback((projectId: string, generation: string) => {
    clearTimeout(flushTimerRef.current);
    flushTimerRef.current = setTimeout(() => {
      if (refs.activeGenRef.current !== generation || refs.projectRef.current !== projectId) return;
      const effects = pendingEffectsRef.current;
      const batchCursor = pendingBatchCursorRef.current;
      pendingEffectsRef.current = createEmptyEffects();
      pendingBatchCursorRef.current = 0;

      invalidateEffectsCache(generation, projectId, effects);
      setDomainRevs(prev => applyEffectsToDomainRevs(prev, effects));

      const needOverview = effects.overview && batchCursor > refs.lastOverviewCursorRef.current;
      const needInbox = effects.inbox && batchCursor > refs.lastInboxCursorRef.current;
      if (needOverview) void refreshRef.current(projectId, generation, { silent: true, skipInbox: !needInbox });
      else if (needInbox) void refreshInbox(projectId, generation);
    }, EVENT_DEBOUNCE_MS);
  }, [refs]);

  const stream = useHubStream({
    refs, pendingEffectsRef, pendingBatchCursorRef,
    setConnection, setProjectAccessDenied, setProjectAccessError, setError, setEvents,
    closePreviews, clearProjectCache, recordDeleted, scheduleEffectsFlush,
    refreshRef, rebuildPermissionRef,
  });
  unsubscribeStreamRef.current = stream.unsubscribeStream;
  clearReconnectRef.current = stream.clearReconnect;
  resetReconnectRef.current = stream.resetReconnectAttempts;

  const refreshInbox = async (id = refs.projectRef.current, generation = refs.renderedGenRef.current) => {
    const expected = refs.epochRef.current;
    if (!id || id !== refs.projectRef.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = inboxFlightsRef.current.get(key);
    if (inFlight) { inFlight.trailingRevision = refs.revisionRef.current; return; }
    const flight: { trailingRevision?: number } = {};
    inboxFlightsRef.current.set(key, flight);
    const sequence = refs.revisionRef.current;
    const selected = () => matches(generation, expected) && id === refs.projectRef.current;
    const applies = () => selected() && sequence === refs.revisionRef.current;
    try {
      const sentAt = performance.now();
      const requestCursor = Math.max(
        refs.scopeRef.current?.consumedCursor ?? 0,
        refs.lastOverviewCursorRef.current,
      );
      const route = objectPath(id, "inbox", "").replace(/\/$/, "");
      const next = await read<ProjectInbox>(generation, route, { force: true });
      if (!applies()) return;
      syncClock(next.captured_at, sentAt);
      refs.lastInboxCursorRef.current = Math.max(
        refs.lastInboxCursorRef.current,
        requestCursor,
      );
      setInbox(next);
      setInboxError("");
    } catch (reason) {
      if (!applies()) return;
      if (reason instanceof HubError && reason.status === 401) { onRevokeSession(); return; }
      if (reason instanceof HubError && reason.status === 403) { void rebuildProjectAfterPermissionChange(id, generation); return; }
      setInboxError(codeOf(reason));
    } finally {
      inboxFlightsRef.current.delete(key);
      if (flight.trailingRevision === refs.revisionRef.current && selected()) void refreshInbox(id, generation);
    }
  };

  const refresh = async (
    id = refs.projectRef.current,
    generation = refs.renderedGenRef.current,
    options?: RefreshOptions,
  ) => {
    const expected = refs.epochRef.current;
    if (!id || id !== refs.projectRef.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = overviewFlightsRef.current.get(key);
    if (inFlight) {
      inFlight.trailingRevision = refs.revisionRef.current;
      if (options?.manual) inFlight.trailingManual = true;
      if (options?.forceResubscribe) inFlight.trailingForceResub = true;
      if (!options?.skipInbox) inFlight.trailingNeedInbox = true;
      return;
    }
    const flight: { trailingRevision?: number; trailingManual?: boolean; trailingForceResub?: boolean; trailingNeedInbox?: boolean } = {};
    overviewFlightsRef.current.set(key, flight);
    const sequence = refs.revisionRef.current;
    const selected = () => matches(generation, expected) && id === refs.projectRef.current;
    const applies = () => selected() && sequence === refs.revisionRef.current;

    stream.clearReconnect();
    if (!options?.silent && !refs.scopeRef.current?.live && !refs.overviewRef.current) setConnection("syncing");

    try {
      const sentAt = performance.now();
      const route = objectPath(id, "overview", "").replace(/\/$/, "");
      const next = await read<ProjectOverview>(generation, route, { force: true });
      if (!applies()) return;
      if ((next.schema_revision && next.schema_revision !== "overview-r1") || next.project.project_id !== id) {
        clearProjectCache();
        setConnection("incompatible");
        return;
      }

      const previousScope = refs.scopeRef.current;
      const previousOverview = refs.overviewRef.current;
      const permissionChanged = Boolean(previousScope && next.permission_revision !== previousScope.permissionRevision);
      const streamChanged = Boolean(previousScope && next.stream_id !== previousScope.streamId);

      if (permissionChanged) {
        stream.unsubscribeStream(previousScope?.subscriptionId ?? null);
        refs.scopeRef.current = null;
        ++refs.scopeEpochRef.current;
        setScopeEpoch(refs.scopeEpochRef.current);
        setInbox(null); setInboxError(""); setEvents([]);
        setDeletedObjects({}); setDeletedObjectVersions({});
      } else if (streamChanged || options?.forceResubscribe) {
        stream.unsubscribeStream(previousScope?.subscriptionId ?? null);
        refs.scopeRef.current = null;
      }

      syncClock(next.captured_at, sentAt);
      stream.resetReconnectAttempts();
      setProjectAccessDenied(false);
      setProjectAccessError("");

      const value = (refs.scopeRef.current ??= {
        projectId: id, streamId: next.stream_id, permissionRevision: next.permission_revision,
        consumedCursor: next.cursor, subscriptionId: "", live: false, runVersions: new Map(),
      });
      if (next.cursor > value.consumedCursor) value.consumedCursor = next.cursor;
      refs.lastOverviewCursorRef.current = Math.max(refs.lastOverviewCursorRef.current, next.cursor);

      const nextEnvs = next.environments ?? [];
      const changedBindings = previousOverview && previousOverview.project.project_id === id
        ? diffChangedBindings(previousOverview.environments ?? [], nextEnvs)
        : [];

      setOverview(next);
      setError("");
      setProjects(previous => previous.map(item => item.project_id === next.project.project_id ? next.project : item));

      if (options?.manual || permissionChanged || streamChanged || options?.forceResubscribe) {
        setDomainRevs(prev => bumpAllDomainRevs(prev, nextEnvs.map(env => env.binding_id)));
      } else if (changedBindings.length > 0) {
        setDomainRevs(prev => {
          const environmentById = { ...prev.environmentById };
          for (const bid of changedBindings) environmentById[bid] = (environmentById[bid] ?? 0) + 1;
          return { ...prev, environments: prev.environments + 1, environmentById };
        });
      }

      const needInbox = shouldRefreshInboxAfterOverview(options, {
        permissionChanged,
        streamChanged,
        hasInbox: Boolean(refs.inboxRef.current),
      });
      if (needInbox) void refreshInbox(id, generation);
      if (value.live) setConnection("live");
      if (!value.subscriptionId) stream.subscribe(value, generation);
    } catch (reason) {
      if (!applies()) return;
      if (reason instanceof HubError && reason.status === 401) { onRevokeSession(); return; }
      if (reason instanceof HubError && reason.status === 403) {
        void purgeProjectConvCache(id);
        clearProjectCache({ keepFeedback: true });
        setProjectAccessDenied(true);
        setProjectAccessError("当前账号无权查看该项目");
        setError("");
        setConnection("forbidden");
        return;
      }
      const code = codeOf(reason);
      setError(code);
      if (code === "api_schema_not_supported") { clearProjectCache(); setConnection("incompatible"); return; }
      stream.scheduleReconnect(generation, "overview");
    } finally {
      overviewFlightsRef.current.delete(key);
      if (flight.trailingRevision === refs.revisionRef.current && selected()) {
        void refresh(id, generation, {
          manual: flight.trailingManual,
          forceResubscribe: flight.trailingForceResub,
          silent: !flight.trailingManual && !flight.trailingForceResub,
          skipInbox: !flight.trailingNeedInbox,
        });
      }
    }
  };
  refreshRef.current = refresh;

  const rebuildProjectAfterPermissionChange = async (
    id = refs.projectRef.current,
    generation = refs.activeGenRef.current,
  ) => {
    const expected = refs.epochRef.current;
    if (!id || !generation || !matches(generation, expected) || refs.projectRef.current !== id) return;
    void purgeProjectConvCache(id);
    clearProjectCache({ keepFeedback: true });
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setConnection("syncing");
    await refresh(id, generation, { forceResubscribe: true });
  };
  rebuildPermissionRef.current = rebuildProjectAfterPermissionChange;

  const handleAuthError = (reason: unknown, route?: string): boolean => {
    if (!(reason instanceof HubError)) return false;
    if (reason.status === 401) { onRevokeSession(); return true; }
    if (reason.status === 403) {
      const id = refs.projectRef.current;
      const generation = refs.activeGenRef.current;
      if (reason.code === "access_revoked" || reason.code === "authorization_changed") {
        if (id && generation) void rebuildProjectAfterPermissionChange(id, generation);
        return true;
      }
      if (id && generation && (!route || isProjectScopedRoute(route, id))) {
        const currentMs = Date.now();
        if (currentMs - lastPermissionRecheckAtRef.current >= 1500) {
          lastPermissionRecheckAtRef.current = currentMs;
          void refresh(id, generation, { silent: true, skipInbox: true });
        }
        return true;
      }
    }
    return false;
  };

  useEffect(() => () => { clearTimeout(flushTimerRef.current); }, []);

  return {
    overview, inbox, inboxError, connection, setConnection,
    projectAccessDenied, setProjectAccessDenied, projectAccessError, setProjectAccessError,
    events, domainRevs, setDomainRevs, deletedObjects, deletedObjectVersions, scopeEpoch, previewRevision,
    unsubscribeStream: stream.unsubscribeStream, closePreviews, clearProjectCache, recordDeleted,
    refresh, refreshInbox, rebuildProjectAfterPermissionChange, handleAuthError,
  };
}
