import { useState } from "react";
import { objectPath } from "../api";
import { formatBytes } from "../lib/format";
import type { Deployment } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, TimeText } from "./Primitives";

export function PlanCloseout({ hub, deployment }: { hub: Hub; deployment: Deployment }) {
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const { status, plan, closeout_receipt: receipt, closeout_receipt_digest: digest } = deployment;
  if (status === "closed_retained") {
    return <Callout tone="neutral" title="已完成手动收尾">部署未成功，环境已解除占用，保留的磁盘空间仍计入配额。</Callout>;
  }
  if (status !== "closeout_pending") {
    if (status !== "needs_reconciliation" && status !== "failed_known" && status !== "execution_registered") return null;
    const firstArchive = plan.value.expected_state.environment_revision === 0
      && deployment.step_progress.every(step => step.step_id === "artifact_prepare" || step.status === "not_started");
    if (status === "execution_registered" && !firstArchive) return null;
    return (
      <Callout tone={status === "execution_registered" ? "info" : "warn"}
        title={status === "execution_registered" ? "如首次安装的归档传输中断" : "请先按原操作 ID 核对节点结果"}>
        {firstArchive
          ? "先核对原操作。若尚未进入运行阶段，由节点维护人员核对专用进程、挂载、Docker 引擎和残留文件。存在其他 Docker 进程时还需核对对应的 socket。Hub 收到收尾回执后，部署审批人才能手动确认。"
          : "结果不明时请保留现场，等待节点核对并补报。不要更换操作 ID 重试或强行释放资源。"}
      </Callout>
    );
  }
  if (!receipt || !digest) {
    return <Callout tone="warn">当前回执不符合首次安装归档收尾条件，请联系节点维护人员核对原操作。</Callout>;
  }
  const unavailable = hub.whyCannot("deployment.approve");
  const disabledReason = unavailable ?? (!confirmed ? "请先核对回执" : undefined);

  const close = async (event: React.FormEvent) => {
    event.preventDefault();
    if (disabledReason) return;
    setError("");
    const outcome = await hub.command(`${objectPath(plan.value.project_id, "deployment-plans", plan.object_id)}/closeout`, {
      plan_digest: plan.digest, receipt_digest: digest,
    });
    setConfirmed(false);
    if (outcome.error) setError(outcome.error);
  };

  return (
    <section className="ch-section">
      <h3 className="ch-section-title">确认首次安装的归档收尾</h3>
      <Callout tone="warn" title="Hub 已收到节点回执">
        节点已确认旧许可不能再次启动、进程已停止，且没有运行时对象。收尾将解除环境占用，保留磁盘配额。此次部署仍未成功。
      </Callout>
      <KeyValueGrid items={[
        { label: "原操作 ID", value: <IdChip value={receipt.operation_id} /> },
        { label: "目标节点", value: <IdChip value={receipt.target_id} /> },
        { label: "执行修订", value: `r${receipt.environment_revision}` },
        { label: "保留磁盘配额", value: formatBytes(receipt.retained_resources.disk_bytes) },
        { label: "已关闭许可", value: `${receipt.closed_grant_ids.length} 份` },
        { label: "节点核对时间", value: <TimeText value={receipt.observed_at} /> },
      ]} />
      <div className="ch-digest-bar">回执摘要 <span className="ch-digest-code">{digest}</span></div>
      <JsonDrawer value={receipt} title="查看节点收尾回执 JSON" />
      <form className="ch-section-head" onSubmit={close}>
        <label className="ch-check">
          <input type="checkbox" disabled={!!unavailable} checked={confirmed}
            onChange={event => setConfirmed(event.target.checked)} />
          <span>我已核对原操作、节点回执和保留的磁盘配额。</span>
        </label>
        <ActionButton type="submit" variant="danger" disabled={!!disabledReason} disabledReason={disabledReason}>
          确认手动收尾
        </ActionButton>
      </form>
      {unavailable && <span className="ch-muted">{unavailable}</span>}
      {error && <ErrorNotice code={error} prefix="提交收尾失败" />}
    </section>
  );
}
