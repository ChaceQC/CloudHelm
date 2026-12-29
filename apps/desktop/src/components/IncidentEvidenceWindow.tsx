import { useMemo, useState } from "react";
import { objectPath } from "../api";
import { formatBytes, formatCpu, formatDuration, formatLocalTime } from "../lib/format";
import { useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { INCIDENT_SOURCE_LABELS } from "../lib/status";
import "../styles/ops-settings.css";
import type { EvidenceMetric, EvidenceWindowView, IncidentView, LogLevel } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconSearch } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, SegmentedControl, StatusBadge } from "./Primitives";
import { ServiceLiveLogs } from "./ServiceLiveLogs";

const LEVEL_STYLES: Record<LogLevel, { bg: string; color: string }> = {
  DEBUG: { bg: "var(--term-badge-bg)", color: "var(--term-muted)" },
  INFO: { bg: "var(--term-info-bg)", color: "var(--term-info-fg)" },
  WARN: { bg: "var(--term-warn-bg)", color: "var(--term-warn-fg)" },
  ERROR: { bg: "var(--term-danger-bg)", color: "var(--term-danger-fg)" },
  FATAL: { bg: "var(--term-danger-bg)", color: "var(--term-danger-fg)" },
  OTHER: { bg: "var(--term-badge-bg)", color: "var(--term-badge-fg)" },
};

const STATE_LABELS: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

function computeHighLatencyThreshold(metrics: EvidenceMetric[]): number {
  const durations = metrics
    .map(row => row.duration_ms)
    .filter((v): v is number => v != null && Number.isFinite(v) && v > 0)
    .sort((a, b) => a - b);
  if (durations.length < 4) return 1500;
  const median = durations[Math.floor(durations.length / 2)];
  return Math.max(800, Math.min(2000, median * 3));
}

function classifyMetricRow(row: EvidenceMetric, highLatencyMs: number): {
  tone: "danger" | "warn" | "normal";
  highLatency: boolean;
} {
  const highLatency = row.duration_ms != null && row.duration_ms >= highLatencyMs;
  if (row.failures > 0 || row.state === "stopped") {
    return { tone: "danger", highLatency };
  }
  if (row.gap || highLatency) {
    return { tone: "warn", highLatency };
  }
  return { tone: "normal", highLatency: false };
}

export function IncidentEvidenceWindow({
  hub,
  incident,
  reload,
  services,
}: {
  hub: Hub;
  nav?: AppNavigation;
  incident: IncidentView;
  route?: string;
  reload: number;
  services: string[];
}) {
  const base = objectPath(incident.project_id, "environments", incident.binding_id) + "/evidence/";
  const defaultService = incident.affected_services?.find(s => services.includes(s)) ?? services[0] ?? "";
  const [mode, setMode] = useState<"window" | "live">("window");
  const [selectedService, setSelectedService] = useState(defaultService);
  const [query, setQuery] = useState({ path: `${defaultService}/15/0`, index: 0 });
  const [until, setUntil] = useState("");

  if (!services.length) {
    return <p className="ch-muted">故障发生时没有关联部署记录，暂无可查询的服务。</p>;
  }

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <h3 className="ch-section-title">服务运行取证与实时日志</h3>
        <SegmentedControl
          value={mode}
          ariaLabel="日志查看模式"
          onChange={setMode}
          options={[
            { value: "window", label: "历史时段取证" },
            { value: "live", label: "实时容器日志" },
          ]}
        />
      </div>

      {mode === "live" ? (
        <ServiceLiveLogs
          hub={hub}
          projectId={incident.project_id}
          bindingId={incident.binding_id}
          services={services}
          initialService={selectedService}
        />
      ) : (
        <section className="ch-card">
          <form
            className="ch-form-stack"
            onSubmit={event => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              const svc = String(form.get("service") ?? defaultService);
              setSelectedService(svc);
              const end = until ? Math.floor(Date.parse(until) / 1000) : 0;
              setQuery({ path: [svc, form.get("minutes"), end].join("/"), index: query.index + 1 });
            }}
          >
            <div className="ch-kv-grid">
              <label className="ch-field">
                <span className="ch-field-label">服务</span>
                <select
                  className="ch-select ch-input-mono"
                  name="service"
                  value={selectedService}
                  onChange={e => setSelectedService(e.target.value)}
                >
                  {services.map(name => <option value={name} key={name}>{name}</option>)}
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
              <ActionButton
                type="button"
                size="sm"
                onClick={() => setUntil(formatLocalTime(incident.first_failed_at).replace(" ", "T"))}
              >
                填入首次异常时间
              </ActionButton>
            </div>
          </form>
          <EvidenceResults key={query.index} hub={hub} route={base + query.path} reload={reload} />
        </section>
      )}
    </div>
  );
}

function EvidenceResults({ hub, route, reload }: { hub: Hub; route: string; reload: number }) {
  const { data, error, reload: reloadEvidence } = useIncidentQuery<EvidenceWindowView>(hub, route, reload);
  const [levelFilter, setLevelFilter] = useState<"ALL" | LogLevel>("ALL");
  const [keyword, setKeyword] = useState("");

  const filteredLogs = useMemo(() => {
    const list = data?.logs ?? [];
    const q = keyword.trim().toLowerCase();
    return list.filter(line => {
      const lvl: LogLevel = line.level ?? "INFO";
      if (levelFilter !== "ALL" && lvl !== levelFilter) return false;
      if (q && !line.message.toLowerCase().includes(q) && !lvl.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [data?.logs, levelFilter, keyword]);

  const highLatencyMs = useMemo(
    () => computeHighLatencyThreshold(data?.metrics ?? []),
    [data?.metrics],
  );

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询运行记录失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadEvidence}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询运行记录…</p>;

  const { service, since, until, logs, events, metrics } = data;
  const spikeCount = metrics.filter(row => classifyMetricRow(row, highLatencyMs).tone !== "normal").length;

  return (
    <>
      <strong>{service} · {formatLocalTime(since)} 至 {formatLocalTime(until)}</strong>
      {(data.log_gap || data.truncated) && (
        <Callout tone="warn">
          {data.log_gap && "部分时段缺少日志。"}
          {data.truncated && "日志或事件已截断，可缩短查询时段。"}
        </Callout>
      )}
      <p className="ch-muted">近 2 小时，最多 1000 行脱敏日志与 100 条事件。</p>

      <details className="ch-disclosure" open={logs.length > 0}>
        <summary>{service} 容器日志 · {filteredLogs.length}/{logs.length} 行<IconChevronDown size={14} /></summary>
        <div className="ch-disclosure-body ch-form-stack">
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <select
              className="ch-select"
              style={{ width: 130 }}
              value={levelFilter}
              onChange={e => setLevelFilter(e.target.value as "ALL" | LogLevel)}
            >
              {(["ALL", "DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OTHER"] as const).map(lvl => (
                <option key={lvl} value={lvl}>{lvl === "ALL" ? "全部级别" : lvl}</option>
              ))}
            </select>
            <div className="ch-search-box" style={{ flex: "1 1 200px", maxWidth: 360 }}>
              <IconSearch size={13} />
              <input
                className="ch-search-input"
                value={keyword}
                onChange={e => setKeyword(e.target.value)}
                placeholder="筛选日志关键词…"
              />
            </div>
          </div>

          <div
            className="ch-mono"
            style={{
              maxHeight: 360,
              overflow: "auto",
              padding: 10,
              fontSize: 12,
              lineHeight: 1.55,
              borderRadius: "var(--radius-sm)",
              border: "1px solid var(--term-border)",
              background: "var(--term-bg)",
              color: "var(--term-fg)",
            }}
          >
            {filteredLogs.length === 0 ? (
              <span style={{ color: "var(--term-muted)" }}>{logs.length === 0 ? "此时段没有日志记录" : "没有符合筛选条件的日志"}</span>
            ) : (
              filteredLogs.map((line, index) => {
                const lvl: LogLevel = line.level ?? "INFO";
                const style = LEVEL_STYLES[lvl] ?? LEVEL_STYLES.OTHER;
                const isStderr = line.stream === "stderr";
                return (
                  <div
                    key={`${line.at}-${index}`}
                    style={{ display: "flex", alignItems: "baseline", gap: 8, whiteSpace: "pre-wrap", wordBreak: "break-word", marginBottom: 2 }}
                  >
                    <span style={{ flexShrink: 0, fontSize: 12, color: "var(--term-muted)" }}>{formatLocalTime(line.at)}</span>
                    <span style={{ flexShrink: 0, fontSize: 12, padding: "0 5px", borderRadius: 4, background: isStderr ? "var(--term-danger-bg)" : "var(--term-badge-bg)", color: isStderr ? "var(--term-danger-fg)" : "var(--term-badge-fg)" }}>
                      {line.stream}
                    </span>
                    <span style={{ flexShrink: 0, fontSize: 12, fontWeight: 600, padding: "0 5px", borderRadius: 4, background: style.bg, color: style.color }}>
                      {lvl}
                    </span>
                    <span style={{ flex: 1, minWidth: 0 }}>{line.message}</span>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </details>

      <details className="ch-disclosure">
        <summary>环境事件 · {events.length} 条<IconChevronDown size={14} /></summary>
        <div className="ch-disclosure-body ch-form-stack ch-scroll-stack" style={{ maxHeight: 280, overflow: "auto" }}>
          {events.map(event => (
            <div key={event.event_id}>
              {formatLocalTime(event.at)} · {event.event_type} <IdChip value={event.event_id} />
            </div>
          ))}
          {!events.length && "此时段没有环境事件"}
        </div>
      </details>

      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <h4 className="ch-section-title">服务资源与业务探测（近 7 天）</h4>
        <span className="ch-muted" style={{ fontSize: 12 }}>
          {spikeCount > 0 ? `共 ${spikeCount} 个异常或突刺时段已高亮` : "近 7 天监控数据汇总"}
        </span>
      </div>
      <div className="ch-table-wrap" style={{ maxHeight: 400 }}>
        <table className="ch-table">
          <thead>
            <tr>
              <th>时段开始</th><th>来源</th><th>样本数</th><th>状态</th><th>CPU 峰值</th>
              <th>内存峰值</th><th>最长耗时</th><th>失败次数</th>
            </tr>
          </thead>
          <tbody>
            {metrics.map(row => {
              const { tone, highLatency } = classifyMetricRow(row, highLatencyMs);
              const rowClass = tone === "danger"
                ? "ch-metric-spike-danger"
                : tone === "warn"
                  ? "ch-metric-spike-warn"
                  : undefined;
              const periodLabel = formatDuration(row.period_seconds);
              return (
                <tr key={row.at + row.source} className={rowClass}>
                  <td>{formatLocalTime(row.at)} · {periodLabel}</td>
                  <td>{INCIDENT_SOURCE_LABELS[row.source] ?? row.source}</td>
                  <td>{row.samples} {row.gap && <StatusBadge value="stale" label="有缺口" />}</td>
                  <td>
                    {row.state ? (
                      row.state === "stopped"
                        ? <StatusBadge value="failed" label={STATE_LABELS[row.state]} />
                        : (STATE_LABELS[row.state] ?? row.state)
                    ) : "—"}
                  </td>
                  <td>{formatCpu(row.cpu_millicores)}</td>
                  <td>{formatBytes(row.memory_bytes)}</td>
                  <td>
                    {row.duration_ms == null ? "—" : (
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <span className="ch-mono">{row.duration_ms} ms</span>
                        {highLatency && <StatusBadge value="warn" label="高延迟" />}
                      </span>
                    )}
                  </td>
                  <td>
                    {row.source === service || !row.samples ? "—" : (
                      row.failures > 0
                        ? <StatusBadge value="failed" label={`${row.failures} 次失败`} />
                        : row.failures
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
