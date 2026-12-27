import {
  NOTIFICATION_ATTEMPT_KIND_LABELS,
  NOTIFICATION_ATTEMPT_OUTCOME_LABELS,
  NOTIFICATION_CHANGE_LABELS,
  NOTIFICATION_ESCALATION_LABELS,
  NOTIFICATION_RECONCILIATION_LABELS,
  NOTIFICATION_SUPPRESSION_LABELS,
} from "../../lib/status";
import type { useCommandAction } from "../../lib/useCommandAction";
import type { NotificationDeliveryView, NotificationManualResolution } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import { ActionButton, Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";

const DELIVERY_STATUS_LABELS: Record<NotificationDeliveryView["status"], string> = {
  pending: "待发送",
  unknown: "送达情况未知",
  delivered: "已送达",
  failed: "发送失败",
  suppressed: "已停发",
};

export function NotificationRowCard({
  item,
  channelName,
  incidentId,
  canRespond,
  hub,
  isExpert,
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
  isExpert: boolean;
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
      <div className="ch-row ch-row-wrap">
        <strong>{NOTIFICATION_CHANGE_LABELS[item.change] ?? item.change}</strong>
        <span className="ch-code-tag" title={item.channel_id ?? undefined}>{channelName}</span>
        {item.policy_revision != null && <span className="ch-code-tag">策略 r{item.policy_revision}</span>}
        <StatusBadge value={item.status} label={DELIVERY_STATUS_LABELS[item.status]} />
        {item.reconciliation_status && item.reconciliation_status !== "none" && (
          <StatusBadge
            value={item.reconciliation_status}
            label={NOTIFICATION_RECONCILIATION_LABELS[item.reconciliation_status] ?? item.reconciliation_status}
          />
        )}
        <span className="ch-field-hint ch-ml-auto"><TimeText value={item.created_at} /></span>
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
            <span title={item.acknowledged_by ?? undefined}>{ackByLabel} 于 <TimeText value={item.acknowledged_at} /> 确认</span>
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

      {item.last_detail && <div className="ch-field-hint">最近说明：{item.last_detail}</div>}

      {item.manual_resolved_at && (
        <div className="ch-field-hint">
          人工核对：{item.manual_resolved_by ?? "成员"} 于 <TimeText value={item.manual_resolved_at} />
          {item.manual_resolution_note && <> · 备注：{item.manual_resolution_note}</>}
        </div>
      )}

      {item.status === "unknown" && (
        <Callout tone="warn" title="投递结果不明，需核对实际送达情况">
          <div className="ch-stack-sm">
            <span className="ch-field-hint">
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
        <details className="ch-disclosure" open={isExpert}>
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
                      <td>
                        <TimeText value={att.started_at} />
                        {att.finished_at && <div className="ch-field-hint">完成 <TimeText value={att.finished_at} /></div>}
                      </td>
                      <td>
                        <StatusBadge
                          value={att.outcome}
                          label={NOTIFICATION_ATTEMPT_OUTCOME_LABELS[att.outcome] ?? att.outcome}
                        />
                      </td>
                      <td>
                        {att.status_code != null && <span className="ch-mono">HTTP {att.status_code} · </span>}
                        <span>{att.detail || "—"}</span>
                        {att.actor_id && <div className="ch-field-hint">操作人：{att.actor_id}</div>}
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
