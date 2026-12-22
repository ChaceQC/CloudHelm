import { useEffect, useState } from "react";
import { formatLocalTime, shortenId } from "../lib/format";
import { incidentStates as states, probeSources as sources, type Incident, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { Project } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { resultText } from "./EnvironmentProbes";
import { IconCheckCircle, IconChevronDown, IconRefresh, IconShieldAlert } from "./Icons";
import {
  IncidentEvidence, IncidentNotifications, IncidentSummary, type IncidentDetail,
} from "./IncidentDetailsSubsections";
import { IncidentEvidenceWindow } from "./IncidentEvidenceWindow";
import { IncidentInvestigation } from "./IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "./IncidentRepair";
import { IncidentResources } from "./IncidentResources";
import { IncidentRestarts } from "./IncidentRestarts";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, SegmentedControl, StatusBadge, TimeText } from "./Primitives";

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

interface InvestigationSummary {
  report: {
    release_id: string | null;
    generated_at: string;
    evidence: string[];
    inferences: string[];
    unknowns: string[];
    suggestions: string[];
    recommendation: "request_restart" | "request_repair" | "inspect" | "inspect_entry";
  };
  run_state: string | null;
  agent_summary: string | null;
  agent_requested_action: "request_restart" | "request_repair" | null;
}

export function ProjectIncidents({ hub, nav, project, initialId, onBack }: {
  hub: Hub; nav: AppNavigation; project: Project; initialId: string; onBack?: () => void;
}) {
  const [id, select] = useState(initialId);
  const [reload, setReload] = useState(0);
  const route = `/api/projects/${encodeURIComponent(project.project_id)}/incidents`;
  const { data, error } = useIncidentQuery<IncidentList>(hub, route, reload);

  useEffect(() => {
    if (initialId) select(initialId);
  }, [initialId]);

  useEffect(() => {
    if (!id && data?.items.length) {
      const current = data.items.find(item => item.status !== "closed") ?? data.items[0];
      select(current.incident_id);
    }
  }, [data, id]);

  useEffect(() => {
    if (hub.connection !== "live") return;
    const timer = setInterval(() => setReload(n => n + 1), 25_000);
    return () => clearInterval(timer);
  }, [hub.connection]);

  return (
    <div className="ch-split">
      <section className="ch-list-pane" aria-label="线上故障列表">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <h1 className="ch-list-title">运维与故障</h1>
            <div className="ch-btn-group">
              {onBack && <ActionButton size="sm" onClick={onBack}>返回</ActionButton>}
              <ActionButton size="sm" onClick={() => setReload(n => n + 1)}>
                <IconRefresh size={12} />
                <span>刷新</span>
              </ActionButton>
            </div>
          </div>
          {data && !data.webhook_configured && (
            <span className="ch-muted" style={{ fontSize: 11 }}>尚未配置外部 Webhook 告警渠道（桌面端仍实时展示）</span>
          )}
        </div>

        <div className="ch-list-scroll">
          {data?.items.map(item => (
            <button
              key={item.incident_id}
              type="button"
              onClick={() => select(item.incident_id)}
              className={`ch-list-row ${id === item.incident_id ? "selected" : ""}`}
              aria-pressed={id === item.incident_id}
            >
              <div className="ch-row-top">
                <span className="ch-row-title">{item.impact}</span>
                <StatusBadge value={item.status} label={states[item.status]} />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">{item.environment_id}</span>
                <span>{item.severity === "critical" ? "严重" : "告警"}</span>
              </div>
              <div className="ch-row-meta">
                <span>发现于 {formatLocalTime(item.first_failed_at)}</span>
                <span>{item.owner_id ? shortenId(item.owner_id, 6, 4) : item.status === "closed" ? "已关闭" : "待处理"}</span>
              </div>
            </button>
          ))}
          {data && data.items.length === 0 && (
            <EmptyState
              icon={<IconCheckCircle size={20} />}
              title="线上运行正常，暂无故障"
              description="当探测发现服务异常或版本漂移时，故障会自动汇总到这里并拉起只读诊断。"
            />
          )}
        </div>
      </section>

      {error ? (
        <div className="ch-single-pane"><ErrorNotice code={error} prefix="读取故障列表失败" /></div>
      ) : !data || (!id && data.items.length > 0) ? (
        <div className="ch-single-pane"><EmptyState title="正在读取故障记录…" /></div>
      ) : !id ? (
        <div className="ch-single-pane">
          <EmptyState
            icon={<IconShieldAlert size={22} />}
            title="当前项目暂无线上故障"
            description="系统持续监测所有已绑定环境的容器状态与 HTTP 探针；一旦发现异常，会自动完成初诊和运维 Agent 只读调查，并把建议操作推送到此处与首页待办。"
          />
        </div>
      ) : (
        <IncidentPane
          key={id}
          hub={hub}
          nav={nav}
          list={data}
          onSelect={select}
          onRefresh={() => setReload(n => n + 1)}
          route={`${route}/${encodeURIComponent(id)}`}
          reload={reload}
        />
      )}
    </div>
  );
}

function IncidentPane({ hub, nav, list, onSelect, onRefresh, route, reload }: {
  hub: Hub; nav: AppNavigation; list: IncidentList; onSelect: (id: string) => void;
  onRefresh: () => void; route: string; reload: number;
}) {
  const { data, error } = useIncidentQuery<IncidentDetail>(hub, route, reload);
  const progress = useIncidentQuery<Progress>(hub, route + "/repair-progress", reload);
  const investigation = useIncidentQuery<InvestigationSummary>(hub, route + "/investigation", reload);
  const [actionError, setActionError] = useState("");
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [tab, setTab] = useState("timeline");
  const [restartOpen, setRestartOpen] = useState(false);
  const [repairOpen, setRepairOpen] = useState(false);
  const [criteria, setCriteria] = useState("");
  const [busyAction, setBusyAction] = useState<"restart" | "repair" | null>(null);

  if (error) return <div className="ch-single-pane"><ErrorNotice code={error} prefix="读取故障详情失败" /></div>;
  if (!data) return <div className="ch-single-pane"><EmptyState title="正在读取故障与自动诊断结论…" /></div>;

  const { incident, recovery, notifications, services } = data;
  const notesActions = services.includes("backend") && services.includes("postgres")
    && !data.probes.some(probe => probe.site);
  const scope = { incident, hub, nav, route, reload };
  const respondDisabledReason = list.can_respond ? hub.whyCannot() : "缺少故障处理权限";
  const isOpen = incident.status === "investigating" || incident.status === "observing";
  const inv = investigation.data;
  const releaseId = inv?.report.release_id ?? null;
  const suggested = inv?.agent_requested_action ?? inv?.report.recommendation;

  const canQuickRestart = incident.status === "investigating" && !!releaseId
    && hub.can("incident.respond") && hub.can("deployment.approve");
  const quickRestartDisabled = incident.status === "observing"
    ? "服务已恢复并进入观察期，当前无需重启后端"
    : incident.status !== "investigating"
      ? "只有处理中的故障可以重启后端"
      : !releaseId
        ? "故障未关联到已部署版本，请在下方排查日志与指标"
        : hub.whyCannot("incident.respond") ?? hub.whyCannot("deployment.approve");

  const hasRepair = Boolean(progress.data?.repair_task_id);
  const canQuickRepair = isOpen && !!releaseId && !hasRepair
    && hub.can("incident.respond")
    && hub.can("incident.request")
    && hub.can("task.command")
    && hub.can("project.manage")
    && hub.can("fact.archive");
  const quickRepairDisabled = hasRepair
    ? "该故障已有进行中的修复任务"
    : !isOpen
      ? "只有处理中的故障可以发起修复"
      : !releaseId
        ? "故障未关联到线上版本，无法定位代码提交"
        : hub.whyCannot("incident.respond")
          ?? hub.whyCannot("incident.request")
          ?? hub.whyCannot("task.command")
          ?? hub.whyCannot("project.manage")
          ?? hub.whyCannot("fact.archive");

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
    setActionError("");
    setBusyAction("restart");
    const outcome = await hub.command(`${route}/restarts/quick-approve`, { incident_revision: incident.revision });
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

  return (
    <section className="ch-single-pane" aria-label="故障决策与排查">
      <div className="ch-events-toolbar">
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <h2 className="ch-detail-title">
            <StatusBadge
              value={incident.severity === "critical" ? "failed" : "blocked"}
              label={incident.severity === "critical" ? "严重故障" : "告警"}
            />
            <span>{incident.impact}</span>
          </h2>
          <div className="ch-detail-subtitle">
            <span>环境 <strong>{incident.environment_id}</strong></span>
            <span>·</span>
            <StatusBadge value={incident.status} label={states[incident.status]} />
            <span>·</span>
            <span>发现于 <TimeText value={incident.opened_at} /></span>
            {releaseId && (
              <>
                <span>·</span>
                <IdChip value={releaseId} label="线上版本" onClick={() => nav.openObject(releaseId)} />
              </>
            )}
          </div>
        </div>

        <div className="ch-btn-group">
          {incident.status === "resolved" && (
            <ActionButton
              variant="primary"
              disabled={!!respondDisabledReason || recovery.length > 0}
              disabledReason={respondDisabledReason ?? "环境尚未满足持续恢复条件"}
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

      {actionError && <ErrorNotice code={actionError} prefix="故障处置失败" />}

      {/* First-screen decision card: preset diagnosis + Ops Agent conclusion + two primary actions */}
      <section className="ch-card ch-incident-decision-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <h3 className="ch-section-title">自动诊断与处置建议</h3>
          {inv?.run_state && (
            <StatusBadge
              value={inv.run_state}
              label={
                inv.run_state === "succeeded" ? "运维 Agent 调查已完成"
                  : inv.run_state === "running" || inv.run_state === "queued" ? "运维 Agent 正在调查…"
                    : "运维 Agent 调查已结束"
              }
            />
          )}
        </div>

        {inv ? (
          <div className="ch-form-stack">
            {inv.report.inferences.length > 0 && (
              <div>
                <strong>预设诊断推断：</strong>
                <span>{inv.report.inferences.join("；")}</span>
              </div>
            )}
            {inv.report.suggestions.length > 0 && (
              <div className="ch-muted">
                <strong>初步建议：</strong>{inv.report.suggestions.join("；")}
              </div>
            )}
            {inv.agent_summary && (
              <Callout tone="info" title="运维 Agent 只读调查结论">
                <div style={{ whiteSpace: "pre-wrap" }}>{inv.agent_summary}</div>
              </Callout>
            )}
          </div>
        ) : (
          <p className="ch-muted" style={{ margin: 0 }}>正在读取预设诊断与运维 Agent 调查结论…</p>
        )}

        {isOpen && (notesActions || !incident.owner_id) && (
          <div className="ch-incident-actions-bar">
            {notesActions && <ActionButton
              variant={canQuickRestart && suggested === "request_restart" ? "danger" : "default"}
              disabled={!canQuickRestart || busyAction !== null}
              disabledReason={quickRestartDisabled}
              onClick={() => setRestartOpen(true)}
            >
              {busyAction === "restart" ? "正在提交重启…" : "批准重启后端"}
            </ActionButton>}
            {notesActions && <ActionButton
              variant={suggested === "request_repair" ? "primary" : "default"}
              disabled={!canQuickRepair || busyAction !== null}
              disabledReason={quickRepairDisabled}
              onClick={() => setRepairOpen(true)}
            >
              {busyAction === "repair" ? "正在启动修复…" : "发起自动修复"}
            </ActionButton>}
            {!incident.owner_id && (
              <ActionButton
                size="sm"
                disabled={!!respondDisabledReason}
                disabledReason={respondDisabledReason}
                onClick={() => void respond({ action: "claim" })}
              >
                仅认领故障
              </ActionButton>
            )}
          </div>
        )}
      </section>

      {/* Recovery & live probes strip */}
      <section className="ch-card">
        <div className="ch-section-head">
          <h3 className="ch-section-title">恢复进度与探测状态</h3>
          {incident.status === "closed" ? (
            <StatusBadge value="passed" label="已关闭" />
          ) : recovery.length === 0 ? (
            <StatusBadge value="passed" label="已满足持续恢复条件" />
          ) : (
            <StatusBadge value="warn" label={`待满足 ${recovery.length} 项恢复条件`} />
          )}
        </div>
        {incident.status !== "closed" && recovery.length > 0 && (
          <Callout tone="warn" title="持续恢复观察条件">
            {recovery.map(line => <div key={line}>{line}</div>)}
          </Callout>
        )}
        <KeyValueGrid items={data.probes.map(({ source, available, coverage, latest, policy }) => ({
          label: sources[source],
          value: !available ? "入口不可用" : !policy ? "未配置探测" : !latest ? "等待探测" : (
            <>{coverage === "stale" ? "结果已过期" : resultText(latest.result)}<br /><TimeText value={latest.observed_at} /></>
          ),
        }))} />
      </section>

      {progress.error && <ErrorNotice code={progress.error} prefix="查询修复进度失败" />}
      {progress.data?.repair_task_id && <RepairProgress nav={nav} progress={progress.data} />}

      {/* Collapsible deep-dive section wrapping the 6 detailed tabs */}
      <details
        className="ch-disclosure"
        open={detailsOpen}
        onToggle={e => setDetailsOpen(e.currentTarget.open)}
      >
        <summary>
          <span>排查详情与历史记录（通知、探测、诊断与运行日志）</span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <IncidentSummary detail={data} nav={nav} items={list.items} onSelect={onSelect} />
          <SegmentedControl
            value={tab}
            onChange={setTab}
            ariaLabel="排查详情分类"
            options={[
              { value: "timeline", label: "通知与探测" },
              { value: "diagnosis", label: "完整诊断与调查" },
              { value: "evidence", label: "日志与指标" },
              ...(notesActions ? [
                { value: "restarts", label: "重启记录" },
                { value: "repair", label: "修复详情" },
              ] : []),
              { value: "resources", label: "排队与预算" },
            ]}
          />
          {tab === "timeline" && <>
            <IncidentNotifications
              items={notifications}
              disabledReason={respondDisabledReason}
              onAck={notification_id => void respond({ action: "acknowledge", notification_id })}
            />
            <IncidentEvidence detail={data} />
          </>}
          {tab === "diagnosis" && (
            <IncidentInvestigation
              {...scope}
              notesActions={notesActions}
              canRequest={list.can_request}
              progress={progress.data}
              onReview={next => { setTab(next); setDetailsOpen(true); }}
            />
          )}
          {tab === "evidence" && <IncidentEvidenceWindow {...scope} services={services} />}
          {notesActions && tab === "restarts" && <IncidentRestarts {...scope} />}
          {notesActions && tab === "repair" && <IncidentRepair {...scope} canRequest={list.can_request} />}
          {tab === "resources" && progress.data && (
            <IncidentResources {...scope} taskId={progress.data.repair_task_id} canApprove={list.can_approve} />
          )}
        </div>
      </details>

      <ConfirmDialog
        open={notesActions && restartOpen}
        title={`确认批准重启「${incident.environment_id}」后端？`}
        confirmLabel="确认批准重启"
        busy={busyAction === "restart"}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              将按线上原镜像原地重启后端容器，期间应用读写会短暂中断，前端和数据库保持运行。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>
              此操作会在同一事务内自动补齐故障认领与未确认通知，并立即下发重启审批。
            </p>
          </div>
        }
        onCancel={() => { if (!busyAction) setRestartOpen(false); }}
        onConfirm={() => { void quickApproveRestart(); }}
      />

      <ConfirmDialog
        open={notesActions && repairOpen}
        title={`基于线上版本为「${incident.environment_id}」发起自动修复？`}
        confirmLabel="确认发起自动修复"
        danger={false}
        busy={busyAction === "repair"}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              系统会自动认领故障、确认通知、核对线上实际版本、创建维护分支并直接启动后台自动开发、验收和打包流程。
            </p>
            <label className="ch-field">
              <span className="ch-field-label">补充验收要求（可选）</span>
              <textarea
                className="ch-textarea"
                rows={3}
                maxLength={2048}
                placeholder="留空则根据故障现场与诊断报告自动生成验收说明"
                value={criteria}
                onChange={e => setCriteria(e.target.value)}
              />
            </label>
          </div>
        }
        onCancel={() => { if (!busyAction) setRepairOpen(false); }}
        onConfirm={() => { void quickStartRepair(); }}
      />
    </section>
  );
}
