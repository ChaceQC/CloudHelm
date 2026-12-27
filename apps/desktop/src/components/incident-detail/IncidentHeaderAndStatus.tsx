import type { AppNavigation } from "../../lib/navigation";
import {
  INCIDENT_SOURCE_LABELS,
  PROBE_GAP_REASON_LABELS,
  PROBE_SOURCE_LABELS,
} from "../../lib/status";
import type { IncidentDetailView, IncidentView, InvestigationRequestedAction } from "../../types";
import { IconChevronDown } from "../Icons";
import { ActionButton, Callout, IdChip, StatusBadge, TimeText } from "../Primitives";
import { isProbeIncidentSource } from "./relatedIncidents";
import { probeStatusLine, summarizeProbes, type IncidentTab } from "./useIncidentDetail";

export function IncidentHeaderAndStatus({
  data,
  nav,
  tab,
  onTabChange,
  probesOpen,
  onToggleProbes,
  relatedIncidents,
  onSelectIncident,
  releaseId,
  repairTaskIds,
  suggested,
  diagnosisSummary,
  investigationRunning,
  pendingNotificationsCount,
  isOpen,
  canAnyRestart,
  canQuickApproveRestart,
  restartDisabledReason,
  restarting,
  onOpenRestart,
  canAnyRepair,
  canQuickStartRepair,
  repairDisabledReason,
  startingRepair,
  onTriggerRepair,
  canClaim,
  claimDisabledReason,
  claiming,
  onClaim,
  closeDisabledReason,
  closing,
  onOpenClose,
}: {
  data: IncidentDetailView;
  nav: AppNavigation;
  tab: IncidentTab;
  onTabChange: (tab: IncidentTab) => void;
  probesOpen: boolean;
  onToggleProbes: () => void;
  relatedIncidents: IncidentView[];
  onSelectIncident: (id: string) => void;
  releaseId: string | null;
  repairTaskIds: string[];
  suggested?: InvestigationRequestedAction | string | null;
  diagnosisSummary?: string | null;
  investigationRunning: boolean;
  pendingNotificationsCount: number;
  isOpen: boolean;
  canAnyRestart: boolean;
  canQuickApproveRestart: boolean;
  restartDisabledReason?: string;
  restarting: boolean;
  onOpenRestart: () => void;
  canAnyRepair: boolean;
  canQuickStartRepair: boolean;
  repairDisabledReason?: string;
  startingRepair: boolean;
  onTriggerRepair: () => void;
  canClaim: boolean;
  claimDisabledReason?: string;
  claiming: boolean;
  onClaim: () => void;
  closeDisabledReason?: string;
  closing: boolean;
  onOpenClose: () => void;
}) {
  const { incident, recovery } = data;
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const incidentDeliveryId = data.delivery_id ?? incident.delivery_id ?? null;
  const repairDeliveryIds = data.repair_delivery_ids ?? [];
  const existingRepairCount = repairTaskIds.length;
  const probeSummary = summarizeProbes(data.probes, hasBusinessProbes);
  const ownerDisplay = incident.owner_display_name ?? incident.owner_id ?? "未认领";
  const ackedByDisplay = incident.acknowledged_by_display_name ?? incident.acknowledged_by;

  const hasContainerProbePair =
    (incident.source === "container" && relatedIncidents.some(r => isProbeIncidentSource(r.source)))
    || (isProbeIncidentSource(incident.source) && relatedIncidents.some(r => r.source === "container"));

  return (
    <div className="ch-detail-header">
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
                onClick={onOpenRestart}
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
                onClick={onTriggerRepair}
              >
                {startingRepair
                  ? "启动中…"
                  : canQuickStartRepair
                    ? (existingRepairCount > 0 ? "发起补充修复" : "发起修复")
                    : (existingRepairCount > 0 ? "创建补充修复" : "创建修复任务")}
              </ActionButton>
            </>
          )}
          {canClaim && (
            <ActionButton
              size="sm"
              disabled={!!claimDisabledReason || claiming}
              disabledReason={claimDisabledReason}
              onClick={onClaim}
            >
              {claiming ? "认领中…" : "认领"}
            </ActionButton>
          )}
          {incident.status === "resolved" && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!!closeDisabledReason || recovery.length > 0 || closing}
              disabledReason={closeDisabledReason ?? (recovery.length > 0 ? "还没满足持续恢复条件" : undefined)}
              onClick={onOpenClose}
            >
              {closing ? "关闭中…" : "关闭故障"}
            </ActionButton>
          )}
          <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id)}>
            查看环境
          </ActionButton>
        </div>
      </div>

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
            <span key={rdId} className="ch-inline-row ch-gap-xs">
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
              onClick={() => nav.openTask(repairTaskIds[0])}
            >
              {repairTaskIds.length > 1 ? `查看修复任务（${repairTaskIds.length}）` : "查看修复任务"}
            </button>
          )}
          <button
            type="button"
            className={`ch-probe-capsule ${probeSummary.tone}`}
            aria-expanded={probesOpen}
            onClick={onToggleProbes}
            title="点击展开或收起各探针明细"
          >
            <span>{probeSummary.label}</span>
            <IconChevronDown size={12} />
          </button>
        </div>
      </div>

      {diagnosisSummary && (
        <div className="ch-field-hint ch-mt-xs ch-truncate-2" title={diagnosisSummary}>
          归因摘要：{diagnosisSummary}
        </div>
      )}

      {relatedIncidents.length > 0 && (
        <div className="ch-mt-sm">
          <Callout
            tone="info"
            title={`同一环境同期相关故障（${relatedIncidents.length} 条）`}
          >
            <div className="ch-stack-xs">
              <span>
                {hasContainerProbePair
                  ? "5 分钟内同一环境同时出现容器异常与探针告警，可能由同一根因引起，可一键切换对照排查："
                  : "5 分钟内同一环境产生多条并发故障，可一键切换查看："}
              </span>
              <div className="ch-btn-group">
                {relatedIncidents.map(peer => (
                  <button
                    key={peer.incident_id}
                    type="button"
                    className="ch-btn ch-btn-xs"
                    onClick={() => onSelectIncident(peer.incident_id)}
                  >
                    <span>
                      {peer.source === "container" ? "容器主故障 · " : `${INCIDENT_SOURCE_LABELS[peer.source] ?? peer.source} · `}
                      {peer.impact}
                    </span>
                    <StatusBadge value={peer.status} domain="incident" />
                  </button>
                ))}
              </div>
            </div>
          </Callout>
        </div>
      )}

      {probesOpen && (
        <div className="ch-probe-drawer">
          {data.probes.length === 0 ? (
            <span className="ch-field-hint">当前环境暂无已配置的业务探针。</span>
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

      <div className="ch-tabs" role="tablist" aria-label="故障排查视图">
        <button type="button" role="tab" className="ch-tab" aria-selected={tab === "diagnosis"} onClick={() => onTabChange("diagnosis")}>
          <span>诊断与处置</span>
          {investigationRunning && <span className="ch-live-dot active" />}
        </button>
        <button type="button" role="tab" className="ch-tab" aria-selected={tab === "evidence"} onClick={() => onTabChange("evidence")}>
          <span>日志与指标</span>
        </button>
        <button type="button" role="tab" className="ch-tab" aria-selected={tab === "probes"} onClick={() => onTabChange("probes")}>
          <span>通知与探测</span>
          {pendingNotificationsCount > 0 && <span className="ch-tab-badge warn">{pendingNotificationsCount}</span>}
        </button>
        <button type="button" role="tab" className="ch-tab" aria-selected={tab === "resources"} onClick={() => onTabChange("resources")}>
          <span>关联与预算</span>
        </button>
      </div>
    </div>
  );
}
