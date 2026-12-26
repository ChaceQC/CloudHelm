import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../api";
import { formatDuration, formatLocalTime } from "../lib/format";
import { type Incident as LegacyIncident, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { INCIDENT_SOURCE_LABELS, PROBE_SOURCE_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/ops-settings.css";
import type {
  EnvironmentView,
  IncidentDetailView,
  IncidentRepairView,
  IncidentView,
  NotificationChannelListView,
  NotificationDeliveryView,
  PendingCommand,
  ProbeEntryView,
  RestartListView,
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

const actionErrors: Record<string, string> = {
  incident_claim_conflict: "故障已被认领或已关闭，请刷新后查看。",
  incident_recovery_incomplete: "环境还没达到持续恢复条件，请刷新后再试。",
  notification_not_delivered: "通知尚未送达或无需确认，请刷新后查看。",
};

const notificationChanges: Record<NotificationDeliveryView["change"], string> = {
  opened: "新故障",
  escalated: "升级通知",
  resolved: "已恢复",
  closed: "已关闭",
};

const notificationDeliveries: Record<NotificationDeliveryView["status"], string> = {
  pending: "待发送",
  unknown: "送达情况未知",
  delivered: "已送达",
  failed: "发送失败",
  suppressed: "已停止发送",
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

function pickDefaultServices(services: string[], affected?: string[]): string[] {
  const fromAffected = (affected ?? []).filter(s => services.includes(s));
  if (fromAffected.length > 0) return fromAffected;
  return services.slice(0, 1);
}

function summarizeProbes(probes: ProbeEntryView[]): {
  label: string;
  tone: "ok" | "warn" | "danger" | "neutral";
} {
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

function toLegacyIncident(incident: IncidentView): LegacyIncident {
  const source: LegacyIncident["source"] =
    incident.source === "external_http" || incident.source === "drift"
      ? incident.source
      : "internal_http";
  return {
    incident_id: incident.incident_id,
    project_id: incident.project_id,
    binding_id: incident.binding_id,
    environment_id: incident.environment_id,
    previous_id: incident.previous_id,
    source,
    severity: incident.severity,
    status: incident.status,
    impact: incident.impact,
    owner_id: incident.owner_id,
    owner_display_name: incident.owner_display_name,
    first_failed_at: incident.first_failed_at,
    opened_at: incident.opened_at,
    resolved_at: incident.resolved_at,
    closed_at: incident.closed_at,
    revision: incident.revision,
  };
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
  const repair = useIncidentQuery<IncidentRepairView | null>(hub, `${route}/repair`, reload);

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
  const [criteria, setCriteria] = useState("");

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

  useEffect(() => {
    if (!restartOpen || !data) return;
    setSelectedServices(pickDefaultServices(data.services, data.incident.affected_services));
  }, [restartOpen, data?.incident.incident_id]);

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
  const confirmedPlanId = data.confirmed_plan_id ?? incident.confirmed_plan_id ?? null;
  const confirmedOperationId = data.confirmed_operation_id ?? incident.confirmed_operation_id ?? data.deployment_id ?? null;
  const confirmedReleaseId = data.confirmed_release_id ?? incident.confirmed_release_id ?? inv?.report.release_id ?? null;
  const confirmedServices = (data.confirmed_services && data.confirmed_services.length > 0)
    ? data.confirmed_services
    : (incident.confirmed_services ?? []);
  const releaseId = confirmedReleaseId;
  const releaseMissing = Boolean(inv && !confirmedReleaseId && !confirmedOperationId && !data.deployment_id);
  const suggested = inv?.agent_requested_action ?? inv?.report.recommendation;

  const snapshotEnvObj = hub.snapshot?.objects.find(
    o => o.kind === "environment" && o.object_id === incident.binding_id,
  );
  const environmentRevision = envDetailQuery.data?.environment_revision ?? snapshotEnvObj?.revision ?? 0;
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
  const quickRestartLockKey = `incident:${incidentId}:quick-restart`;
  const quickRepairLockKey = `incident:${incidentId}:quick-repair`;

  const claiming = respondAction.isRunning(claimLockKey);
  const closing = respondAction.isRunning(closeLockKey);
  const restarting = restartAction.isRunning(quickRestartLockKey);
  const startingRepair = repairAction.isRunning(quickRepairLockKey);

  const claimDisabledReason = list.can_respond ? hub.whyCannot(undefined, claimLockKey) : "没有故障处理权限";
  const closeDisabledReason = list.can_respond ? hub.whyCannot(undefined, closeLockKey) : "没有故障处理权限";

  // 统一顶部快捷操作与 Tab 内部重启权限与条件校验（统一走环境维护权限 maintenance.request / maintenance.approve）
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

  // 统一顶部快捷操作与 Tab 内部修复权限与验收要求规则
  const hasRepair = Boolean(progress.data?.repair_task_id || repair.data);
  const canQuickStartRepair = Boolean(list.can_respond && list.can_request)
    && hub.can("incident.respond", quickRepairLockKey)
    && hub.can("incident.request", quickRepairLockKey)
    && hub.can("task.command", quickRepairLockKey)
    && hub.can("project.manage", quickRepairLockKey)
    && hub.can("fact.archive", quickRepairLockKey);
  const canManualRepair = !canQuickStartRepair
    && Boolean(list.can_request)
    && hub.can("incident.request", quickRepairLockKey);
  const canAnyRepair = isOpen && !releaseMissing && !hasRepair && (canQuickStartRepair || canManualRepair);
  const repairDisabledReason = hasRepair
    ? "已有进行中的修复任务"
    : !isOpen
      ? "只有未关闭的故障可发起修复"
      : releaseMissing
        ? "未关联线上版本"
        : !list.can_request
          ? "当前账号没有创建修复任务的权限"
          : hub.whyCannot("incident.request", quickRepairLockKey);

  const unackedCount = notifications.filter(
    n => (n.change === "opened" || n.change === "escalated") && n.status === "delivered" && !n.acknowledged_at,
  ).length;

  const probeSummary = summarizeProbes(data.probes);

  const findPending = (conflict: PendingCommand | null): PendingCommand | null => (
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null
  );

  const respondPending = findPending(respondAction.pendingConflict);
  const restartPending = findPending(restartAction.pendingConflict);
  const repairPending = findPending(repairAction.pendingConflict);

  const retryPending = async (
    target: PendingCommand,
    actionHook: ReturnType<typeof useCommandAction>,
    onOk?: () => void,
  ) => {
    const outcome = await hub.retry(target);
    if (outcome.ok) {
      actionHook.clearError();
      onRefresh();
      void hub.refreshInbox();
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

  const respond = async (body: { action: "claim" | "close" } | { action: "acknowledge"; notification_id: string }) => {
    const lockKey = body.action === "acknowledge"
      ? `incident:${incidentId}:ack:${body.notification_id}`
      : `incident:${incidentId}:${body.action}`;
    const outcome = await respondAction.run(`${route}/actions`, body, "POST", { lockKey, actionKey: lockKey });
    if (outcome.ok) {
      onRefresh();
      void hub.refreshInbox();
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
      restarts.reload();
      envDetailQuery.reload();
      onRefresh();
      void hub.refreshInbox();
    }
  };

  const quickStartRepair = async () => {
    if (startingRepair) return;
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    const outcome = await repairAction.run(
      `${route}/repair/quick-start`,
      body,
      "POST",
      { lockKey: quickRepairLockKey },
    );
    if (outcome.ok) {
      setRepairOpen(false);
      setCriteria("");
      repair.reload();
      progress.reload();
      onRefresh();
      void hub.refreshInbox();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    }
  };

  const scrollToRemediation = (sectionId: "incident-restarts" | "incident-repair") => {
    setTab("diagnosis");
    requestAnimationFrame(() => {
      document.getElementById(sectionId)?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  };

  const handleInvestigationJump = (target: "restarts" | "repair" | "evidence" | "probes") => {
    if (target === "evidence") {
      setTab("evidence");
      return;
    }
    if (target === "probes") {
      setTab("probes");
      return;
    }
    scrollToRemediation(target === "restarts" ? "incident-restarts" : "incident-repair");
  };

  const toggleRestartService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const defaultRestartServices = pickDefaultServices(services, incident.affected_services);
  const restartDirty = restartOpen && (
    selectedServices.length !== defaultRestartServices.length
    || selectedServices.some(s => !defaultRestartServices.includes(s))
  );
  const repairDirty = repairOpen && criteria.trim() !== "";

  const nextIncident = list.items.find(item => item.previous_id === incident.incident_id);
  const operationChip = (id: string) => (
    <IdChip value={id} onClick={() => nav.openOperation({ kind: "deployment", operationId: id, autoQuery: true })} />
  );

  const respondErrorMessage = respondAction.error ? (actionErrors[respondAction.error] ?? respondAction.error) : "";
  const ownerDisplay = incident.owner_display_name ?? incident.owner_id ?? "未认领";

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
                      scrollToRemediation("incident-repair");
                    }
                  }}
                >
                  {startingRepair ? "启动中…" : canQuickStartRepair ? "发起修复" : "创建修复任务"}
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
            {releaseId && (
              <>
                <span>·</span>
                <IdChip value={releaseId} label="版本" onClick={() => nav.openRelease(releaseId)} />
              </>
            )}
          </div>

          <div className="ch-incident-pills">
            {incident.status !== "closed" && (
              recovery.length === 0
                ? <StatusBadge value="resolved" domain="incident" label="已满足持续恢复" />
                : <StatusBadge value="investigating" domain="incident" label={`待满足 ${recovery.length} 项恢复条件`} />
            )}
            {progress.data?.repair_task_id && (
              <button
                type="button"
                className="ch-id-chip-jump"
                style={{ fontSize: 12 }}
                onClick={() => nav.openTask(progress.data!.repair_task_id!)}
              >
                查看修复任务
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
              <span className="ch-muted" style={{ fontSize: 12 }}>当前环境暂无已配置的探针。</span>
            ) : (
              data.probes.map(probe => {
                const st = probeStatusLine(probe);
                return (
                  <div className="ch-probe-item" key={probe.probe_key}>
                    <div className="ch-probe-item-head">
                      <strong className="ch-mono">{probe.probe_key}</strong>
                      <StatusBadge value={st.tone} label={st.tone === "passed" ? "正常" : st.tone === "failed" ? "异常" : st.tone === "stale" ? "过期" : "待定"} />
                    </div>
                    <span className="ch-muted">{PROBE_SOURCE_LABELS[probe.source] ?? probe.source}</span>
                    <span>{st.text}</span>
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
            {unackedCount > 0 && <span className="ch-tab-badge warn">{unackedCount}</span>}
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
        {respondErrorMessage && (
          <ErrorNotice
            code={respondErrorMessage}
            prefix="故障操作失败"
            action={renderPendingButton(respondPending, respondAction)}
          />
        )}

        {tab === "diagnosis" && (
          <div className="ch-form-stack">
            {incident.status !== "closed" && recovery.length > 0 && (
              <Callout tone="warn" title="待满足的恢复条件">
                {recovery.map(line => <div key={line}>{line}</div>)}
              </Callout>
            )}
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
            {progress.data?.repair_task_id && <RepairProgress nav={nav} progress={progress.data} />}

            <IncidentInvestigation
              {...scope}
              canRequest={list.can_request}
              progress={progress.data}
              investigation={investigation}
              restarts={restarts}
              onInvestigationStarted={onRefresh}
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
              onChanged={() => {
                envDetailQuery.reload();
                onRefresh();
              }}
            />

            <IncidentRepair
              {...scope}
              canRequest={list.can_request}
              canQuickStart={canQuickStartRepair}
              releaseMissing={releaseMissing}
              repairQuery={repair}
              onChanged={() => {
                progress.reload();
                onRefresh();
              }}
            />
          </div>
        )}

        {tab === "evidence" && <IncidentEvidenceWindow {...scope} services={services} />}

        {tab === "probes" && (
          <div className="ch-form-stack">
            <section className="ch-card">
              <div className="ch-section-head">
                <h3 className="ch-section-title">通知与人工确认</h3>
                <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id, "environments")}>
                  管理通知渠道
                </ActionButton>
              </div>
              {!notifications.length ? (
                <span className="ch-muted">暂无通知记录</span>
              ) : (
                <div className="ch-table-wrap">
                  <table className="ch-table">
                    <thead>
                      <tr><th>通知</th><th>渠道</th><th>接收人</th><th>渠道送达</th><th>人工确认</th></tr>
                    </thead>
                    <tbody>
                      {notifications.map(item => {
                        const needsAck = item.change === "opened" || item.change === "escalated";
                        const ackLockKey = `incident:${incidentId}:ack:${item.notification_id}`;
                        const acking = respondAction.isRunning(ackLockKey);
                        const ackDisabledReason = list.can_respond
                          ? hub.whyCannot(undefined, ackLockKey)
                          : "没有故障处理权限";
                        const channelName = item.channel_id
                          ? (channelNameMap.get(item.channel_id) ?? item.channel_id)
                          : "默认渠道";
                        const recipientLabel = item.recipient_display_name ?? item.recipient_id;
                        const ackByLabel = item.acknowledged_by_display_name ?? item.acknowledged_by;
                        return (
                          <tr key={item.notification_id}>
                            <td title={item.notification_id}>
                              {notificationChanges[item.change]}<br />{formatLocalTime(item.created_at)}
                            </td>
                            <td title={item.channel_id ?? undefined}>{channelName}</td>
                            <td title={item.recipient_id}>{recipientLabel}</td>
                            <td>
                              {notificationDeliveries[item.status]} · 尝试 {item.attempts} 次
                              {item.delivered_at && <><br />{formatLocalTime(item.delivered_at)}</>}
                            </td>
                            <td>
                              {item.acknowledged_at ? (
                                <span title={item.acknowledged_by ?? undefined}>
                                  {ackByLabel} 已确认<br />{formatLocalTime(item.acknowledged_at)}
                                </span>
                              ) : !needsAck ? "无需确认" : item.status !== "delivered" ? "尚未确认" : (
                                <div className="ch-btn-group">
                                  待确认
                                  <ActionButton
                                    size="sm"
                                    variant="primary"
                                    disabled={!!ackDisabledReason || acking}
                                    disabledReason={ackDisabledReason}
                                    onClick={() => { void respond({ action: "acknowledge", notification_id: item.notification_id }); }}
                                  >
                                    {acking ? "确认中…" : "确认收到"}
                                  </ActionButton>
                                </div>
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

            {data.drift && (
              <DriftSummary drift={data.drift} title={incident.source === "drift" ? "发现故障时的版本核对" : undefined} />
            )}

            <section className="ch-card">
              <h3 className="ch-section-title">
                探测时间线
                {data.policy && (
                  <> · <span className="ch-mono">{data.policy.probe_key}</span> · {PROBE_SOURCE_LABELS[data.policy.settings.source] ?? data.policy.settings.source} · 策略 r{data.policy.revision}</>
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
                    <thead><tr><th>序号</th><th>探测时间</th><th>探测结果</th></tr></thead>
                    <tbody>
                      {data.samples.map(sample => {
                        const timeTooltip = `探测时间：${formatLocalTime(sample.observed_at)}\nHub 收到时间：${formatLocalTime(sample.received_at)}\n原始时间：${sample.observed_at}`;
                        return (
                          <tr key={`${sample.policy_id}:${sample.sequence}`}>
                            <td>#{sample.sequence}</td>
                            <td title={timeTooltip}>{formatLocalTime(sample.observed_at)}</td>
                            <td><StatusBadge value={sample.result.passed ? "passed" : "failed"} /> {resultText(sample.result)}</td>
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
              <KeyValueGrid items={[
                { label: "处理人", value: <span title={incident.owner_id ?? undefined}>{ownerDisplay}</span> },
                { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
                { label: "故障来源", value: INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source },
                { label: "受影响服务", value: incident.affected_services?.length ? incident.affected_services.join("、") : "未指定" },
                { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
                { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
                ...(incident.resolved_at ? [{ label: "业务恢复", value: <TimeText value={incident.resolved_at} /> }] : []),
                ...(incident.closed_at ? [{ label: "关闭故障", value: <TimeText value={incident.closed_at} /> }] : []),
                { label: "关联部署", value: data.deployment_id ? operationChip(data.deployment_id) : "暂无" },
                ...(confirmedPlanId ? [{
                  label: "确认部署计划",
                  value: <IdChip value={confirmedPlanId} onClick={() => nav.openPlan(confirmedPlanId)} />,
                }] : []),
                ...(confirmedOperationId ? [{
                  label: "确认部署操作",
                  value: operationChip(confirmedOperationId),
                }] : []),
                ...(confirmedReleaseId ? [{
                  label: "确认生效版本",
                  value: <IdChip value={confirmedReleaseId} onClick={() => nav.openRelease(confirmedReleaseId)} />,
                }] : []),
                ...(confirmedServices.length > 0 ? [{
                  label: "确认运行服务",
                  value: <span className="ch-mono">{confirmedServices.join("、")}</span>,
                }] : []),
                { label: "进行中操作", value: data.active_operation_id ? operationChip(data.active_operation_id) : "无" },
                ...(incident.previous_id ? [{ label: "上次故障", value: <IdChip value={incident.previous_id} onClick={() => onSelect(incident.previous_id!)} /> }] : []),
                ...(nextIncident ? [{ label: "关闭后复发", value: <IdChip value={nextIncident.incident_id} onClick={() => onSelect(nextIncident.incident_id)} /> }] : []),
              ]} />
            </section>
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
                incident={toLegacyIncident(incident)}
                taskId={progress.data.repair_task_id}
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
        }}
        bodyClassName="ch-form-stack"
        title={`基于线上版本为「${incident.environment_id}」发起修复？`}
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={startingRepair} onClick={requestClose}>
              取消
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-primary"
              disabled={startingRepair}
              onClick={() => { void quickStartRepair(); }}
            >
              {startingRepair ? "提交中…" : "发起修复"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>
          将基于当前线上版本创建修复任务并开始处理。
        </p>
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
            })}
          />
        )}
      </ModalShell>
    </article>
  );
}
