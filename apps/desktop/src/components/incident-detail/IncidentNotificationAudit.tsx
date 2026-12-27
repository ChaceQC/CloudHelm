import type { AppNavigation } from "../../lib/navigation";
import type { useCommandAction } from "../../lib/useCommandAction";
import { useUxMode } from "../../lib/uxMode";
import type { IncidentDetailView, NotificationManualResolution } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import { ActionButton, StatusBadge, TimeText } from "../Primitives";
import { NotificationRowCard } from "./NotificationRowCard";

export function IncidentNotificationAudit({
  data,
  hub,
  nav,
  canRespond,
  channelNameMap,
  respondAction,
  ackIncidentLockKey,
  reconcileNotes,
  onNoteChange,
  onAcknowledgeIncident,
  onAcknowledgeNotification,
  onReconcileNotification,
}: {
  data: IncidentDetailView;
  hub: Hub;
  nav: AppNavigation;
  canRespond: boolean;
  channelNameMap: Map<string, string>;
  respondAction: ReturnType<typeof useCommandAction>;
  ackIncidentLockKey: string;
  reconcileNotes: Record<string, string>;
  onNoteChange: (notificationId: string, value: string) => void;
  onAcknowledgeIncident: () => void;
  onAcknowledgeNotification: (notificationId: string) => void;
  onReconcileNotification: (
    notificationId: string,
    resolution: NotificationManualResolution,
    note: string,
  ) => void;
}) {
  const { isExpert } = useUxMode();
  const { incident, recovery, notifications } = data;
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const ackedByDisplay = incident.acknowledged_by_display_name ?? incident.acknowledged_by;
  const ackingIncident = respondAction.isRunning(ackIncidentLockKey);
  const ackIncidentDisabledReason = canRespond
    ? hub.whyCannot(undefined, ackIncidentLockKey)
    : "没有故障处理权限";
  const unknownCount = notifications.filter(n => n.status === "unknown").length;

  return (
    <div className="ch-form-stack">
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
            <div className="ch-stack-xs">
              <div>
                <strong title={incident.acknowledged_by ?? undefined}>{ackedByDisplay ?? "已确认"}</strong>
                {" "}于 <TimeText value={incident.acknowledged_at} /> 确认已收到告警。
              </div>
              <span className="ch-field-hint">
                已停止后续告警升级与重发；确认告警不会改变业务恢复状态。
              </span>
            </div>
          ) : (
            <div className="ch-stack-sm">
              <span className="ch-field-hint">
                点击下方按钮记录人工确认，会停止继续升级与重复提醒，但不改变业务恢复状态。
              </span>
              <div className="ch-btn-group">
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!!ackIncidentDisabledReason || ackingIncident}
                  disabledReason={ackIncidentDisabledReason}
                  onClick={onAcknowledgeIncident}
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
            <div className="ch-field-hint">
              {data.recovery_note || "当前环境未配置业务探针，无法自动确认业务恢复。"}
            </div>
          ) : recovery.length > 0 ? (
            <div className="ch-stack-xs ch-field-hint">
              {data.recovery_note && <div>{data.recovery_note}</div>}
              {recovery.map(line => <div key={line}>• {line}</div>)}
            </div>
          ) : (
            <div className="ch-field-hint">
              {data.recovery_note || "当前等待恢复观察窗口结果。"}
            </div>
          )}
        </section>
      </div>

      <details className="ch-expert-section" open={isExpert || unknownCount > 0}>
        <summary>
          <span className="ch-row ch-row-wrap">
            <span>通知送达明细与人工核对（{notifications.length}）</span>
            {unknownCount > 0 && <StatusBadge value="warn" label={`${unknownCount} 条待核对`} />}
            {!isExpert && unknownCount === 0 && <span className="ch-code-tag">专家明细</span>}
          </span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-expert-section-body">
          <div className="ch-section-head">
            <span className="ch-field-hint">查看每次故障告警投递、渠道尝试记录以及送达不明通知的人工核对。</span>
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
                  incidentId={incident.incident_id}
                  canRespond={canRespond}
                  hub={hub}
                  isExpert={isExpert}
                  respondAction={respondAction}
                  noteValue={reconcileNotes[item.notification_id] ?? ""}
                  onNoteChange={val => onNoteChange(item.notification_id, val)}
                  onAcknowledge={() => onAcknowledgeNotification(item.notification_id)}
                  onReconcile={(resolution, note) => onReconcileNotification(item.notification_id, resolution, note)}
                />
              ))}
            </div>
          )}
        </div>
      </details>
    </div>
  );
}
