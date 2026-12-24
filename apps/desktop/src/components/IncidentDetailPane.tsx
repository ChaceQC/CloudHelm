import { useEffect, useState } from "react";
import { formatLocalTime } from "../lib/format";
import { incidentStates as states, type Incident as LegacyIncident, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { INCIDENT_SOURCE_LABELS, PROBE_SOURCE_LABELS } from "../lib/status";
import type { IncidentDetailView, IncidentView, NotificationDeliveryView } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { DriftSummary } from "./DriftSummary";
import { resultText, settingsText } from "./EnvironmentProbes";
import { IconAlert, IconClose } from "./Icons";
import { IncidentEvidenceWindow } from "./IncidentEvidenceWindow";
import { IncidentInvestigation } from "./IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "./IncidentRepair";
import { IncidentResources } from "./IncidentResources";
import { IncidentRestarts } from "./IncidentRestarts";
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

interface InvestigationSummary {
  report: {
    release_id: string | null;
    recommendation: "request_restart" | "request_repair" | "inspect" | "inspect_entry";
  };
  run_state: string | null;
  agent_requested_action: "request_restart" | "request_repair" | null;
}

type IncidentTab = "diagnosis" | "evidence" | "probes" | "remediation" | "resources";

function pickDefaultServices(services: string[], affected?: string[]): string[] {
  const fromAffected = (affected ?? []).filter(s => services.includes(s));
  if (fromAffected.length > 0) return fromAffected;
  return services.slice(0, 1);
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
  const { data, error } = useIncidentQuery<IncidentDetailView>(hub, route, reload);
  const progress = useIncidentQuery<Progress>(hub, `${route}/repair-progress`, reload);
  const investigation = useIncidentQuery<InvestigationSummary>(hub, `${route}/investigation`, reload);

  const [tab, setTab] = useState<IncidentTab>("diagnosis");
  const [actionError, setActionError] = useState("");
  const [restartOpen, setRestartOpen] = useState(false);
  const [selectedServices, setSelectedServices] = useState<string[]>([]);
  const [repairOpen, setRepairOpen] = useState(false);
  const [criteria, setCriteria] = useState("");
  const [busyAction, setBusyAction] = useState<"restart" | "repair" | null>(null);

  useEffect(() => {
    if (!restartOpen || !data) return;
    setSelectedServices(pickDefaultServices(data.services, data.incident.affected_services));
  }, [restartOpen, data?.incident.incident_id]);

  if (error) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll"><ErrorNotice code={error} prefix="读取故障详情失败" /></div>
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
  const respondDisabledReason = list.can_respond ? hub.whyCannot() : "没有故障处理权限";
  const isOpen = incident.status === "investigating" || incident.status === "observing";
  const inv = investigation.data;
  const releaseId = inv?.report.release_id ?? null;
  const suggested = inv?.agent_requested_action ?? inv?.report.recommendation;

  const canQuickRestart = incident.status === "investigating" && !!releaseId && services.length > 0
    && hub.can("incident.respond") && hub.can("deployment.approve");
  const quickRestartDisabled = incident.status === "observing"
    ? "服务已进入恢复观察期，暂无需重启"
    : incident.status !== "investigating"
      ? "只有排查中的故障可重启"
      : !releaseId
        ? "未关联线上版本"
        : services.length === 0
          ? "当前环境暂无可重启的服务"
          : hub.whyCannot("incident.respond") ?? hub.whyCannot("deployment.approve");

  const hasRepair = Boolean(progress.data?.repair_task_id);
  const canQuickRepair = isOpen && !!releaseId && !hasRepair
    && hub.can("incident.respond")
    && hub.can("incident.request")
    && hub.can("task.command")
    && hub.can("project.manage")
    && hub.can("fact.archive");
  const quickRepairDisabled = hasRepair
    ? "已有进行中的修复任务"
    : !isOpen
      ? "只有未关闭的故障可发起修复"
      : !releaseId
        ? "未关联线上版本"
        : hub.whyCannot("incident.respond")
          ?? hub.whyCannot("incident.request")
          ?? hub.whyCannot("task.command")
          ?? hub.whyCannot("project.manage")
          ?? hub.whyCannot("fact.archive");

  const unackedCount = notifications.filter(
    n => (n.change === "opened" || n.change === "escalated") && n.status === "delivered" && !n.acknowledged_at,
  ).length;

  const respond = async (body: { action: "claim" | "close" } | { action: "acknowledge"; notification_id: string }) => {
    setActionError("");
    const outcome = await hub.command(`${route}/actions`, body);
    if (outcome.ok) {
      onRefresh();
      void hub.refreshInbox();
    } else if (outcome.error) {
      setActionError(actionErrors[outcome.error] ?? outcome.error);
    }
  };

  const quickApproveRestart = async () => {
    if (selectedServices.length === 0) return;
    setActionError("");
    setBusyAction("restart");
    const outcome = await hub.command(`${route}/restarts/quick-approve`, {
      incident_revision: incident.revision,
      services: selectedServices,
    });
    setBusyAction(null);
    setRestartOpen(false);
    if (outcome.ok) {
      onRefresh();
      void hub.refreshInbox();
    } else if (outcome.error) {
      setActionError(outcome.error);
    }
  };

  const quickStartRepair = async () => {
    setActionError("");
    setBusyAction("repair");
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    const outcome = await hub.command(`${route}/repair/quick-start`, body);
    setBusyAction(null);
    setRepairOpen(false);
    if (outcome.ok) {
      setCriteria("");
      onRefresh();
      void hub.refreshInbox();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    } else if (outcome.error) {
      setActionError(outcome.error);
    }
  };

  const toggleRestartService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const nextIncident = list.items.find(item => item.previous_id === incident.incident_id);
  const operationChip = (id: string) => (
    <IdChip value={id} onClick={() => nav.openOperation({ kind: "deployment", operationId: id, autoQuery: true })} />
  );

  return (
    <article className="ch-detail-pane" aria-label="故障详情与处置">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <StatusBadge
                value={incident.severity === "critical" ? "failed" : "blocked"}
                label={incident.severity === "critical" ? "严重" : "告警"}
              />
              <span>{incident.impact}</span>
            </h2>
            <div className="ch-detail-subtitle">
              <span>环境 <strong>{incident.environment_id}</strong></span>
              <span>·</span>
              <StatusBadge value={incident.status} label={states[incident.status]} />
              <span>·</span>
              <span>来源 {INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source}</span>
              {incident.affected_services && incident.affected_services.length > 0 && (
                <>
                  <span>·</span>
                  <span>受影响服务 <strong className="ch-mono">{incident.affected_services.join("、")}</strong></span>
                </>
              )}
              <span>·</span>
              <span>发现于 <TimeText value={incident.opened_at} /></span>
              {releaseId && (
                <>
                  <span>·</span>
                  <IdChip value={releaseId} label="版本" onClick={() => nav.openObject(releaseId)} />
                </>
              )}
            </div>
          </div>

          <div className="ch-btn-group">
            {isOpen && (
              <>
                <ActionButton
                  size="sm"
                  variant={canQuickRestart && suggested === "request_restart" ? "danger" : "default"}
                  disabled={!canQuickRestart || busyAction !== null}
                  disabledReason={quickRestartDisabled}
                  onClick={() => setRestartOpen(true)}
                >
                  {busyAction === "restart" ? "重启中…" : "批准重启服务"}
                </ActionButton>
                <ActionButton
                  size="sm"
                  variant={suggested === "request_repair" ? "primary" : "default"}
                  disabled={!canQuickRepair || busyAction !== null}
                  disabledReason={quickRepairDisabled}
                  onClick={() => setRepairOpen(true)}
                >
                  {busyAction === "repair" ? "启动中…" : "发起修复"}
                </ActionButton>
              </>
            )}
            {isOpen && !incident.owner_id && (
              <ActionButton
                size="sm"
                disabled={!!respondDisabledReason}
                disabledReason={respondDisabledReason}
                onClick={() => void respond({ action: "claim" })}
              >
                认领
              </ActionButton>
            )}
            {incident.status === "resolved" && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!!respondDisabledReason || recovery.length > 0}
                disabledReason={respondDisabledReason ?? "还没满足持续恢复条件"}
                onClick={() => void respond({ action: "close" })}
              >
                关闭故障
              </ActionButton>
            )}
            <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id)}>
              查看环境
            </ActionButton>
          </div>
        </div>

        <div className="ch-incident-sticky-bar">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            {incident.status === "closed" ? (
              <StatusBadge value="passed" label="已关闭" />
            ) : recovery.length === 0 ? (
              <StatusBadge value="passed" label="已满足持续恢复" />
            ) : (
              <StatusBadge value="warn" label={`待满足 ${recovery.length} 项恢复条件`} />
            )}
            {progress.data?.repair_task_id && (
              <button
                type="button"
                className="ch-id-chip-jump"
                style={{ fontSize: 12 }}
                onClick={() => setTab("remediation")}
              >
                修复任务进行中
              </button>
            )}
          </div>
          <div className="ch-incident-probe-pills">
            {data.probes.map(({ probe_key, source, available, coverage, latest, policy }) => {
              const summary = !available
                ? "入口不可用"
                : !policy
                  ? "未配置"
                  : !latest
                    ? "等待探测"
                    : coverage === "stale"
                      ? "结果过期"
                      : resultText(latest.result);
              return (
                <span key={probe_key}>
                  <strong>{probe_key}</strong>（{PROBE_SOURCE_LABELS[source] ?? source}）：{summary}
                </span>
              );
            })}
          </div>
        </div>

        <div className="ch-tabs" role="tablist" aria-label="故障排查视图">
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "diagnosis"}
            onClick={() => setTab("diagnosis")}
          >
            <span>诊断与调查</span>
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
            aria-selected={tab === "remediation"}
            onClick={() => setTab("remediation")}
          >
            <span>重启与修复</span>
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
        {actionError && <ErrorNotice code={actionError} prefix="故障操作失败" />}

        {tab === "diagnosis" && (
          <>
            {incident.status !== "closed" && recovery.length > 0 && (
              <Callout tone="warn" title="待满足的恢复条件">
                {recovery.map(line => <div key={line}>{line}</div>)}
              </Callout>
            )}
            <IncidentInvestigation
              {...scope}
              canRequest={list.can_request}
              progress={progress.data}
              onReview={() => setTab("remediation")}
            />
          </>
        )}

        {tab === "evidence" && <IncidentEvidenceWindow {...scope} services={services} />}

        {tab === "probes" && (
          <div className="ch-form-stack">
            <section className="ch-card">
              <h3 className="ch-section-title">通知与人工确认</h3>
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
                        return (
                          <tr key={item.notification_id}>
                            <td title={item.notification_id}>
                              {notificationChanges[item.change]}<br />{formatLocalTime(item.created_at)}
                            </td>
                            <td className="ch-mono">{item.channel_id ?? "default"}</td>
                            <td>{item.recipient_id}</td>
                            <td>
                              {notificationDeliveries[item.status]} · 尝试 {item.attempts} 次
                              {item.delivered_at && <><br />{formatLocalTime(item.delivered_at)}</>}
                            </td>
                            <td>
                              {item.acknowledged_at ? (
                                <>{item.acknowledged_by} 已确认<br />{formatLocalTime(item.acknowledged_at)}</>
                              ) : !needsAck ? "无需确认" : item.status !== "delivered" ? "尚未确认" : (
                                <div className="ch-btn-group">
                                  待确认
                                  <ActionButton
                                    size="sm"
                                    variant="primary"
                                    disabled={!!respondDisabledReason}
                                    disabledReason={respondDisabledReason}
                                    onClick={() => void respond({ action: "acknowledge", notification_id: item.notification_id })}
                                  >
                                    确认收到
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
                    每 {data.policy.settings.interval_seconds} 秒一次 · 连续失败 {data.policy.settings.failure_threshold} 次告警 ·
                    恢复观察 {data.policy.settings.recovery_seconds} 秒 · 最多显示最近 40 次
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
                    <thead><tr><th>序号</th><th>探测时间</th><th>Hub 收到时间</th><th>探测结果</th></tr></thead>
                    <tbody>
                      {data.samples.map(sample => (
                        <tr key={`${sample.policy_id}:${sample.sequence}`}>
                          <td>#{sample.sequence}</td>
                          <td>{formatLocalTime(sample.observed_at)}</td>
                          <td>{formatLocalTime(sample.received_at)}</td>
                          <td><StatusBadge value={sample.result.passed ? "passed" : "failed"} /> {resultText(sample.result)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        )}

        {tab === "remediation" && (
          <div className="ch-form-stack">
            {progress.error && <ErrorNotice code={progress.error} prefix="查询修复进度失败" />}
            {progress.data?.repair_task_id && <RepairProgress nav={nav} progress={progress.data} />}
            <IncidentRestarts {...scope} services={services} />
            <IncidentRepair {...scope} canRequest={list.can_request} />
          </div>
        )}

        {tab === "resources" && (
          <div className="ch-form-stack">
            <section className="ch-card">
              <KeyValueGrid items={[
                { label: "处理人", value: incident.owner_id ?? "暂未认领" },
                { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
                { label: "故障来源", value: INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source },
                { label: "受影响服务", value: incident.affected_services?.length ? incident.affected_services.join("、") : "未指定" },
                { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
                { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
                ...(incident.resolved_at ? [{ label: "业务恢复", value: <TimeText value={incident.resolved_at} /> }] : []),
                ...(incident.closed_at ? [{ label: "关闭故障", value: <TimeText value={incident.closed_at} /> }] : []),
                { label: "关联部署", value: data.deployment_id ? operationChip(data.deployment_id) : "暂无" },
                { label: "进行中操作", value: data.active_operation_id ? operationChip(data.active_operation_id) : "无" },
                ...(incident.previous_id ? [{ label: "上次故障", value: <IdChip value={incident.previous_id} onClick={() => onSelect(incident.previous_id!)} /> }] : []),
                ...(nextIncident ? [{ label: "关闭后复发", value: <IdChip value={nextIncident.incident_id} onClick={() => onSelect(nextIncident.incident_id)} /> }] : []),
              ]} />
            </section>
            {progress.data ? (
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

      {restartOpen && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="批准重启服务"
          onClick={e => { if (e.target === e.currentTarget && !busyAction) setRestartOpen(false); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
                <span>确认批准重启「{incident.environment_id}」服务？</span>
              </h2>
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                disabled={busyAction === "restart"}
                aria-label="关闭"
                onClick={() => setRestartOpen(false)}
              >
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <p style={{ margin: 0 }}>选择需要按原镜像重启的服务，重启期间对应服务会短暂中断。</p>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {services.map(name => (
                  <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                    <input
                      type="checkbox"
                      checked={selectedServices.includes(name)}
                      disabled={busyAction === "restart"}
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
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={busyAction === "restart"} onClick={() => setRestartOpen(false)}>
                取消
              </button>
              <button
                type="button"
                className="ch-btn ch-btn-danger"
                disabled={busyAction === "restart" || selectedServices.length === 0}
                onClick={() => { void quickApproveRestart(); }}
              >
                {busyAction === "restart" ? "提交中…" : `确认重启（${selectedServices.length} 个服务）`}
              </button>
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={repairOpen}
        title={`基于线上版本为「${incident.environment_id}」发起修复？`}
        confirmLabel="发起修复"
        danger={false}
        busy={busyAction === "repair"}
        description={(
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              将基于当前线上版本创建修复任务并开始处理。
            </p>
            <label className="ch-field">
              <span className="ch-field-label">补充验收要求（可选）</span>
              <textarea
                className="ch-textarea"
                rows={3}
                maxLength={2048}
                placeholder="留空则按故障现场和诊断结果自动生成"
                value={criteria}
                onChange={e => setCriteria(e.target.value)}
              />
            </label>
          </div>
        )}
        onCancel={() => { if (!busyAction) setRepairOpen(false); }}
        onConfirm={() => { void quickStartRepair(); }}
      />
    </article>
  );
}
