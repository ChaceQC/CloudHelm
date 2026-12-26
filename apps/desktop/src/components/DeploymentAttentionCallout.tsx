import type { AppNavigation } from "../lib/navigation";
import { explainCode, STEP_KIND_LABELS } from "../lib/status";
import type { Deployment, DeploymentPlanSummary } from "../types";
import { IconArrowUpRight } from "./Icons";
import { ActionButton, Callout, IdChip } from "./Primitives";

export const ATTENTION_PLAN_META: Record<
  string,
  { badge: string; title: string; summary: string; tone: "danger" | "warn" }
> = {
  partially_applied: {
    badge: "部分应用",
    title: "最近一次部署部分服务未完成",
    summary: "部分服务更新失败，请打开计划详情查看具体失败步骤并核对节点状态。",
    tone: "danger",
  },
  failed_known: {
    badge: "部署失败",
    title: "最近一次部署执行失败",
    summary: "部署在执行过程中报错中止，请打开计划详情查看失败步骤与原因。",
    tone: "danger",
  },
  closeout_pending: {
    badge: "等待首装清理",
    title: "部署已停止，等待确认首装清理",
    summary: "目标节点已上报停止结果，请打开计划详情核对并确认清理。",
    tone: "warn",
  },
  cancel_requested: {
    badge: "正在停止部署",
    title: "已提交停止请求，等待目标节点确认",
    summary: "请打开计划详情查看停止进度并核对当前服务状态。",
    tone: "warn",
  },
  stopped: {
    badge: "已停止待核对",
    title: "最近一次部署已停止",
    summary: "部署已中止，请打开计划详情核对目标节点状态或按恢复选项处理。",
    tone: "warn",
  },
};

export function effectivePlanState(plan: DeploymentPlanSummary): string {
  return plan.cancellation_status ?? plan.status;
}

export function pickAttentionPlan(
  envPlans: DeploymentPlanSummary[],
  activeOpId: string | null | undefined,
): DeploymentPlanSummary | undefined {
  if (activeOpId) {
    const active = envPlans.find(p => p.operation_id === activeOpId);
    if (active && ATTENTION_PLAN_META[effectivePlanState(active)]) return active;
  }
  for (const plan of envPlans) {
    const st = effectivePlanState(plan);
    if (st === "succeeded") return undefined;
    if (ATTENTION_PLAN_META[st]) return plan;
  }
  return undefined;
}

export function DeploymentAttentionCallout({
  plan,
  deployment,
  nav,
  reworking,
  reworkDisabledReason,
  onRework,
}: {
  plan: DeploymentPlanSummary;
  deployment: Deployment | null;
  nav: AppNavigation;
  reworking?: boolean;
  reworkDisabledReason?: string;
  onRework?: () => void;
}) {
  const status = effectivePlanState(plan);
  const meta = ATTENTION_PLAN_META[status];
  if (!meta) return null;

  const problemSteps = (deployment?.step_progress ?? []).filter(
    step => step.status === "failed_known" || step.status === "unknown",
  );

  return (
    <Callout
      tone={meta.tone}
      title={meta.title}
      action={
        <div className="ch-btn-group">
          {onRework && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!!reworkDisabledReason || !!reworking}
              disabledReason={reworkDisabledReason}
              onClick={onRework}
            >
              <span>{reworking ? "正在创建修复任务…" : "交由 Agent 返工修复"}</span>
            </ActionButton>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => nav.openPlan(plan.object_id)}
          >
            <span>查看失败计划并处理</span>
            <IconArrowUpRight size={12} />
          </button>
        </div>
      }
    >
      <div className="ch-attention-body">
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <span>{meta.summary}</span>
          <IdChip value={plan.object_id} label="计划" onClick={() => nav.openPlan(plan.object_id)} />
          {plan.delivery_id && (
            <IdChip value={plan.delivery_id} label="交付" onClick={() => nav.openDelivery(plan.delivery_id!)} />
          )}
        </div>
        {deployment && deployment.step_progress.length > 0 && (
          <div className="ch-workflow-steps">
            {deployment.step_progress.map((step, idx) => (
              <span key={step.step_id} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <span
                  className={`ch-step-pill ${
                    step.status === "succeeded"
                      ? "done"
                      : step.status === "failed_known"
                        ? "danger"
                        : step.status === "unknown"
                          ? "warn"
                          : step.status === "running" || step.status === "permit_issued"
                            ? "active"
                            : "pending"
                  }`}
                >
                  <span className="ch-step-pill-num">{idx + 1}</span>
                  <span>{STEP_KIND_LABELS[step.step_id] ?? step.step_id}</span>
                </span>
                {idx < deployment.step_progress.length - 1 && <span className="ch-step-sep">→</span>}
              </span>
            ))}
          </div>
        )}
        {problemSteps.length > 0 && (
          <div className="ch-attention-reasons">
            {problemSteps.map(step => {
              const reason = step.reason_code ? explainCode(step.reason_code).title : null;
              return (
                <div key={step.step_id}>
                  <strong>{STEP_KIND_LABELS[step.step_id] ?? step.step_id}</strong>：
                  {step.status === "failed_known" ? "执行失败" : "结果待核对"}
                  {reason ? `（${reason}）` : ""}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </Callout>
  );
}
