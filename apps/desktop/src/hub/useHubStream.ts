import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef } from "react";
import { codeOf } from "../api";
import { collectEventEffects, type PendingEventEffects } from "../lib/syncDomains";
import type { Connection, SyncEvent, SyncNotice } from "../types";
import { purgeProjectConvCache } from "./convCache";
import { isValidSyncBatch, processBatchEvents } from "./syncHelpers";
import {
  EMPTY_ENVIRONMENTS, EVENT_LIMIT, isBatchData, noticeCode,
  RECONNECT_DELAYS_MS, safeInvoke, type HubSharedRefs, type RefreshOptions, type SyncScope,
} from "./types";

interface UseHubStreamParams {
  refs: HubSharedRefs;
  pendingEffectsRef: React.MutableRefObject<PendingEventEffects>;
  pendingBatchCursorRef: React.MutableRefObject<number>;
  setConnection: React.Dispatch<React.SetStateAction<Connection>>;
  setProjectAccessDenied: (value: boolean) => void;
  setProjectAccessError: (value: string) => void;
  setError: (value: string) => void;
  setEvents: React.Dispatch<React.SetStateAction<SyncEvent[]>>;
  closePreviews: () => void;
  clearProjectCache: (options?: { keepFeedback?: boolean }) => void;
  recordDeleted: (entries: Array<{ kind: string; id: string; version: number }>) => void;
  scheduleEffectsFlush: (projectId: string, generation: string) => void;
  refreshRef: React.MutableRefObject<(id?: string, generation?: string | null, options?: RefreshOptions) => Promise<void>>;
  rebuildPermissionRef: React.MutableRefObject<(id?: string, generation?: string | null) => Promise<void>>;
}

export function useHubStream({
  refs, pendingEffectsRef, pendingBatchCursorRef,
  setConnection, setProjectAccessDenied, setProjectAccessError, setError, setEvents,
  closePreviews, clearProjectCache, recordDeleted, scheduleEffectsFlush,
  refreshRef, rebuildPermissionRef,
}: UseHubStreamParams) {
  const subscriptionsRef = useRef<Promise<void>>(Promise.resolve());
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const reconnectAttemptRef = useRef(0);
  const receiverRef = useRef<(notice: SyncNotice) => void>(() => {});

  const matches = (generation: string, expected: number) =>
    refs.activeGenRef.current === generation && refs.epochRef.current === expected;

  const unsubscribeStream = useCallback((subscriptionId?: string | null) => {
    safeInvoke("hub_unsubscribe", { subscriptionId: subscriptionId ?? null });
  }, []);

  const clearReconnect = useCallback(() => {
    clearTimeout(reconnectTimerRef.current);
  }, []);

  const resetReconnectAttempts = useCallback(() => {
    reconnectAttemptRef.current = 0;
  }, []);

  const scheduleReconnect = useCallback((generation: string, mode: "resubscribe" | "overview") => {
    const expected = refs.epochRef.current;
    const id = refs.projectRef.current;
    if (!id || !matches(generation, expected)) return;
    setConnection("offline");
    clearTimeout(reconnectTimerRef.current);
    const delay = RECONNECT_DELAYS_MS[Math.min(reconnectAttemptRef.current, RECONNECT_DELAYS_MS.length - 1)];
    reconnectAttemptRef.current += 1;
    reconnectTimerRef.current = setTimeout(() => {
      if (!matches(generation, expected) || refs.projectRef.current !== id) return;
      const currentScope = refs.scopeRef.current;
      if (mode === "resubscribe" && currentScope && currentScope.projectId === id) {
        subscribe(currentScope, generation);
      } else {
        void refreshRef.current(id, generation);
      }
    }, delay);
  }, [refs, setConnection, refreshRef]);

  const subscribe = useCallback((value: SyncScope, generation: string) => {
    subscriptionsRef.current = subscriptionsRef.current.then(async () => {
      if (refs.scopeRef.current !== value || value.subscriptionId) return;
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
        if (refs.scopeRef.current !== value || value.subscriptionId !== id) return;
        value.subscriptionId = "";
        value.live = false;
        setError(codeOf(reason));
        scheduleReconnect(generation, "resubscribe");
      });
    });
  }, [refs, scheduleReconnect, setError]);

  receiverRef.current = notice => {
    const value = refs.scopeRef.current;
    const generation = refs.activeGenRef.current;
    if (!value || notice.subscription_id !== value.subscriptionId || !generation) return;

    if (notice.kind === "batch") {
      const rawBatch = isBatchData(notice.data) ? notice.data : null;
      if (!isValidSyncBatch(rawBatch, value)) {
        unsubscribeStream(value.subscriptionId);
        refs.scopeRef.current = null;
        void refreshRef.current(value.projectId, generation, { forceResubscribe: true });
        return;
      }
      const { recent, deletedBatch, shouldClosePreviews } = processBatchEvents(rawBatch, value);
      if (shouldClosePreviews) closePreviews();
      if (deletedBatch.length > 0) recordDeleted(deletedBatch);
      if (recent.length > 0) {
        setEvents(previous => [...[...recent].reverse(), ...previous].slice(0, EVENT_LIMIT));
        collectEventEffects(pendingEffectsRef.current, rawBatch.events, refs.overviewRef.current?.environments ?? EMPTY_ENVIRONMENTS);
        pendingBatchCursorRef.current = Math.max(pendingBatchCursorRef.current, rawBatch.cursor);
        scheduleEffectsFlush(value.projectId, generation);
      }
      value.consumedCursor = rawBatch.cursor;
      value.live = true;
      reconnectAttemptRef.current = 0;
      setConnection("live");
      return;
    }

    if (notice.kind === "access_revoked") {
      void rebuildPermissionRef.current(value.projectId, generation);
      return;
    }
    if (notice.kind === "incompatible") {
      clearProjectCache();
      setConnection("incompatible");
      return;
    }
    if (notice.kind === "reset") {
      if (noticeCode(notice.data) === "authorization_changed") {
        void rebuildPermissionRef.current(value.projectId, generation);
      } else {
        unsubscribeStream(value.subscriptionId);
        refs.scopeRef.current = null;
        void refreshRef.current(value.projectId, generation, { forceResubscribe: true });
      }
      return;
    }
    if (notice.kind === "not_found") {
      void purgeProjectConvCache(value.projectId);
      clearProjectCache({ keepFeedback: true });
      setProjectAccessDenied(true);
      setProjectAccessError("找不到该项目或当前账号无权查看");
      setConnection("forbidden");
      return;
    }

    value.subscriptionId = "";
    if (notice.kind === "end") subscribe(value, generation);
    else { value.live = false; scheduleReconnect(generation, "resubscribe"); }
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
    };
  }, [setError]);

  return { subscribe, scheduleReconnect, unsubscribeStream, clearReconnect, resetReconnectAttempts };
}
