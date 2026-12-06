import { formatBytes, formatCpu, shortenId } from "../lib/format";
import { FAILURE_POLICY_LABELS, STEP_KIND_LABELS, STOP_MODE_LABELS } from "../lib/status";
import type { Json } from "../types";
import { IconChevronDown, IconDatabase, IconPackage } from "./Icons";
import { Callout, IdChip, JsonDrawer, KeyValueGrid, StatusBadge } from "./Primitives";

interface PlanStepData {
  step_id: string;
  kind: string;
  max_runtime_seconds: number;
  stop_mode: string;
  on_failure?: string;
  result_query_ref: string;
  input_ref: string;
  input_digest: string;
  preconditions_digest: string;
  postconditions_digest: string;
  compensation_step_id?: string | null;
}

export function PlanBaselineSection({
  expectedState,
  currentEnvRevision,
  hasDbMigration,
}: {
  expectedState: Json;
  currentEnvRevision: number;
  hasDbMigration: boolean;
}) {
  const startRev = Number(expectedState.environment_revision ?? 0);
  const revDrift = startRev !== currentEnvRevision;
  const dbRev = expectedState.database_revision as string | null | undefined;
  const unregistered = (expectedState.unregistered_resources as string[] | undefined) ?? [];
  const services = (expectedState.services as Record<string, Json> | undefined) ?? {};
  const serviceEntries = Object.entries(services);

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          <IconDatabase size={15} />
          <span>起始环境基线与数据库影响</span>
        </h3>
        {hasDbMigration
          ? <StatusBadge value="waiting" label="包含数据库迁移步骤" />
          : <StatusBadge value="idle" label="无数据库迁移步骤" />}
      </div>

      {revDrift && (
        <Callout tone="warn" title={`环境版本已漂移：计划基于起始 r${startRev}，当前环境为 r${currentEnvRevision}`}>
          批准前请确认当前环境变更是否已使本固定计划失效。
        </Callout>
      )}

      {hasDbMigration && (
        <Callout tone="warn" title="本计划包含数据库迁移步骤（database_migrate）">
          当前观察数据库修订为 <span className="ch-code-inline">{dbRev ?? "空库 / 尚未登记"}</span>。迁移执行遵循线性 Alembic 修订链，结果未知时保持阻塞，不自动回滚或重放。
        </Callout>
      )}

      {unregistered.length > 0 && (
        <Callout tone="danger" title={`检测到 ${unregistered.length} 项未登记资源`}>
          {unregistered.join("、")}
        </Callout>
      )}

      <KeyValueGrid
        items={[
          { label: "起始环境版本", value: <span className="ch-mono">r{startRev}</span> },
          { label: "当前环境版本", value: <span className="ch-mono">r{currentEnvRevision}</span> },
          { label: "起始数据库修订", value: dbRev ? <span className="ch-code-inline">{dbRev}</span> : "空库 / 无记录" },
          { label: "当前运行 Release", value: <IdChip value={expectedState.release_id as string | null} /> },
          { label: "当前配置修订", value: <IdChip value={expectedState.config_revision_id as string | null} /> },
        ]}
      />

      {serviceEntries.length > 0 ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>当前服务</th>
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
        <p className="ch-muted">起始环境当前无已登记的运行服务（首次空环境部署）。</p>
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
                <th>固定镜像</th>
                <th>端口</th>
                <th>重启策略</th>
                <th>健康检查</th>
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
                    <td>{health ? <StatusBadge value="current" label="已配置" /> : <span className="ch-muted">无</span>}</td>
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

export function PlanStepperSection({
  steps,
  stepInputs,
}: {
  steps: PlanStepData[];
  stepInputs: Record<string, Json>;
}) {
  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">执行步骤与停止核对策略 ({steps.length} 步)</h3>
        <span className="ch-muted">每步启动前须在线获取受限许可</span>
      </div>

      <div className="ch-stepper">
        {steps.map((step, index) => {
          const input = stepInputs[step.step_id];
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
                    <span className="ch-code-tag">{step.step_id}</span>
                  </div>
                  <span className="ch-muted ch-mono">超时上限 {step.max_runtime_seconds}s</span>
                </div>

                <div style={{ display: "flex", flexWrap: "wrap", gap: 12, fontSize: 12, color: "var(--text-secondary)" }}>
                  <span>停止模式：<strong>{STOP_MODE_LABELS[step.stop_mode] ?? step.stop_mode}</strong></span>
                  <span>失败策略：<strong>{FAILURE_POLICY_LABELS[step.on_failure ?? "stop_and_reconcile"] ?? step.on_failure}</strong></span>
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
