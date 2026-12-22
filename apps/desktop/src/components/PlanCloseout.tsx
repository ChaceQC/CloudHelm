import { useState } from "react";
import { objectPath } from "../api";
import { formatBytes } from "../lib/format";
import type { Deployment } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, TimeText } from "./Primitives";

export function PlanCloseout({ hub, deployment }: { hub: Hub; deployment: Deployment }) {
  const [confirmedDigest, setConfirmedDigest] = useState("");
  const [error, setError] = useState("");
  const { status, plan, closeout_receipt: receipt, closeout_receipt_digest: digest } = deployment;
  const baseline = plan.value.expected_state;
  const firstInstall = baseline.environment_revision === 0;
  const retained = baseline.database_revision === null ? "原镜像和配置" : "原镜像、配置和数据库版本";
  if (status === "closed_retained") {
    return <Callout tone="neutral" title="已确认归档清理">
      本次部署未成功，已解除原操作对环境的占用。{!firstInstall && `${retained}均已保留。`}保留的磁盘空间仍计入配额。
    </Callout>;
  }
  if (status !== "closeout_pending") {
    if (status !== "needs_reconciliation" && status !== "failed_known" && status !== "execution_registered") return null;
    const archive = deployment.step_progress.find(step => step.step_id === "artifact_prepare");
    const stoppedBeforeMigration = deployment.cancellation_status === "stopped" &&
      deployment.step_progress.every(step => ["artifact_prepare", "runtime_input_check"].includes(step.step_id)
        || step.status === "not_started" || step.status === "permit_issued");
    const interrupted = (firstInstall || (baseline.release_id && (archive?.status === "unknown" || archive?.status === "running")))
      && deployment.step_progress.every(step => step.step_id === "artifact_prepare" || step.status === "not_started");
    const archiveOnly = plan.value.step_inputs.artifact_prepare?.delivery_mode === "archive"
      && (stoppedBeforeMigration || interrupted);
    if (status === "execution_registered" && !archiveOnly) return null;
    let guidance = "结果不明时请保留现场，等待节点核对并补报。不要更换操作 ID 重试或强行释放资源。";
    if (archiveOnly) {
      guidance = firstInstall
        ? "请节点维护人员核对专用进程、挂载、Docker 引擎和残留文件。确认没有运行中的进程、容器和业务卷后，再由部署审批人确认清理。"
        : `请保留运行中的服务和 Docker 引擎。节点维护人员需按原操作核对${retained}，再由部署审批人确认清理。`;
    }
    return (
      <Callout tone={status === "execution_registered" ? "info" : "warn"}
        title={status === "execution_registered" ? "如果制品准备中断" : "请先按原操作 ID 核对节点结果"}>
        {guidance}
      </Callout>
    );
  }
  if (!receipt || !digest) {
    return <Callout tone="warn">当前记录不符合归档清理条件，请联系节点维护人员核对原操作。</Callout>;
  }
  const upgrade = receipt.scope === "upgrade_before_runtime";
  const confirmed = confirmedDigest === digest;
  const unavailable = hub.whyCannot("deployment.approve");
  const disabledReason = unavailable ?? (!confirmed ? "请先核对回执" : undefined);

  const close = async (event: React.FormEvent) => {
    event.preventDefault();
    if (disabledReason) return;
    setError("");
    const outcome = await hub.command(`${objectPath(plan.value.project_id, "deployment-plans", plan.object_id)}/closeout`, {
      plan_digest: plan.digest, receipt_digest: digest,
    });
    setConfirmedDigest("");
    if (outcome.error) setError(outcome.error);
  };

  return (
    <section className="ch-section">
      <h3 className="ch-section-title">确认{upgrade ? "升级" : "首次安装"}的归档清理</h3>
      <Callout tone="warn" title="Hub 已收到节点回执">
        {upgrade
          ? `节点已确认原服务仍在运行，${retained}与升级前一致。确认后保留原版本和运行资源。`
          : "节点已确认专用进程停止，容器和业务卷为空。"}
        原操作已永久作废。确认后解除环境占用并保留磁盘配额，本次部署仍未成功。
      </Callout>
      <KeyValueGrid items={[
        { label: "原操作 ID", value: <IdChip value={receipt.operation_id} /> },
        { label: "目标节点", value: <IdChip value={receipt.target_id} /> },
        { label: "执行修订", value: `r${receipt.environment_revision}` },
        ...(upgrade ? [
          { label: "保留的 Release", value: <IdChip value={baseline.release_id} /> },
          { label: "保留的配置", value: <IdChip value={baseline.config_revision_id} /> },
          ...(baseline.database_revision ? [{ label: "数据库版本", value: baseline.database_revision }] : []),
        ] : []),
        { label: "保留磁盘配额", value: formatBytes(receipt.retained_resources.disk_bytes) },
        { label: "已关闭许可", value: `${receipt.closed_grant_ids.length} 份` },
        { label: "节点核对时间", value: <TimeText value={receipt.observed_at} /> },
      ]} />
      <div className="ch-digest-bar">回执摘要 <span className="ch-digest-code">{digest}</span></div>
      <JsonDrawer value={receipt} title="查看节点清理回执 JSON" />
      <form className="ch-section-head" onSubmit={close}>
        <label className="ch-check">
          <input type="checkbox" disabled={!!unavailable} checked={confirmed}
            onChange={event => setConfirmedDigest(event.target.checked ? digest : "")} />
          <span>我已核对原操作、节点回执、{upgrade && "原服务版本和配置、"}保留的磁盘配额。</span>
        </label>
        <ActionButton type="submit" variant="danger" disabled={!!disabledReason} disabledReason={disabledReason}>
          确认清理并解除占用
        </ActionButton>
      </form>
      {unavailable && <span className="ch-muted">{unavailable}</span>}
      {error && <ErrorNotice code={error} prefix="提交清理确认失败" />}
    </section>
  );
}
