import { useState } from "react";
import { objectPath } from "../api";
import { formatLocalTime } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { statusInfo } from "../lib/status";
import type { EmergencyMaintenanceView } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

interface Props {
  hub: Hub;
  nav: AppNavigation;
  projectId: string;
  loading: boolean;
  refresh: () => void;
}

const serviceStateLabels: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

export function EmergencyMaintenance({ items, ...props }: Props & { items: EmergencyMaintenanceView[] }) {
  const [selected, setSelected] = useState("");
  const pending = items.filter(item => item.status !== "handed_back");
  const record = items.find(item => item.maintenance_id === selected) ?? pending[0] ?? items[0];
  if (!record) return (
    <span className="ch-muted">{props.loading ? "正在查询目标机维护记录…" : "Hub 尚未收到目标机上报的本机应急维护记录。"}</span>
  );

  return (
    <details className="ch-disclosure" onToggle={e => setSelected(e.currentTarget.open ? record.maintenance_id : "")}>
      <summary>
        <span className="ch-btn-group">
          <strong>目标机维护与控制权交还</strong>
          {pending.length > 0 && <StatusBadge value="blocked" label={`${pending.length} 项尚未交还`} />}
          <span>{record.report.target_id}</span>
          <StatusBadge value={record.status} label={record.status === "needs_reconciliation" ? "恢复结果待核对" : undefined} />
        </span>
        <span className="ch-btn-group">查看维护报告 <IconChevronDown size={14} /></span>
      </summary>
      <div className="ch-disclosure-body ch-section">
        {items.length > 1 && (
          <label className="ch-field">
            <span>选择维护记录</span>
            <select className="ch-select" value={record.maintenance_id} onChange={e => setSelected(e.target.value)}>
              {items.map(item => (
                <option key={item.maintenance_id} value={item.maintenance_id}>
                  {statusInfo(item.status).label} · {item.report.target_id} · {formatLocalTime(item.report.observed_at)} · {item.maintenance_id}
                </option>
              ))}
            </select>
          </label>
        )}
        <MaintenanceReport {...props} key={record.recheck_id ?? record.recovery_result_digest} record={record} />
      </div>
    </details>
  );
}

function MaintenanceReport({ record, nav, ...props }: Props & { record: EmergencyMaintenanceView }) {
  const { report, decision, receipt, status } = record;
  const { gate, plan, state } = report;
  const action = plan.action === "controlled_restart" ? "重启服务" : "恢复兼容制品";
  const databaseRevisionText = !plan.before.database_revision && !state.database_revision
    ? "无数据库"
    : `${plan.before.database_revision ?? "无数据库"} → ${state.database_revision ?? "无数据库"}`;

  return (
    <>
      <div className="ch-section-head">
        <h3 className="ch-section-title"><span className="ch-mono">{plan.service}</span> · {action} <StatusBadge value={report.outcome} /></h3>
        <TimeText value={report.observed_at} />
      </div>
      <KeyValueGrid items={[
        { label: "维护编号", value: <IdChip value={record.maintenance_id} /> },
        { label: "环境绑定", value: <IdChip value={plan.binding_id} /> },
        { label: "节点安装标识", value: <IdChip value={gate.installation_id} /> },
        { label: "本机管理员", value: gate.local_admin_identity },
        {
          label: "原部署操作",
          value: <IdChip value={gate.original_operation_id} jumpTitle="核对原部署结果"
            onClick={() => nav.openOperation({ kind: "deployment", operationId: gate.original_operation_id, autoQuery: true })} />,
        },
        { label: "原操作状态", value: <StatusBadge value={report.original_status} /> },
        { label: "恢复操作", value: <IdChip value={plan.recovery_operation_id} /> },
        { label: "恢复结果摘要", value: <IdChip value={record.recovery_result_digest} /> },
        { label: "执行器实例", value: <IdChip value={gate.executor_instance} /> },
        { label: "上报时的执行器版本", value: report.generation },
        { label: "上报时的环境修订", value: state.environment_revision },
        { label: "数据库修订（恢复前 → 上报时）", value: databaseRevisionText },
      ]} />
      {plan.source_operation_id && <span>恢复制品来自部署操作 <IdChip value={plan.source_operation_id} /></span>}
      <RecoveryComparison report={report} />
      {status === "needs_reconciliation" && (
        <Callout tone="warn">尚未确认恢复成功，或仍有未登记资源。请联系本机管理员核对现场，普通部署继续暂停。</Callout>
      )}
      {status === "awaiting_hub" && <HandbackApproval {...props} record={record} />}
      {decision && (
        <KeyValueGrid items={[
          { label: "Hub 审批人", value: decision.hub_confirmation_ref.authority },
          { label: "Hub 确认编号", value: <IdChip value={decision.hub_confirmation_ref.object_id} /> },
          { label: "核对编号", value: <IdChip value={decision.reconciliation_ref.object_id} /> },
          { label: "新执行器版本", value: decision.expected_generation },
        ]} />
      )}
      {status === "awaiting_local" && (
        <Callout tone="info">Hub 已确认交还。请本机管理员在目标机上核对并确认，Hub 收到解锁记录前仍暂停普通部署。</Callout>
      )}
      {receipt && (
        <Callout tone="success" title="双方已确认，普通部署控制权已交还 Hub">
          本机确认编号 <IdChip value={receipt.handback.local_admin_confirmation_ref.object_id} />，
          解锁时间 <TimeText value={receipt.unlocked_at} />，交还后环境修订为 r{receipt.environment_revision}。
        </Callout>
      )}
    </>
  );
}

function RecoveryComparison({ report }: { report: EmergencyMaintenanceView["report"] }) {
  const { plan, state } = report;
  const services = new Set([...Object.keys(plan.before.services), ...Object.keys(state.services)]);
  return (
    <>
      {!state.release_id && <Callout tone="warn">没有统一的环境版本，请逐项核对服务版本与镜像。</Callout>}
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead><tr><th>服务</th><th>时间</th><th>运行状态</th><th>Release</th><th>配置修订</th><th>镜像 ID</th><th>来源操作</th></tr></thead>
          <tbody>
            {[...services].map(name => [plan.before, state].map((snapshot, index) => {
              const service = snapshot.services[name];
              return (
                <tr key={`${name}-${index}`}>
                  <td className="ch-mono">{name === plan.service ? <strong>{name}</strong> : name}</td>
                  <td>{index ? "上报时" : "恢复前"}</td>
                  <td>
                    {service
                      ? <StatusBadge value={service.state} label={serviceStateLabels[service.state] ?? service.state} />
                      : "未发现"}
                  </td>
                  <td><IdChip value={service?.release_id} /></td>
                  <td><IdChip value={service?.config_revision_id} /></td>
                  <td><IdChip value={service?.loaded_image_id} /></td>
                  <td><IdChip value={service?.operation_id} /></td>
                </tr>
              );
            }))}
          </tbody>
        </table>
      </div>
      {state.unregistered_resources.length > 0 && (
        <Callout tone="warn" title="未登记资源">{state.unregistered_resources.join("、")}</Callout>
      )}
    </>
  );
}

function HandbackApproval({ record, hub, projectId, loading, refresh }: Omit<Props, "nav"> & { record: EmergencyMaintenanceView }) {
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const route = `${objectPath(projectId, "emergency-maintenance", record.maintenance_id)}/approvals`;
  const disabledReason = hub.whyCannot("project.manage")
    ?? (loading ? "正在刷新维护记录" : hub.pending.some(item => item.route === route) ? "请先核对上次提交结果" : undefined);
  const approve = async () => {
    setError("");
    setConfirmed(false);
    const result = await hub.command(route, {
      recovery_result_digest: record.recovery_result_digest,
      resource_scope: record.report.gate.resource_scope,
      recheck_id: record.recheck_id,
    });
    if (result.error) setError(result.error);
    refresh();
  };

  return (
    <>
      <Callout tone="warn" title={record.recheck_id ? "Hub 通道身份已变化，请重新核对交还记录" : "请核对环境绑定和节点安装标识"}>
        {record.recheck_id && <>本次核对编号 <IdChip value={record.recheck_id} />。旧通道的审批不能用于本次交还。</>}
        批准后需本机管理员确认交还，完成前将暂停普通部署。
      </Callout>
      <label className="ch-check">
        <input type="checkbox" checked={confirmed} disabled={!!disabledReason} onChange={e => setConfirmed(e.target.checked)} />
        我已核对原操作、恢复结果、数据库修订和受影响的资源，确认向 Hub 交还控制权。
      </label>
      {error && <ErrorNotice code={error} prefix="交还审批未确认" />}
      <div className="ch-section-head">
        <span className="ch-muted">{disabledReason}</span>
        <ActionButton
          type="button"
          variant="primary"
          disabled={!confirmed || !!disabledReason}
          disabledReason={disabledReason ?? "请先勾选确认"}
          onClick={approve}
        >
          在 Hub 确认交还
        </ActionButton>
      </div>
    </>
  );
}
