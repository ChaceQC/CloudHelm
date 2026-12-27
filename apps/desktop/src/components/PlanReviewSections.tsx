import { stringify } from "../api";
import { formatBytes, formatCpu, formatDuration, shortenId } from "../lib/format";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS, STOP_MODE_LABELS } from "../lib/status";
import "../styles/deploy.css";
import type {
  ComposeEnvConfigFileMount, ComposeNetworkSpec, ComposeSecretFileMount, Deployment,
  DeploymentHealthProbe, DeploymentStepProgress, EnvironmentConfigFileRef, Json, RegistryImageSource,
} from "../types";
import { IconChevronDown, IconDatabase, IconPackage } from "./Icons";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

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
  remote_database_secret_rotation_failed: "数据库凭据轮换失败",
  remote_database_readiness_unresolved: "尚未确认数据库就绪",
  remote_migration_rolled_back: "迁移事务已回滚，数据库仍为原修订",
  remote_migration_command_failed: "数据库迁移命令执行失败",
  remote_registry_access_denied: "目标节点拉取 Registry 镜像被拒绝，请检查凭据权限",
  deployment_target_capacity_exceeded: "目标节点剩余资源不足",
  deployment_registry_source_invalid: "Registry 镜像源配置无效",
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

function formatMemoryQuota(memoryMib: number | undefined): string {
  if (memoryMib == null || !Number.isFinite(memoryMib)) return "—";
  if (memoryMib >= 1024) {
    const gib = memoryMib / 1024;
    const text = Number.isInteger(gib) ? String(gib) : gib.toFixed(2).replace(/\.?0+$/, "");
    return `${text} GiB`;
  }
  return `${memoryMib} MiB`;
}

function RegistrySourcesTable({ sources }: { sources: RegistryImageSource[] }) {
  if (sources.length === 0) return null;
  return (
    <div className="ch-table-wrap">
      <table className="ch-table">
        <thead>
          <tr>
            <th>服务</th>
            <th>镜像仓库</th>
            <th>Manifest 摘要</th>
            <th>Config 摘要</th>
            <th>架构</th>
            <th>拉取凭据</th>
          </tr>
        </thead>
        <tbody>
          {sources.map(src => (
            <tr key={src.role}>
              <td className="ch-mono" style={{ fontWeight: 500 }}>{src.role}</td>
              <td className="ch-mono">{src.registry_host}/{src.repository}</td>
              <td><IdChip value={src.manifest_digest} /></td>
              <td><IdChip value={src.config_digest} /></td>
              <td><span className="ch-code-inline">{src.platform ?? "—"}</span></td>
              <td className="ch-mono">{src.credential_id ? <IdChip value={src.credential_id} /> : "匿名拉取"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function formatProbeLine(probe: DeploymentHealthProbe): string {
  const kind = probe.kind ?? (probe.path ? "http" : probe.command?.length ? "exec" : probe.port ? "tcp" : "process");
  if (kind === "http") {
    const expected = probe.expected_statuses?.length
      ? probe.expected_statuses.join("/")
      : probe.status_min != null && probe.status_max != null
        ? (probe.status_min === probe.status_max ? String(probe.status_min) : `${probe.status_min}..${probe.status_max}`)
        : String(probe.expected_status ?? 200);
    return `${probe.service}${probe.port ? `:${probe.port}` : ""} · HTTP GET ${probe.path ?? "/"} → 预期状态 ${expected}`;
  }
  if (kind === "tcp") {
    return `${probe.service}${probe.port ? `:${probe.port}` : ""} · TCP 端口连通性检查`;
  }
  if (kind === "exec") {
    return `${probe.service} · 容器命令探针 ${probe.command?.join(" ") ?? ""}`.trim();
  }
  return `${probe.service} · 后台进程持续运行检查（无暴露端口）`;
}

export function PlanBaselineSection({ deployment }: { deployment: Deployment }) {
  const { expected_state: expectedState, steps, step_inputs, platform, rollback_skip_migrations, rollback_risk_summary } = deployment.plan.value;
  const hasDbMigration = steps.some(step => step.kind === "database_migrate");
  const startRev = expectedState.environment_revision;
  const revDrift = deployment.status === "approval_pending" && startRev !== deployment.environment_revision;
  const dbRev = expectedState.database_revision as string | null | undefined;
  const unregistered = (expectedState.unregistered_resources as string[] | undefined) ?? [];
  const services = (expectedState.services as Record<string, Json> | undefined) ?? {};
  const serviceEntries = Object.entries(services);
  const migrateInput = step_inputs.database_migrate as Json | undefined;
  const migrationService = String(
    migrateInput?.migration_service ?? step_inputs.health_verify?.migration_service ?? "未指定",
  );
  const databaseService = (migrateInput?.database_service ?? step_inputs.health_verify?.database_service) as string | null | undefined;
  const migrateCommand = Array.isArray(migrateInput?.command)
    ? (migrateInput.command as string[]).join(" ")
    : typeof migrateInput?.command === "string"
      ? migrateInput.command
      : "";
  const targetDbRev = migrateInput?.target_database_revision != null
    ? String(migrateInput.target_database_revision)
    : "目标版本";

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          <IconDatabase size={15} />
          <span>部署前的环境状态</span>
        </h3>
        {hasDbMigration
          ? <StatusBadge value="waiting" label="包含数据库迁移步骤" />
          : rollback_skip_migrations
            ? <StatusBadge value="info" label="应用回滚（不动业务数据库）" />
            : <StatusBadge value="idle" label="无数据库迁移步骤" />}
      </div>

      {rollback_skip_migrations && (
        <Callout tone="warn" title="应用版本回滚（保留当前数据库版本）">
          <div>仅回滚应用容器与配置，不改动业务数据库。</div>
          {rollback_risk_summary && <div style={{ marginTop: 4 }}>{rollback_risk_summary}</div>}
        </Callout>
      )}

      {revDrift && (
        <Callout tone="warn" title={`计划基于 r${startRev}，Hub 已登记 r${deployment.environment_revision}`}>
          请核对节点最新观察，按新的环境修订创建计划。
        </Callout>
      )}

      {hasDbMigration && (
        <Callout tone="warn" title={`数据库迁移 · ${dbRev ?? "空库"} → ${targetDbRev}`}>
          <div>
            {databaseService
              ? <>使用 <span className="ch-code-inline">{migrationService}</span> 服务对容器数据库 <span className="ch-code-inline">{databaseService}</span> 执行迁移。</>
              : <>使用 <span className="ch-code-inline">{migrationService}</span> 服务对外部托管数据库执行迁移。</>}
          </div>
          {migrateCommand && (
            <div style={{ marginTop: 4 }}>
              迁移命令：<span className="ch-code-inline">{migrateCommand}</span>
            </div>
          )}
        </Callout>
      )}

      {deployment.plan.value.allow_database_restart && (
        <Callout tone="warn" title="允许数据库凭据轮换与重启">
          本次部署计划已开启数据库凭据轮换，维护窗口内将同步更新凭据并短暂重启数据库服务。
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
          ...(platform ? [{ label: "目标架构", value: <span className="ch-code-inline">{platform}</span> }] : []),
          ...(step_inputs.health_verify?.database_revision === null ? [] : [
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
  registrySources,
}: {
  normalizedSpec: Json;
  configuration: Json;
  registrySources?: RegistryImageSource[];
}) {
  const services = (normalizedSpec.services as Record<string, Json> | undefined) ?? {};
  const serviceEntries = Object.entries(services);
  const networks = Object.entries((normalizedSpec.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {});
  const inlineConfigs = Object.entries(
    (normalizedSpec.configs as Record<string, { content_digest?: string; size_bytes?: number; content_utf8?: string }> | undefined) ?? {},
  );
  const secretFileMounts = Object.entries(
    (normalizedSpec.secret_file_mounts as Record<string, ComposeSecretFileMount[]> | undefined) ?? {},
  ).flatMap(([service, mounts]) => (mounts ?? []).map(mount => ({ service, ...mount })));
  const configFileMounts = Object.entries(
    (normalizedSpec.config_file_mounts as Record<string, ComposeEnvConfigFileMount[]> | undefined) ?? {},
  ).flatMap(([service, mounts]) => (mounts ?? []).map(mount => ({ service, ...mount })));
  const effectiveRegistrySources = (registrySources && registrySources.length > 0)
    ? registrySources
    : ((normalizedSpec.registry_sources as RegistryImageSource[] | undefined) ?? []);

  const resources = (configuration.resources as Json | undefined) ?? {};
  const innerConfig = (configuration.configuration as Json | undefined) ?? {};
  const params = (innerConfig.parameters as Record<string, string> | undefined) ?? {};
  const secretRefs = (innerConfig.secret_refs as Record<string, string> | undefined) ?? {};
  const configFiles = (innerConfig.config_files as Record<string, EnvironmentConfigFileRef> | undefined) ?? {};
  const paramEntries = Object.entries(params);
  const secretEntries = Object.entries(secretRefs);
  const configFileEntries = Object.entries(configFiles);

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
          <span className="ch-stat-value ch-mono">{formatMemoryQuota(resources.memory_mib as number | undefined)}</span>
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

      {networks.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <strong style={{ fontSize: 13 }}>网络与外网访问策略 ({networks.length})</strong>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>网络名称</th>
                  <th>驱动</th>
                  <th>外网出站 (egress)</th>
                  <th>仅内网 (internal)</th>
                </tr>
              </thead>
              <tbody>
                {networks.map(([name, net]) => {
                  const allowsEgress = net.egress === "allowed" || net.internal === false;
                  return (
                    <tr key={name}>
                      <td className="ch-mono">{name}</td>
                      <td><span className="ch-code-inline">{net.driver ?? "bridge"}</span></td>
                      <td>
                        <StatusBadge
                          value={allowsEgress ? "waiting" : "idle"}
                          label={allowsEgress ? "允许访问外网 (allowed)" : "仅内网隔离 (restricted)"}
                        />
                      </td>
                      <td className="ch-mono">{String(net.internal ?? !allowsEgress)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {effectiveRegistrySources.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <strong style={{ fontSize: 13 }}>Registry 镜像源覆盖 ({effectiveRegistrySources.length})</strong>
          <RegistrySourcesTable sources={effectiveRegistrySources} />
        </div>
      )}

      {(paramEntries.length > 0 || secretEntries.length > 0 || configFileEntries.length > 0) && (
        <details className="ch-disclosure">
          <summary>
            <span>
              环境参数 ({paramEntries.length})、密钥引用 ({secretEntries.length}) 与配置文件 ({configFileEntries.length})
            </span>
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
                  <thead><tr><th>密钥槽位</th><th>脱敏引用标识（不含明文值）</th></tr></thead>
                  <tbody>
                    {secretEntries.map(([k, v]) => (
                      <tr key={k}><td className="ch-mono">{k}</td><td><span className="ch-code-inline">{v}</span></td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {configFileEntries.length > 0 && (
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead><tr><th>配置文件槽位</th><th>文件版本 ID</th><th>内容摘要</th></tr></thead>
                  <tbody>
                    {configFileEntries.map(([k, v]) => (
                      <tr key={k}>
                        <td className="ch-mono">{k}</td>
                        <td><IdChip value={v.file_version_id} /></td>
                        <td><IdChip value={v.content_sha256} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </details>
      )}

      {secretFileMounts.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>机密文件挂载 ({secretFileMounts.length})</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body">
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr>
                    <th>服务</th>
                    <th>槽位</th>
                    <th>挂载路径</th>
                    <th>权限</th>
                    <th>密钥引用</th>
                  </tr>
                </thead>
                <tbody>
                  {secretFileMounts.map(item => (
                    <tr key={`${item.service}:${item.slot}:${item.target}`}>
                      <td className="ch-mono">{item.service}</td>
                      <td className="ch-mono">{item.slot}</td>
                      <td className="ch-mono">{item.target}</td>
                      <td className="ch-mono">{item.mode ?? "0400"}</td>
                      <td><span className="ch-code-inline">{item.secret_ref}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      )}

      {configFileMounts.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>环境配置文件挂载 ({configFileMounts.length})</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body">
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr>
                    <th>服务</th>
                    <th>槽位</th>
                    <th>挂载路径</th>
                    <th>权限</th>
                    <th>文件版本 ID</th>
                  </tr>
                </thead>
                <tbody>
                  {configFileMounts.map(item => (
                    <tr key={`${item.service}:${item.slot}:${item.target}`}>
                      <td className="ch-mono">{item.service}</td>
                      <td className="ch-mono">{item.slot}</td>
                      <td className="ch-mono">{item.target}</td>
                      <td className="ch-mono">{item.mode ?? "0444"}</td>
                      <td><IdChip value={item.file_version_id} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      )}

      {inlineConfigs.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>内联配置 ({inlineConfigs.length})</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {inlineConfigs.map(([name, item]) => (
              <div key={name} className="ch-card-subtle" style={{ gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong className="ch-mono">{name}</strong>
                  <span className="ch-muted" style={{ fontSize: 12 }}>{formatBytes(item.size_bytes)}</span>
                  <IdChip value={item.content_digest} />
                </div>
                {item.content_utf8 != null && (
                  <pre
                    className="ch-mono"
                    style={{
                      margin: 0,
                      padding: 8,
                      borderRadius: 6,
                      background: "var(--bg-subtle)",
                      fontSize: 12,
                      maxHeight: 160,
                      overflow: "auto",
                      whiteSpace: "pre-wrap",
                    }}
                  >
                    {item.content_utf8}
                  </pre>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </section>
  );
}

export function PlanStepperSection({ deployment }: { deployment: Deployment }) {
  const { steps, step_inputs: stepInputs, registry_sources: planRegistrySources, allow_database_restart: allowDbRestart } = deployment.plan.value;
  const completed = deployment.step_progress.filter(step => step.status === "succeeded").length;
  const pending = deployment.status === "approval_pending";

  const stepRegistryMap = (stepInputs.artifact_prepare?.registry_sources as Record<string, Json> | undefined) ?? {};
  const registrySources: Array<Pick<
    RegistryImageSource,
    "role" | "registry_host" | "repository" | "manifest_digest" | "config_digest" | "platform" | "credential_id"
  >> = (planRegistrySources && planRegistrySources.length > 0)
    ? planRegistrySources
    : Object.entries(stepRegistryMap).map(([role, item]) => ({
      role,
      registry_host: String(item.registry_host ?? ""),
      repository: String(item.repository ?? ""),
      manifest_digest: String(item.manifest_digest ?? ""),
      config_digest: String(item.config_digest ?? ""),
      platform: item.platform as RegistryImageSource["platform"],
      credential_id: (item.credential_id as string | null | undefined) ?? null,
    }));

  const healthVerify = stepInputs.health_verify;
  const genericProbes = healthVerify?.probes ?? [];
  const legacyHttpProbes = healthVerify?.http_probes ?? [];

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          {pending ? `计划执行步骤（共 ${steps.length} 步）` : `部署进度 · 已成功 ${completed}/${steps.length}`}
        </h3>
      </div>

      {allowDbRestart && (
        <Callout tone="warn" title="已启用数据库凭据轮换（允许重启数据库）">
          执行过程中将按计划更新数据库凭据并在维护窗口内重启数据库服务，再切换依赖应用。
        </Callout>
      )}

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
                      ? <StatusBadge value="stopped" label="许可已关闭，未启动" domain="deployment" />
                      : <StatusBadge value={progress.status} label={STEP_STATUS[progress.status]} domain="deployment" />}
                    {progress.observed_at && <TimeText value={progress.observed_at} />}
                  </div>
                  <span className="ch-muted ch-mono">超时上限 {formatDuration(step.max_runtime_seconds)}</span>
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
                    {allowDbRestart && (
                      <div className="ch-muted" style={{ fontSize: 12 }}>已允许数据库凭据轮换与重启</div>
                    )}
                  </div>
                )}
                {step.kind === "health_verify" && (
                  <div>
                    <strong>健康检查 · 持续观察 {formatDuration(deployment.plan.value.health_window_seconds)}</strong>
                    {genericProbes.length > 0 ? (
                      genericProbes.map((probe, idx) => (
                        <div key={`${probe.service}-${probe.kind ?? "probe"}-${probe.port ?? idx}-${probe.path ?? idx}`} className="ch-mono">
                          {formatProbeLine(probe)}
                        </div>
                      ))
                    ) : legacyHttpProbes.length > 0 ? (
                      legacyHttpProbes.map(probe => (
                        <div key={`${probe.service}:${probe.port}${probe.path}`} className="ch-mono">
                          {probe.service}:{probe.port} · HTTP GET {probe.path} → 预期 HTTP {probe.expected_status}
                        </div>
                      ))
                    ) : (
                      <div className="ch-muted">
                        无暴露端口（后台服务部署），持续确认全部服务进程稳定运行
                        {healthVerify?.required_services?.length ? `：${healthVerify.required_services.join("、")}` : ""}。
                      </div>
                    )}
                  </div>
                )}
                {step.kind === "artifact_prepare" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div className="ch-muted">
                      {deployment.node_runner_id
                        ? `使用目标机 Runner ${deployment.node_runner_id} 构建的本地镜像。`
                        : registrySources.length > 0
                          ? `以下 ${registrySources.length} 个服务从容器 Registry 拉取镜像，其余服务优先复用节点归档或从 Hub 下载。`
                          : "优先复用节点本地归档，缺失时从 Hub 下载。"}
                      {input?.archive_bytes != null ? ` 归档大小：${formatBytes(input.archive_bytes as number)}。` : ""}
                    </div>
                    {registrySources.length > 0 && (
                      <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                        {registrySources.map(src => (
                          <div key={src.role} className="ch-mono" style={{ fontSize: 12 }}>
                            {src.role} ← {src.registry_host}/{src.repository}@{shortenId(src.manifest_digest)}
                            {src.platform ? ` (${src.platform})` : ""}
                            {" · "}
                            {src.credential_id ? `凭据 ${shortenId(src.credential_id)}` : "匿名拉取"}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                <div style={{ display: "flex", flexWrap: "wrap", gap: 12, fontSize: 12, color: "var(--text-secondary)" }}>
                  <span>停止模式：<strong>{STOP_MODE_LABELS[step.stop_mode] ?? step.stop_mode}</strong></span>
                  <span>失败策略：<strong>{FAILURE_POLICY_LABELS[step.on_failure] ?? step.on_failure}</strong></span>
                </div>

                <details className="ch-disclosure">
                  <summary>
                    <span>技术摘要与步骤输入 ({step.step_id})</span>
                    <IconChevronDown size={13} />
                  </summary>
                  <div className="ch-disclosure-body ch-form-stack" style={{ gap: 8 }}>
                    <div className="ch-digest-grid">
                      <div className="ch-kv-item">
                        <dt>结果查询引用 (result_query_ref)</dt>
                        <dd><IdChip value={step.result_query_ref} /></dd>
                      </div>
                      <div className="ch-kv-item">
                        <dt>输入引用 (input_ref)</dt>
                        <dd><IdChip value={step.input_ref} /></dd>
                      </div>
                      <div className="ch-kv-item">
                        <dt>输入摘要 (input_digest)</dt>
                        <dd><IdChip value={step.input_digest} /></dd>
                      </div>
                      <div className="ch-kv-item">
                        <dt>前置条件摘要 (preconditions_digest)</dt>
                        <dd><IdChip value={step.preconditions_digest} /></dd>
                      </div>
                      <div className="ch-kv-item">
                        <dt>后置条件摘要 (postconditions_digest)</dt>
                        <dd><IdChip value={step.postconditions_digest} /></dd>
                      </div>
                    </div>
                    <pre className="ch-pre">{stringify(input ?? null)}</pre>
                  </div>
                </details>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
