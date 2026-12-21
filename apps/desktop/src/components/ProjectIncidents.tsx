import { useEffect, useState } from "react";
import { formatLocalTime, shortenId } from "../lib/format";
import { incidentStates as states, probeSources as sources, type Incident, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { Project } from "../types";
import type { Hub } from "../useHub";
import { DriftSummary, type DriftRecord } from "./DriftSummary";
import { resultText, settingsText, type ProbeEntry } from "./EnvironmentProbes";
import { IconRefresh } from "./Icons";
import { IncidentEvidenceWindow } from "./IncidentEvidenceWindow";
import { IncidentInvestigation } from "./IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "./IncidentRepair";
import { IncidentResources } from "./IncidentResources";
import { IncidentRestarts } from "./IncidentRestarts";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, SegmentedControl, StatusBadge, TimeText } from "./Primitives";

const changes = { opened: "新故障", escalated: "升级通知", resolved: "已恢复", closed: "已关闭" };
const deliveries = { pending: "待发送", unknown: "送达情况未知", delivered: "已送达", failed: "发送失败", suppressed: "已停止发送" };
const actionErrors: Record<string, string> = {
  incident_claim_conflict: "故障已被认领或已关闭，请刷新后查看。",
  incident_recovery_incomplete: "当前环境尚未满足持续恢复条件，请刷新后查看恢复进度。",
  notification_not_delivered: "该通知尚未送达或无需确认，请刷新后查看。",
};

interface IncidentList {
  items: Incident[];
  can_respond: boolean;
  can_request: boolean;
  can_approve: boolean;
  webhook_configured: boolean;
}

interface NotificationView {
  notification_id: string; recipient_id: string; change: keyof typeof changes;
  status: keyof typeof deliveries; created_at: string; delivered_at: string | null;
  acknowledged_at: string | null; acknowledged_by: string | null; attempts: number;
}

interface IncidentDetail {
  incident: Incident;
  probes: ProbeEntry[];
  policy: NonNullable<ProbeEntry["policy"]>;
  samples: NonNullable<ProbeEntry["latest"]>[];
  drift: DriftRecord | null;
  recovery: string[];
  notifications: NotificationView[];
  deployment_id: string | null;
  active_operation_id: string | null;
}

export function ProjectIncidents({ hub, nav, project, initialId, onBack }: {
  hub: Hub; nav: AppNavigation; project: Project; initialId: string; onBack: () => void;
}) {
  const [id, select] = useState(initialId);
  const [reload, setReload] = useState(0);
  const route = `/api/projects/${encodeURIComponent(project.project_id)}/incidents`;
  const { data, error } = useIncidentQuery<IncidentList>(hub, route, reload);
  useEffect(() => {
    if (!id && data?.items.length) {
      const current = data.items.find(item => item.status !== "closed") ?? data.items[0];
      select(current.incident_id);
    }
  }, [data, id]);
  useEffect(() => {
    if (hub.connection !== "live") return;
    // 探测样本和通知送达不会逐条产生项目事件。
    const timer = setInterval(() => setReload(n => n + 1), 30_000);
    return () => clearInterval(timer);
  }, [hub.connection]);
  return (
    <div className="ch-split">
      <section className="ch-list-pane" aria-label="项目故障">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <ActionButton size="sm" onClick={onBack}>返回事件流</ActionButton>
            <ActionButton size="sm" onClick={() => setReload(n => n + 1)}><IconRefresh size={13} />刷新故障</ActionButton>
          </div>
          <h1 className="ch-list-title">{project.name} · 项目故障</h1>
          {data && !data.webhook_configured && <span className="ch-muted">未配置 Webhook 通知渠道</span>}
          {data && !data.can_respond && !data.can_request && !data.can_approve &&
            <span className="ch-muted">当前账号只能查看故障</span>}
        </div>
        <div className="ch-list-scroll">
          {data?.items.map(item => (
            <button key={item.incident_id} type="button" onClick={() => select(item.incident_id)}
              className={`ch-list-row ${id === item.incident_id ? "selected" : ""}`} aria-pressed={id === item.incident_id}>
              <div className="ch-row-top">
                <span className="ch-row-title">{item.impact}</span>
                <StatusBadge value={item.status} label={states[item.status]} />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">{item.environment_id}</span>
                <span>{item.owner_id ? shortenId(item.owner_id, 8, 4) : item.status === "closed" ? "未认领" : "待认领"}</span>
              </div>
              <div className="ch-row-meta">首次异常 {formatLocalTime(item.first_failed_at)}</div>
            </button>
          ))}
        </div>
      </section>
      {error ? <ErrorNotice code={error} prefix="查询项目故障失败" />
        : !data || (!id && data.items.length) ? <EmptyState title="正在查询项目故障…" />
        : !id ? <EmptyState title="当前项目暂无故障" />
        : <IncidentPane key={id} hub={hub} nav={nav} list={data} onSelect={select}
            route={`${route}/${encodeURIComponent(id)}`} reload={reload} />}
    </div>
  );
}

function IncidentPane({ hub, nav, list, onSelect, route, reload }: {
  hub: Hub; nav: AppNavigation; list: IncidentList; onSelect: (id: string) => void; route: string; reload: number;
}) {
  const { data, error } = useIncidentQuery<IncidentDetail>(hub, route, reload);
  const progress = useIncidentQuery<Progress>(hub, route + "/repair-progress", reload);
  const [actionError, setActionError] = useState("");
  const [tab, setTab] = useState("timeline");
  if (error) return <ErrorNotice code={error} prefix="查询故障详情失败" />;
  if (!data) return <EmptyState title="正在查询故障详情…" />;
  const { incident, recovery, notifications } = data;
  const scope = { incident, hub, nav, route, reload };
  const disabledReason = list.can_respond ? hub.whyCannot() : "缺少处理故障的权限";
  const respond = async (body: { action: "claim" | "close" } | { action: "acknowledge"; notification_id: string }) => {
    setActionError("");
    const outcome = await hub.command(`${route}/actions`, body);
    if (!outcome.ok && outcome.error) setActionError(actionErrors[outcome.error] ?? outcome.error);
  };
  return (
    <section className="ch-single-pane" aria-label="故障详情">
      <div className="ch-events-toolbar">
        <h2 className="ch-detail-title">
          <StatusBadge value={incident.severity === "critical" ? "failed" : "blocked"}
            label={incident.severity === "critical" ? "严重" : "警告"} />
          {incident.impact}
        </h2>
        <div className="ch-btn-group">
          {!incident.owner_id && incident.status !== "closed" &&
            <ActionButton disabled={!!disabledReason} disabledReason={disabledReason}
              onClick={() => respond({ action: "claim" })}>认领故障</ActionButton>}
          {incident.status === "resolved" &&
            <ActionButton disabled={!!disabledReason || !!recovery.length}
              disabledReason={disabledReason ?? "当前环境尚未满足恢复条件"}
              onClick={() => respond({ action: "close" })}>关闭故障</ActionButton>}
        </div>
      </div>
      {actionError && <ErrorNotice code={actionError} prefix="处理故障失败" />}
      <IncidentSummary detail={data} nav={nav} items={list.items} onSelect={onSelect} />
      <section className="ch-card">
        <h3 className="ch-section-title">当前业务与恢复进度</h3>
        {incident.status === "closed" ? <p className="ch-muted">本次故障已关闭。下方显示环境的最新探测结果。</p>
        : recovery.length ? <Callout tone="warn" title="还需满足以下条件">
          {recovery.map(line => <div key={line}>{line}</div>)}
        </Callout> : <Callout tone="success">当前环境已满足持续恢复条件。</Callout>}
        <KeyValueGrid items={data.probes.map(({ source, available, coverage, latest, policy }) => ({
          label: sources[source],
          value: !available ? "入口不可用" : !policy ? "未配置探测" : !latest ? "等待探测" : (
            <>{coverage === "stale" ? "结果已过期" : resultText(latest.result)}<br /><TimeText value={latest.observed_at} /></>
          ),
        }))} />
      </section>
      {progress.error && <ErrorNotice code={progress.error} prefix="查询修复进度失败" />}
      {progress.data?.repair_task_id && <RepairProgress nav={nav} progress={progress.data} />}
      <SegmentedControl value={tab} onChange={setTab} ariaLabel="故障处理" options={[
        { value: "timeline", label: "通知与探测" },
        { value: "diagnosis", label: "故障诊断" },
        { value: "evidence", label: "日志与指标" },
        { value: "restarts", label: "重启后端" },
        { value: "repair", label: "代码修复" },
        { value: "resources", label: "排队与预算" },
      ]} />
      {tab === "timeline" && <>
        <IncidentNotifications items={notifications} disabledReason={disabledReason}
          onAck={notification_id => respond({ action: "acknowledge", notification_id })} />
        <IncidentEvidence detail={data} />
      </>}
      {tab === "diagnosis" && <IncidentInvestigation {...scope} canRequest={list.can_request}
        progress={progress.data} onReview={setTab} />}
      {tab === "evidence" && <IncidentEvidenceWindow {...scope} />}
      {tab === "restarts" && <IncidentRestarts {...scope} />}
      {tab === "repair" && <IncidentRepair {...scope} canRequest={list.can_request} />}
      {tab === "resources" && progress.data &&
        <IncidentResources {...scope} taskId={progress.data.repair_task_id} canApprove={list.can_approve} />}
    </section>
  );
}

function IncidentSummary({ detail, nav, items, onSelect }: {
  detail: IncidentDetail; nav: AppNavigation; items: Incident[]; onSelect: (id: string) => void;
}) {
  const { incident, deployment_id, active_operation_id } = detail;
  const { previous_id, resolved_at, closed_at } = incident;
  const next = items.find(item => item.previous_id === incident.incident_id);
  const operation = (id: string) => <IdChip value={id}
    onClick={() => nav.openOperation({ kind: "deployment", operationId: id, autoQuery: true })} />;
  return (
    <section className="ch-card">
      <KeyValueGrid items={[
        { label: "处理进度", value: <StatusBadge value={incident.status} label={states[incident.status]} /> },
        { label: "处理人", value: incident.owner_id ?? "暂未认领" },
        { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
        { label: "环境", value: <IdChip value={incident.environment_id} onClick={() => nav.openObject(incident.binding_id)} /> },
        { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
        { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
        ...(resolved_at ? [{ label: "业务恢复", value: <TimeText value={resolved_at} /> }] : []),
        ...(closed_at ? [{ label: "关闭故障", value: <TimeText value={closed_at} /> }] : []),
        { label: "关联部署", value: deployment_id ? operation(deployment_id) : "暂无" },
        { label: "未决操作", value: active_operation_id ? operation(active_operation_id) : "无" },
        ...(previous_id ? [{ label: "上次故障", value: <IdChip value={previous_id} onClick={() => onSelect(previous_id)} /> }] : []),
        ...(next ? [{ label: "关闭后复发", value: <IdChip value={next.incident_id} onClick={() => onSelect(next.incident_id)} /> }] : []),
      ]} />
    </section>
  );
}

function IncidentNotifications({ items, disabledReason, onAck }: {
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

function IncidentEvidence({ detail }: { detail: IncidentDetail }) {
  const { drift, samples, policy, incident } = detail;
  const { settings } = policy;
  return (
    <>
      {drift && <DriftSummary drift={drift} title={incident.source === "drift" ? "发现故障时的版本核对" : undefined} />}
      <section className="ch-card">
        <h3 className="ch-section-title">探测时间线 · {sources[settings.source]} · 故障发生时的策略 r{policy.revision}</h3>
        <div>
          <strong>{settingsText(settings)}</strong>
          <div className="ch-muted">
            每 {settings.interval_seconds / 60} 分钟一次 · 连续失败 {settings.failure_threshold} 次告警 ·
            恢复观察 {settings.recovery_seconds / 60} 分钟 · 最多显示最近 40 次探测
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
