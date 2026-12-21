import { IdChip, TimeText } from "./Primitives";

const driftKinds = { planned: "计划内变更", partial: "部分部署", unexpected: "计划外变化", matched: "与交付记录一致" };
const fields: Record<string, string> = {
  environment_revision: "环境修订", database_revision: "数据库修订", release_id: "发布版本",
  config_revision_id: "运行配置修订", service: "服务", loaded_image_id: "已加载镜像",
  manifest_digest: "镜像清单摘要", config_digest: "镜像配置摘要", unregistered_resource: "未登记资源",
};

export interface DriftRecord {
  kind: keyof typeof driftKinds;
  observed_at: string;
  differences: { service: string; field: string; expected: string | null; actual: string | null }[];
}

export function DriftSummary({ drift, title = "最近一次版本核对" }: { drift: DriftRecord | null; title?: string }) {
  return (
    <section className="ch-card">
      <div className="ch-section-head">
        <h3 className="ch-section-title">{title} · {drift ? driftKinds[drift.kind] : "暂无核对结果"}</h3>
        {drift && <TimeText value={drift.observed_at} />}
      </div>
      {!!drift?.differences.length && (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead><tr><th>服务</th><th>差异项</th><th>预期值</th><th>实际值</th></tr></thead>
            <tbody>{drift.differences.map(({ service, field, expected, actual }) => (
              <tr key={`${service}:${field}:${actual}`}>
                <td>{service === "environment" ? "环境" : service}</td>
                <td>{fields[field] ?? field}</td>
                <td><IdChip value={expected} /></td><td><IdChip value={actual} /></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}
