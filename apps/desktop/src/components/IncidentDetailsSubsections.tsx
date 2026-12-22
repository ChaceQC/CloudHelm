import { formatLocalTime } from "../lib/format";
import { probeSources as sources, type Incident } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { DriftSummary, type DriftRecord } from "./DriftSummary";
import { resultText, settingsText, type ProbeEntry } from "./EnvironmentProbes";
import { ActionButton, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const changes = { opened: "新故障", escalated: "升级通知", resolved: "已恢复", closed: "已关闭" };
const deliveries = { pending: "待发送", unknown: "送达情况未知", delivered: "已送达", failed: "发送失败", suppressed: "已停止发送" };

export interface NotificationView {
  notification_id: string; recipient_id: string; change: keyof typeof changes;
  status: keyof typeof deliveries; created_at: string; delivered_at: string | null;
  acknowledged_at: string | null; acknowledged_by: string | null; attempts: number;
}

export interface IncidentDetail {
  incident: Incident;
  services: string[];
  probes: ProbeEntry[];
  policy: NonNullable<ProbeEntry["policy"]>;
  samples: NonNullable<ProbeEntry["latest"]>[];
  drift: DriftRecord | null;
  recovery: string[];
  notifications: NotificationView[];
  deployment_id: string | null;
  active_operation_id: string | null;
}

export function IncidentSummary({ detail, nav, items, onSelect }: {
  detail: IncidentDetail; nav: AppNavigation; items: Incident[]; onSelect: (id: string) => void;
}) {
  const { incident, deployment_id, active_operation_id } = detail;
  const { previous_id, resolved_at, closed_at } = incident;
  const next = items.find(item => item.previous_id === incident.incident_id);
  const operation = (id: string) => (
    <IdChip value={id} onClick={() => nav.openOperation({ kind: "deployment", operationId: id, autoQuery: true })} />
  );
  return (
    <section className="ch-card">
      <KeyValueGrid items={[
        { label: "处理人", value: incident.owner_id ?? "暂未认领" },
        { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
        { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
        { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
        ...(resolved_at ? [{ label: "业务恢复", value: <TimeText value={resolved_at} /> }] : []),
        ...(closed_at ? [{ label: "关闭故障", value: <TimeText value={closed_at} /> }] : []),
        { label: "关联部署", value: deployment_id ? operation(deployment_id) : "暂无" },
        { label: "进行中操作", value: active_operation_id ? operation(active_operation_id) : "无" },
        ...(previous_id ? [{ label: "上次故障", value: <IdChip value={previous_id} onClick={() => onSelect(previous_id)} /> }] : []),
        ...(next ? [{ label: "关闭后复发", value: <IdChip value={next.incident_id} onClick={() => onSelect(next.incident_id)} /> }] : []),
      ]} />
    </section>
  );
}

export function IncidentNotifications({ items, disabledReason, onAck }: {
  items: NotificationView[]; disabledReason?: string; onAck: (id: string) => void;
}) {
  return (
    <section className="ch-card">
      <h3 className="ch-section-title">通知与人工确认</h3>
      {!items.length ? <span className="ch-muted">暂无通知记录</span> : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead><tr><th>通知</th><th>接收人</th><th>渠道送达</th><th>人工确认</th></tr></thead>
            <tbody>{items.map(item => {
              const needsAck = item.change === "opened" || item.change === "escalated";
              return (
                <tr key={item.notification_id}>
                  <td title={item.notification_id}>{changes[item.change]}<br />{formatLocalTime(item.created_at)}</td>
                  <td>{item.recipient_id}</td>
                  <td>
                    {deliveries[item.status]} · 尝试 {item.attempts} 次
                    {item.delivered_at && <><br />{formatLocalTime(item.delivered_at)}</>}
                  </td>
                  <td>
                    {item.acknowledged_at ? (
                      <>{item.acknowledged_by} 已确认<br />{formatLocalTime(item.acknowledged_at)}</>
                    ) : !needsAck ? "无需确认" : item.status !== "delivered" ? "尚未确认" : (
                      <div className="ch-btn-group">
                        待确认
                        <ActionButton size="sm" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}
                          onClick={() => onAck(item.notification_id)}>确认收到</ActionButton>
                      </div>
                    )}
                  </td>
                </tr>
              );
            })}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function IncidentEvidence({ detail }: { detail: IncidentDetail }) {
  const { drift, samples, policy, incident } = detail;
  const { settings } = policy;
  return (
    <>
      {drift && <DriftSummary drift={drift} title={incident.source === "drift" ? "发现故障时的版本核对" : undefined} />}
      <section className="ch-card">
        <h3 className="ch-section-title">探测时间线 · {sources[settings.source]} · 策略 r{policy.revision}</h3>
        <div>
          <strong>{settingsText(settings)}</strong>
          <div className="ch-muted">
            每 {settings.interval_seconds / 60} 分钟一次 · 连续失败 {settings.failure_threshold} 次告警 ·
            恢复观察 {settings.recovery_seconds / 60} 分钟 · 最多显示最近 40 次
          </div>
        </div>
        {!samples.length ? <span className="ch-muted">暂无探测记录</span> : (
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead><tr><th>序号</th><th>探测时间</th><th>Hub 收到时间</th><th>探测结果</th></tr></thead>
              <tbody>{samples.map(sample => (
                <tr key={`${sample.policy_id}:${sample.sequence}`}>
                  <td>#{sample.sequence}</td>
                  <td>{formatLocalTime(sample.observed_at)}</td>
                  <td>{formatLocalTime(sample.received_at)}</td>
                  <td><StatusBadge value={sample.result.passed ? "passed" : "failed"} /> {resultText(sample.result)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
