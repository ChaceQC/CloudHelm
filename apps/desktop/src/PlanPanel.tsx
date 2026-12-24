import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "./api";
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
import type { AppNavigation } from "./lib/navigation";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS } from "./lib/status";
import type { Deployment } from "./types";
import type { Hub } from "./useHub";

type PlanTab = "execution" | "changes" | "policy";

export function PlanPanel({ hub, planId, nav }: { hub: Hub; planId: string; nav: AppNavigation }) {
  const [tab, setTab] = useState<PlanTab>("execution");
  const [value, setValue] = useState<Deployment | null>(null);
  const [error, setError] = useState("");
  const [copiedDigest, setCopiedDigest] = useState(false);
  const [reload, setReload] = useState(0);

  const projectId = hub.snapshot?.project.project_id;
  const captured = hub.snapshot?.captured_at;
  const inProgress = !value?.cancellation_status
    && (value?.status === "awaiting_remote_agent" || value?.status === "execution_registered");
  const awaitingResult = inProgress
    || value?.cancellation_status === "cancel_requested"
    || value?.status === "needs_reconciliation";

  useEffect(() => {
    setTab("execution");
  }, [planId]);

  useEffect(() => {
    if (!planId || !projectId) return;
    let active = true;
    void hub.query<Deployment>(objectPath(projectId, "deployment-plans", planId), () => active)
      .then(next => { setValue(next); setError(""); })
      .catch(reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { active = false; };
  }, [planId, projectId, captured, reload]);

  useEffect(() => {
    if (!awaitingResult || hub.connection !== "live" || error) return;
    const timer = setTimeout(() => setReload(count => count + 1), 10000);
    return () => clearTimeout(timer);
  }, [value, awaitingResult, hub.connection, error]);

  useEffect(() => {
    if (!copiedDigest) return;
    const t = setTimeout(() => setCopiedDigest(false), 1400);
    return () => clearTimeout(t);
  }, [copiedDigest]);

  const reloadPlan = () => setReload(count => count + 1);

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
  if (error) {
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
  const canApprove = !!hub.snapshot?.available_actions.includes("deployment.approve");

  const jumpToApproval = () => {
    setTab("execution");
    window.requestAnimationFrame(() => {
      document.getElementById("plan-approval-section")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  };

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{plan.recovery_of ? "恢复计划" : "部署计划"} · {plan.binding.environment_id}</span>
              <StatusBadge value={value.cancellation_status ?? value.status} />
              {value.cancellation_status && value.status !== "awaiting_remote_agent" && value.status !== "execution_registered"
                && <StatusBadge value={value.status} />}
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={value.plan.object_id} label="计划" />
              <IdChip value={plan.release_id} label="Release" onClick={() => nav.openObject(plan.release_id)} />
              <IdChip value={configId} label="配置" onClick={() => nav.openObject(configId)} />
              <span className="ch-muted">节点 <strong className="ch-mono">{plan.binding.target_id}</strong></span>
            </div>
          </div>

          <div className="ch-btn-group">
            {pending && canApprove && (
              <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={jumpToApproval}>
                <IconCheckCircle size={12} />
                <span>去预检与批准</span>
              </button>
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
            <ActionButton type="button" size="sm" onClick={reloadPlan}>
              <IconRefresh size={12} />
              <span>刷新</span>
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
            {(pending || awaitingResult) && <span className="ch-tab-dot" />}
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
        {tab === "execution" && (
          <>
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
            {pending && (
              <div id="plan-approval-section">
                {canApprove
                  ? <PlanApproval key={value.observed_state_digest} hub={hub} deployment={value} />
                  : <Callout tone="info">当前账号只能查看计划，预检和批准需要部署审批权限。</Callout>}
              </div>
            )}
          </>
        )}

        {tab === "changes" && (
          <>
            <PlanReleaseComparison hub={hub} deployment={value} nav={nav} />
            <PlanBaselineSection deployment={value} />
            <PlanSpecSection normalizedSpec={plan.normalized_spec} configuration={plan.configuration} />
          </>
        )}

        {tab === "policy" && (
          <>
            {approval && (
              <section className="ch-card">
                <h3 className="ch-section-title">批准记录</h3>
                <KeyValueGrid items={[
                  { label: "批准记录", value: <IdChip value={approval.approval_id} /> },
                  { label: "批准人", value: <IdChip value={approval.approver_user_id} /> },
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
                <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent)" }}>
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
                { label: "目标环境", value: <IdChip value={plan.binding.environment_id} /> },
                { label: "执行截止", value: <TimeText value={plan.start_before} mode={pending || inProgress ? "countdown" : "auto"} /> },
                { label: "最大运行窗口", value: `${plan.max_runtime_seconds} 秒` },
                { label: "健康观察窗口", value: `${plan.health_window_seconds} 秒` },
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
    </article>
  );
}
