import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../api";
import { formatDuration, formatLocalTime } from "../lib/format";
import { useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import {
  explainCode,
  INCIDENT_REMEDIATION_STATUS_LABELS,
  INCIDENT_RESPONSE_KIND_LABELS,
  INCIDENT_RESPONSE_ORIGIN_LABELS,
  INCIDENT_SOURCE_LABELS,
  NOTIFICATION_ATTEMPT_KIND_LABELS,
  NOTIFICATION_ATTEMPT_OUTCOME_LABELS,
  NOTIFICATION_CHANGE_LABELS,
  NOTIFICATION_ESCALATION_LABELS,
  NOTIFICATION_RECONCILIATION_LABELS,
  NOTIFICATION_SUPPRESSION_LABELS,
  PROBE_GAP_REASON_LABELS,
  PROBE_SOURCE_LABELS,
} from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/ops-settings.css";
import type {
  EnvironmentView,
  IncidentDetailView,
  IncidentLiveSourceView,
  IncidentRemediationStateView,
  IncidentRepairListView,
  IncidentResponseItemView,
  IncidentView,
  NotificationChannelListView,
  NotificationDeliveryView,
  NotificationManualResolution,
  PendingCommand,
  ProbeEntryView,
  RestartListView,
  TriggerSampleRefView,
} from "../types";
import type { Hub } from "../useHub";
import { DriftSummary } from "./DriftSummary";
import { resultText, settingsText } from "./EnvironmentProbes";
import { IconAlert, IconChevronDown } from "./Icons";
import { IncidentEvidenceWindow } from "./IncidentEvidenceWindow";
import { IncidentInvestigation, type Investigation } from "./IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "./IncidentRepair";
import { IncidentResources } from "./IncidentResources";
import { IncidentRestarts } from "./IncidentRestarts";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const notificationDeliveries: Record<NotificationDeliveryView["status"], string> = {
  pending: "待发送",
  unknown: "送达情况未知",
  delivered: "已送达",
  failed: "发送失败",
  suppressed: "已停发",
};

const triggerSampleKindLabels: Record<TriggerSampleRefView["kind"], string> = {
  probe: "健康探针样本",
  container: "容器状态观测",
  drift: "版本核对记录",
};

const versionStatusLabels: Record<IncidentLiveSourceView["version_status"], string> = {
  confirmed: "已确认单一版本",
  mixed: "混合版本",
  unverified: "来源待核实",
  not_deployed: "尚未部署",
};

const serviceOriginStatusLabels: Record<string, string> = {
  confirmed: "已确认",
  drifted: "计划外变动",
  unverified: "未核对",
  missing: "未运行",
};

export interface IncidentListData {
  items: IncidentView[];
  can_manage?: boolean;
  can_respond: boolean;
  can_request: boolean;
  can_approve: boolean;
  channels_configured?: boolean;
  webhook_configured?: boolean;
}

type IncidentTab = "diagnosis" | "evidence" | "probes" | "resources";

type IncidentActionBody =
  | { action: "claim" | "close" }
  | { action: "acknowledge"; notification_id?: string }
  | {
    action: "reconcile_notification";
    notification_id: string;
    resolution: NotificationManualResolution;
    note?: string;
  };

function pickDefaultServices(services: string[], affected?: string[]): string[] {
  const fromAffected = (affected ?? []).filter(s => services.includes(s));
  if (fromAffected.length > 0) return fromAffected;
  return services.slice(0, 1);
}

function summarizeProbes(probes: ProbeEntryView[], hasBusinessProbes: boolean): {
  label: string;
  tone: "ok" | "warn" | "danger" | "neutral";
} {
  if (!hasBusinessProbes && probes.length === 0) return { label: "无业务探针", tone: "warn" };
  if (probes.length === 0) return { label: "探针：暂无", tone: "neutral" };
  let ok = 0;
  let abnormal = 0;
  let pending = 0;
  for (const probe of probes) {
    if (!probe.available || !probe.policy || !probe.latest) {
      pending += 1;
    } else if (probe.coverage === "stale" || !probe.latest.result.passed) {
      abnormal += 1;
    } else {
      ok += 1;
    }
  }
  const parts: string[] = [];
  if (ok > 0) parts.push(`${ok} 正常`);
  if (abnormal > 0) parts.push(`${abnormal} 异常`);
  if (pending > 0) parts.push(`${pending} 待定`);
  const tone = abnormal > 0 ? "danger" : ok > 0 && pending > 0 ? "warn" : ok > 0 ? "ok" : "neutral";
  return { label: `探针：${parts.join(" / ")}`, tone };
}

function probeStatusLine(probe: ProbeEntryView): { text: string; tone: "passed" | "failed" | "stale" | "pending" } {
  if (!probe.available) return { text: "入口不可用", tone: "pending" };
  if (!probe.policy) return { text: "未配置策略", tone: "pending" };
  if (!probe.latest) return { text: "等待首次探测", tone: "pending" };
  if (probe.coverage === "stale") return { text: "结果已过期", tone: "stale" };
  return {
    text: resultText(probe.latest.result),
    tone: probe.latest.result.passed ? "passed" : "failed",
  };
}

function formatStopReason(reason: string): string {
  const explained = explainCode(reason);
  return explained.hint ? `${explained.title}（${explained.hint}）` : explained.title;
}

export function IncidentDetailPane({
  hub,
  nav,
  list,
  onSelect,
  onRefresh,
  route,
  reload,
}: {
  hub: Hub;
  nav: AppNavigation;
  list: IncidentListData;
  onSelect: (id: string) => void;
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
  const channelsQuery = useIncidentQuery<NotificationChannelListView>(
    hub,
    channelsRoute,
    reload,
    Boolean(channelsRoute),
  );

  const [tab, setTab] = useState<IncidentTab>("diagnosis");
  const [probesOpen, setProbesOpen] = useState(false);
  const [restartOpen, setRestartOpen] = useState(false);
  const [selectedServices, setSelectedServices] = useState<string[]>([]);
  const [repairOpen, setRepairOpen] = useState(false);
  const [repairTargetServices, setRepairTargetServices] = useState<string[]>([]);
  const [criteria, setCriteria] = useState("");
  const [reconcileNotes, setReconcileNotes] = useState<Record<string, string>>({});

  const respondAction = useCommandAction(hub);
  const restartAction = useCommandAction(hub);
  const repairAction = useCommandAction(hub);

  const { data, error, refreshError, reload: reloadDetail } = detail;

  const channelNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const ch of channelsQuery.data?.items ?? []) {
      map.set(ch.channel_id, ch.name);
    }
    return map;
  }, [channelsQuery.data]);

  const repairTaskIds = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    const add = (id?: string | null) => {
      if (id && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    };
    for (const item of progress.data?.items ?? []) add(item.repair_task_id);
    for (const item of repairs.data?.items ?? []) add(item.task_id);
    add(progress.data?.repair_task_id);
    return out;
  }, [progress.data, repairs.data]);

  useEffect(() => {
    if (!restartOpen || !data) return;
    setSelectedServices(pickDefaultServices(data.services, data.incident.affected_services));
  }, [restartOpen, data?.incident.incident_id]);

  useEffect(() => {
    if (!repairOpen || !data) return;
    const isMixed = data.current_runtime?.version_status === "mixed";
    if (isMixed) {
      const runtimeServices = (data.current_runtime?.services ?? []).map(s => s.service);
      const affected = (data.incident.affected_services ?? []).filter(s => runtimeServices.includes(s));
      setRepairTargetServices(affected);
    } else {
      setRepairTargetServices([]);
    }
  }, [repairOpen, data?.incident.incident_id]);

  if (error && !data) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice
            code={error}
            prefix="读取故障详情失败"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>
                重试
              </button>
            )}
          />
        </div>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="ch-detail-pane">
        <EmptyState title="正在读取故障与诊断信息…" />
      </div>
    );
  }

  const { incident, recovery, notifications, services } = data;
  const scope = { incident, hub, nav, route, reload };
  const incidentId = incident.incident_id;
  const isOpen = incident.status === "investigating" || incident.status === "observing";
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const incidentLiveSource = data.incident_live_source ?? incident.live_source ?? null;
  const currentRuntime = data.current_runtime ?? null;
  const responses = data.responses ?? [];
  const remediation = data.remediation ?? null;

  const isMixedRuntime = currentRuntime?.version_status === "mixed";
  const releaseId = incidentLiveSource?.confirmed_release_id
    ?? currentRuntime?.confirmed_release_id
    ?? data.confirmed_release_id
    ?? incident.confirmed_release_id
    ?? inv?.report.release_id
    ?? null;
  const releaseMissing = Boolean(
    !releaseId
    && !isMixedRuntime
    && !data.confirmed_operation_id
    && !incident.confirmed_operation_id
    && !data.deployment_id,
  );
  const suggested = inv?.agent_requested_action ?? inv?.report.recommendation;

  const envRef = hub.environments.find(o => o.binding_id === incident.binding_id);
  const environmentRevision = envDetailQuery.data?.environment_revision
    ?? currentRuntime?.environment_revision
    ?? envRef?.revision
    ?? 0;
  const incidentDeliveryId = data.delivery_id ?? incident.delivery_id ?? null;
  const repairDeliveryIds = data.repair_delivery_ids ?? [];

  const restartServices = (() => {
    const rtServices = envDetailQuery.data?.runtime?.services;
    if (rtServices && Object.keys(rtServices).length > 0) {
      const longRunning = Object.values(rtServices)
        .filter(s => s.state !== "completed" && s.state !== "missing")
        .map(s => s.service);
      if (longRunning.length > 0) return longRunning;
    }
    return services;
  })();

  const claimLockKey = `incident:${incidentId}:claim`;
  const closeLockKey = `incident:${incidentId}:close`;
  const ackIncidentLockKey = `incident:${incidentId}:ack-incident`;
  const quickRestartLockKey = `incident:${incidentId}:quick-restart`;
  const quickRepairLockKey = `incident:${incidentId}:quick-repair`;

  const claiming = respondAction.isRunning(claimLockKey);
  const closing = respondAction.isRunning(closeLockKey);
  const ackingIncident = respondAction.isRunning(ackIncidentLockKey);
  const restarting = restartAction.isRunning(quickRestartLockKey);
  const startingRepair = repairAction.isRunning(quickRepairLockKey);

  const claimDisabledReason = list.can_respond ? hub.whyCannot(undefined, claimLockKey) : "没有故障处理权限";
  const closeDisabledReason = list.can_respond ? hub.whyCannot(undefined, closeLockKey) : "没有故障处理权限";
  const ackIncidentDisabledReason = list.can_respond ? hub.whyCannot(undefined, ackIncidentLockKey) : "没有故障处理权限";

  const hasPendingRestart = Boolean(
    restarts.data?.items.some(item => ["pending", "approved", "issued", "unknown"].includes(item.status)),
  );
  const canApproveMaintenance = (restarts.data?.can_approve ?? hub.can("maintenance.approve"))
    && hub.can("maintenance.approve", quickRestartLockKey);
  const canRequestMaintenance = !canApproveMaintenance
    && (restarts.data?.can_request ?? hub.can("maintenance.request"))
    && hub.can("maintenance.request", quickRestartLockKey);
  const canQuickApproveRestart = canApproveMaintenance;
  const canRequestOnlyRestart = canRequestMaintenance;
  const liveMutationBlocked = envDetailQuery.data?.runtime?.can_mutate_from_live_source === false;
  const canAnyRestart = incident.status === "investigating"
    && !liveMutationBlocked
    && !hasPendingRestart
    && restartServices.length > 0
    && (canQuickApproveRestart || canRequestOnlyRestart);
  const restartDisabledReason = incident.status === "observing"
    ? "服务已进入恢复观察期，暂无需重启"
    : incident.status !== "investigating"
      ? "只有排查中的故障可重启服务"
      : liveMutationBlocked
        ? "节点现场观测尚未核清，请等待重新采集后再重启"
        : hasPendingRestart
          ? "已有重启申请待处理，请先核对原操作"
          : restartServices.length === 0
            ? "当前环境暂无可重启的常驻服务"
            : (!canQuickApproveRestart && !canRequestOnlyRestart)
              ? (hub.whyCannot("maintenance.approve", quickRestartLockKey)
                ?? hub.whyCannot("maintenance.request", quickRestartLockKey)
                ?? "当前账号没有环境维护申请或审批权限")
              : undefined;

  const existingRepairCount = repairTaskIds.length;
  const canQuickStartRepair = Boolean(list.can_respond && list.can_request)
    && hub.can("incident.respond", quickRepairLockKey)
    && hub.can("incident.request", quickRepairLockKey)
    && hub.can("task.command", quickRepairLockKey)
    && hub.can("project.manage", quickRepairLockKey)
    && hub.can("fact.archive", quickRepairLockKey);
  const canManualRepair = !canQuickStartRepair
    && Boolean(list.can_request)
    && hub.can("incident.request", quickRepairLockKey);
  const canAnyRepair = isOpen && !releaseMissing && (canQuickStartRepair || canManualRepair);
  const repairDisabledReason = !isOpen
    ? "只有未关闭的故障可发起修复"
    : releaseMissing
      ? "未关联线上版本"
      : !list.can_request
        ? "当前账号没有创建修复任务的权限"
        : hub.whyCannot("incident.request", quickRepairLockKey);

  const pendingNotificationsCount = notifications.filter(
    n => n.status === "unknown"
      || ((n.change === "opened" || n.change === "escalated") && n.status === "delivered" && !n.acknowledged_at),
  ).length;

  const probeSummary = summarizeProbes(data.probes, hasBusinessProbes);

  const findPending = (conflict: PendingCommand | null): PendingCommand | null => (
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null
  );

  const respondPending = findPending(respondAction.pendingConflict);
  const restartPending = findPending(restartAction.pendingConflict);
  const repairPending = findPending(repairAction.pendingConflict);

  const refreshAllIncidentData = () => {
    reloadDetail();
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

  const renderPendingButton = (
    target: PendingCommand | null,
    actionHook: ReturnType<typeof useCommandAction>,
    onOk?: () => void,
  ) => {
    if (!target) return undefined;
    const busy = hub.isBusy(`retry:${target.idempotency_key}`);
    return (
      <ActionButton
        type="button"
        size="sm"
        disabled={busy}
        onClick={() => { void retryPending(target, actionHook, onOk); }}
      >
        {busy ? "核对中…" : "核对结果"}
      </ActionButton>
    );
  };

  const respond = async (body: IncidentActionBody) => {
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
      refreshAllIncidentData();
    }
  };

  const submitRestartModal = async () => {
    if (selectedServices.length === 0 || restarting || !envRestartsBaseRoute) return;
    const endpoint = canQuickApproveRestart
      ? `${envRestartsBaseRoute}/quick-approve`
      : envRestartsBaseRoute;
    const outcome = await restartAction.run(
      endpoint,
      {
        expected_environment_revision: environmentRevision,
        services: selectedServices,
        incident_id: incidentId,
      },
      "POST",
      { lockKey: quickRestartLockKey },
    );
    if (outcome.ok) {
      setRestartOpen(false);
      refreshAllIncidentData();
    }
  };

  const quickStartRepair = async () => {
    if (startingRepair || (isMixedRuntime && repairTargetServices.length === 0)) return;
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    if (repairTargetServices.length > 0) body.target_services = repairTargetServices;
    const outcome = await repairAction.run(
      `${route}/repair/quick-start`,
      body,
      "POST",
      { lockKey: quickRepairLockKey },
    );
    if (outcome.ok) {
      setRepairOpen(false);
      setCriteria("");
      setRepairTargetServices([]);
      refreshAllIncidentData();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    }
  };

  const scrollToSection = (sectionId: "incident-restarts" | "incident-repair" | "incident-investigation") => {
    setTab("diagnosis");
    requestAnimationFrame(() => {
      document.getElementById(sectionId)?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  };

  const handleInvestigationJump = (target: "restarts" | "rollback" | "repair" | "evidence" | "probes") => {
    if (target === "evidence") {
      setTab("evidence");
      return;
    }
    if (target === "probes") {
      setTab("probes");
      return;
    }
    if (target === "rollback") {
      nav.openDeploy(incident.binding_id, "environments");
      return;
    }
    scrollToSection(target === "restarts" ? "incident-restarts" : "incident-repair");
  };

  const toggleRestartService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const toggleRepairService = (name: string) => {
    setRepairTargetServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const defaultRestartServices = pickDefaultServices(services, incident.affected_services);
  const restartDirty = restartOpen && (
    selectedServices.length !== defaultRestartServices.length
    || selectedServices.some(s => !defaultRestartServices.includes(s))
  );
  const repairDirty = repairOpen && (criteria.trim() !== "" || repairTargetServices.length > 0);

  const nextIncident = list.items.find(item => item.previous_id === incident.incident_id);
  const ownerDisplay = incident.owner_display_name ?? incident.owner_id ?? "未认领";
  const ackedByDisplay = incident.acknowledged_by_display_name ?? incident.acknowledged_by;

  return (
    <article className="ch-detail-pane" aria-label="故障详情与处置">
      <div className="ch-detail-header">
        {/* 第 1 行：严重级别 + 标题 + 统一快捷操作 */}
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span className={`ch-sev-badge ${incident.severity}`}>
                {incident.severity === "critical" ? "严重" : "告警"}
              </span>
              <span>{incident.impact}</span>
            </h2>
          </div>

          <div className="ch-btn-group">
            {isOpen && (
              <>
                <ActionButton
                  size="sm"
                  variant={canAnyRestart && suggested === "request_restart" ? "danger" : "default"}
                  disabled={!canAnyRestart || restarting}
                  disabledReason={restartDisabledReason}
                  onClick={() => {
                    restartAction.clearError();
                    setRestartOpen(true);
                  }}
                >
                  {restarting ? "提交中…" : canQuickApproveRestart ? "批准重启服务" : "申请重启服务"}
                </ActionButton>
                {suggested === "request_rollback" && (
                  <ActionButton
                    size="sm"
                    variant="primary"
                    onClick={() => nav.openDeploy(incident.binding_id, "environments")}
                  >
                    前往回滚
                  </ActionButton>
                )}
                <ActionButton
                  size="sm"
                  variant={suggested === "request_repair" ? "primary" : "default"}
                  disabled={!canAnyRepair || startingRepair}
                  disabledReason={repairDisabledReason}
                  onClick={() => {
                    if (canQuickStartRepair) {
                      repairAction.clearError();
                      setRepairOpen(true);
                    } else {
                      scrollToSection("incident-repair");
                    }
                  }}
                >
                  {startingRepair
                    ? "启动中…"
                    : canQuickStartRepair
                      ? (existingRepairCount > 0 ? "发起补充修复" : "发起修复")
                      : (existingRepairCount > 0 ? "创建补充修复" : "创建修复任务")}
                </ActionButton>
              </>
            )}
            {isOpen && !incident.owner_id && (
              <ActionButton
                size="sm"
                disabled={!!claimDisabledReason || claiming}
                disabledReason={claimDisabledReason}
                onClick={() => { void respond({ action: "claim" }); }}
              >
                {claiming ? "认领中…" : "认领"}
              </ActionButton>
            )}
            {incident.status === "resolved" && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!!closeDisabledReason || recovery.length > 0 || closing}
                disabledReason={closeDisabledReason ?? "还没满足持续恢复条件"}
                onClick={() => { void respond({ action: "close" }); }}
              >
                {closing ? "关闭中…" : "关闭故障"}
              </ActionButton>
            )}
            <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id)}>
              查看环境
            </ActionButton>
          </div>
        </div>

        {/* 第 2 行：核心元信息 + 恢复摘要 + 单行可展开探针胶囊 */}
        <div className="ch-incident-subbar">
          <div className="ch-incident-meta">
            <span>环境 <strong>{incident.environment_id}</strong></span>
            <span>·</span>
            <StatusBadge value={incident.status} domain="incident" />
            <span>·</span>
            <span>{INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source}</span>
            {incident.affected_services && incident.affected_services.length > 0 && (
              <>
                <span>·</span>
                <span className="ch-mono">{incident.affected_services.join("、")}</span>
              </>
            )}
            <span>·</span>
            <span>处理人 <strong title={incident.owner_id ?? undefined}>{ownerDisplay}</strong></span>
            <span>·</span>
            <TimeText value={incident.opened_at} relativeOnly />
            {incident.acknowledged_at && (
              <>
                <span>·</span>
                <span className="ch-code-tag" title={`由 ${ackedByDisplay ?? "成员"} 确认`}>已确认告警</span>
              </>
            )}
            {releaseId && (
              <>
                <span>·</span>
                <IdChip value={releaseId} label="版本" onClick={() => nav.openRelease(releaseId)} />
              </>
            )}
            {incidentDeliveryId && (
              <>
                <span>·</span>
                <IdChip value={incidentDeliveryId} label="交付" onClick={() => nav.openDelivery(incidentDeliveryId)} />
              </>
            )}
            {repairDeliveryIds.map((rdId, idx) => (
              <span key={rdId} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                <span>·</span>
                <IdChip
                  value={rdId}
                  label={repairDeliveryIds.length > 1 ? `修复交付 #${idx + 1}` : "修复交付"}
                  onClick={() => nav.openDelivery(rdId)}
                />
              </span>
            ))}
          </div>

          <div className="ch-incident-pills">
            {incident.status !== "closed" && (
              !hasBusinessProbes
                ? <StatusBadge value="warn" label="无业务探针" />
                : recovery.length === 0
                  ? <StatusBadge value="resolved" domain="incident" label="已满足持续恢复" />
                  : <StatusBadge value="investigating" domain="incident" label={`待满足 ${recovery.length} 项恢复条件`} />
            )}
            {repairTaskIds.length > 0 && (
              <button
                type="button"
                className="ch-id-chip-jump"
                style={{ fontSize: 12 }}
                onClick={() => nav.openTask(repairTaskIds[0])}
              >
                {repairTaskIds.length > 1 ? `查看修复任务（${repairTaskIds.length}）` : "查看修复任务"}
              </button>
            )}
            <button
              type="button"
              className={`ch-probe-capsule ${probeSummary.tone}`}
              aria-expanded={probesOpen}
              onClick={() => setProbesOpen(v => !v)}
              title="点击展开或收起各探针明细"
            >
              <span>{probeSummary.label}</span>
              <IconChevronDown
                size={12}
                style={{ transform: probesOpen ? "rotate(180deg)" : undefined, transition: "transform 140ms ease" }}
              />
            </button>
          </div>
        </div>

        {probesOpen && (
          <div className="ch-probe-drawer">
            {data.probes.length === 0 ? (
              <span className="ch-muted" style={{ fontSize: 12 }}>当前环境暂无已配置的业务探针。</span>
            ) : (
              data.probes.map(probe => {
                const st = probeStatusLine(probe);
                return (
                  <div className="ch-probe-item" key={probe.probe_key}>
                    <div className="ch-probe-item-head">
                      <strong className="ch-mono">{probe.probe_key}</strong>
                      <StatusBadge
                        value={st.tone}
                        label={st.tone === "passed" ? "正常" : st.tone === "failed" ? "异常" : st.tone === "stale" ? "过期" : "待定"}
                      />
                    </div>
                    <span className="ch-muted">{PROBE_SOURCE_LABELS[probe.source] ?? probe.source}</span>
                    <span>{st.text}</span>
                    {probe.gap_reason && (
                      <span className="ch-muted">
                        漏采：{PROBE_GAP_REASON_LABELS[probe.gap_reason] ?? probe.gap_reason}
                      </span>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* 4 Tab 导航 */}
        <div className="ch-tabs" role="tablist" aria-label="故障排查视图">
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "diagnosis"}
            onClick={() => setTab("diagnosis")}
          >
            <span>诊断与处置</span>
            {(inv?.run_state === "running" || inv?.run_state === "queued") && <span className="ch-live-dot active" />}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "evidence"}
            onClick={() => setTab("evidence")}
          >
            <span>日志与指标</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "probes"}
            onClick={() => setTab("probes")}
          >
            <span>通知与探测</span>
            {pendingNotificationsCount > 0 && <span className="ch-tab-badge warn">{pendingNotificationsCount}</span>}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "resources"}
            onClick={() => setTab("resources")}
          >
            <span>关联与预算</span>
          </button>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="刷新故障详情失败"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>
                重试
              </button>
            )}
          />
        )}
        {respondAction.error && (
          <ErrorNotice
            code={respondAction.error}
            prefix="故障操作失败"
            action={renderPendingButton(respondPending, respondAction)}
          />
        )}

        {tab === "diagnosis" && (
          <div className="ch-form-stack">
            {!hasBusinessProbes && (
              <Callout
                tone="warn"
                title="当前环境未配置业务探针"
                action={(
                  <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id, "environments")}>
                    前往配置探针
                  </ActionButton>
                )}
              >
                {data.recovery_note || "环境没有启用的业务健康探针，系统无法自动确认业务已经恢复。请人工确认服务状态或为环境补配健康探针。"}
              </Callout>
            )}

            {hasBusinessProbes && data.recovery_note && (
              <Callout tone="warn" title="恢复观察说明">
                {data.recovery_note}
              </Callout>
            )}

            {incident.status !== "closed" && recovery.length > 0 && (
              <Callout tone="warn" title="待满足的恢复条件">
                {recovery.map(line => <div key={line}>{line}</div>)}
              </Callout>
            )}

            {remediation && <RemediationCard remediation={remediation} nav={nav} />}

            <ResponseTimelineCard
              responses={responses}
              nav={nav}
              onJumpInvestigation={() => scrollToSection("incident-investigation")}
              onJumpRestarts={() => scrollToSection("incident-restarts")}
            />

            {progress.error && !progress.data && (
              <ErrorNotice
                code={progress.error}
                prefix="查询修复进度失败"
                action={(
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => setProgressReload(n => n + 1)}
                  >
                    重试
                  </button>
                )}
              />
            )}
            {progress.refreshError && (
              <ErrorNotice
                tone="warn"
                code={progress.refreshError}
                prefix="刷新修复进度失败"
                action={(
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={progress.reload}
                  >
                    重试
                  </button>
                )}
              />
            )}
            {progress.data && <RepairProgress nav={nav} progress={progress.data} />}

            <IncidentInvestigation
              {...scope}
              canRequest={list.can_request}
              progress={progress.data}
              investigation={investigation}
              restarts={restarts}
              onInvestigationStarted={() => {
                reloadDetail();
                onRefresh();
              }}
              onReview={handleInvestigationJump}
            />

            <IncidentRestarts
              hub={hub}
              nav={nav}
              incident={incident}
              environmentRevision={environmentRevision}
              envDetail={envDetailQuery.data ?? null}
              reload={reload}
              services={restartServices}
              restartsQuery={restarts}
              onChanged={refreshAllIncidentData}
            />

            <IncidentRepair
              {...scope}
              canRequest={list.can_request}
              canQuickStart={canQuickStartRepair}
              releaseMissing={releaseMissing}
              availableServices={services}
              currentRuntime={currentRuntime}
              repairsQuery={repairs}
              onChanged={refreshAllIncidentData}
            />
          </div>
        )}

        {tab === "evidence" && <IncidentEvidenceWindow {...scope} services={services} />}

        {tab === "probes" && (
          <div className="ch-form-stack">
            {/* OPS-03: 拆开展示人工确认状态与业务恢复状态 */}
            <div className="ch-diag-grid">
              <section className="ch-card ch-form-stack">
                <div className="ch-section-head">
                  <h3 className="ch-section-title">人工确认状态</h3>
                  <StatusBadge
                    value={incident.acknowledged_at ? "passed" : "pending"}
                    label={incident.acknowledged_at ? "已确认告警" : "待确认"}
                  />
                </div>
                {incident.acknowledged_at ? (
                  <div className="ch-form-stack" style={{ gap: 4 }}>
                    <div>
                      <strong title={incident.acknowledged_by ?? undefined}>{ackedByDisplay ?? "已确认"}</strong>
                      {" "}于 <TimeText value={incident.acknowledged_at} /> 确认已收到告警。
                    </div>
                    <span className="ch-muted" style={{ fontSize: 12 }}>
                      已停止后续告警升级与重发；确认告警不会改变业务恢复状态。
                    </span>
                  </div>
                ) : (
                  <div className="ch-form-stack" style={{ gap: 8 }}>
                    <span className="ch-muted" style={{ fontSize: 12 }}>
                      点击下方按钮记录人工确认，会停止继续升级与重复提醒，但不改变业务恢复状态。
                    </span>
                    <div className="ch-btn-group">
                      <ActionButton
                        size="sm"
                        variant="primary"
                        disabled={!!ackIncidentDisabledReason || ackingIncident}
                        disabledReason={ackIncidentDisabledReason}
                        onClick={() => { void respond({ action: "acknowledge" }); }}
                      >
                        {ackingIncident ? "确认中…" : "确认已收到告警"}
                      </ActionButton>
                    </div>
                  </div>
                )}
              </section>

              <section className="ch-card ch-form-stack">
                <div className="ch-section-head">
                  <h3 className="ch-section-title">业务恢复状态</h3>
                  <StatusBadge value={incident.status} domain="incident" />
                </div>
                {incident.resolved_at ? (
                  <div>
                    业务已于 <TimeText value={incident.resolved_at} /> 确认恢复。
                    {incident.closed_at && <>（已于 <TimeText value={incident.closed_at} /> 关闭）</>}
                  </div>
                ) : !hasBusinessProbes ? (
                  <div className="ch-muted" style={{ fontSize: 12 }}>
                    {data.recovery_note || "当前环境未配置业务探针，无法自动确认业务恢复。"}
                  </div>
                ) : recovery.length > 0 ? (
                  <div className="ch-form-stack" style={{ gap: 4, fontSize: 12 }}>
                    {data.recovery_note && <div>{data.recovery_note}</div>}
                    {recovery.map(line => <div key={line}>• {line}</div>)}
                  </div>
                ) : (
                  <div className="ch-muted" style={{ fontSize: 12 }}>
                    {data.recovery_note || "当前等待恢复观察窗口结果。"}
                  </div>
                )}
              </section>
            </div>

            <section className="ch-card ch-form-stack">
              <div className="ch-section-head">
                <h3 className="ch-section-title">通知投递记录（{notifications.length}）</h3>
                <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id, "environments")}>
                  管理通知渠道
                </ActionButton>
              </div>
              {!notifications.length ? (
                <span className="ch-muted">暂无通知记录</span>
              ) : (
                <div className="ch-form-stack">
                  {notifications.map(item => (
                    <NotificationRowCard
                      key={item.notification_id}
                      item={item}
                      channelName={
                        item.channel_name
                        ?? (item.channel_id ? (channelNameMap.get(item.channel_id) ?? item.channel_id) : "默认渠道")
                      }
                      incidentId={incidentId}
                      canRespond={list.can_respond}
                      hub={hub}
                      respondAction={respondAction}
                      noteValue={reconcileNotes[item.notification_id] ?? ""}
                      onNoteChange={value => setReconcileNotes(prev => ({ ...prev, [item.notification_id]: value }))}
                      onAcknowledge={() => { void respond({ action: "acknowledge", notification_id: item.notification_id }); }}
                      onReconcile={(resolution, note) => {
                        void respond({
                          action: "reconcile_notification",
                          notification_id: item.notification_id,
                          resolution,
                          ...(note.trim() ? { note: note.trim() } : {}),
                        });
                      }}
                    />
                  ))}
                </div>
              )}
            </section>

            {data.drift && (
              <DriftSummary drift={data.drift} title={incident.source === "drift" ? "发现故障时的版本核对" : undefined} />
            )}

            <section className="ch-card">
              <h3 className="ch-section-title">
                探测时间线
                {data.policy && (
                  <>
                    {" · "}
                    <span className="ch-mono">{data.policy.probe_key}</span>
                    {" · "}
                    {PROBE_SOURCE_LABELS[data.policy.settings.source] ?? data.policy.settings.source}
                    {" · 策略 r"}
                    {data.policy.revision}
                  </>
                )}
              </h3>
              {data.policy ? (
                <div>
                  <strong>{settingsText(data.policy.settings)}</strong>
                  <div className="ch-muted">
                    每 {formatDuration(data.policy.settings.interval_seconds)}一次 · 连续失败 {data.policy.settings.failure_threshold} 次告警 ·
                    恢复观察 {formatDuration(data.policy.settings.recovery_seconds)} · 最多显示最近 40 次
                  </div>
                </div>
              ) : (
                <p className="ch-muted" style={{ margin: 0 }}>本次故障由容器状态或版本漂移触发，未绑定单个探测策略。</p>
              )}
              {!data.samples.length ? (
                <span className="ch-muted">暂无探测记录</span>
              ) : (
                <div className="ch-table-wrap">
                  <table className="ch-table">
                    <thead><tr><th>序号</th><th>观测时间</th><th>探测结果</th><th>漏采 / 采样说明</th></tr></thead>
                    <tbody>
                      {data.samples.map(sample => {
                        const timeTooltip = [
                          `观测时间：${formatLocalTime(sample.observed_at)}`,
                          sample.scheduled_at ? `计划采样时间：${formatLocalTime(sample.scheduled_at)}` : null,
                          `Hub 收到时间：${formatLocalTime(sample.received_at)}`,
                          `原始时间：${sample.observed_at}`,
                        ].filter(Boolean).join("\n");
                        return (
                          <tr key={`${sample.policy_id}:${sample.sequence}`}>
                            <td>#{sample.sequence}</td>
                            <td title={timeTooltip}>{formatLocalTime(sample.observed_at)}</td>
                            <td><StatusBadge value={sample.result.passed ? "passed" : "failed"} /> {resultText(sample.result)}</td>
                            <td style={{ fontSize: 12 }}>
                              {sample.gap_reason
                                ? (PROBE_GAP_REASON_LABELS[sample.gap_reason] ?? sample.gap_reason)
                                : sample.gap_before
                                  ? "此前存在采样缺口"
                                  : "—"}
                              {sample.sampler_error && (
                                <div className="ch-muted ch-mono">{sample.sampler_error}</div>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        )}

        {tab === "resources" && (
          <div className="ch-form-stack">
            <section className="ch-card">
              <h3 className="ch-section-title">事故基本信息</h3>
              <KeyValueGrid items={[
                { label: "处理人", value: <span title={incident.owner_id ?? undefined}>{ownerDisplay}</span> },
                { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
                { label: "故障来源", value: INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source },
                { label: "受影响服务", value: incident.affected_services?.length ? incident.affected_services.join("、") : "未指定" },
                { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
                { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
                ...(incident.last_observed_at ? [{ label: "最后观测时间", value: <TimeText value={incident.last_observed_at} /> }] : []),
                ...(incident.acknowledged_at ? [{
                  label: "人工确认",
                  value: (
                    <span title={incident.acknowledged_by ?? undefined}>
                      {ackedByDisplay ?? "已确认"} · <TimeText value={incident.acknowledged_at} />
                    </span>
                  ),
                }] : []),
                ...(incident.resolved_at ? [{ label: "业务恢复", value: <TimeText value={incident.resolved_at} /> }] : []),
                ...(incident.closed_at ? [{ label: "关闭故障", value: <TimeText value={incident.closed_at} /> }] : []),
                ...(incident.previous_id ? [{
                  label: "关联前次事故 / 复发自",
                  value: <IdChip value={incident.previous_id} onClick={() => onSelect(incident.previous_id!)} />,
                }] : []),
                ...(nextIncident ? [{
                  label: "后续复发事故",
                  value: <IdChip value={nextIncident.incident_id} onClick={() => onSelect(nextIncident.incident_id)} />,
                }] : []),
              ]} />
            </section>

            {/* OPS-02: 建单时固化的线上来源与触发样本 vs 环境当前实际运行态拆开展示 */}
            <LiveSourceCard
              title="建单时固化的线上来源与触发样本"
              source={incidentLiveSource}
              triggerSample={incident.trigger_sample ?? null}
              emptyText="建单时未记录线上版本快照。"
              nav={nav}
            />

            <LiveSourceCard
              title="环境当前实际运行态"
              source={currentRuntime}
              emptyText="暂未获取到环境当前的运行态快照。"
              nav={nav}
            />

            {progress.refreshError && (
              <ErrorNotice
                tone="warn"
                code={progress.refreshError}
                prefix="刷新关联任务与应急预算失败"
                action={(
                  <button type="button" className="ch-btn ch-btn-sm" onClick={progress.reload}>
                    重试
                  </button>
                )}
              />
            )}
            {progress.error && !progress.data ? (
              <ErrorNotice
                code={progress.error}
                prefix="读取关联任务与应急预算失败"
                action={(
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => setProgressReload(n => n + 1)}
                  >
                    重试
                  </button>
                )}
              />
            ) : progress.data ? (
              <IncidentResources
                hub={hub}
                nav={nav}
                route={route}
                reload={reload}
                incident={incident}
                repairTaskIds={repairTaskIds}
                defaultTaskId={progress.data.repair_task_id}
                canApprove={list.can_approve}
              />
            ) : (
              <p className="ch-muted">正在读取关联任务与应急预算…</p>
            )}
          </div>
        )}
      </div>

      <ModalShell
        open={restartOpen}
        size="sm"
        busy={restarting}
        dirty={restartDirty}
        onClose={() => {
          restartAction.clearError();
          setRestartOpen(false);
        }}
        bodyClassName="ch-form-stack"
        title={
          <>
            <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            <span>{canQuickApproveRestart ? `确认批准重启「${incident.environment_id}」服务？` : `提交「${incident.environment_id}」重启申请？`}</span>
          </>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={restarting} onClick={requestClose}>
              取消
            </button>
            <button
              type="button"
              className={`ch-btn ${canQuickApproveRestart ? "ch-btn-danger" : "ch-btn-primary"}`}
              disabled={restarting || selectedServices.length === 0}
              onClick={() => { void submitRestartModal(); }}
            >
              {restarting
                ? "提交中…"
                : canQuickApproveRestart
                  ? `确认重启（${selectedServices.length} 个服务）`
                  : `提交申请（${selectedServices.length} 个服务）`}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>
          {canQuickApproveRestart
            ? "选择需要按原镜像重启的常驻服务，重启期间对应服务会短暂中断。"
            : "选择需要按原镜像重启的常驻服务；提交后需由具备环境维护审批权限的成员批准执行。"}
        </p>
        <Callout tone="info">
          重启服务成功后不会自动关闭故障，系统会继续等待健康探测连续通过恢复窗口后再确认业务恢复。
        </Callout>
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {restartServices.map(name => (
            <label key={name} className="ch-check" style={{ fontSize: 13 }}>
              <input
                type="checkbox"
                checked={selectedServices.includes(name)}
                disabled={restarting}
                onChange={() => toggleRestartService(name)}
              />
              <span className="ch-mono">{name}</span>
              {incident.affected_services?.includes(name) && <span className="ch-code-tag">受影响</span>}
            </label>
          ))}
        </div>
        {selectedServices.length === 0 && (
          <span className="ch-muted" style={{ fontSize: 12 }}>请至少选择一个要重启的服务。</span>
        )}
        {restartAction.error && (
          <ErrorNotice
            code={restartAction.error}
            prefix={canQuickApproveRestart ? "批准重启失败" : "申请重启失败"}
            action={renderPendingButton(restartPending, restartAction, () => setRestartOpen(false))}
          />
        )}
      </ModalShell>

      <ModalShell
        open={repairOpen}
        size="md"
        busy={startingRepair}
        dirty={repairDirty}
        onClose={() => {
          repairAction.clearError();
          setRepairOpen(false);
          setCriteria("");
          setRepairTargetServices([]);
        }}
        bodyClassName="ch-form-stack"
        title={existingRepairCount > 0
          ? `为「${incident.environment_id}」发起补充修复？`
          : `基于线上版本为「${incident.environment_id}」发起修复？`}
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={startingRepair} onClick={requestClose}>
              取消
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-primary"
              disabled={startingRepair || (isMixedRuntime && repairTargetServices.length === 0)}
              onClick={() => { void quickStartRepair(); }}
            >
              {startingRepair ? "提交中…" : existingRepairCount > 0 ? "发起补充修复" : "发起修复"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>
          将基于当前线上版本创建新的修复任务并开始处理。
        </p>
        {isMixedRuntime && currentRuntime && (
          <div className="ch-field">
            <Callout tone="warn" title="当前环境为混合版本，请先选择同一发布版本的目标服务">
              选定的服务需归属同一发布版本，提交后将按对应版本的源码提交创建维护分支。
            </Callout>
            <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
              {(currentRuntime.services ?? []).map(svc => (
                <label key={svc.service} className="ch-check" style={{ fontSize: 13 }}>
                  <input
                    type="checkbox"
                    checked={repairTargetServices.includes(svc.service)}
                    disabled={startingRepair}
                    onChange={() => toggleRepairService(svc.service)}
                  />
                  <span className="ch-mono">{svc.service}</span>
                  {incident.affected_services?.includes(svc.service) && <span className="ch-code-tag">受影响</span>}
                  {svc.origin_release_id && <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>版本 {svc.origin_release_id}</span>}
                </label>
              ))}
            </div>
            {repairTargetServices.length === 0 && (
              <span className="ch-muted" style={{ fontSize: 12 }}>请至少勾选一个目标服务。</span>
            )}
          </div>
        )}
        <label className="ch-field">
          <span className="ch-field-label">补充验收要求（可选）</span>
          <textarea
            className="ch-textarea"
            rows={3}
            maxLength={2048}
            disabled={startingRepair}
            placeholder="留空则按故障现场和诊断结果自动生成"
            value={criteria}
            onChange={e => setCriteria(e.target.value)}
          />
        </label>
        {repairAction.error && (
          <ErrorNotice
            code={repairAction.error}
            prefix="发起修复失败"
            action={renderPendingButton(repairPending, repairAction, () => {
              setRepairOpen(false);
              setCriteria("");
              setRepairTargetServices([]);
            })}
          />
        )}
      </ModalShell>
    </article>
  );
}

function RemediationCard({
  remediation,
  nav,
}: {
  remediation: IncidentRemediationStateView;
  nav: AppNavigation;
}) {
  const statusLabel = INCIDENT_REMEDIATION_STATUS_LABELS[remediation.status] ?? remediation.status;
  const budgetText = remediation.repair_budget_amount
    ? `已用 ${remediation.repair_budget_spent} / 上限 ${remediation.repair_budget_amount} ${remediation.repair_budget_currency ?? ""}`.trim()
    : `已用 ${remediation.repair_budget_spent}`;

  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">自动处置进度</h3>
        <StatusBadge value={remediation.status} label={statusLabel} />
        <span className="ch-muted" style={{ marginLeft: "auto", fontSize: 12 }}>
          更新于 <TimeText value={remediation.updated_at} />
        </span>
      </div>

      {(remediation.stop_reason || remediation.status === "stopped" || remediation.status === "waiting_human") && (
        <Callout
          tone={remediation.status === "stopped" ? "warn" : "info"}
          title={remediation.status === "stopped" ? "自动处置已停止，请人工接手" : "等待人工处理"}
        >
          {remediation.stop_reason
            ? formatStopReason(remediation.stop_reason)
            : "当前步骤需要有权限的成员确认或手动继续处理。"}
        </Callout>
      )}

      <KeyValueGrid items={[
        {
          label: "动作已用次数",
          value: `调查 ${remediation.investigate_count} · 重启 ${remediation.restart_count} · 回滚 ${remediation.rollback_count} · 修复 ${remediation.repair_count}`,
        },
        {
          label: "自动返工进度",
          value: `${remediation.rework_attempts_used} / ${remediation.rework_attempts_limit} 次`,
        },
        {
          label: "自动修复预算",
          value: budgetText,
        },
        ...(remediation.last_action_kind ? [{
          label: "最近动作",
          value: (
            <>
              {INCIDENT_RESPONSE_KIND_LABELS[remediation.last_action_kind] ?? remediation.last_action_kind}
              {remediation.last_response_id && <> · <IdChip value={remediation.last_response_id} /></>}
            </>
          ),
        }] : []),
        ...(remediation.pending_todo_kind || remediation.pending_target_id ? [{
          label: "当前等待项",
          value: (
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              {remediation.pending_todo_kind && <span>{remediation.pending_todo_kind}</span>}
              {remediation.pending_target_id && (
                <IdChip
                  value={remediation.pending_target_id}
                  onClick={() => {
                    if (remediation.last_action_kind === "repair" || remediation.last_action_kind === "backmerge") {
                      nav.openTask(remediation.pending_target_id!);
                    } else if (remediation.last_action_kind === "rollback") {
                      nav.openPlan(remediation.pending_target_id!);
                    } else {
                      nav.openOperation({ operationId: remediation.pending_target_id!, autoQuery: true });
                    }
                  }}
                />
              )}
            </div>
          ),
        }] : []),
      ]} />
    </section>
  );
}

function ResponseTimelineCard({
  responses,
  nav,
  onJumpInvestigation,
  onJumpRestarts,
}: {
  responses: IncidentResponseItemView[];
  nav: AppNavigation;
  onJumpInvestigation: () => void;
  onJumpRestarts: () => void;
}) {
  const openTarget = (item: IncidentResponseItemView) => {
    if (item.target_kind === "task") {
      nav.openTask(item.target_id);
    } else if (item.target_kind === "deployment_plan") {
      nav.openPlan(item.target_id);
    } else if (item.target_kind === "agent_run") {
      onJumpInvestigation();
    } else if (item.target_kind === "restart_operation") {
      nav.openOperation({ operationId: item.target_id, autoQuery: true });
    } else if (item.target_kind === "restore_operation") {
      nav.openOperation({ operationId: item.target_id, autoQuery: true });
    }
  };

  const targetActionLabel = (item: IncidentResponseItemView): string => {
    if (item.target_kind === "task") return "查看任务";
    if (item.target_kind === "deployment_plan") return "查看部署计划";
    if (item.target_kind === "agent_run") return "定位调查轮次";
    if (item.target_kind === "restart_operation") return "查看重启操作";
    if (item.target_kind === "restore_operation") return "查看恢复操作";
    return "查看详情";
  };

  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">处置时间线（{responses.length}）</h3>
      </div>
      {responses.length === 0 ? (
        <span className="ch-muted" style={{ fontSize: 12 }}>
          暂未记录处置动作，可在下方开展调查、重启服务、前往回滚或创建修复任务。
        </span>
      ) : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>处置类型</th>
                <th>来源与发起人</th>
                <th>时间</th>
                <th>实时状态与详情</th>
                <th>关联对象</th>
              </tr>
            </thead>
            <tbody>
              {responses.map(item => {
                const actorLabel = item.created_by_display_name
                  ?? item.created_by
                  ?? (item.origin === "automatic" ? "系统自动" : "—");
                return (
                  <tr key={item.response_id}>
                    <td>
                      <strong>{INCIDENT_RESPONSE_KIND_LABELS[item.kind] ?? item.kind}</strong>
                      <div className="ch-muted ch-mono" style={{ fontSize: 11 }}>{item.response_id}</div>
                    </td>
                    <td>
                      <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
                      <div style={{ marginTop: 3, fontSize: 12 }} title={item.created_by ?? undefined}>{actorLabel}</div>
                    </td>
                    <td style={{ fontSize: 12 }}>
                      <div><TimeText value={item.created_at} /></div>
                      {item.finished_at && (
                        <div className="ch-muted">结束于 <TimeText value={item.finished_at} /></div>
                      )}
                    </td>
                    <td>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <StatusBadge value={item.live_status} />
                        {item.target_services && item.target_services.length > 0 && (
                          <span className="ch-mono" style={{ fontSize: 12 }}>{item.target_services.join("、")}</span>
                        )}
                      </div>
                      {(item.summary || item.live_detail) && (
                        <div className="ch-muted" style={{ fontSize: 12, marginTop: 3 }}>
                          {item.summary ?? item.live_detail}
                        </div>
                      )}
                    </td>
                    <td>
                      <div className="ch-btn-group">
                        <IdChip value={item.target_id} onClick={() => openTarget(item)} />
                        <ActionButton size="sm" onClick={() => openTarget(item)}>
                          {targetActionLabel(item)}
                        </ActionButton>
                        {item.target_kind === "restart_operation" && (
                          <button type="button" className="ch-btn ch-btn-sm" onClick={onJumpRestarts}>
                            定位重启区
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function NotificationRowCard({
  item,
  channelName,
  incidentId,
  canRespond,
  hub,
  respondAction,
  noteValue,
  onNoteChange,
  onAcknowledge,
  onReconcile,
}: {
  item: NotificationDeliveryView;
  channelName: string;
  incidentId: string;
  canRespond: boolean;
  hub: Hub;
  respondAction: ReturnType<typeof useCommandAction>;
  noteValue: string;
  onNoteChange: (val: string) => void;
  onAcknowledge: () => void;
  onReconcile: (resolution: NotificationManualResolution, note: string) => void;
}) {
  const needsAck = item.change === "opened" || item.change === "escalated";
  const ackLockKey = `incident:${incidentId}:ack:${item.notification_id}`;
  const acking = respondAction.isRunning(ackLockKey);
  const ackDisabledReason = canRespond ? hub.whyCannot(undefined, ackLockKey) : "没有故障处理权限";
  const recipientLabel = item.recipient_display_name ?? item.recipient_id;
  const ackByLabel = item.acknowledged_by_display_name ?? item.acknowledged_by;
  const attemptsLog = item.attempts_log ?? [];

  const isReconcilingAny =
    respondAction.isRunning(`incident:${incidentId}:reconcile:${item.notification_id}:confirmed_delivered`)
    || respondAction.isRunning(`incident:${incidentId}:reconcile:${item.notification_id}:mark_failed`)
    || respondAction.isRunning(`incident:${incidentId}:reconcile:${item.notification_id}:retry_query`);
  const reconcileDisabledReason = canRespond ? hub.whyCannot() : "没有故障处理权限";

  return (
    <div className="ch-card-subtle ch-form-stack">
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <strong>{NOTIFICATION_CHANGE_LABELS[item.change] ?? item.change}</strong>
        <span className="ch-code-tag" title={item.channel_id ?? undefined}>{channelName}</span>
        {item.policy_revision != null && <span className="ch-code-tag">策略 r{item.policy_revision}</span>}
        <StatusBadge value={item.status} label={notificationDeliveries[item.status]} />
        {item.reconciliation_status && item.reconciliation_status !== "none" && (
          <StatusBadge
            value={item.reconciliation_status}
            label={NOTIFICATION_RECONCILIATION_LABELS[item.reconciliation_status] ?? item.reconciliation_status}
          />
        )}
        <span className="ch-muted" style={{ marginLeft: "auto", fontSize: 12 }}>
          <TimeText value={item.created_at} />
        </span>
      </div>

      <KeyValueGrid items={[
        { label: "接收人", value: <span title={item.recipient_id}>{recipientLabel}</span> },
        {
          label: "投递与尝试",
          value: (
            <>
              已尝试 {item.attempts} 次
              {item.last_status_code != null && <> · HTTP {item.last_status_code}</>}
              {item.delivered_at && <> · 送达于 <TimeText value={item.delivered_at} /></>}
            </>
          ),
        },
        ...(item.next_attempt_at ? [{
          label: item.status === "delivered" && !item.acknowledged_at ? "超时升级时间" : "下次重试/回查时间",
          value: <TimeText value={item.next_attempt_at} />,
        }] : []),
        ...(item.suppression_reason ? [{
          label: "静默 / 冷却 / 停发原因",
          value: (
            <>
              {NOTIFICATION_SUPPRESSION_LABELS[item.suppression_reason] ?? item.suppression_reason}
              {item.silence_until && <>（静默至 <TimeText value={item.silence_until} />）</>}
            </>
          ),
        }] : []),
        ...(item.escalation_reason ? [{
          label: "升级原因",
          value: (
            <>
              {NOTIFICATION_ESCALATION_LABELS[item.escalation_reason] ?? item.escalation_reason}
              {item.escalated_from_id && <> · 来自 <IdChip value={item.escalated_from_id} /></>}
            </>
          ),
        }] : []),
        {
          label: "单条确认",
          value: item.acknowledged_at ? (
            <span title={item.acknowledged_by ?? undefined}>
              {ackByLabel} 于 <TimeText value={item.acknowledged_at} /> 确认
            </span>
          ) : !needsAck ? "无需确认" : item.status === "delivered" ? (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!!ackDisabledReason || acking}
              disabledReason={ackDisabledReason}
              onClick={onAcknowledge}
            >
              {acking ? "确认中…" : "确认收到"}
            </ActionButton>
          ) : "尚未送达",
        },
      ]} />

      {item.last_detail && (
        <div className="ch-muted" style={{ fontSize: 12 }}>
          最近说明：{item.last_detail}
        </div>
      )}

      {item.manual_resolved_at && (
        <div className="ch-muted" style={{ fontSize: 12 }}>
          人工核对：{item.manual_resolved_by ?? "成员"} 于 <TimeText value={item.manual_resolved_at} />
          {item.manual_resolution_note && <> · 备注：{item.manual_resolution_note}</>}
        </div>
      )}

      {item.status === "unknown" && (
        <Callout tone="warn" title="投递结果不明，需核对实际送达情况">
          <div className="ch-form-stack" style={{ gap: 8 }}>
            <span style={{ fontSize: 12 }}>
              该通知发送后未收到明确响应，系统不会默认视为已送达。你可以核实目标渠道后确认送达、标为失败（按策略升级），或重新向渠道回查。
            </span>
            <input
              className="ch-input"
              maxLength={512}
              disabled={isReconcilingAny}
              value={noteValue}
              onChange={e => onNoteChange(e.target.value)}
              placeholder="可选：填写核对说明（例如已在飞书群确认收到）"
            />
            <div className="ch-btn-group">
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!!reconcileDisabledReason || isReconcilingAny}
                disabledReason={reconcileDisabledReason}
                onClick={() => onReconcile("confirmed_delivered", noteValue)}
              >
                确认已送达
              </ActionButton>
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!!reconcileDisabledReason || isReconcilingAny}
                disabledReason={reconcileDisabledReason}
                onClick={() => onReconcile("mark_failed", noteValue)}
              >
                标记发送失败
              </ActionButton>
              <ActionButton
                size="sm"
                disabled={!!reconcileDisabledReason || isReconcilingAny}
                disabledReason={reconcileDisabledReason}
                onClick={() => onReconcile("retry_query", noteValue)}
              >
                重新向渠道回查
              </ActionButton>
            </div>
          </div>
        </Callout>
      )}

      {attemptsLog.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>查看逐次投递与核对记录（{attemptsLog.length} 次）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body">
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr>
                    <th>次数</th>
                    <th>类型</th>
                    <th>时间</th>
                    <th>结果</th>
                    <th>状态码与说明</th>
                  </tr>
                </thead>
                <tbody>
                  {attemptsLog.map(att => (
                    <tr key={att.attempt_id}>
                      <td>#{att.attempt_no}</td>
                      <td>{NOTIFICATION_ATTEMPT_KIND_LABELS[att.kind] ?? att.kind}</td>
                      <td style={{ fontSize: 12 }}>
                        <TimeText value={att.started_at} />
                        {att.finished_at && <div className="ch-muted">完成 <TimeText value={att.finished_at} /></div>}
                      </td>
                      <td>
                        <StatusBadge
                          value={att.outcome}
                          label={NOTIFICATION_ATTEMPT_OUTCOME_LABELS[att.outcome] ?? att.outcome}
                        />
                      </td>
                      <td style={{ fontSize: 12 }}>
                        {att.status_code != null && <span className="ch-mono">HTTP {att.status_code} · </span>}
                        <span>{att.detail || "—"}</span>
                        {att.actor_id && <div className="ch-muted">操作人：{att.actor_id}</div>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      )}
    </div>
  );
}

function LiveSourceCard({
  title,
  source,
  triggerSample,
  emptyText,
  nav,
}: {
  title: string;
  source: IncidentLiveSourceView | null | undefined;
  triggerSample?: TriggerSampleRefView | null;
  emptyText: string;
  nav: AppNavigation;
}) {
  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">{title}</h3>
        {source && (
          <StatusBadge
            value={source.version_status}
            label={versionStatusLabels[source.version_status] ?? source.version_status}
          />
        )}
      </div>

      {triggerSample && (
        <div className="ch-card-subtle">
          <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>触发建单样本</div>
          <KeyValueGrid items={[
            { label: "样本类型", value: triggerSampleKindLabels[triggerSample.kind] ?? triggerSample.kind },
            { label: "样本观测时间", value: <TimeText value={triggerSample.observed_at} /> },
            ...(triggerSample.scheduled_at ? [{ label: "计划采样时间", value: <TimeText value={triggerSample.scheduled_at} /> }] : []),
            ...(triggerSample.probe_key ? [{
              label: "触发探针",
              value: (
                <span className="ch-mono">
                  {triggerSample.probe_key}
                  {triggerSample.sequence != null ? ` #${triggerSample.sequence}` : ""}
                </span>
              ),
            }] : []),
            ...(triggerSample.observation_id ? [{ label: "观测编号", value: <IdChip value={triggerSample.observation_id} /> }] : []),
            ...(triggerSample.drift_id ? [{ label: "核对编号", value: <IdChip value={triggerSample.drift_id} /> }] : []),
          ]} />
        </div>
      )}

      {!source ? (
        <span className="ch-muted" style={{ fontSize: 12 }}>{emptyText}</span>
      ) : (
        <>
          {(source.unverified_services?.length ?? 0) > 0 && (
            <Callout tone="warn" title="存在来源未核对的服务">
              以下服务当前无法确认所属发布版本或配置修订：<span className="ch-mono">{(source.unverified_services ?? []).join("、")}</span>
            </Callout>
          )}
          <KeyValueGrid items={[
            ...(source.environment_revision != null ? [{ label: "环境修订", value: `r${source.environment_revision}` }] : []),
            ...(source.observed_at ? [{ label: "观测时间", value: <TimeText value={source.observed_at} /> }] : []),
            ...(source.observation_id ? [{ label: "观测编号", value: <IdChip value={source.observation_id} /> }] : []),
            ...(source.confirmed_release_id ? [{
              label: "确认发布版本",
              value: <IdChip value={source.confirmed_release_id} onClick={() => nav.openRelease(source.confirmed_release_id!)} />,
            }] : []),
            ...(source.confirmed_config_revision_id ? [{
              label: "确认配置修订",
              value: <IdChip value={source.confirmed_config_revision_id} onClick={() => nav.openObject(source.confirmed_config_revision_id!)} />,
            }] : []),
            ...(source.confirmed_plan_id ? [{
              label: "确认部署计划",
              value: <IdChip value={source.confirmed_plan_id} onClick={() => nav.openPlan(source.confirmed_plan_id!)} />,
            }] : []),
            ...(source.confirmed_operation_id ? [{
              label: "确认部署操作",
              value: (
                <IdChip
                  value={source.confirmed_operation_id}
                  onClick={() => nav.openOperation({ kind: "deployment", operationId: source.confirmed_operation_id!, autoQuery: true })}
                />
              ),
            }] : []),
            ...(source.active_operation_id ? [{
              label: "进行中操作",
              value: (
                <IdChip
                  value={source.active_operation_id}
                  onClick={() => nav.openOperation({ kind: "deployment", operationId: source.active_operation_id!, autoQuery: true })}
                />
              ),
            }] : []),
          ]} />
          {(source.services?.length ?? 0) > 0 && (
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr>
                    <th>服务</th>
                    <th>来源状态</th>
                    <th>运行态</th>
                    <th>发布版本</th>
                    <th>配置修订</th>
                    <th>来源部署</th>
                  </tr>
                </thead>
                <tbody>
                  {(source.services ?? []).map(svc => (
                    <tr key={svc.service}>
                      <td className="ch-mono">{svc.service}</td>
                      <td>
                        <StatusBadge
                          value={svc.status}
                          label={serviceOriginStatusLabels[svc.status] ?? svc.status}
                        />
                      </td>
                      <td>{svc.running_state ?? "—"}</td>
                      <td>
                        {svc.origin_release_id
                          ? <IdChip value={svc.origin_release_id} onClick={() => nav.openRelease(svc.origin_release_id!)} />
                          : "—"}
                      </td>
                      <td>
                        {svc.origin_config_revision_id
                          ? <IdChip value={svc.origin_config_revision_id} onClick={() => nav.openObject(svc.origin_config_revision_id!)} />
                          : "—"}
                      </td>
                      <td>
                        {svc.origin_operation_id
                          ? (
                            <IdChip
                              value={svc.origin_operation_id}
                              onClick={() => nav.openOperation({ kind: "deployment", operationId: svc.origin_operation_id!, autoQuery: true })}
                            />
                          )
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </section>
  );
}
