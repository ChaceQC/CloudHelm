import { useState } from "react";
import { type IncidentProps, useIncidentQuery } from "../lib/incidents";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const restartStates = {
  pending: "待审批", approved: "已批准，等待节点执行", expired: "已过期", invalidated: "计划已失效",
  issued: "已发执行许可，等待节点上报", unknown: "结果待核对", succeeded: "后端重启成功", not_started: "未开始重启",
};

interface Restart {
  operation_id: string; status: keyof typeof restartStates; plan_digest: string;
  requested_by: string; created_at: string; approved_by: string | null; approved_at: string | null;
  plan: {
    incident_revision: number; expires_at: string; impact: string; release_id: string;
    binding: { environment_id: string; target_id: string }; environment_revision: number;
    loaded_image_id: string; backend_state: "running" | "stopped"; observation_id: string;
    config_revision_id: string; database_revision: string; deployment_id: string;
  };
  result: { observed_at: string; loaded_image_id: string | null; before_digest: string | null; after_digest: string | null } | null;
}

interface RestartList { items: Restart[]; can_request: boolean; can_approve: boolean }

export function IncidentRestarts(props: IncidentProps) {
  const { hub, route, reload, incident } = props;
  const [selected, setSelected] = useState({ id: "", index: 0 });
  const { data, error } = useIncidentQuery<RestartList>(hub, route + "/restarts", reload);
  if (error) return <ErrorNotice code={error} prefix="查询重启申请失败" />;
  if (!data) return <p className="ch-muted">正在查询重启申请…</p>;
  const pending = data.items.some(item => ["pending", "approved", "issued", "unknown"].includes(item.status));
  const disabled = hub.whyCannot() ?? (incident.status !== "investigating" ? "只有排查中的故障可以申请重启"
    : pending ? "已有申请待处理，请核对原操作" : undefined);
  return <>
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">按原镜像重启便签后端</h3>
        {data.can_request && <ActionButton disabled={!!disabled} disabledReason={disabled} onClick={async () => {
          const outcome = await hub.command(route + "/restarts", { incident_revision: incident.revision });
          if (outcome.ok && outcome.receipt) {
            setSelected({ id: outcome.receipt.result.operation_id as string, index: selected.index + 1 });
          }
        }}>申请重启</ActionButton>}
      </div>
      <p className="ch-muted">经审批后由目标机执行，期间便签读写会短暂中断。重启结果与业务恢复进度分别记录。</p>
      {!data.items.length && <p className="ch-muted">暂无重启申请</p>}
      {data.items.map(item => <div className="ch-events-toolbar" key={item.operation_id}>
        <IdChip value={item.operation_id} />
        <TimeText value={item.created_at} />
        <StatusBadge value={item.status} label={restartStates[item.status]} />
        <ActionButton size="sm" onClick={() => setSelected({ id: item.operation_id, index: selected.index + 1 })}>
          {selected.id === item.operation_id ? "刷新原操作" : "核对原操作"}
        </ActionButton>
      </div>)}
    </section>
    {selected.id && <RestartDetails key={selected.index} {...props} operationId={selected.id} canApprove={data.can_approve} />}
  </>;
}

function RestartDetails({ hub, nav, route, incident, reload, operationId, canApprove }:
  IncidentProps & { operationId: string; canApprove: boolean }) {
  const path = route + "/restarts/" + encodeURIComponent(operationId);
  const { data, error } = useIncidentQuery<Restart>(hub, path, reload);
  if (error) return <ErrorNotice code={error} prefix="查询原重启操作失败" />;
  if (!data) return <p className="ch-muted">正在核对重启计划和节点上报结果…</p>;
  const { plan, result, status, approved_by, approved_at, requested_by, created_at } = data;
  const changed = incident.revision !== plan.incident_revision || incident.status !== "investigating";
  const reason = changed ? "故障已变化，请重新核对现场" : hub.whyCannot();
  return (
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">重启计划 <IdChip value={operationId} /></h3>
        <StatusBadge value={status} label={restartStates[status]} />
      </div>
      <Callout tone={status === "pending" ? "warn" : "neutral"} title="重启影响">{plan.impact}</Callout>
      <KeyValueGrid items={[
        { label: "申请人", value: requested_by }, { label: "申请时间", value: <TimeText value={created_at} /> },
        { label: "计划有效期至", value: <TimeText value={plan.expires_at} mode={status === "pending" ? "countdown" : "auto"} /> },
        { label: "目标环境", value: <>{plan.binding.environment_id} · r{plan.environment_revision}</> },
        { label: "目标机", value: <IdChip value={plan.binding.target_id} /> },
        { label: "申请时后端状态", value: plan.backend_state === "running" ? "运行中" : "已停止" },
        { label: "原镜像", value: <IdChip value={plan.loaded_image_id} /> },
        { label: "发布版本", value: <IdChip value={plan.release_id} onClick={() => nav.openObject(plan.release_id)} /> },
        { label: "配置", value: <IdChip value={plan.config_revision_id} onClick={() => nav.openObject(plan.config_revision_id)} /> },
        { label: "数据库修订", value: plan.database_revision },
        { label: "来源部署", value: <IdChip value={plan.deployment_id} onClick={() =>
          nav.openOperation({ kind: "deployment", operationId: plan.deployment_id, autoQuery: true })} /> },
        { label: "现场观测", value: <IdChip value={plan.observation_id} /> },
        { label: "计划摘要", value: <IdChip value={data.plan_digest} /> },
      ]} />
      {status === "pending" && canApprove && <div className="ch-btn-group">
        <ActionButton variant="danger" disabled={!!reason} disabledReason={reason}
          onClick={() => hub.command(path + "/approve", { plan_digest: data.plan_digest })}>批准按原镜像重启</ActionButton>
        {reason && <span className="ch-muted">{reason}</span>}
      </div>}
      {approved_by && <div>{approved_by} 已批准 · <TimeText value={approved_at} /></div>}
      {status === "unknown" && <Callout tone="warn">原操作结果尚未核清，请等待目标机上报，勿重复重启。</Callout>}
      {result && <KeyValueGrid items={[
        { label: "节点核对时间", value: <TimeText value={result.observed_at} /> },
        { label: "实际镜像", value: <IdChip value={result.loaded_image_id} /> },
        { label: "重启前摘要", value: <IdChip value={result.before_digest} /> },
        { label: "重启后摘要", value: <IdChip value={result.after_digest} /> },
      ]} />}
    </section>
  );
}
