import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "./api";
import { DeployedApp } from "./components/DeployedApp";
import { IconCheck, IconCopy, IconPlan, IconRefresh } from "./components/Icons";
import { PlanActions } from "./components/PlanActions";
import { PlanApproval } from "./components/PlanApproval";
import { PlanCloseout } from "./components/PlanCloseout";
import { PlanObservation } from "./components/PlanObservation";
import { PlanReleaseComparison } from "./components/PlanReleaseComparison";
import { PlanBaselineSection, PlanSpecSection, PlanStepperSection } from "./components/PlanReviewSections";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS } from "./lib/status";
import type { Deployment } from "./types";
import type { Hub } from "./useHub";

export function PlanPanel({ hub, planId, nav }: { hub: Hub; planId: string; nav: AppNavigation }) {
  const [value, setValue] = useState<Deployment | null>(null);
  const [error, setError] = useState("");
  const [copiedDigest, setCopiedDigest] = useState(false);
  const [reload, setReload] = useState(0);
  const projectId = hub.snapshot?.project.project_id;
  const captured = hub.snapshot?.captured_at;
  const inProgress = !value?.cancellation_status && (value?.status === "awaiting_remote_agent" || value?.status === "execution_registered");
  const awaitingResult = inProgress || value?.cancellation_status === "cancel_requested" || value?.status === "needs_reconciliation";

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
  const refresh = (
    <ActionButton type="button" size="sm" onClick={reloadPlan}>
      <IconRefresh size={12} />刷新计划与节点状态
    </ActionButton>
  );
  if (!planId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconPlan size={20} />}
          title="选择部署计划"
          description="部署流程：先在「交付对象」准备 Release、配置修订与环境 → 在左侧点击「新建计划」→ 核对配置与步骤后点击批准执行。"
        />
      </div>
    );
  }
  if (error) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll"><ErrorNotice code={error} prefix="读取部署计划失败" action={refresh} /></div>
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
  const expired = inProgress && approval && Date.parse(approval.expires_at) <= Date.now();
  const current = value.step_progress.find(step => step.status !== "succeeded");

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{plan.recovery_of ? "恢复计划" : "部署计划"} · {plan.binding.target_id}</span>
              <StatusBadge value={value.cancellation_status ?? value.status} />
              {value.cancellation_status && value.status !== "awaiting_remote_agent" && value.status !== "execution_registered"
                && <StatusBadge value={value.status} />}
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={value.plan.object_id} label="计划" />
              <IdChip value={plan.release_id} label="Release" onClick={() => nav.openObject(plan.release_id)} />
              <IdChip value={configId} label="配置" onClick={() => nav.openObject(configId)} />
              {operationId && (
                <IdChip value={operationId} label="操作 ID" jumpTitle="按原操作 ID 查询部署状态"
                  onClick={() => nav.openOperation({ kind: "deployment", operationId, autoQuery: true })} />
              )}
            </div>
          </div>
          {refresh}
        </div>
      </div>

      <div className="ch-detail-scroll">
        {value.status === "succeeded" && <DeployedApp hub={hub} deployment={value} />}
        <PlanObservation deployment={value} nav={nav} />
        {expired && current && (
          <Callout tone="warn" title={`批准已过期，尚未完成「${STEP_KIND_LABELS[current.step_id] ?? current.step_id}」`}>
            后续步骤不能取得新许可。已启动的步骤仍需等待节点回报，请按原操作 ID 核对结果。
          </Callout>
        )}
        {approval && (
          <>
            <PlanActions hub={hub} deployment={value} nav={nav} refresh={reloadPlan} />
            {(value.cancellation_status !== "stopped" || value.status === "closeout_pending" || value.status === "closed_retained") &&
              <PlanCloseout key={value.closeout_receipt_digest} hub={hub} deployment={value} />}
            <KeyValueGrid items={[
              { label: "批准记录", value: <IdChip value={approval.approval_id} /> },
              { label: "批准人", value: <IdChip value={approval.approver_user_id} /> },
              { label: "批准时间", value: <TimeText value={approval.approved_at} /> },
              { label: "批准有效期", value: <TimeText value={approval.expires_at} mode={inProgress ? "countdown" : "auto"} /> },
            ]} />
            <PlanStepperSection deployment={value} />
          </>
        )}
        <div className="ch-digest-bar">
          <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
            <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent)" }}>
              {pending ? "部署计划摘要（批准时将绑定此摘要）" : "部署计划摘要"}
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
            <span>{copiedDigest ? "已复制" : "复制完整摘要"}</span>
          </button>
        </div>

        <KeyValueGrid items={[
          { label: "目标环境", value: <IdChip value={plan.binding.environment_id} /> },
          { label: "执行截止", value: <TimeText value={plan.start_before} mode={pending || inProgress ? "countdown" : "auto"} /> },
          { label: "最大运行窗口", value: `${plan.max_runtime_seconds} 秒` },
          { label: "健康观察窗口", value: `${plan.health_window_seconds} 秒` },
          { label: "失联处理策略", value: FAILURE_POLICY_LABELS[plan.on_disconnect] ?? plan.on_disconnect },
          { label: plan.recovery_of ? "恢复方式" : "失败处理策略", value: FAILURE_POLICY_LABELS[plan.compensation] ?? plan.compensation },
        ]} />

        <PlanReleaseComparison hub={hub} deployment={value} nav={nav} />
        <PlanBaselineSection deployment={value} />
        <PlanSpecSection normalizedSpec={plan.normalized_spec} configuration={plan.configuration} />

        {pending && (
          <>
            <PlanStepperSection deployment={value} />
            {hub.snapshot?.available_actions.includes("deployment.approve")
              ? <PlanApproval key={value.observed_state_digest} hub={hub} deployment={value} />
              : <Callout tone="info">预检和批准需要部署审批权限。当前账号可以查看计划和执行记录。</Callout>}
          </>
        )}

        <section className="ch-section">
          {approval && <JsonDrawer value={approval} title="查看完整批准记录 JSON" />}
          <JsonDrawer value={value} title="查看完整部署计划与执行 JSON" />
        </section>
      </div>
    </article>
  );
}
