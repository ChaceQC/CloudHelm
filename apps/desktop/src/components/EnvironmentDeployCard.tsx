import { useEffect, useState } from "react";
import { objectPath, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import { approvalExpiry } from "../lib/hubTime";
import type { AppNavigation } from "../lib/navigation";
import { STEP_KIND_LABELS } from "../lib/status";
import type {
  DeliveryObject, Deployment, EnvironmentView, InboxConfigNeeded, InboxPendingApproval, TargetListItemView,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { DeployedApp } from "./DeployedApp";
import {
  ATTENTION_PLAN_META,
  DeploymentAttentionCallout,
  pickAttentionPlan,
} from "./DeploymentAttentionCallout";
import { IconArrowUpRight, IconCheckCircle, IconChevronDown, IconRocket, IconServer } from "./Icons";
import { ApprovalChangeDetails, ApprovalDiffButton } from "./InboxDeliveryCards";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS: Record<string, string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

const PROBE_LABELS: Record<string, string> = {
  current: "正常",
  stale: "结果过期",
  missing: "未配置",
  unknown: "待核对",
};

export function EnvironmentDeployCard({
  hub,
  projectId,
  envObj,
  target,
  plans,
  latestReleaseId,
  inboxApproval,
  inboxConfig,
  highlighted = false,
  nav,
  onDeployOther,
}: {
  hub: Hub;
  projectId: string;
  envObj: DeliveryObject;
  target?: TargetListItemView;
  plans: DeliveryObject[];
  latestReleaseId?: string;
  inboxApproval?: InboxPendingApproval;
  inboxConfig?: InboxConfigNeeded;
  highlighted?: boolean;
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
}) {
  const [envDetail, setEnvDetail] = useState<EnvironmentView | null>(null);
  const [activeDeployment, setActiveDeployment] = useState<Deployment | null>(null);
  const [attentionDeployment, setAttentionDeployment] = useState<Deployment | null>(null);
  const [liveDeployment, setLiveDeployment] = useState<Deployment | null>(null);
  const [preset, setPreset] = useState<"auto" | "15" | "30" | "60">("auto");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approveError, setApproveError] = useState("");

  const bindingId = envObj.object_id;
  const captured = hub.snapshot?.captured_at;

  const envPlans = plans.filter(p => p.binding_id === bindingId);
  const runningPlan = envPlans.find(p =>
    p.status === "awaiting_remote_agent" || p.status === "execution_registered" || p.status === "needs_reconciliation",
  );
  const currentEnvRevision = envObj.revision;
  const attentionPlan = pickAttentionPlan(envPlans, envObj.operation_id, currentEnvRevision);
  const succeededPlan = currentEnvRevision > 0
    ? envPlans.find(p => p.status === "succeeded" && p.revision === currentEnvRevision)
    : undefined;

  useEffect(() => {
    let active = true;
    void hub.query<EnvironmentView>(objectPath(projectId, "environments", bindingId), () => active)
      .then(data => { if (active) setEnvDetail(data); })
      .catch(() => {});
    return () => { active = false; };
  }, [projectId, bindingId, captured]);

  useEffect(() => {
    if (!runningPlan) { setActiveDeployment(null); return; }
    let active = true;
    void hub.query<Deployment>(objectPath(projectId, "deployment-plans", runningPlan.object_id), () => active)
      .then(data => { if (active) setActiveDeployment(data); })
      .catch(() => {});
    return () => { active = false; };
  }, [projectId, runningPlan?.object_id, captured]);

  useEffect(() => {
    if (!attentionPlan) { setAttentionDeployment(null); return; }
    setAttentionDeployment(prev => (prev && prev.plan.object_id === attentionPlan.object_id ? prev : null));
    let active = true;
    void hub.query<Deployment>(objectPath(projectId, "deployment-plans", attentionPlan.object_id), () => active)
      .then(data => { if (active) setAttentionDeployment(data); })
      .catch(reason => { if (!sessionChanged(reason) && active) setAttentionDeployment(null); });
    return () => { active = false; };
  }, [projectId, attentionPlan?.object_id, captured]);

  useEffect(() => {
    if (!succeededPlan) { setLiveDeployment(null); return; }
    setLiveDeployment(prev => (prev && prev.plan.object_id === succeededPlan.object_id ? prev : null));
    let active = true;
    void hub.query<Deployment>(objectPath(projectId, "deployment-plans", succeededPlan.object_id), () => active)
      .then(data => { if (active) setLiveDeployment(data); })
      .catch(reason => { if (!sessionChanged(reason) && active) setLiveDeployment(null); });
    return () => { active = false; };
  }, [projectId, succeededPlan?.object_id, captured]);

  const envName = envDetail?.value?.environment_id ?? shortenId(bindingId, 14, 4);
  const targetName = envDetail?.value?.target_id ?? envObj.target_id ?? "未绑定节点";
  const currentReleaseId = envDetail?.observation?.state?.release_id ?? null;
  const obsStatus = envDetail?.observation_status ?? "missing";
  const nodeOnline = target ? target.heartbeat_status === "online" : obsStatus === "current";
  const hasNewerRelease = !!latestReleaseId && latestReleaseId !== currentReleaseId;
  const services = Object.entries(envDetail?.observation?.state?.services ?? {});
  const attentionStatus = attentionPlan?.status ?? null;
  const attentionMeta = attentionStatus ? ATTENTION_PLAN_META[attentionStatus] : undefined;

  const approveDisabledReason = inboxApproval
    ? (!inboxApproval.can_approve
        ? "当前账号没有批准部署的权限"
        : hub.whyCannot("deployment.approve")
          ?? (!inboxApproval.readiness_ready ? "预检未通过或尚未完成，请查看计划详情" : undefined))
    : undefined;

  const approvePending = async () => {
    if (!inboxApproval) return;
    setApproveError("");
    setApproving(true);
    const body: Record<string, unknown> = { plan_digest: inboxApproval.plan_digest };
    if (preset !== "auto") {
      body.expires_at = approvalExpiry(Date.parse(inboxApproval.start_before), Number(preset), hub.now());
    }
    const route = `${objectPath(projectId, "deployment-plans", inboxApproval.plan_id)}/approvals`;
    const outcome = await hub.command(route, body);
    setApproving(false);
    setConfirmOpen(false);
    if (outcome.ok) void hub.refreshInbox();
    else if (outcome.error) setApproveError(outcome.error);
  };

  return (
    <article
      id={`env-card-${bindingId}`}
      className={`ch-card ch-env-card${highlighted ? " ch-env-card-highlight" : ""}`}
    >
      <div className="ch-env-card-head">
        <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <IconServer size={15} />
            <h2 className="ch-section-title">{envName}</h2>
            <StatusBadge
              value={nodeOnline ? "online" : target?.heartbeat_status ?? obsStatus}
              label={nodeOnline ? "节点在线" : obsStatus === "stale" ? "心跳过期" : "等待上报"}
            />
            {attentionStatus && attentionMeta && (
              <StatusBadge value={attentionStatus} label={attentionMeta.badge} />
            )}
            {inboxApproval && <StatusBadge value="approval_pending" label="有待批准部署" />}
            {runningPlan && <StatusBadge value="running" label="部署执行中" />}
            {!inboxApproval && !runningPlan && !attentionPlan && hasNewerRelease && (
              <span className="ch-code-tag">有新版本可发布</span>
            )}
          </div>
          <div className="ch-detail-subtitle">
            <span>目标节点 <strong className="ch-mono">{targetName}</strong></span>
            <span>·</span>
            <span>环境修订 r{currentEnvRevision}</span>
            {envDetail?.observation?.observed_at && (
              <>
                <span>·</span>
                <span>最近上报 <TimeText value={envDetail.observation.observed_at} /></span>
              </>
            )}
          </div>
        </div>

        <div className="ch-btn-group">
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDeployOther(bindingId)}>
            <IconRocket size={12} />
            <span>部署其他版本</span>
          </button>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openObject(bindingId)}>
            <span>环境与探测</span>
            <IconArrowUpRight size={12} />
          </button>
        </div>
      </div>

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">当前线上版本</span>
          <span className="ch-stat-value">
            {currentReleaseId
              ? <IdChip value={currentReleaseId} onClick={() => nav.openObject(currentReleaseId)} />
              : <span className="ch-muted">尚未部署</span>}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">最新可用 Release</span>
          <span className="ch-stat-value">
            {latestReleaseId
              ? <IdChip value={latestReleaseId} onClick={() => nav.openObject(latestReleaseId)} />
              : <span className="ch-muted">暂无版本</span>}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">服务运行情况</span>
          <span className="ch-stat-value">
            {services.length > 0
              ? `${services.filter(([, s]) => s.state === "running").length} / ${services.length} 运行中`
              : <span className="ch-muted">暂无服务</span>}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">健康探测</span>
          <span className="ch-stat-value" style={{ fontSize: 12 }}>
            {envDetail?.probe_coverage
              ? `机内 ${PROBE_LABELS[envDetail.probe_coverage.internal_http] ?? envDetail.probe_coverage.internal_http} · 机外 ${PROBE_LABELS[envDetail.probe_coverage.external_http] ?? envDetail.probe_coverage.external_http}`
              : <span className="ch-muted">读取中…</span>}
          </span>
        </div>
      </div>

      {attentionPlan && (
        <DeploymentAttentionCallout plan={attentionPlan} deployment={attentionDeployment} nav={nav} />
      )}

      {liveDeployment
        && liveDeployment.status === "succeeded"
        && liveDeployment.execution_revision === liveDeployment.environment_revision && (
        <DeployedApp hub={hub} deployment={liveDeployment} />
      )}

      {activeDeployment && (
        <div className="ch-card-subtle">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <strong>正在执行部署</strong>
              <StatusBadge value={activeDeployment.status} />
            </div>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(activeDeployment.plan.object_id)}>
              查看执行步骤
            </button>
          </div>
          <div className="ch-workflow-steps">
            {activeDeployment.step_progress.map((step, idx) => (
              <span key={step.step_id} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <span className={`ch-step-pill ${step.status === "succeeded" ? "done" : step.status === "running" || step.status === "permit_issued" ? "active" : step.status === "failed_known" || step.status === "unknown" ? "warn" : "pending"}`}>
                  <span className="ch-step-pill-num">{idx + 1}</span>
                  <span>{STEP_KIND_LABELS[step.step_id] ?? step.step_id}</span>
                </span>
                {idx < activeDeployment.step_progress.length - 1 && <span className="ch-step-sep">→</span>}
              </span>
            ))}
          </div>
        </div>
      )}

      {inboxApproval && (
        <div className="ch-env-approval-box">
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong>待批准部署：{inboxApproval.task_title}</strong>
              <StatusBadge
                value={inboxApproval.readiness_ready ? "passed" : inboxApproval.readiness ? "failed" : "pending"}
                label={inboxApproval.readiness_ready ? "L3 预检全绿" : inboxApproval.readiness ? "预检未通过" : "待预检"}
              />
            </div>
            <div className="ch-btn-group">
              <ApprovalDiffButton hub={hub} nav={nav} taskId={inboxApproval.task_id} />
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(inboxApproval.plan_id)}>
                完整计划详情
              </button>
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!!approveDisabledReason || approving}
                disabledReason={approveDisabledReason}
                onClick={() => setConfirmOpen(true)}
              >
                <IconCheckCircle size={13} />
                <span>{approving ? "批准中…" : "批准部署"}</span>
              </ActionButton>
            </div>
          </div>

          <p style={{ margin: 0, fontSize: 13 }}>{inboxApproval.change_summary}</p>
          <div className="ch-inbox-meta-row">
            <span>提交 <span className="ch-code-inline">{inboxApproval.source_commit.slice(0, 8)}</span></span>
            {inboxApproval.services && inboxApproval.services.length > 0 && (
              <span>影响服务：{inboxApproval.services.join("、")}</span>
            )}
            <span>
              {inboxApproval.has_database_migration
                ? `数据库迁移：${inboxApproval.from_database_revision ?? "空"} → ${inboxApproval.target_database_revision}`
                : "无数据库迁移"}
            </span>
          </div>

          <ApprovalChangeDetails item={inboxApproval} />

          {inboxApproval.readiness && (
            <details className="ch-disclosure">
              <summary>
                <span>
                  自动预检明细（{inboxApproval.readiness.checks.filter(c => c.passed).length}/{inboxApproval.readiness.checks.length} 通过）
                </span>
                <IconChevronDown size={13} />
              </summary>
              <div className="ch-disclosure-body ch-checklist">
                {inboxApproval.readiness.checks.map((chk, idx) => (
                  <div key={`${chk.kind}-${chk.role ?? idx}`} className="ch-check-row">
                    <span>
                      <strong>{CHECK_LABELS[chk.kind] ?? chk.kind}</strong>
                      {chk.role ? ` · ${chk.role}` : ""}：{chk.detail}
                    </span>
                    <StatusBadge value={chk.passed ? "passed" : "failed"} label={chk.passed ? "通过" : "未通过"} />
                  </div>
                ))}
              </div>
            </details>
          )}
          {approveError && <ErrorNotice code={approveError} prefix="批准部署失败" />}
        </div>
      )}

      {inboxConfig && (
        <div className="ch-card-subtle">
          <strong style={{ color: "var(--warn-fg)" }}>新版本需要补充配置：{inboxConfig.task_title}</strong>
          <p className="ch-muted" style={{ margin: 0 }}>{inboxConfig.summary}</p>
          <MissingConfigForm
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            releaseId={inboxConfig.release_id}
            missingParameters={inboxConfig.missing_parameters ?? []}
            missingSecretSlots={inboxConfig.missing_secret_slots ?? []}
            availableSecretRefs={inboxConfig.available_secret_refs ?? []}
            disabledReason={!inboxConfig.can_manage ? "需要项目管理权限" : hub.whyCannot("project.manage")}
          />
        </div>
      )}

      {inboxApproval && (
        <ConfirmDialog
          open={confirmOpen}
          title={`确认批准部署到「${envName}」？`}
          confirmLabel="确认批准并开始部署"
          danger={false}
          busy={approving}
          description={
            <div className="ch-form-stack">
              <p style={{ margin: 0 }}>{inboxApproval.change_summary}</p>
              <div className="ch-field">
                <span className="ch-field-label">批准有效期</span>
                <div className="ch-preset-row">
                  {([
                    ["auto", "默认（30 分钟内自动计算）"],
                    ["15", "15 分钟"],
                    ["30", "30 分钟"],
                    ["60", "60 分钟"],
                  ] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      className={`ch-preset-btn ${preset === key ? "active" : ""}`}
                      onClick={() => setPreset(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          }
          onCancel={() => { if (!approving) setConfirmOpen(false); }}
          onConfirm={() => { void approvePending(); }}
        />
      )}
    </article>
  );
}
