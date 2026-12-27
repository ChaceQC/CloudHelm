import type {
  EnvironmentView,
  IncidentDetailView,
  InvestigationView,
  NotificationManualResolution,
  ProbeEntryView,
} from "../../types";
import type { Hub } from "../../useHub";
import { resultText } from "../EnvironmentProbes";
import type { IncidentListData } from "./useIncidentDetail";

export type IncidentTab = "diagnosis" | "evidence" | "probes" | "resources";

export type IncidentActionBody =
  | { action: "claim" }
  | { action: "close"; note?: string }
  | { action: "acknowledge"; notification_id?: string }
  | {
    action: "reconcile_notification";
    notification_id: string;
    resolution: NotificationManualResolution;
    note?: string;
  };

export function pickDefaultServices(services: string[], affected?: string[]): string[] {
  const fromAffected = (affected ?? []).filter(s => services.includes(s));
  if (fromAffected.length > 0) return fromAffected;
  return services.slice(0, 1);
}

export function summarizeProbes(probes: ProbeEntryView[], hasBusinessProbes: boolean): {
  label: string;
  tone: "ok" | "warn" | "danger" | "neutral";
} {
  if (!hasBusinessProbes && probes.length === 0) return { label: "无业务探针", tone: "warn" };
  if (probes.length === 0) return { label: "探针：暂无", tone: "neutral" };
  let ok = 0;
  let abnormal = 0;
  let pending = 0;
  for (const probe of probes) {
    if (!probe.available || !probe.policy || !probe.latest) pending += 1;
    else if (probe.coverage === "stale" || !probe.latest.result.passed) abnormal += 1;
    else ok += 1;
  }
  const parts: string[] = [];
  if (ok > 0) parts.push(`${ok} 正常`);
  if (abnormal > 0) parts.push(`${abnormal} 异常`);
  if (pending > 0) parts.push(`${pending} 待定`);
  const tone = abnormal > 0 ? "danger" : ok > 0 && pending > 0 ? "warn" : ok > 0 ? "ok" : "neutral";
  return { label: `探针：${parts.join(" / ")}`, tone };
}

export function probeStatusLine(probe: ProbeEntryView): {
  text: string;
  tone: "passed" | "failed" | "stale" | "pending";
} {
  if (!probe.available) return { text: "入口不可用", tone: "pending" };
  if (!probe.policy) return { text: "未配置策略", tone: "pending" };
  if (!probe.latest) return { text: "等待首次探测", tone: "pending" };
  if (probe.coverage === "stale") return { text: "结果已过期", tone: "stale" };
  return {
    text: resultText(probe.latest.result),
    tone: probe.latest.result.passed ? "passed" : "failed",
  };
}

export function deriveIncidentActionRules({
  data,
  inv,
  hub,
  list,
  envDetail,
  restartServices,
  canQuickApproveRestart,
  canRequestOnlyRestart,
  hasPendingRestart,
  isMixedRuntime,
  locks,
}: {
  data: IncidentDetailView;
  inv: InvestigationView | undefined;
  hub: Hub;
  list: IncidentListData;
  envDetail: EnvironmentView | undefined;
  restartServices: string[];
  canQuickApproveRestart: boolean;
  canRequestOnlyRestart: boolean;
  hasPendingRestart: boolean;
  isMixedRuntime: boolean;
  locks: {
    claimLockKey: string;
    closeLockKey: string;
    quickRestartLockKey: string;
    quickRepairLockKey: string;
  };
}) {
  const { incident, notifications } = data;
  const isOpen = incident.status === "investigating" || incident.status === "observing";
  const incidentLiveSource = data.incident_live_source ?? incident.live_source ?? null;
  const currentRuntime = data.current_runtime ?? null;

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
  const diagnosisSummary = inv?.agent_summary?.split("\n")[0]?.trim()
    || inv?.report.inferences?.[0]
    || inv?.report.evidence?.[0]
    || null;

  const claimDisabledReason = list.can_respond ? hub.whyCannot(undefined, locks.claimLockKey) : "没有故障处理权限";
  const closeDisabledReason = list.can_respond ? hub.whyCannot(undefined, locks.closeLockKey) : "没有故障处理权限";

  const liveMutationBlocked = envDetail?.runtime?.can_mutate_from_live_source === false;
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
              ? (hub.whyCannot("maintenance.approve", locks.quickRestartLockKey)
                ?? hub.whyCannot("maintenance.request", locks.quickRestartLockKey)
                ?? "当前账号没有环境维护申请或审批权限")
              : undefined;

  const canQuickStartRepair = Boolean(list.can_respond && list.can_request)
    && hub.can("incident.respond", locks.quickRepairLockKey)
    && hub.can("incident.request", locks.quickRepairLockKey)
    && hub.can("task.command", locks.quickRepairLockKey)
    && hub.can("project.manage", locks.quickRepairLockKey)
    && hub.can("fact.archive", locks.quickRepairLockKey);
  const canManualRepair = !canQuickStartRepair
    && Boolean(list.can_request)
    && hub.can("incident.request", locks.quickRepairLockKey);
  const canAnyRepair = isOpen && !releaseMissing && (canQuickStartRepair || canManualRepair);
  const repairDisabledReason = !isOpen
    ? "只有未关闭的故障可发起修复"
    : releaseMissing
      ? "未关联线上版本"
      : !list.can_request
        ? "当前账号没有创建修复任务的权限"
        : hub.whyCannot("incident.request", locks.quickRepairLockKey);

  const pendingNotificationsCount = notifications.filter(
    n => n.status === "unknown"
      || ((n.change === "opened" || n.change === "escalated") && n.status === "delivered" && !n.acknowledged_at),
  ).length;

  return {
    isOpen,
    releaseId,
    releaseMissing,
    suggested,
    diagnosisSummary,
    claimDisabledReason,
    closeDisabledReason,
    canAnyRestart,
    restartDisabledReason,
    canQuickStartRepair,
    canAnyRepair,
    repairDisabledReason,
    pendingNotificationsCount,
  };
}
