import type { AppNavigation } from "../lib/navigation";
import type { Deployment, DeploymentState } from "../types";
import { IconArrowUpRight } from "./Icons";
import { ActionButton, Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

function ServiceTable({ deployment, state }: { deployment: Deployment; state: DeploymentState }) {
  const plan = deployment.plan.value;
  const { expected_loaded_image_ids: images, downtime_services: replace } = plan.step_inputs.service_update;
  const config = plan.configuration.configuration.config_revision_id;
  const names = new Set([...Object.keys(images), ...Object.keys(state.services)]);
  const versions = new Set<string>();
  const rows = [...names].map(name => {
    const service = state.services[name];
    const database = name === plan.step_inputs.health_verify.database_service;
    const retained = replace.includes(name) ? undefined : plan.expected_state.services[name];
    if (!retained && !database && service?.release_id && service.state === "running") versions.add(service.release_id);
    let difference;
    if (!images[name]) difference = "计划外服务";
    else if (!service) difference = "未发现服务";
    else if (service.state === "stopped") difference = "服务已停";
    else if (service.loaded_image_id !== images[name]) difference = "镜像不同";
    else if (!service.release_id || !service.config_revision_id) difference = "来源或配置待核对";
    else if (retained && service.operation_id !== retained.operation_id) difference = "服务所属操作不同";
    else if (service.release_id !== (retained?.release_id ?? plan.release_id)) difference = "版本不同";
    else if (service.config_revision_id !== (retained?.config_revision_id ?? config)) difference = "配置不同";
    else if (database) {
      if (!state.database_revision) difference = "数据库修订待核对";
      else if (state.database_revision !== plan.step_inputs.health_verify.database_revision) difference = "数据库修订不同";
    }
    if (!difference && deployment.observation_status !== "current") difference = "待核对";
    return (
      <tr key={name}>
        <td className="ch-mono">{name}</td>
        <td>{service ? (service.state === "running" ? "运行中" : "已停止") : "未发现"}</td>
        <td><StatusBadge value={difference ? "needs_review" : "current"} label={difference ?? (retained ? "按计划保留" : "符合计划")} domain="deployment" /></td>
        <td><IdChip value={service?.release_id} /></td>
        <td><IdChip value={service?.config_revision_id} /></td>
        <td><IdChip value={service?.loaded_image_id} /></td>
      </tr>
    );
  });
  return (
    <>
      {versions.size > 1 && <Callout tone="warn" title="应用服务正在运行不同版本">
        请核对本次需要替换的服务及其实际 Release。
      </Callout>}
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead><tr><th>服务</th><th>运行状态</th><th>与计划对比</th><th>实际 Release</th><th>配置修订</th><th>实际镜像 ID</th></tr></thead>
          <tbody>{rows}</tbody>
        </table>
      </div>
      {state.unregistered_resources.length > 0 && (
        <Callout tone="warn" title="节点发现未登记的资源或状态差异">{state.unregistered_resources.join("、")}</Callout>
      )}
    </>
  );
}

export function PlanObservation({ deployment, nav }: { deployment: Deployment; nav: AppNavigation }) {
  const { observed_state: state, observation_status: observation, cancellation_status: cancellation } = deployment;
  const plan = deployment.plan.value;
  const original = plan.recovery_of;
  const downtime = plan.step_inputs.service_update.downtime_services;
  const revision = deployment.execution_revision ?? plan.expected_state.environment_revision;
  return (
    <section className="ch-section">
      {original && (
        <Callout tone="warn" title="服务恢复计划">
          原操作 <IdChip value={original} jumpTitle="核对原部署结果"
            onClick={() => nav.openOperation({ kind: "deployment", operationId: original, autoQuery: true })} />。
          {downtime.length ? `仅重建 ${downtime.join("、")}，切换期间这些服务会短暂中断。` : "无需重建服务。"}
          {plan.expected_state.database_revision && `保留数据库修订 ${plan.expected_state.database_revision}，跳过数据库迁移。`}
          恢复后执行健康检查。
        </Callout>
      )}
      {cancellation === "cancel_requested" && (
        <Callout tone="warn" title="已受理取消申请，等待节点确认停止">
          Hub 已停止签发新许可。请保留原操作占用的资源，等待节点核对已发许可和执行结果。
          如果节点已重启，请维护人员在原安装上用此操作 ID 运行 <code>--reconcile-operation</code>，确认停止后再重新登记。
        </Callout>
      )}
      {cancellation === "stopped" && (
        <Callout tone="neutral" title="已确认部署停止">
          {deployment.execution_revision == null ? "节点未启动本次部署。" : "已执行的变更会保留。请核对服务状态和各步骤结果。"}
        </Callout>
      )}
      <div className="ch-section-head">
        <h3 className="ch-section-title">节点上报的环境状态</h3>
        <div className="ch-btn-group">
          <StatusBadge value={observation} domain="deployment" />
          <ActionButton size="sm" type="button" onClick={() => nav.openObject(plan.binding.binding_id)}>
            查看当前环境 <IconArrowUpRight size={12} />
          </ActionButton>
        </div>
      </div>
      <KeyValueGrid items={[
        { label: "计划 Release", value: <IdChip value={plan.release_id} /> },
        { label: "环境整体版本", value: state?.release_id ? <IdChip value={state.release_id} /> : "尚未确认完整版本" },
        ...(plan.step_inputs.health_verify.database_revision === null ? [
          { label: "数据库", value: "此应用无需数据库和迁移" },
        ] : [
          { label: "数据库目标修订", value: plan.step_inputs.health_verify.database_revision },
          { label: "数据库实际修订", value: state?.database_revision ?? "暂无修订记录" },
        ]),
        { label: "节点上报时间", value: <TimeText value={deployment.observed_at} /> },
        { label: "节点 / Hub 环境修订", value: `${state ? "r" + state.environment_revision : "—"} / r${deployment.environment_revision}` },
      ]} />
      {observation !== "current" && (
        <Callout tone="warn">{state ? "上次上报已过期或尚未核对，以下数据只能用于排查。" : "当前登记的执行器尚未上报此环境的状态。"}
          请确认节点在线，等待新上报后刷新。
        </Callout>
      )}
      {state && state.environment_revision !== revision && (
        <Callout tone="info">此计划对应 r{revision}，下表来自节点上报的 r{state.environment_revision}。请按步骤记录核对本次执行结果。</Callout>
      )}
      {state && <ServiceTable deployment={deployment} state={state} />}
    </section>
  );
}
