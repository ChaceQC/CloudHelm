import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../../api";
import { useIncidentQuery } from "../../lib/incidents";
import type { AppNavigation } from "../../lib/navigation";
import { useCommandAction } from "../../lib/useCommandAction";
import type {
  EnvironmentView,
  IncidentDetailView,
  IncidentRepairListView,
  IncidentView,
  NotificationChannelListView,
  PendingCommand,
  RestartListView,
} from "../../types";
import type { Hub } from "../../useHub";
import type { Investigation } from "../IncidentInvestigation";
import type { Progress } from "../IncidentRepair";
import {
  pickDefaultServices,
  probeStatusLine,
  summarizeProbes,
  type IncidentActionBody,
  type IncidentTab,
} from "./incidentHelpers";
import { getRelatedIncidents } from "./relatedIncidents";
import { resolveRestartStatus } from "./restartStatus";

export { pickDefaultServices, probeStatusLine, summarizeProbes };
export type { IncidentActionBody, IncidentTab };

export interface IncidentListData {
  items: IncidentView[];
  can_manage?: boolean;
  can_respond: boolean;
  can_request: boolean;
  can_approve: boolean;
  channels_configured?: boolean;
  webhook_configured?: boolean;
}

export function useIncidentDetail({
  hub,
  nav,
  list,
  onRefresh,
  route,
  reload,
}: {
  hub: Hub;
  nav: AppNavigation;
  list: IncidentListData;
  onRefresh: () => void;
  route: string;
  reload: number;
}) {
  const [progressReload, setProgressReload] = useState(0);
  const detail = useIncidentQuery<IncidentDetailView>(hub, route, reload);
  const progress = useIncidentQuery<Progress>(hub, `${route}/repair-progress`, reload + progressReload);
  const investigation = useIncidentQuery<Investigation>(hub, `${route}/investigation`, reload);
  const repairs = useIncidentQuery<IncidentRepairListView>(hub, `${route}/repairs`, reload);
  const { data: inv, reload: reloadInvestigation } = investigation;

  useEffect(() => {
    if (inv?.run_state !== "queued" && inv?.run_state !== "running") return;
    const timer = window.setTimeout(reloadInvestigation, 3000);
    return () => window.clearTimeout(timer);
  }, [inv, reloadInvestigation]);

  const envBaseRoute = detail.data
    ? objectPath(detail.data.incident.project_id, "environments", detail.data.incident.binding_id)
    : "";
  const envRestartsBaseRoute = envBaseRoute ? `${envBaseRoute}/restarts` : "";
  const envRestartsListRoute = detail.data && envRestartsBaseRoute
    ? `${envRestartsBaseRoute}?incident_id=${encodeURIComponent(detail.data.incident.incident_id)}`
    : "";

  const envDetailQuery = useIncidentQuery<EnvironmentView>(hub, envBaseRoute, reload, Boolean(envBaseRoute));
  const restarts = useIncidentQuery<RestartListView>(hub, envRestartsListRoute, reload, Boolean(envRestartsListRoute));
  const channelsRoute = envBaseRoute ? `${envBaseRoute}/notification-channels` : "";
  const channelsQuery = useIncidentQuery<NotificationChannelListView>(hub, channelsRoute, reload, Boolean(channelsRoute));

  const [tab, setTab] = useState<IncidentTab>("diagnosis");
  const [probesOpen, setProbesOpen] = useState(false);
  const [restartOpen, setRestartOpen] = useState(false);
  const [selectedServices, setSelectedServices] = useState<string[]>([]);
  const [repairOpen, setRepairOpen] = useState(false);
  const [repairTargetServices, setRepairTargetServices] = useState<string[]>([]);
  const [criteria, setCriteria] = useState("");
  const [closeOpen, setCloseOpen] = useState(false);
  const [reconcileNotes, setReconcileNotes] = useState<Record<string, string>>({});

  const respondAction = useCommandAction(hub);
  const restartAction = useCommandAction(hub);
  const repairAction = useCommandAction(hub);

  const data = detail.data;

  const channelNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const ch of channelsQuery.data?.items ?? []) map.set(ch.channel_id, ch.name);
    return map;
  }, [channelsQuery.data]);

  const repairTaskIds = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    const add = (id?: string | null) => {
      if (id && !seen.has(id)) { seen.add(id); out.push(id); }
    };
    for (const item of progress.data?.items ?? []) add(item.repair_task_id);
    for (const item of repairs.data?.items ?? []) add(item.task_id);
    add(progress.data?.repair_task_id);
    return out;
  }, [progress.data, repairs.data]);

  const relatedIncidents = useMemo(
    () => (data ? getRelatedIncidents(data.incident, list.items) : []),
    [data?.incident, list.items],
  );

  useEffect(() => {
    if (!restartOpen || !data) return;
    setSelectedServices(pickDefaultServices(data.services, data.incident.affected_services));
  }, [restartOpen, data?.incident.incident_id]);

  useEffect(() => {
    if (!repairOpen || !data) return;
    const isMixed = data.current_runtime?.version_status === "mixed";
    if (isMixed) {
      const runtimeServices = (data.current_runtime?.services ?? []).map(s => s.service);
      setRepairTargetServices((data.incident.affected_services ?? []).filter(s => runtimeServices.includes(s)));
    } else {
      setRepairTargetServices([]);
    }
  }, [repairOpen, data?.incident.incident_id]);

  const findPending = (conflict: PendingCommand | null): PendingCommand | null => (
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null
  );

  const refreshAllIncidentData = () => {
    detail.reload();
    progress.reload();
    repairs.reload();
    restarts.reload();
    envDetailQuery.reload();
    onRefresh();
    void hub.refreshInbox();
  };

  const retryPending = async (
    target: PendingCommand,
    actionHook: ReturnType<typeof useCommandAction>,
    onOk?: () => void,
  ) => {
    const outcome = await hub.retry(target);
    if (outcome.ok) {
      actionHook.clearError();
      refreshAllIncidentData();
      onOk?.();
    } else if (outcome.error) {
      actionHook.setError(outcome.error);
    }
  };

  const incidentId = data?.incident.incident_id ?? "";
  const ackIncidentLockKey = `incident:${incidentId}:ack-incident`;
  const claimLockKey = `incident:${incidentId}:claim`;
  const closeLockKey = `incident:${incidentId}:close`;
  const quickRestartLockKey = `incident:${incidentId}:quick-restart`;
  const quickRepairLockKey = `incident:${incidentId}:quick-repair`;

  const respond = async (body: IncidentActionBody): Promise<boolean> => {
    if (!incidentId) return false;
    const lockKey = body.action === "acknowledge"
      ? (body.notification_id ? `incident:${incidentId}:ack:${body.notification_id}` : ackIncidentLockKey)
      : body.action === "reconcile_notification"
        ? `incident:${incidentId}:reconcile:${body.notification_id}:${body.resolution}`
        : `incident:${incidentId}:${body.action}`;
    const outcome = await respondAction.run(`${route}/actions`, body as unknown as Record<string, unknown>, "POST", {
      lockKey,
      actionKey: lockKey,
    });
    if (outcome.ok) {
      if (body.action === "reconcile_notification") {
        setReconcileNotes(prev => {
          const next = { ...prev };
          delete next[body.notification_id];
          return next;
        });
      }
      if (body.action === "close") setCloseOpen(false);
      refreshAllIncidentData();
      return true;
    }
    return false;
  };

  const envRef = data ? hub.environments.find(o => o.binding_id === data.incident.binding_id) : undefined;
  const currentRuntime = data?.current_runtime ?? null;
  const environmentRevision = envDetailQuery.data?.environment_revision
    ?? currentRuntime?.environment_revision
    ?? envRef?.revision
    ?? 0;

  const restartServices = useMemo(() => {
    if (!data) return [];
    const rtServices = envDetailQuery.data?.runtime?.services;
    if (rtServices && Object.keys(rtServices).length > 0) {
      const longRunning = Object.values(rtServices)
        .filter(s => s.state !== "completed" && s.state !== "missing")
        .map(s => s.service);
      if (longRunning.length > 0) return longRunning;
    }
    return data.services;
  }, [data, envDetailQuery.data?.runtime?.services]);

  const canApproveMaintenance = (restarts.data?.can_approve ?? hub.can("maintenance.approve"))
    && hub.can("maintenance.approve", quickRestartLockKey);
  const canRequestMaintenance = !canApproveMaintenance
    && (restarts.data?.can_request ?? hub.can("maintenance.request"))
    && hub.can("maintenance.request", quickRestartLockKey);

  const hasPendingRestart = Boolean(
    restarts.data?.items.some(item =>
      ["pending", "approved", "issued", "unknown"].includes(resolveRestartStatus(item)),
    ),
  );

  const submitRestartModal = async () => {
    if (selectedServices.length === 0 || restartAction.isRunning(quickRestartLockKey) || !envRestartsBaseRoute) return;
    const endpoint = canApproveMaintenance ? `${envRestartsBaseRoute}/quick-approve` : envRestartsBaseRoute;
    const outcome = await restartAction.run(
      endpoint,
      { expected_environment_revision: environmentRevision, services: selectedServices, incident_id: incidentId },
      "POST",
      { lockKey: quickRestartLockKey },
    );
    if (outcome.ok) { setRestartOpen(false); refreshAllIncidentData(); }
  };

  const isMixedRuntime = currentRuntime?.version_status === "mixed";
  const quickStartRepair = async () => {
    if (repairAction.isRunning(quickRepairLockKey) || (isMixedRuntime && repairTargetServices.length === 0)) return;
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    if (repairTargetServices.length > 0) body.target_services = repairTargetServices;
    const outcome = await repairAction.run(`${route}/repair/quick-start`, body, "POST", { lockKey: quickRepairLockKey });
    if (outcome.ok) {
      setRepairOpen(false);
      setCriteria("");
      setRepairTargetServices([]);
      refreshAllIncidentData();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    }
  };

  return {
    detail, progress, setProgressReload, investigation, repairs, envDetailQuery, restarts,
    channelNameMap, repairTaskIds, relatedIncidents, environmentRevision, restartServices,
    canQuickApproveRestart: canApproveMaintenance, canRequestOnlyRestart: canRequestMaintenance,
    hasPendingRestart, isMixedRuntime,
    tab, setTab, probesOpen, setProbesOpen, restartOpen, setRestartOpen,
    selectedServices, setSelectedServices, repairOpen, setRepairOpen,
    repairTargetServices, setRepairTargetServices, criteria, setCriteria,
    closeOpen, setCloseOpen, reconcileNotes, setReconcileNotes,
    respondAction, restartAction, repairAction,
    locks: { claimLockKey, closeLockKey, ackIncidentLockKey, quickRestartLockKey, quickRepairLockKey },
    pendingCommands: {
      respond: findPending(respondAction.pendingConflict),
      restart: findPending(restartAction.pendingConflict),
      repair: findPending(repairAction.pendingConflict),
    },
    respond, submitRestartModal, quickStartRepair, retryPending, refreshAllIncidentData,
  };
}
