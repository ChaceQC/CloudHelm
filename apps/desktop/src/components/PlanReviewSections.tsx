import { formatBytes, formatCpu, shortenId } from "../lib/format";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS, STOP_MODE_LABELS } from "../lib/status";
import type { Deployment, DeploymentStepProgress, Json } from "../types";
import { IconChevronDown, IconDatabase, IconPackage } from "./Icons";
import { Callout, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const STEP_STATUS: Record<DeploymentStepProgress["status"], string> = {
  not_started: "未开始", permit_issued: "已签发许可，等待节点回报", running: "运行中",
  succeeded: "已成功", failed_known: "失败", unknown: "待核对",
};

const STEP_REASON: Record<string, string> = {
  deployment_entry_port_conflict: "目标机入口端口已被其他进程占用",
  remote_step_execution_error: "步骤执行出错",
  remote_step_start_check_failed: "步骤启动前检查失败",
  remote_step_result_unconfirmed: "步骤结果尚未确认",
  remote_connection_unavailable: "远端连接不可用",
  remote_archive_transfer_unknown: "归档传输结果未知",
  remote_archive_deadline_exceeded: "制品准备超时",
  remote_archive_supervisor_unresolved: "归档处理进程状态未确认",
  remote_archive_content_mismatch: "归档内容与计划不符",
  remote_archive_incomplete: "归档不完整",
  remote_archive_bound_exceeded: "归档超出限制",
  remote_archive_space_insufficient: "归档处理所需磁盘空间不足",
  remote_loaded_image_identity_mismatch: "加载的镜像与计划不符",
  remote_database_secret_scope_invalid: "数据库凭据适用范围不符",
  remote_database_secret_rotation_requires_plan: "更换数据库凭据需要另行制定计划",
  remote_database_readiness_unresolved: "尚未确认数据库就绪",
  remote_migration_rolled_back: "迁移事务已回滚，数据库仍为原修订",
  remote_service_update_failed: "服务更新未完成，请核对各服务的运行版本",
  remote_network_ownership_conflict: "目标网络归属冲突",
  remote_volume_ownership_conflict: "目标卷归属冲突",
  remote_docker_request_unresolved: "Docker 请求结果未确认",
  remote_docker_connection_unresolved: "Docker 连接状态未确认",
  remote_docker_command_unresolved: "Docker 命令结果未确认",
  remote_health_failed: "持续健康检查未通过",
  remote_maintenance_active: "节点正在维护",
  remote_plan_expired: "计划已过期",
  remote_secret_reference_unavailable: "节点缺少所需的密钥引用",
  remote_actual_state_drift: "节点实际状态与步骤要求不符",
  remote_artifact_store_unavailable: "制品存储不可用",
  remote_channel_unavailable: "远端通信通道不可用",
};

export function PlanBaselineSection({ deployment }: { deployment: Deployment }) {
  const { expected_state: expectedState, steps, step_inputs } = deployment.plan.value;
  const hasDbMigration = steps.some(step => step.kind === "database_migrate");
  const startRev = expectedState.environment_revision;
  const revDrift = deployment.status === "approval_pending" && startRev !== deployment.environment_revision;
  const dbRev = expectedState.database_revision as string | null | undefined;
  const unregistered = (expectedState.unregistered_resources as string[] | undefined) ?? [];
  const services = (expectedState.services as Record<string, Json> | undefined) ?? {};
  const serviceEntries = Object.entries(services);

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          <IconDatabase size={15} />
          <span>部署前的环境状态</span>
        </h3>
        {hasDbMigration
          ? <StatusBadge value="waiting" label="包含数据库迁移步骤" />
          : <StatusBadge value="idle" label="无数据库迁移步骤" />}
      </div>

      {revDrift && (
        <Callout tone="warn" title={`计划基于 r${startRev}，Hub 已登记 r${deployment.environment_revision}`}>
          请核对节点最新观察，按新的环境修订创建计划。
        </Callout>
      )}

      {hasDbMigration && (
        <Callout tone="warn" title={`数据库迁移 · ${dbRev ?? "空库"} → ${String(step_inputs.database_migrate.target_database_revision)}`}>
          用 {step_inputs.health_verify.migration_service} 的镜像对 {step_inputs.health_verify.database_service} 执行 Alembic 迁移。
          结果未知时需核对原操作，不会自动回滚或重试。
        </Callout>
      )}

      {unregistered.length > 0 && (
        <Callout tone="danger" title={`检测到 ${unregistered.length} 项未登记资源`}>
          {unregistered.join("、")}
        </Callout>
      )}

      <KeyValueGrid
        items={[
          { label: "计划起点", value: `r${startRev}` },
          { label: "本次执行修订", value: deployment.execution_revision == null ? "尚未登记" : `r${deployment.execution_revision}` },
          { label: "Hub 当前修订", value: `r${deployment.environment_revision}` },
          { label: "节点最新观察", value: <>
            {deployment.observed_environment_revision != null && `r${deployment.observed_environment_revision} `}
            <StatusBadge value={deployment.observation_status} />
          </> },
          ...(step_inputs.health_verify.database_revision === null ? [] : [
            { label: "起始数据库修订", value: dbRev ? <span className="ch-code-inline">{dbRev}</span> : "空库 / 无记录" },
          ]),
          { label: "起始 Release", value: <IdChip value={expectedState.release_id as string | null} /> },
          { label: "起始配置修订", value: <IdChip value={expectedState.config_revision_id as string | null} /> },
        ]}
      />

      {serviceEntries.length > 0 ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>起始服务</th>
                <th>运行状态</th>
                <th>Manifest 摘要</th>
                <th>Config 摘要</th>
                <th>身份类型</th>
              </tr>
            </thead>
            <tbody>
              {serviceEntries.map(([name, svc]) => (
                <tr key={name}>
                  <td className="ch-mono" style={{ fontWeight: 500 }}>{name}</td>
                  <td><StatusBadge value={String(svc.state ?? "unknown")} /></td>
                  <td><IdChip value={String(svc.manifest_digest ?? "")} /></td>
                  <td><IdChip value={String(svc.config_digest ?? "")} /></td>
                  <td><span className="ch-code-inline">{String(svc.docker_identity_kind ?? "—")}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="ch-muted">创建计划时，目标环境没有已登记的运行服务。</p>
      )}
    </section>
  );
}

export function PlanSpecSection({
  normalizedSpec,
  configuration,
}: {
  normalizedSpec: Json;
  configuration: Json;
}) {
  const services = (normalizedSpec.services as Record<string, Json> | undefined) ?? {};
  const serviceEntries = Object.entries(services);
  const resources = (configuration.resources as Json | undefined) ?? {};
  const innerConfig = (configuration.configuration as Json | undefined) ?? {};
  const params = (innerConfig.parameters as Record<string, string> | undefined) ?? {};
  const secretRefs = (innerConfig.secret_refs as Record<string, string> | undefined) ?? {};
  const paramEntries = Object.entries(params);
  const secretEntries = Object.entries(secretRefs);

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          <IconPackage size={15} />
          <span>目标服务、配置与资源配额 ({serviceEntries.length} 个服务)</span>
        </h3>
      </div>

      {serviceEntries.length > 0 && (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>服务名</th>
                <th>目标镜像</th>
                <th>入口端口（目标机 → 容器）</th>
                <th>重启策略</th>
                <th>容器健康检查</th>
              </tr>
            </thead>
            <tbody>
              {serviceEntries.map(([name, svc]) => {
                const ports = (svc.ports as Array<Json> | undefined) ?? [];
                const health = svc.healthcheck as Json | null | undefined;
                const image = String(svc.image ?? "");
                return (
                  <tr key={name}>
                    <td className="ch-mono" style={{ fontWeight: 600 }}>{name}</td>
                    <td><IdChip value={image} /></td>
                    <td className="ch-mono">
                      {ports.length === 0 ? "—" : ports.map(p => `${p.host_ip ?? ""}${p.host_ip ? ":" : ""}${p.published ?? ""}→${p.target ?? ""}`).join(", ")}
                    </td>
                    <td><span className="ch-code-inline">{String(svc.restart ?? "no")}</span></td>
                    <td>{health && !health.disable ? <StatusBadge value="current" label="已启用" /> : <span className="ch-muted">无</span>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">内存配额</span>
          <span className="ch-stat-value ch-mono">{resources.memory_mib != null ? `${String(resources.memory_mib)} MiB` : "—"}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">CPU 配额</span>
          <span className="ch-stat-value ch-mono">{formatCpu(resources.cpu_millicores as number | undefined)}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">磁盘配额</span>
          <span className="ch-stat-value ch-mono">{formatBytes(resources.disk_bytes as number | undefined)}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">进程数上限 (PIDs)</span>
          <span className="ch-stat-value ch-mono">{String(resources.pids ?? "—")}</span>
        </div>
      </div>

      {(paramEntries.length > 0 || secretEntries.length > 0) && (
        <details className="ch-disclosure">
          <summary>
            <span>环境参数 ({paramEntries.length}) 与 Secret 引用 ({secretEntries.length})</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {paramEntries.length > 0 && (
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead><tr><th>参数键</th><th>参数值</th></tr></thead>
                  <tbody>
                    {paramEntries.map(([k, v]) => (
                      <tr key={k}><td className="ch-mono">{k}</td><td className="ch-mono">{v}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {secretEntries.length > 0 && (
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead><tr><th>Secret 槽位</th><th>脱敏引用标识（不含明文值）</th></tr></thead>
                  <tbody>
                    {secretEntries.map(([k, v]) => (
                      <tr key={k}><td className="ch-mono">{k}</td><td><span className="ch-code-inline">{v}</span></td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </details>
      )}
    </section>
  );
}

export function PlanStepperSection({ deployment }: { deployment: Deployment }) {
  const { steps, step_inputs: stepInputs } = deployment.plan.value;
  const completed = deployment.step_progress.filter(step => step.status === "succeeded").length;
  const pending = deployment.status === "approval_pending";
  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          {pending ? `计划执行步骤（共 ${steps.length} 步）` : `部署进度 · 已成功 ${completed}/${steps.length}`}
        </h3>
        <span className="ch-muted">{pending ? "每步开始前，节点都要在线申请执行许可" : "进度取自最近回报，运行中表示节点已报告启动"}</span>
      </div>

      <div className="ch-stepper">
        {steps.map((step, index) => {
          const input = stepInputs[step.step_id];
          const progress = deployment.step_progress.find(item => item.step_id === step.step_id)!;
          const isDb = step.kind === "database_migrate";
          return (
            <div
              className="ch-step-item"
              key={step.step_id}
              style={isDb ? { borderColor: "var(--warn-border)", background: "var(--warn-bg)" } : undefined}
            >
              <span className="ch-step-num">{index + 1}</span>
              <div className="ch-step-content">
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong>{STEP_KIND_LABELS[step.kind] ?? step.kind}</strong>
                    {deployment.cancellation_status === "stopped" && progress.status === "permit_issued"
                      ? <StatusBadge value="stopped" label="许可已关闭，未启动" />
                      : <StatusBadge value={progress.status} label={STEP_STATUS[progress.status]} />}
                    {progress.observed_at && <TimeText value={progress.observed_at} />}
                  </div>
                  <span className="ch-muted ch-mono">超时上限 {step.max_runtime_seconds}s</span>
                </div>

                {progress.reason_code && (
                  <div>
                    {STEP_REASON[progress.reason_code]} <span className="ch-code-tag">{progress.reason_code}</span>
                  </div>
                )}
                {step.step_id === "service_update" && (
                  <div>
                    <div>依赖顺序　{stepInputs.service_update.order.join(" → ")}</div>
                    <div>本步启动或替换　{stepInputs.service_update.downtime_services.join("、") || "无"}</div>
                  </div>
                )}
                {step.kind === "health_verify" && (
                  <div>
                    <strong>HTTP 探针 · 持续检查 {deployment.plan.value.health_window_seconds} 秒</strong>
                    {stepInputs.health_verify.http_probes.map(probe => (
                      <div key={probe.service + probe.path} className="ch-mono">
                        {probe.service}:{probe.port} · GET {probe.path} → 预期 HTTP {probe.expected_status}
                      </div>
                    ))}
                  </div>
                )}
                {step.kind === "artifact_prepare" && (
                  <div className="ch-muted">
                    {deployment.node_runner_id
                      ? `目标机 Runner ${deployment.node_runner_id} 已用源码构建镜像。本步在目标机校验并加载，镜像不经 Hub 传输。`
                      : input.delivery_mode === "ghcr"
                        ? "目标节点从 GHCR 拉取获批的镜像，其余镜像从归档加载。"
                        : "目标节点优先复用本地归档，缺少时从 Hub 下载。每份归档最多尝试 3 次，退出本步后不再续传。"}
                    镜像归档共 {formatBytes(input.archive_bytes as number)}，此处未统计网络流量。
                  </div>
                )}

                <div style={{ display: "flex", flexWrap: "wrap", gap: 12, fontSize: 12, color: "var(--text-secondary)" }}>
                  <span>停止模式：<strong>{STOP_MODE_LABELS[step.stop_mode] ?? step.stop_mode}</strong></span>
                  <span>失败策略：<strong>{FAILURE_POLICY_LABELS[step.on_failure] ?? step.on_failure}</strong></span>
                  <span>结果查询：<span className="ch-code-inline">{shortenId(step.result_query_ref, 20, 8)}</span></span>
                </div>

                <JsonDrawer
                  title={`步骤输入与前后置摘要 (${step.step_id})`}
                  value={{
                    input_ref: step.input_ref,
                    input_digest: step.input_digest,
                    preconditions_digest: step.preconditions_digest,
                    postconditions_digest: step.postconditions_digest,
                    step_input: input ?? null,
                  }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
