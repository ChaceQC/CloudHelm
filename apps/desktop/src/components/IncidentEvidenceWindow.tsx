import { useState } from "react";
import { objectPath } from "../api";
import { formatBytes, formatCpu, formatLocalTime } from "../lib/format";
import { type IncidentProps, probeSources, serviceNames, useIncidentQuery } from "../lib/incidents";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

type Service = keyof typeof serviceNames;
interface EvidenceWindow {
  service: Service; since: string; until: string; truncated: boolean; log_gap: boolean;
  logs: { at: string; stream: "stdout" | "stderr"; message: string }[];
  events: { at: string; event_id: string; event_type: string }[];
  metrics: {
    at: string; period_seconds: 60 | 300; source: Service | "internal_http" | "external_http";
    samples: number; state: "running" | "stopped" | null; cpu_millicores: number | null;
    memory_bytes: number | null; duration_ms: number | null; failures: number; gap: boolean;
  }[];
}

export function IncidentEvidenceWindow({ hub, incident, reload }: IncidentProps) {
  const base = objectPath(incident.project_id, "environments", incident.binding_id) + "/evidence/";
  const [query, setQuery] = useState({ path: "backend/15/0", index: 0 });
  const [until, setUntil] = useState("");
  return (
    <section className="ch-card">
      <h3 className="ch-section-title">查看故障前后的运行情况</h3>
      <form className="ch-form-stack" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const end = until ? Math.floor(Date.parse(until) / 1000) : 0;
        setQuery({ path: [form.get("service"), form.get("minutes"), end].join("/"), index: query.index + 1 });
      }}>
        <div className="ch-kv-grid">
          <label className="ch-field">
            <span className="ch-field-label">服务</span>
            <select className="ch-select" name="service">
              {Object.entries(serviceNames).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
            </select>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">向前查询（分钟）</span>
            <input className="ch-input" type="number" name="minutes" required min={1} max={120} defaultValue={15} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">截止时间（本地，留空查最新）</span>
            <input className="ch-input" type="datetime-local" step={1} value={until} onChange={e => setUntil(e.target.value)} />
          </label>
        </div>
        <div className="ch-btn-group">
          <ActionButton type="submit" size="sm" variant="primary">查询时段</ActionButton>
          <ActionButton type="button" size="sm" onClick={() =>
            setUntil(formatLocalTime(incident.first_failed_at).replace(" ", "T"))}>填入首次异常时间</ActionButton>
        </div>
      </form>
      <EvidenceResults key={query.index} hub={hub} route={base + query.path} reload={reload} />
    </section>
  );
}

function EvidenceResults({ hub, route, reload }: Pick<IncidentProps, "hub" | "route" | "reload">) {
  const { data, error } = useIncidentQuery<EvidenceWindow>(hub, route, reload);
  if (error) return <ErrorNotice code={error} prefix="查询运行记录失败" />;
  if (!data) return <p className="ch-muted">正在查询运行记录…</p>;
  const { service, since, until, logs, events, metrics } = data;
  return <>
    <strong>{serviceNames[service]} · {formatLocalTime(since)} 至 {formatLocalTime(until)}</strong>
    {(data.log_gap || data.truncated) && <Callout tone="warn">
      {data.log_gap && "部分时段缺少日志。"}{data.truncated && "日志或事件已截断，可缩短查询时段。"}
    </Callout>}
    <p className="ch-muted">日志仅保留近 2 小时的脱敏分类，最多显示 500 行、1 MiB。环境事件最多显示 100 条。</p>
    <details className="ch-disclosure">
      <summary>{serviceNames[service]}容器日志 · {logs.length} 行<IconChevronDown size={14} /></summary>
      <pre className="ch-pre">{logs.map(line =>
        [formatLocalTime(line.at), line.stream, line.message].join("  ")).join("\n") || "此时段没有日志记录"}</pre>
    </details>
    <details className="ch-disclosure">
      <summary>环境事件 · {events.length} 条<IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-form-stack" style={{ maxHeight: 280, overflow: "auto" }}>
        {events.map(event => <div key={event.event_id}>
          {formatLocalTime(event.at)} · {event.event_type} <IdChip value={event.event_id} />
        </div>)}
        {!events.length && "此时段没有环境事件"}
      </div>
    </details>
    <h4 className="ch-section-title">服务资源与业务探测</h4>
    <p className="ch-muted">近 24 小时按分钟汇总，此前按 5 分钟汇总，共保留 7 天。容器状态取时段内最后一次上报。</p>
    <div className="ch-table-wrap" style={{ maxHeight: 400 }}>
      <table className="ch-table">
        <thead><tr><th>时段开始</th><th>来源</th><th>样本数</th><th>状态</th><th>CPU 峰值</th>
          <th>内存峰值</th><th>最长耗时</th><th>失败次数</th></tr></thead>
        <tbody>{metrics.map(row => (
          <tr key={row.at + row.source}>
            <td>{formatLocalTime(row.at)} · {row.period_seconds / 60} 分钟</td>
            <td>{row.source === "internal_http" || row.source === "external_http"
              ? probeSources[row.source] : serviceNames[row.source]}</td>
            <td>{row.samples} {row.gap && <StatusBadge value="stale" label="有缺口" />}</td>
            <td>{row.state ? row.state === "running" ? "运行中" : "已停止" : "—"}</td>
            <td>{formatCpu(row.cpu_millicores)}</td><td>{formatBytes(row.memory_bytes)}</td>
            <td>{row.duration_ms == null ? "—" : row.duration_ms + " ms"}</td>
            <td>{row.source === service || !row.samples ? "—" : row.failures}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  </>;
}
