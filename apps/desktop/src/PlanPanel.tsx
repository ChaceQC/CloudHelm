import { useEffect, useState } from "react";
import { objectPath } from "./api";
import { ApproveDeploymentModal } from "./components/ApproveDeploymentModal";
import { DeployedApp } from "./components/DeployedApp";
import { IconCheck, IconCheckCircle, IconCopy, IconPlan, IconRefresh, IconSearch } from "./components/Icons";
import { PlanActions } from "./components/PlanActions";
import { PlanApproval } from "./components/PlanApproval";
import { PlanCloseout } from "./components/PlanCloseout";
import { PlanObservation } from "./components/PlanObservation";
import { PlanReleaseComparison } from "./components/PlanReleaseComparison";
import { PlanBaselineSection, PlanSpecSection, PlanStepperSection } from "./components/PlanReviewSections";
import {
  ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText,
} from "./components/Primitives";
import { formatDuration, shortenId } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import "./styles/deploy.css";
import type { Deployment, DeploymentReadiness, ReleaseListItem } from "./types";
import type { Hub } from "./useHub";

type PlanTab = "execution" | "changes" | "policy";

const CHECK_LABELS: Record<DeploymentReadiness["checks"][number]["kind"], string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

export function PlanPanel({ hub, planId, nav }: { hub: Hub; planId: string; nav: AppNavigation }) {
  const [tab, setTab] = useState<PlanTab>("execution");
  const [copiedDigest, setCopiedDigest] = useState(false);
  const [approveModalOpen, setApproveModalOpen] = useState(false);
  const [liveReadiness, setLiveReadiness] = useState<DeploymentReadiness | null>(null);
  const [reworkReason, setReworkReason] = useState("");
  const reworkAction = useCommandAction(hub);

  const projectId = hub.project?.project_id ?? "";
  const planRoute = planId && projectId ? objectPath(projectId, "deployment-plans", planId) : undefined;
  const planQuery = useScopedQuery<Deployment>({
    hub,
    route: planRoute,
    enabled: Boolean(planRoute),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0plan\0${planId}`,
    deps: [hub.domainRevs.deployments],
  });
  const value = planQuery.data ?? null;
  const error = planQuery.error;
  const refreshError = planQuery.refreshError;
  const reloadPlan = planQuery.reload;

  const releaseIdForQuery = value?.plan.value.release_id ?? "";
  const releaseQuery = useScopedQuery<ReleaseListItem>({
    hub,
    route: projectId && releaseIdForQuery ? objectPath(projectId, "releases", releaseIdForQuery) : undefined,
    enabled: Boolean(projectId && releaseIdForQuery),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0plan-release\0${releaseIdForQuery}`,
    deps: [hub.domainRevs.releases],
  });

  const inProgress = !value?.cancellation_status
    && (value?.status === "awaiting_remote_agent" || value?.status === "execution_registered");
  const awaitingResult = inProgress
    || value?.cancellation_status === "cancel_requested"
    || value?.status === "needs_reconciliation";

  useEffect(() => {
    setTab("execution");
    setLiveReadiness(null);
    setApproveModalOpen(false);
    setReworkReason("");
    reworkAction.clearError();
  }, [planId]);

  useEffect(() => {
    if (!awaitingResult || hub.connection !== "live" || error) return;
    const onFocus = () => reloadPlan();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [awaitingResult, hub.connection, error, reloadPlan]);

  useEffect(() => {
    if (!copiedDigest) return;
    const t = setTimeout(() => setCopiedDigest(false), 1400);
    return () => clearTimeout(t);
  }, [copiedDigest]);

  if (!planId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconPlan size={20} />}
          title="选择一条部署计划"
          description="从左侧选择部署计划查看执行进度、变更规格与审批记录，或点「新建计划」创建。"
        />
      </div>
    );
  }
  if (!value && error) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice
            code={error}
            prefix="读取部署计划失败"
            action={<ActionButton type="button" size="sm" onClick={reloadPlan}><IconRefresh size={12} />重试</ActionButton>}
          />
        </div>
      </div>
    );
  }
  if (!value) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconPlan size={20} />} title="正在读取部署计划…" />
      </div>
    );
  }

  const { approval, operation_id: operationId } = value;
  const plan = value.plan.value;
  const configId = plan.configuration.configuration.config_revision_id;
  const pending = value.status === "approval_pending";
  const expired = inProgress && approval && Date.parse(approval.expires_at) <= hub.now();
  const current = value.step_progress.find(step => step.status !== "succeeded");
  const canApprove = hub.availableActions.includes("deployment.approve");

  const relDetail = releaseQuery.data;
  const releaseSeq = relDetail?.sequence_number != null ? `#${relDetail.sequence_number}` : "";
  const relTaskTitle = relDetail?.task_title ?? null;
  const relCommit = typeof relDetail?.value?.source_commit === "string"
    ? relDetail.value.source_commit.slice(0, 8)
    : "";
  const readableReleaseLabel = relTaskTitle || releaseSeq
    ? `${releaseSeq ? `${releaseSeq} ` : ""}${relTaskTitle ?? shortenId(plan.release_id, 12, 6)}${relCommit ? ` · ${relCommit}` : ""}`
    : undefined;

  const cachedReadiness = value.latest_readiness?.plan_digest === value.plan.digest
    ? value.latest_readiness
    : null;
  const effectiveReadiness = liveReadiness?.plan_digest === value.plan.digest
    ? liveReadiness
    : cachedReadiness;
  const readinessFailed = Boolean(effectiveReadiness && !effectiveReadiness.ready);

  // 当已有批准且进入失败终态时 PlanActions 内部会渲染 ReworkPlanCard；其他场景（尤其是预检失败但尚未批准）由顶部返工入口兜底。
  const planActionsShowsRework = Boolean(
    approval
    && value.status !== "succeeded"
    && value.status !== "awaiting_remote_agent"
    && value.status !== "execution_registered",
  );
  const showReadinessReworkBanner = readinessFailed && !planActionsShowsRework && value.status !== "succeeded";

  const reworkLockKey = `plan:${value.plan.object_id}:rework`;
  const reworking = reworkAction.isRunning(reworkLockKey) || hub.isBusy(reworkLockKey);
  const reworkDisabledReason = hub.whyCannot("project.manage", reworkLockKey)
    ?? hub.whyCannot("task.command", reworkLockKey)
    ?? hub.whyCannot("workspace.write", reworkLockKey);

  const startRework = async () => {
    if (reworkDisabledReason || reworking) return;
    const route = objectPath(plan.project_id, "deployment-plans", value.plan.object_id) + "/rework";
    const body: Record<string, unknown> = { collaboration_mode: "single" };
    if (reworkReason.trim()) body.reason = reworkReason.trim();
    const outcome = await reworkAction.run(route, body, "POST", {
      lockKey: reworkLockKey,
      actionKey: reworkLockKey,
    });
    const taskId = outcome.receipt?.result?.task_id;
    if (outcome.ok && typeof taskId === "string" && taskId) {
      void hub.refresh();
      nav.openTask(taskId, "overview");
    }
  };

  const approverLabel = approval
    ? (approval.approver_display_name
        ? (
          <span>
            <strong>{approval.approver_display_name}</strong>{" "}
            <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>({approval.approver_user_id})</span>
          </span>
        )
        : <IdChip value={approval.approver_user_id} />)
    : null;

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>
                {plan.recovery_of ? "恢复计划" : (plan.rollback_skip_migrations || plan.rollback_source_deployment_id) ? "回滚计划" : "部署计划"} · {plan.binding.environment_id} · {plan.binding.target_id}
              </span>
              <StatusBadge value={value.cancellation_status ?? value.status} domain="deployment" />
              {value.cancellation_status && value.status !== "awaiting_remote_agent" && value.status !== "execution_registered"
                && <StatusBadge value={value.status} domain="deployment" />}
            </h2>
            <div className="ch-detail-subtitle">
              {readableReleaseLabel ? (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-ghost"
                  style={{ height: 22, padding: "0 6px" }}
                  onClick={() => nav.openRelease(plan.release_id)}
                >
                  <span>版本：{readableReleaseLabel}</span>
                </button>
              ) : (
                <IdChip value={plan.release_id} label="版本" onClick={() => nav.openRelease(plan.release_id)} />
              )}
              <IdChip value={value.plan.object_id} label="计划" />
              <IdChip value={configId} label="配置" onClick={() => nav.openObject(configId)} />
              {value.delivery_id && (
                <IdChip value={value.delivery_id} label="交付" onClick={() => nav.openDelivery(value.delivery_id!)} />
              )}
            </div>
          </div>

          <div className="ch-btn-group">
            {value.delivery_id && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openDelivery(value.delivery_id!)}
              >
                <span>交付进度</span>
              </button>
            )}
            {pending && canApprove && (
              <ActionButton
                type="button"
                size="sm"
                variant="primary"
                onClick={() => setApproveModalOpen(true)}
              >
                <IconCheckCircle size={12} />
                <span>批准部署</span>
              </ActionButton>
            )}
            {operationId && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openOperation({ kind: "deployment", operationId, autoQuery: true })}
              >
                <IconSearch size={12} />
                <span>核对操作</span>
              </button>
            )}
            <ActionButton type="button" size="sm" disabled={planQuery.loading || planQuery.refreshing} onClick={reloadPlan}>
              <IconRefresh size={12} />
              <span>{planQuery.refreshing ? "刷新中…" : "刷新"}</span>
            </ActionButton>
          </div>
        </div>

        <div className="ch-tabs" role="tablist" aria-label="部署计划分区">
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "execution"}
            onClick={() => setTab("execution")}
          >
            <span>执行与观测</span>
            {(pending || awaitingResult || readinessFailed) && <span className="ch-tab-dot" />}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "changes"}
            onClick={() => setTab("changes")}
          >
            <span>变更与规格</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={tab === "policy"}
            onClick={() => setTab("policy")}
          >
            <span>策略与元数据</span>
          </button>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="后台刷新部署计划失败（仍显示上次结果）"
            action={<ActionButton type="button" size="sm" onClick={reloadPlan}><IconRefresh size={12} />重试</ActionButton>}
          />
        )}

        {tab === "execution" && (
          <>
            {pending && (
              <div id="plan-approval-section" className="ch-form-stack">
                {canApprove ? (
                  <PlanApproval
                    key={value.observed_state_digest}
                    hub={hub}
                    deployment={value}
                    onReadinessChange={setLiveReadiness}
                    onApproved={() => {
                      reloadPlan();
                      void hub.refresh();
                    }}
                    onOpenModal={() => setApproveModalOpen(true)}
                  />
                ) : (
                  <section className="ch-approval-top">
                    <div className="ch-section-head">
                      <h3 className="ch-section-title">部署前预检与批准</h3>
                      {effectiveReadiness && (
                        <StatusBadge
                          value={effectiveReadiness.ready ? "passed" : "failed"}
                          label={effectiveReadiness.ready ? "预检通过" : "预检未通过"}
                          domain="deployment"
                        />
                      )}
                    </div>
                    <Callout tone="info">当前账号只能查看计划，执行预检和批准需要部署审批权限。</Callout>
                    {effectiveReadiness && (
                      <div className="ch-checklist">
                        {effectiveReadiness.checks.map((item, idx) => (
                          <div key={`${item.kind}-${item.role ?? idx}`} className="ch-check-row">
                            <span>
                              <strong>{CHECK_LABELS[item.kind] ?? item.kind}</strong>
                              {item.role ? ` (${item.role})` : ""}：{item.detail}
                            </span>
                            <StatusBadge
                              value={item.passed ? "passed" : "failed"}
                              label={item.passed ? "通过" : "未通过"}
                              domain="deployment"
                            />
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}
              </div>
            )}

            {showReadinessReworkBanner && (
              <section className="ch-card">
                <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
                  <h3 className="ch-section-title">预检未通过 · 交由 Agent 返工修复</h3>
                  <ActionButton
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={!!reworkDisabledReason || reworking}
                    disabledReason={reworkDisabledReason}
                    onClick={() => { void startRework(); }}
                  >
                    <span>{reworking ? "正在创建修复任务…" : "交由 Agent 返工修复"}</span>
                  </ActionButton>
                </div>
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  将带上本次预检失败明细与端口冲突信息，在最新代码上自动创建修复任务，合并后重新打包。
                </span>
                <label className="ch-field">
                  <span className="ch-field-label">补充说明（可选）</span>
                  <input
                    className="ch-input"
                    placeholder="例如：更换冲突端口、补齐依赖或调整服务健康检查路径"
                    value={reworkReason}
                    maxLength={2000}
                    disabled={!!reworkDisabledReason || reworking}
                    onChange={e => setReworkReason(e.target.value)}
                  />
                </label>
                {reworkAction.error && <ErrorNotice code={reworkAction.error} prefix="发起返工修复失败" />}
              </section>
            )}

            {value.status === "succeeded" && <DeployedApp hub={hub} deployment={value} />}
            <PlanObservation deployment={value} nav={nav} />
            {expired && current && (
              <Callout tone="warn" title={`批准已过期，尚未完成「${STEP_KIND_LABELS[current.step_id] ?? current.step_id}」`}>
                后续步骤不会再获批，已启动的步骤请点右上角「核对操作」查看结果。
              </Callout>
            )}
            {approval && (
              <>
                <PlanActions hub={hub} deployment={value} nav={nav} refresh={reloadPlan} />
                {(value.cancellation_status !== "stopped" || value.status === "closeout_pending" || value.status === "closed_retained") && (
                  <PlanCloseout key={value.closeout_receipt_digest} hub={hub} deployment={value} />
                )}
              </>
            )}
            <PlanStepperSection deployment={value} />
          </>
        )}

        {tab === "changes" && (
          <>
            <PlanReleaseComparison hub={hub} deployment={value} nav={nav} />
            <PlanBaselineSection deployment={value} />
            <PlanSpecSection
              normalizedSpec={plan.normalized_spec}
              configuration={plan.configuration}
              registrySources={plan.registry_sources}
            />
          </>
        )}

        {tab === "policy" && (
          <>
            {approval && (
              <section className="ch-card">
                <h3 className="ch-section-title">批准记录</h3>
                <KeyValueGrid items={[
                  { label: "批准记录", value: <IdChip value={approval.approval_id} /> },
                  { label: "批准方式", value: approval.preauthorization_revision == null
                    ? "人工审批" : `环境预授权 · r${approval.preauthorization_revision}` },
                  { label: approval.preauthorization_revision == null ? "批准人" : "授权人", value: approverLabel },
                  { label: "批准时间", value: <TimeText value={approval.approved_at} /> },
                  { label: "批准有效期", value: <TimeText value={approval.expires_at} mode={inProgress ? "countdown" : "auto"} /> },
                  ...(operationId ? [{
                    label: "操作 ID",
                    value: <IdChip value={operationId} onClick={() => nav.openOperation({ kind: "deployment", operationId, autoQuery: true })} />,
                  }] : []),
                ]} />
              </section>
            )}

            <div className="ch-digest-bar">
              <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                <span style={{ fontSize: 12, fontWeight: 600, color: "var(--accent-text)" }}>
                  {pending ? "计划摘要（批准时绑定）" : "计划摘要"}
                </span>
                <span className="ch-digest-code">{value.plan.digest}</span>
              </div>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  void navigator.clipboard?.writeText(value.plan.digest).then(() => setCopiedDigest(true)).catch(() => {});
                }}
              >
                {copiedDigest ? <IconCheck size={12} /> : <IconCopy size={12} />}
                <span>{copiedDigest ? "已复制" : "复制摘要"}</span>
              </button>
            </div>

            <section className="ch-card">
              <h3 className="ch-section-title">超时与失败策略</h3>
              <KeyValueGrid items={[
                { label: "目标环境", value: `${plan.binding.environment_id} · ${plan.binding.target_id}` },
                { label: "执行截止", value: <TimeText value={plan.start_before} mode={pending || inProgress ? "countdown" : "auto"} /> },
                { label: "最大运行窗口", value: formatDuration(plan.max_runtime_seconds) },
                { label: "健康观察窗口", value: formatDuration(plan.health_window_seconds) },
                { label: "失联策略", value: FAILURE_POLICY_LABELS[plan.on_disconnect] ?? plan.on_disconnect },
                { label: plan.recovery_of ? "恢复方式" : "失败策略", value: FAILURE_POLICY_LABELS[plan.compensation] ?? plan.compensation },
              ]} />
            </section>

            <section className="ch-section">
              {approval && <JsonDrawer value={approval} title="查看批准记录 JSON" />}
              <JsonDrawer value={value} title="查看部署计划完整 JSON" />
            </section>
          </>
        )}
      </div>

      {pending && canApprove && (
        <ApproveDeploymentModal
          open={approveModalOpen}
          hub={hub}
          projectId={plan.project_id}
          planId={value.plan.object_id}
          initialDeployment={value}
          environmentLabel={plan.binding.environment_id}
          releaseLabel={readableReleaseLabel}
          onApproved={() => {
            reloadPlan();
            void hub.refresh();
            void hub.refreshInbox();
          }}
          onClose={() => setApproveModalOpen(false)}
        />
      )}
    </article>
  );
}
