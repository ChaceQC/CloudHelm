import { useState } from "react";
import { objectPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { Deployment } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

interface PlanActionProps {
  hub: Hub;
  deployment: Deployment;
  nav: AppNavigation;
  refresh: () => void;
}

function RecoveryForm({ hub, deployment, nav }: Pick<PlanActionProps, "hub" | "deployment" | "nav">) {
  const { operation_id, observed_state_digest, recovery_release_ids: releases } = deployment;
  const plan = deployment.plan.value;
  const configId = plan.configuration.configuration.config_revision_id;
  const [releaseId, setReleaseId] = useState(releases[0]);
  const [hours, setHours] = useState(4);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const route = objectPath(plan.project_id, "environments", plan.binding.binding_id) + "/deployment-plans";
  const unavailable = hub.whyCannot("project.manage")
    ?? (hub.pending.some(p => p.route === route) ? "请先核对上一次创建计划的结果" : undefined);
  const blocked = unavailable ?? (!confirmed ? "请确认恢复目标和影响" : undefined);

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (blocked) return;
    setError("");
    const outcome = await hub.command(route, {
      recovery_of: operation_id,
      release_id: releaseId,
      config_revision_id: configId,
      expected_environment_revision: deployment.environment_revision,
      expected_state_digest: observed_state_digest,
      start_before: new Date(hub.now() + hours * 3600_000).toISOString(),
    });
    setConfirmed(false);
    const id = outcome.receipt?.result.object_id;
    if (outcome.ok && typeof id === "string") nav.openPlan(id);
    else setError(outcome.error ?? "请刷新计划列表，核对恢复计划是否已生成");
  };

  return (
    <form className="ch-card" onSubmit={create}>
      <h3 className="ch-section-title">根据停止时的环境状态生成恢复计划</h3>
      <label className="ch-field">
        <span className="ch-field-label">恢复目标</span>
        <select className="ch-select" value={releaseId} disabled={!!unavailable}
          onChange={event => { setReleaseId(event.target.value); setConfirmed(false); }}>
          {releases.map(id => <option key={id} value={id}>
            {id === plan.release_id ? "继续部署目标版本" : "切换到兼容的旧版本"} · {id}
          </option>)}
        </select>
      </label>
      <label className="ch-field">
        <span className="ch-field-label">计划执行期限</span>
        <select className="ch-select" value={hours} disabled={!!unavailable}
          onChange={event => { setHours(Number(event.target.value)); setConfirmed(false); }}>
          {[1, 4, 12].map(value => <option key={value} value={value}>从提交起 {value} 小时内</option>)}
        </select>
      </label>
      <Callout tone="warn" title="生成计划后还需预检和批准">
        目标 <IdChip value={releaseId} />，沿用原计划配置 <IdChip value={configId} />，
        {deployment.observed_state?.database_revision && `保留数据库修订 ${deployment.observed_state.database_revision}，不执行迁移或降级。`}
        需要重建的应用服务会短暂中断，请在批准前核对新计划列出的服务。
      </Callout>
      <label className="ch-check">
        <input type="checkbox" checked={confirmed} disabled={!!unavailable} onChange={event => setConfirmed(event.target.checked)} />
        <span>我已核对目标版本、原配置和环境 r{deployment.environment_revision} 的服务{deployment.observed_state?.database_revision && "及数据库"}状态。</span>
      </label>
      <div className="ch-section-head">
        <span className="ch-muted">{unavailable}</span>
        <ActionButton type="submit" variant="primary" disabled={!!blocked} disabledReason={blocked}>生成恢复计划</ActionButton>
      </div>
      {error && <ErrorNotice code={error} prefix="生成恢复计划失败" />}
    </form>
  );
}

export function PlanActions({ hub, deployment, nav, refresh }: PlanActionProps) {
  const [confirming, setConfirming] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState("");
  const { plan, status, operation_id: operationId, control_revision, cancellation_status: cancellation } = deployment;
  if (!operationId || control_revision == null || status === "succeeded" || status === "closeout_pending"
      || status === "closed_retained" || cancellation === "cancel_requested") return null;
  if (cancellation === "stopped") {
    if (deployment.execution_revision !== deployment.environment_revision) return null;
    if (plan.value.step_inputs.artifact_prepare && deployment.step_progress.every(step =>
      ["artifact_prepare", "runtime_input_check"].includes(step.step_id)
      || step.status === "not_started" || step.status === "permit_issued")) return null;
    if (!deployment.recovery_release_ids.length || !deployment.observed_state_digest) {
      return <Callout tone="info" title="当前没有可用的恢复版本">
        {plan.value.step_inputs.health_verify.database_revision === null
          ? "请核对站点版本和原操作的停止记录，等待节点上报最新状态后刷新。"
          : "请核对原操作的迁移结果，等待节点上报最新状态后刷新。只有数据库修订、应用版本和停止记录相符时才能恢复服务。"}
      </Callout>;
    }
    return <RecoveryForm key={deployment.observed_state_digest} hub={hub} deployment={deployment} nav={nav} />;
  }
  if (submitted) return <Callout>取消申请已受理，正在查询原操作的停止进度。</Callout>;

  const route = objectPath(plan.value.project_id, "deployment-operations", operationId) + "/cancel";
  const blocked = hub.whyCannot("deployment.approve")
    ?? (hub.pending.some(p => p.route === route) ? "请先核对上次取消申请的结果" : undefined);
  const cancel = async () => {
    setConfirming(false);
    if (blocked) return;
    setError("");
    const outcome = await hub.command(route, { plan_digest: plan.digest, expected_control_revision: control_revision });
    if (outcome.ok) setSubmitted(true);
    else if (outcome.error) setError(outcome.error);
    refresh();
  };
  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <span className="ch-muted">{blocked ?? "要恢复未完成的部署，请先申请停止，待节点确认后再选择恢复版本。"}</span>
        <ActionButton type="button" variant="danger" disabled={!!blocked} disabledReason={blocked}
          onClick={() => setConfirming(true)}>申请取消部署</ActionButton>
      </div>
      <ConfirmDialog open={confirming && !blocked} title="确认申请停止部署？" confirmLabel="提交取消申请"
        onCancel={() => setConfirming(false)} onConfirm={cancel} description={<>
          <div>目标环境 <IdChip value={plan.value.binding.environment_id} /> · 操作 <IdChip value={operationId} /></div>
          <div>提交后将阻止新步骤启动。正在执行的步骤需要安全结束，已执行的变更不会自动回滚。请等待节点确认停止后再处理资源。</div>
        </>} />
      {error && <ErrorNotice code={error} prefix="提交取消申请失败" />}
    </section>
  );
}
