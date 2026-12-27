import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { HubError, sessionChanged } from "../../api";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  NotificationOverviewView,
  ProbeEntryView,
  ProbeOverviewView,
  ProbeSettings,
  ProbeTrial,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  deriveTrialStatus,
  submitProbeTrialRequest,
  type ProbeTrialFeedback,
  type ProbeTrialStatus,
} from "./probeTrialClient";
import { extractBindingId } from "./probeUtils";

export type { ProbeTrialFeedback, ProbeTrialStatus };

const TRIAL_POLL_INTERVAL_MS = 2000;
const TRIAL_POLL_MAX_ROUNDS = 15;

export function useEnvironmentProbes({
  hub,
  route,
  bindingId,
  reload,
  services = [],
}: {
  hub: Hub;
  route: string;
  bindingId?: string;
  reload: number;
  services?: string[];
}) {
  const [createOpen, setCreateOpen] = useState(false);
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [trialBySlot, setTrialBySlot] = useState<Record<string, ProbeTrialFeedback>>({});
  const [busySlots, setBusySlots] = useState<Record<string, string>>({});
  const [cardErrors, setCardErrors] = useState<Record<string, unknown>>({});

  const pollRoundsRef = useRef<Record<string, number>>({});
  const effectiveBindingId = bindingId || extractBindingId(route);
  const envRev = effectiveBindingId
    ? ((hub.domainRevs.environmentById[effectiveBindingId] ?? 0) + hub.domainRevs.environments)
    : hub.domainRevs.environments;
  const incidentRev = hub.domainRevs.incidents;
  const notificationRoute = route.replace(/\/probes$/, "/notification-policy");

  const probesQuery = useScopedQuery<ProbeOverviewView>({
    hub,
    route,
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${route}`,
    deps: [envRev, incidentRev, reload],
  });

  const notificationsQuery = useScopedQuery<NotificationOverviewView>({
    hub,
    route: notificationRoute,
    enabled: Boolean(notificationRoute),
    resetKey: `${hub.generation ?? ""}\0${notificationRoute}`,
    deps: [envRev, incidentRev, reload],
  });

  const data = probesQuery.data ?? null;
  const notificationsData = notificationsQuery.data ?? null;

  const serviceOptions = useMemo(
    () => Array.from(new Set([
      ...services,
      ...(data?.entries
        .map(e => e.policy?.settings.service ?? e.trial?.settings.service)
        .filter((s): s is string => Boolean(s)) ?? []),
    ])),
    [services, data?.entries],
  );

  const reloadAll = useCallback(() => {
    probesQuery.reload();
    notificationsQuery.reload();
  }, [probesQuery.reload, notificationsQuery.reload]);

  useEffect(() => {
    const entries = data?.entries;
    if (!entries || entries.length === 0) return;
    setTrialBySlot(prev => {
      let changed = false;
      const next = { ...prev };
      for (const [slotKey, fb] of Object.entries(prev)) {
        if (!fb.trial || fb.status !== "awaiting_result") continue;
        const matched = entries.find(e => e.probe_key === fb.trial?.probe_key)?.trial;
        if (!matched || matched.trial_id !== fb.trial.trial_id) continue;
        const nextStatus = deriveTrialStatus(matched);
        if (nextStatus !== fb.status || matched.result !== fb.trial.result || matched.expired !== fb.trial.expired) {
          next[slotKey] = { ...fb, status: nextStatus, trial: matched };
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [data?.entries]);

  const hasAwaitingTrial = useMemo(
    () => Object.values(trialBySlot).some(fb => fb.status === "awaiting_result"),
    [trialBySlot],
  );

  useEffect(() => {
    if (!hasAwaitingTrial) {
      pollRoundsRef.current = {};
      return;
    }
    const timer = window.setTimeout(() => {
      const activeKeys = Object.entries(trialBySlot)
        .filter(([, fb]) => fb.status === "awaiting_result")
        .map(([k]) => k);
      let shouldPoll = false;
      for (const key of activeKeys) {
        const count = (pollRoundsRef.current[key] ?? 0) + 1;
        pollRoundsRef.current[key] = count;
        if (count <= TRIAL_POLL_MAX_ROUNDS) shouldPoll = true;
      }
      if (shouldPoll) probesQuery.reload();
    }, TRIAL_POLL_INTERVAL_MS);
    return () => window.clearTimeout(timer);
  }, [hasAwaitingTrial, trialBySlot, probesQuery.reload]);

  const setSlotBusy = (slot: string, kind: string | null) => {
    setBusySlots(prev => {
      if (!kind) {
        const next = { ...prev };
        delete next[slot];
        return next;
      }
      return { ...prev, [slot]: kind };
    });
  };

  const clearTrialFeedback = useCallback((slotKey: string) => {
    setTrialBySlot(prev => {
      if (!(slotKey in prev)) return prev;
      const next = { ...prev };
      delete next[slotKey];
      return next;
    });
  }, []);

  const runProbeTrial = useCallback(async (
    slotKey: string,
    payload: ProbeSettings,
  ): Promise<{ ok: boolean; trial?: ProbeTrial; error?: unknown }> => {
    if (!hub.generation) {
      const err = new HubError("session_changed");
      setTrialBySlot(prev => ({ ...prev, [slotKey]: { status: "error", trial: null, error: err, unsaved: true } }));
      return { ok: false, error: err };
    }
    if (!hub.writable) {
      const err = new Error(hub.whyCannot() ?? "需保持实时连接状态才能试跑");
      setTrialBySlot(prev => ({ ...prev, [slotKey]: { status: "error", trial: null, error: err, unsaved: true } }));
      return { ok: false, error: err };
    }

    pollRoundsRef.current[slotKey] = 0;
    setSlotBusy(slotKey, "trial");
    setCardErrors(prev => {
      const next = { ...prev };
      delete next[slotKey];
      return next;
    });
    setTrialBySlot(prev => ({
      ...prev,
      [slotKey]: { status: "running", trial: prev[slotKey]?.trial ?? null, error: null, unsaved: true },
    }));

    try {
      const trial = await submitProbeTrialRequest(hub.generation, route, payload);
      setTrialBySlot(prev => ({
        ...prev,
        [slotKey]: { status: deriveTrialStatus(trial), trial, error: null, unsaved: true },
      }));
      probesQuery.reload();
      return { ok: true, trial };
    } catch (reason) {
      if (!sessionChanged(reason)) {
        setTrialBySlot(prev => ({
          ...prev,
          [slotKey]: { status: "error", trial: null, error: reason, unsaved: true },
        }));
      }
      return { ok: false, error: reason };
    } finally {
      setSlotBusy(slotKey, null);
    }
  }, [hub, route, probesQuery.reload]);

  const saveProbePolicy = useCallback(async (
    slotKey: string,
    payload: ProbeSettings,
  ): Promise<{ ok: boolean; error?: unknown }> => {
    const lockKey = `env:${effectiveBindingId || "unknown"}:probe:${payload.probe_key}:save`;
    setSlotBusy(slotKey, "save");
    try {
      const outcome = await hub.command(
        route,
        payload as unknown as Record<string, unknown>,
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        setTrialBySlot(prev => (prev[slotKey] ? { ...prev, [slotKey]: { ...prev[slotKey], unsaved: false } } : prev));
        reloadAll();
        return { ok: true };
      }
      return { ok: false, error: outcome.receipt?.result ?? outcome.error ?? "保存探针配置失败" };
    } finally {
      setSlotBusy(slotKey, null);
    }
  }, [effectiveBindingId, hub, route, reloadAll]);

  const toggleProbeEnabled = useCallback(async (entry: ProbeEntryView) => {
    if (!entry.policy) return;
    const slotKey = entry.probe_key;
    const lockKey = `env:${effectiveBindingId || "unknown"}:probe:${entry.probe_key}:toggle`;
    setSlotBusy(slotKey, "toggle");
    setCardErrors(prev => {
      const next = { ...prev };
      delete next[slotKey];
      return next;
    });
    try {
      const nextSettings: ProbeSettings = { ...entry.policy.settings, enabled: !entry.policy.settings.enabled };
      const outcome = await hub.command(
        route,
        nextSettings as unknown as Record<string, unknown>,
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) reloadAll();
      else setCardErrors(prev => ({ ...prev, [slotKey]: outcome.receipt?.result ?? outcome.error }));
    } finally {
      setSlotBusy(slotKey, null);
    }
  }, [effectiveBindingId, hub, route, reloadAll]);

  const deleteProbe = useCallback(async (probeKey: string): Promise<{ ok: boolean; error?: unknown }> => {
    const lockKey = `env:${effectiveBindingId || "unknown"}:probe:${probeKey}:delete`;
    setSlotBusy(probeKey, "delete");
    try {
      const outcome = await hub.command(
        `${route}/${encodeURIComponent(probeKey)}/delete`,
        {},
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        if (editingKey === probeKey) setEditingKey(null);
        clearTrialFeedback(probeKey);
        reloadAll();
        return { ok: true };
      }
      return { ok: false, error: outcome.receipt?.result ?? outcome.error ?? "删除探针失败" };
    } finally {
      setSlotBusy(probeKey, null);
    }
  }, [effectiveBindingId, hub, route, editingKey, clearTrialFeedback, reloadAll]);

  return {
    effectiveBindingId,
    notificationRoute,
    probesQuery,
    notificationsQuery,
    data,
    notificationsData,
    serviceOptions,
    createOpen,
    setCreateOpen,
    editingKey,
    setEditingKey,
    trialBySlot,
    busySlots,
    cardErrors,
    clearTrialFeedback,
    runProbeTrial,
    saveProbePolicy,
    toggleProbeEnabled,
    deleteProbe,
    reloadAll,
  };
}
