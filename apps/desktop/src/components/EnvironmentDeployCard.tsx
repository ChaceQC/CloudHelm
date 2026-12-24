import { useEffect, useState } from "react";
import { objectPath, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import { approvalExpiry } from "../lib/hubTime";
import type { AppNavigation, EnvDetailTab } from "../lib/navigation";
import { STEP_KIND_LABELS } from "../lib/status";
import type {
  DeliverySummaryItem, Deployment, EnvironmentView, InboxConfigNeeded, InboxPendingApproval, TargetListItemView,
} from "../types";
import type { Hub } from "../useHub";
import { BackupViewer } from "./BackupViewer";
import { ConfirmDialog } from "./ConfirmDialog";
import { DeployedApp } from "./DeployedApp";
import {
  ATTENTION_PLAN_META,
  DeploymentAttentionCallout,
  pickAttentionPlan,
} from "./DeploymentAttentionCallout";
import { EnvironmentPlansTab } from "./EnvironmentPlansTab";
import { EnvironmentProbes } from "./EnvironmentProbes";
import { EnvironmentSecretsPanel } from "./EnvironmentSecretsPanel";
import { IconArrowUpRight, IconCheckCircle, IconChevronDown, IconRocket, IconServer } from "./Icons";
import { ApprovalChangeDetails, ApprovalDiffButton } from "./InboxDeliveryCards";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";
import { ServiceLiveLogs } from "./ServiceLiveLogs";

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

type EnvTab = EnvDetailTab;

export function EnvironmentDeployCard({
  hub,
  projectId,
  envObj,
  initialEnvDetail,
  target,
  plans,
  latestReleaseId,
  inboxApproval,
  inboxConfig,
  nav,
  onDeployOther,
}: {
  hub: Hub;
  projectId: string;
  envObj: DeliverySummaryItem;
  initialEnvDetail?: EnvironmentView;
  target?: TargetListItemView;
  plans: DeliverySummaryItem[];
  latestReleaseId?: string;
  inboxApproval?: InboxPendingApproval;
  inboxConfig?: InboxConfigNeeded;
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
}) {
  const [tab, setTab] = useState<EnvTab>("status");
  const [envDetail, setEnvDetail] = useState<EnvironmentView | null>(initialEnvDetail ?? null);
  const [activeDeployment, setActiveDeployment] = useState<Deployment | null>(null);
  const [attentionDeployment, setAttentionDeployment] = useState<Deployment | null>(null);
  const [liveDeployment, setLiveDeployment] = useState<Deployment | null>(null);
  const [preset, setPreset] = useState<"auto" | "15" | "30" | "60">("auto");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approveError, setApproveError] = useState("");
  const [reworking, setReworking] = useState(false);
  const [reworkError, setReworkError] = useState("");
  const [probesReload, setProbesReload] = useState(0);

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
    if (initialEnvDetail) setEnvDetail(initialEnvDetail);
  }, [initialEnvDetail]);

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
  const serviceNames = services.length > 0
    ? services.map(([name]) => name)
    : (liveDeployment?.plan.value.step_inputs.service_update.order ?? []);
  const attentionStatus = attentionPlan?.status ?? null;
  const attentionMeta = attentionStatus ? ATTENTION_PLAN_META[attentionStatus] : undefined;

  const approveDisabledReason = inboxApproval
    ? (!inboxApproval.can_approve
        ? "没有批准部署的权限"
        : hub.whyCannot("deployment.approve")
          ?? (!inboxApproval.readiness_ready ? "部署前预检尚未通过，请查看计划详情" : undefined))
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

  const reworkDisabledReason = hub.whyCannot("project.manage")
    ?? hub.whyCannot("task.command")
    ?? hub.whyCannot("workspace.write");

  const startDeploymentRework = async (planId: string) => {
    setReworkError("");
    setReworking(true);
    const route = `${objectPath(projectId, "deployment-plans", planId)}/rework`;
    const outcome = await hub.command(route, { collaboration_mode: "single" });
    setReworking(false);
    const taskId = outcome.receipt?.result?.task_id;
    if (outcome.ok && typeof taskId === "string" && taskId) {
      void hub.refresh();
      nav.openTask(taskId, "overview");
    } else if (outcome.error) {
      setReworkError(outcome.error);
    }
  };

  const envBaseRoute = objectPath(projectId, "environments", bindingId);

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <IconServer size={16} />
              <span>{envName}</span>
              <StatusBadge
                value={nodeOnline ? "online" : target?.heartbeat_status ?? obsStatus}
                label={nodeOnline ? "节点在线" : obsStatus === "stale" ? "心跳过期" : "等待上报"}
              />
              {attentionStatus && attentionMeta && (
                <StatusBadge value={attentionStatus} label={attentionMeta.badge} />
              )}
              {inboxApproval && <StatusBadge value="approval_pending" label="待批准部署" />}
              {runningPlan && <StatusBadge value="running" label="部署中" />}
              {!inboxApproval && !runningPlan && !attentionPlan && hasNewerRelease && (
                <span className="ch-code-tag">有新版本</span>
              )}
            </h2>
            <div className="ch-detail-subtitle">
              <span>节点 <strong className="ch-mono">{targetName}</strong></span>
              {target?.platform && (
                <>
                  <span>·</span>
                  <span className="ch-mono">{target.platform}</span>
                </>
              )}
              {target != null && (
                <>
                  <span>·</span>
                  <span>节点已绑 {target.binding_count} 个环境</span>
                </>
              )}
              <span>·</span>
              <span>修订 r{currentEnvRevision}</span>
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
              <span>环境对象详情</span>
              <IconArrowUpRight size={12} />
            </button>
          </div>
        </div>

        <div className="ch-tabs" role="tablist" aria-label="环境详情视图">
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "status"}
            onClick={() => setTab("status")}
          >
            <span>当前状态与部署</span>
            {(inboxApproval || inboxConfig || attentionPlan) && <span className="ch-tab-dot" />}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "secrets"}
            onClick={() => setTab("secrets")}
          >
            <span>密钥与配置文件</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "plans"}
            onClick={() => setTab("plans")}
          >
            <span>历史部署与回滚</span>
            {envPlans.length > 0 && <span className="ch-tab-badge">{envPlans.length}</span>}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "logs"}
            onClick={() => setTab("logs")}
          >
            <span>实时日志</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "probes"}
            onClick={() => {
              setTab("probes");
              setProbesReload(n => n + 1);
            }}
          >
            <span>探针与通知</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "backups"}
            onClick={() => setTab("backups")}
          >
            <span>备份与还原</span>
          </button>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {tab === "status" ? (
          <>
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
                <span className="ch-stat-label">运行服务</span>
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
              <DeploymentAttentionCallout
                plan={attentionPlan}
                deployment={attentionDeployment}
                nav={nav}
                reworking={reworking}
                reworkDisabledReason={reworkDisabledReason}
                onRework={() => { void startDeploymentRework(attentionPlan.object_id); }}
              />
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
                    查看步骤详情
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
                      label={inboxApproval.readiness_ready ? "预检通过" : inboxApproval.readiness ? "预检未通过" : "待预检"}
                    />
                  </div>
                  <div className="ch-btn-group">
                    <ApprovalDiffButton hub={hub} nav={nav} taskId={inboxApproval.task_id} />
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(inboxApproval.plan_id)}>
                      计划详情
                    </button>
                    {!inboxApproval.readiness_ready && inboxApproval.readiness && (
                      <ActionButton
                        size="sm"
                        disabled={!!reworkDisabledReason || reworking}
                        disabledReason={reworkDisabledReason}
                        onClick={() => { void startDeploymentRework(inboxApproval.plan_id); }}
                      >
                        <span>{reworking ? "正在创建修复任务…" : "交由 Agent 返工修复"}</span>
                      </ActionButton>
                    )}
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
                  <details className="ch-disclosure" open={!inboxApproval.readiness_ready}>
                    <summary>
                      <span>
                        预检明细（{inboxApproval.readiness.checks.filter(c => c.passed).length}/{inboxApproval.readiness.checks.length} 通过）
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
                {reworkError && <ErrorNotice code={reworkError} prefix="发起返工修复失败" />}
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
                  missingConfigFiles={inboxConfig.missing_config_files ?? []}
                  disabledReason={!inboxConfig.can_manage ? "需要项目管理权限" : hub.whyCannot("project.manage")}
                />
              </div>
            )}

            {!inboxApproval && !inboxConfig && !activeDeployment && !attentionPlan && !liveDeployment && (
              <div className="ch-card-subtle">
                <span className="ch-muted">当前环境没有待处理的部署任务。可以点击右上角「部署其他版本」手动选择 Release。</span>
              </div>
            )}
          </>
        ) : tab === "secrets" ? (
          <EnvironmentSecretsPanel
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            onChanged={() => { void hub.refreshInbox(); }}
          />
        ) : tab === "plans" ? (
          <EnvironmentPlansTab
            hub={hub}
            projectId={projectId}
            envName={envName}
            bindingId={bindingId}
            currentEnvRevision={currentEnvRevision}
            plans={envPlans}
            nav={nav}
            onDeployOther={onDeployOther}
          />
        ) : tab === "logs" ? (
          <ServiceLiveLogs
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            services={serviceNames}
          />
        ) : tab === "probes" ? (
          <EnvironmentProbes
            hub={hub}
            route={`${envBaseRoute}/probes`}
            reload={probesReload}
            services={serviceNames}
          />
        ) : (
          <BackupViewer
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            envName={envName}
            environmentRevision={currentEnvRevision}
          />
        )}
      </div>

      {inboxApproval && (
        <ConfirmDialog
          open={confirmOpen}
          title={`确认批准部署到「${envName}」？`}
          confirmLabel="确认批准"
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
