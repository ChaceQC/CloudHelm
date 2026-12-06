import { formatBytes, formatCpu } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import type { Json } from "../types";
import { IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function ReleaseDetailView({ detail, nav }: { detail: Json; nav: AppNavigation }) {
  const val = (detail.value as Json | undefined) ?? detail;
  const artifacts = (val.artifacts as Array<Json> | undefined) ?? [];
  const verificationRefs = (val.verification_refs as Array<Json> | undefined) ?? [];
  const runtime = (val.runtime as Json | undefined) ?? {};
  const services = (runtime.services as Record<string, Json> | undefined) ?? {};

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <KeyValueGrid
        items={[
          {
            label: "来源 Task",
            value: val.task_id
              ? <IdChip value={String(val.task_id)} onClick={() => nav.openTask(String(val.task_id))} />
              : null,
          },
          { label: "固定源码提交", value: <IdChip value={val.source_commit as string | undefined} /> },
          { label: "构建变体", value: val.variant ? <span className="ch-code-inline">{String(val.variant)}</span> : null },
          {
            label: "构建原操作",
            value: val.build_operation_id ? (
              <IdChip
                value={String(val.build_operation_id)}
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: val.task_id ? String(val.task_id) : undefined,
                  operationId: String(val.build_operation_id),
                  autoQuery: !!val.task_id,
                })}
                jumpTitle="前往原操作查询核对构建结果"
              />
            ) : null,
          },
          { label: "Build Run", value: <IdChip value={val.build_run_id as string | undefined} /> },
          { label: "构建输入摘要", value: <IdChip value={val.build_input_digest as string | undefined} /> },
          { label: "变体摘要", value: <IdChip value={val.variant_digest as string | undefined} /> },
          { label: "适用验证证据数", value: <span className="ch-mono">{verificationRefs.length} 项</span> },
        ]}
      />

      {artifacts.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">固定 OCI 制品清单 ({artifacts.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>角色 / 名称</th>
                  <th>归档摘要</th>
                  <th>Manifest 摘要</th>
                  <th>Config 摘要</th>
                  <th className="num">体积</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((art, i) => (
                  <tr key={String(art.role ?? art.name ?? i)}>
                    <td className="ch-mono" style={{ fontWeight: 500 }}>{String(art.role ?? art.name ?? `制品 #${i + 1}`)}</td>
                    <td><IdChip value={art.archive_digest as string | undefined} /></td>
                    <td><IdChip value={art.manifest_digest as string | undefined} /></td>
                    <td><IdChip value={art.config_digest as string | undefined} /></td>
                    <td className="num">{formatBytes((art.archive_bytes ?? art.size_bytes) as number | undefined)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {Object.keys(services).length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">可参数化运行契约服务 ({Object.keys(services).length})</h3>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {Object.keys(services).map(name => <span className="ch-code-inline" key={name}>{name}</span>)}
          </div>
        </section>
      )}
    </div>
  );
}

export function ConfigurationDetailView({ detail }: { detail: Json }) {
  const val = (detail.value as Json | undefined) ?? detail;
  const resources = (val.resources as Json | undefined) ?? {};
  const cfg = (val.configuration as Json | undefined) ?? {};
  const params = Object.entries((cfg.parameters as Record<string, string> | undefined) ?? {});
  const secrets = Object.entries((cfg.secret_refs as Record<string, string> | undefined) ?? {});

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <KeyValueGrid
        items={[
          { label: "绑定 ID", value: <IdChip value={val.binding_id as string | undefined} /> },
          { label: "配置修订 ID", value: <IdChip value={cfg.config_revision_id as string | undefined} /> },
          { label: "配置修订序号", value: val.revision != null ? `r${String(val.revision)}` : null },
          { label: "参数契约摘要", value: <IdChip value={val.parameter_contract_digest as string | undefined} /> },
        ]}
      />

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
          <span className="ch-stat-label">PIDs 上限</span>
          <span className="ch-stat-value ch-mono">{String(resources.pids ?? "—")}</span>
        </div>
      </div>

      {params.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">运行参数 ({params.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead><tr><th>参数名</th><th>值</th></tr></thead>
              <tbody>
                {params.map(([k, v]) => <tr key={k}><td className="ch-mono">{k}</td><td className="ch-mono">{v}</td></tr>)}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {secrets.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">Secret 引用 ({secrets.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead><tr><th>槽位</th><th>脱敏引用（不含明文值）</th></tr></thead>
              <tbody>
                {secrets.map(([k, v]) => <tr key={k}><td className="ch-mono">{k}</td><td><span className="ch-code-inline">{v}</span></td></tr>)}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

export function EnvironmentDetailView({
  detail,
  nav,
  matchedPlanId,
}: {
  detail: Json;
  nav: AppNavigation;
  matchedPlanId?: string;
}) {
  const binding = (detail.value as Json | undefined) ?? {};
  const obs = detail.observation as Json | null | undefined;
  const obsState = (obs?.state as Json | undefined) ?? {};
  const services = Object.entries((obsState.services as Record<string, Json> | undefined) ?? {});
  const secretRefs = (obs?.available_secret_refs as string[] | undefined) ?? [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <KeyValueGrid
        items={[
          { label: "观察状态", value: <StatusBadge value={String(detail.observation_status ?? "missing")} /> },
          { label: "目标标识", value: <IdChip value={binding.target_id as string | undefined} /> },
          { label: "环境版本", value: detail.environment_revision != null ? `r${String(detail.environment_revision)}` : null },
          { label: "配置版本", value: detail.config_revision != null ? `r${String(detail.config_revision)}` : null },
          { label: "命名空间", value: binding.namespace ? <span className="ch-code-inline">{String(binding.namespace)}</span> : null },
          { label: "安装标识", value: <IdChip value={binding.installation_id as string | undefined} /> },
          {
            label: "活动 Operation",
            value: detail.active_operation_id ? (
              <IdChip
                value={String(detail.active_operation_id)}
                onClick={matchedPlanId
                  ? () => nav.openOperation(buildOperationJump(String(detail.active_operation_id), {
                    planId: matchedPlanId,
                    fallback: "deployment",
                  }))
                  : undefined}
                jumpTitle={matchedPlanId ? `前往原操作查询核对部署计划 ${matchedPlanId}` : "复制活动部署 Operation ID"}
              />
            ) : "无",
          },
        ]}
      />

      {obs && (
        <section className="ch-section">
          <h3 className="ch-section-title">最近一次远端观察事实</h3>
          <KeyValueGrid
            items={[
              { label: "观察时间", value: <TimeText value={obs.observed_at as string | undefined} /> },
              { label: "执行器实例", value: <IdChip value={obs.executor_instance as string | undefined} /> },
              { label: "执行器代次", value: obs.generation != null ? `代次 ${String(obs.generation)}` : null },
              { label: "已核对收束", value: obs.reconciled ? "是" : "否" },
              { label: "数据库修订", value: obsState.database_revision ? <span className="ch-code-inline">{String(obsState.database_revision)}</span> : "空库 / 未登记" },
              { label: "观察状态摘要", value: <IdChip value={detail.observation_state_digest as string | undefined} /> },
            ]}
          />

          {services.length > 0 && (
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr><th>服务</th><th>状态</th><th>Manifest 摘要</th><th>镜像 ID</th></tr>
                </thead>
                <tbody>
                  {services.map(([name, svc]) => (
                    <tr key={name}>
                      <td className="ch-mono" style={{ fontWeight: 500 }}>{name}</td>
                      <td><StatusBadge value={String(svc.state ?? "unknown")} /></td>
                      <td><IdChip value={svc.manifest_digest as string | undefined} /></td>
                      <td><IdChip value={svc.loaded_image_id as string | undefined} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {secretRefs.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
              <span className="ch-muted">可用 Secret 引用：</span>
              {secretRefs.map(ref => <span className="ch-code-inline" key={ref}>{ref}</span>)}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
