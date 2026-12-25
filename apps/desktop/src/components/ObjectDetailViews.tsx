import type { ReactNode } from "react";
import { formatBytes, formatCpu } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import type {
  ComposeNetworkSpec, DeliverySummaryItem, EnvironmentConfigFileRef, EnvironmentView, Json,
} from "../types";
import { IconChevronDown } from "./Icons";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function ReleaseDetailView({ detail, nav }: { detail: Json; nav: AppNavigation }) {
  const val = (detail.value as Json | undefined) ?? detail;
  const artifacts = (val.artifacts as Array<Json> | undefined) ?? [];
  const verificationRefs = (val.verification_refs as Array<Json> | undefined) ?? [];
  const definition = (val.definition as Json | undefined) ?? {};
  const releasePlatform = (definition.platform as string | undefined) ?? (artifacts[0]?.platform as string | undefined);
  const runtime = (val.runtime as Json | undefined) ?? {};
  const services = (runtime.services as Record<string, Json> | undefined) ?? {};
  const networks = Object.entries((runtime.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {});
  const configs = Object.entries(
    (runtime.configs as Record<string, { content_digest?: string; size_bytes?: number; content_utf8?: string }> | undefined) ?? {},
  );
  const configFileContract = Object.entries(
    (runtime.config_file_contract as Record<string, { services?: string[]; target?: string; mode?: string; required?: boolean }> | undefined) ?? {},
  );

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
          { label: "源码提交", value: <IdChip value={val.source_commit as string | undefined} /> },
          { label: "构建变体", value: val.variant ? <span className="ch-code-inline">{String(val.variant)}</span> : null },
          { label: "目标架构", value: releasePlatform ? <span className="ch-code-inline">{releasePlatform}</span> : null },
          {
            label: "构建操作",
            value: val.build_operation_id ? (
              <IdChip
                value={String(val.build_operation_id)}
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: val.task_id ? String(val.task_id) : undefined,
                  operationId: String(val.build_operation_id),
                  autoQuery: !!val.task_id,
                })}
                jumpTitle="前往操作状态查询核对构建结果"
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
          <h3 className="ch-section-title">OCI 制品清单 ({artifacts.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>角色 / 名称</th>
                  <th>目标架构</th>
                  <th>归档摘要</th>
                  <th>Manifest 摘要</th>
                  <th>Config 摘要</th>
                  <th className="num">体积</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((art, i) => (
                  <tr key={String(art.role ?? i)}>
                    <td className="ch-mono" style={{ fontWeight: 500 }}>{String(art.role ?? `制品 #${i + 1}`)}</td>
                    <td><span className="ch-code-inline">{String(art.platform ?? releasePlatform ?? "—")}</span></td>
                    <td><IdChip value={art.archive_digest as string | undefined} /></td>
                    <td><IdChip value={art.manifest_digest as string | undefined} /></td>
                    <td><IdChip value={art.config_digest as string | undefined} /></td>
                    <td className="num">{formatBytes(art.archive_bytes as number | undefined)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {Object.keys(services).length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">可配置运行服务 ({Object.keys(services).length})</h3>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {Object.keys(services).map(name => <span className="ch-code-inline" key={name}>{name}</span>)}
          </div>
        </section>
      )}

      {networks.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">网络与外网访问策略 ({networks.length})</h3>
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
        </section>
      )}

      {configs.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">内联配置 ({configs.length})</h3>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {configs.map(([name, item]) => (
              <details key={name} className="ch-disclosure">
                <summary>
                  <span style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
                    <span className="ch-mono" style={{ fontWeight: 600, color: "var(--text-primary)" }}>{name}</span>
                    <span className="ch-muted" style={{ fontSize: 12 }}>{formatBytes(item.size_bytes)}</span>
                    <IdChip value={item.content_digest} />
                  </span>
                  <IconChevronDown size={14} style={{ flexShrink: 0 }} />
                </summary>
                <div className="ch-disclosure-body">
                  {item.content_utf8 != null ? (
                    <pre
                      className="ch-mono"
                      style={{
                        margin: 0,
                        padding: 8,
                        borderRadius: 6,
                        background: "var(--bg-subtle)",
                        fontSize: 12,
                        maxHeight: 200,
                        overflow: "auto",
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      {item.content_utf8}
                    </pre>
                  ) : (
                    <span className="ch-muted">无内联文本内容</span>
                  )}
                </div>
              </details>
            ))}
          </div>
        </section>
      )}

      {configFileContract.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">环境配置文件槽位 ({configFileContract.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>槽位名</th>
                  <th>适用服务</th>
                  <th>容器挂载路径</th>
                  <th>权限</th>
                  <th>要求</th>
                </tr>
              </thead>
              <tbody>
                {configFileContract.map(([slotName, slot]) => (
                  <tr key={slotName}>
                    <td className="ch-mono">{slotName}</td>
                    <td className="ch-mono">{(slot.services ?? []).join("、") || "—"}</td>
                    <td className="ch-mono">{slot.target ?? "—"}</td>
                    <td className="ch-mono">{slot.mode ?? "0444"}</td>
                    <td>{slot.required === false ? "可选" : "必填"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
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
  const configFiles = Object.entries(
    (cfg.config_files as Record<string, EnvironmentConfigFileRef> | undefined) ?? {},
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <KeyValueGrid
        items={[
          { label: "绑定 ID", value: <IdChip value={val.binding_id as string | undefined} /> },
          { label: "配置修订 ID", value: <IdChip value={cfg.config_revision_id as string | undefined} /> },
          { label: "配置修订序号", value: val.revision != null ? `r${String(val.revision)}` : null },
          { label: "参数定义摘要", value: <IdChip value={val.parameter_contract_digest as string | undefined} /> },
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
          <h3 className="ch-section-title">密钥引用 ({secrets.length})</h3>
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

      {configFiles.length > 0 && (
        <section className="ch-section">
          <h3 className="ch-section-title">环境配置文件 ({configFiles.length})</h3>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead><tr><th>槽位</th><th>文件版本 ID</th><th>内容摘要 (SHA-256)</th></tr></thead>
              <tbody>
                {configFiles.map(([k, v]) => (
                  <tr key={k}>
                    <td className="ch-mono">{k}</td>
                    <td><IdChip value={v.file_version_id} /></td>
                    <td><IdChip value={v.content_sha256} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

const observationLabels = {
  current: "有最新数据", stale: "已过期", unknown: "待核对", missing: "暂无数据",
};

function ReportedServices({ obs }: { obs: EnvironmentView["observation"] }) {
  const services = Object.entries(obs?.state.services ?? {});
  return (
    <section className="ch-section">
      <h3 className="ch-section-title">上报时的服务版本</h3>
      {services.length ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead><tr><th>服务</th><th>状态</th><th>Release</th><th>配置修订</th><th>镜像 ID</th><th>Manifest 摘要</th></tr></thead>
            <tbody>
              {services.map(([name, svc]) => (
                <tr key={name}>
                  <td className="ch-mono">{name}</td>
                  <td>{svc.state === "running" ? "运行中" : svc.state === "completed" ? "已完成" : "已停止"}</td>
                  <td>{svc.release_id ? <IdChip value={svc.release_id} /> : "待核对"}</td>
                  <td>{svc.config_revision_id ? <IdChip value={svc.config_revision_id} /> : "待核对"}</td>
                  <td><IdChip value={svc.loaded_image_id} /></td>
                  <td><IdChip value={svc.manifest_digest} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <span className="ch-muted">{obs?.reconciled ? "本次上报未发现服务。" : "暂无数据"}</span>}
      {!!obs?.state.unregistered_resources.length && (
        <Callout tone="warn" title="节点发现未登记的资源或状态差异">{obs.state.unregistered_resources.join("、")}</Callout>
      )}
    </section>
  );
}

export function EnvironmentDetailView({ detail, object, nav, children }: {
  detail: EnvironmentView; object: DeliverySummaryItem; nav: AppNavigation; children: ReactNode;
}) {
  const { value: binding, observation: obs, observation_status: status, probe_coverage: coverage } = detail;
  const { release_id: release, config_revision_id: config } = object;
  const operation = detail.active_operation_id;
  return (
    <>
      <section className="ch-section">
        <div className="ch-section-head">
          <h3 className="ch-section-title">环境 · {binding.environment_id}</h3>
          <StatusBadge value={status} label={observationLabels[status]} />
        </div>
        <KeyValueGrid items={[
          { label: "最后上报时间", value: <TimeText value={obs?.observed_at} fallback="暂无数据" /> },
          { label: "节点上报（近 60 秒）", value: detail.reported_recently ? "有上报" : obs ? "已过期" : "暂无数据" },
          { label: "数据库修订", value: obs?.state.database_revision ?? "暂无数据" },
        ]} />
        {obs && status !== "current" &&
          <Callout tone="warn">上报数据{status === "stale" ? "已过期" : "尚未核对"}，请等待节点重新上报后刷新。</Callout>}
      </section>
      <section className="ch-section">
        <h3 className="ch-section-title">探测覆盖</h3>
        <KeyValueGrid items={[
          { label: "容器", value: <StatusBadge value={coverage.containers} label={observationLabels[coverage.containers]} /> },
          { label: "机内 HTTP", value: observationLabels[coverage.internal_http] },
          { label: "机外 HTTP", value: observationLabels[coverage.external_http] },
        ]} />
        {children}
      </section>
      <ReportedServices obs={obs} />
      <section className="ch-section">
        <h3 className="ch-section-title">环境登记信息</h3>
        <KeyValueGrid items={[
          { label: "环境修订", value: `r${detail.environment_revision}` },
          { label: "配置版本", value: `r${detail.config_revision}` },
          { label: "关联 Release", value: release && <IdChip value={release} onClick={() => nav.openObject(release)} /> },
          { label: "关联配置修订", value: config && <IdChip value={config} onClick={() => nav.openObject(config)} /> },
          { label: "进行中操作", value: operation ? <IdChip value={operation}
            onClick={() => nav.openOperation(buildOperationJump(operation, { fallback: "deployment" }))} /> : "无" },
          { label: "目标标识", value: <IdChip value={binding.target_id} /> },
          { label: "命名空间", value: <span className="ch-code-inline">{binding.namespace}</span> },
          { label: "安装标识", value: <IdChip value={binding.installation_id} /> },
        ]} />
      </section>
      {obs && (
        <section className="ch-section">
          <h3 className="ch-section-title">上报来源</h3>
          <KeyValueGrid items={[
            { label: "执行器实例", value: <IdChip value={obs.executor_instance} /> },
            { label: "执行器版本", value: obs.generation },
            { label: "上报时已完成核对", value: obs.reconciled ? "是" : "否" },
            { label: "状态摘要", value: <IdChip value={detail.observation_state_digest} /> },
          ]} />
        </section>
      )}
    </>
  );
}
