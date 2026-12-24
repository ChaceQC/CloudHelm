import { listen } from "@tauri-apps/api/event";
import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { formatLocalTime } from "../lib/format";
import type {
  EvidenceLine, LogLevel, LogStream, ServiceLogTailResponse, ServiceLogsStreamNotice,
} from "../types";
import type { Hub } from "../useHub";
import { IconPlay, IconRefresh, IconSearch, IconStop, IconTerminal } from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge } from "./Primitives";

const MAX_DISPLAY_LINES = 2000;
const TAIL_OPTIONS = [100, 200, 500, 1000] as const;
const LEVELS: readonly ("ALL" | LogLevel)[] = ["ALL", "DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OTHER"];
const STREAMS: readonly ("all" | LogStream)[] = ["all", "stdout", "stderr", "tty"];

const LEVEL_STYLES: Record<LogLevel, { bg: string; color: string }> = {
  DEBUG: { bg: "var(--surface-2)", color: "var(--text-muted)" },
  INFO: { bg: "var(--info-bg)", color: "var(--info-fg)" },
  WARN: { bg: "var(--warn-bg)", color: "var(--warn-fg)" },
  ERROR: { bg: "var(--danger-bg)", color: "var(--danger-fg)" },
  FATAL: { bg: "var(--danger-bg)", color: "var(--danger-fg)" },
  OTHER: { bg: "var(--surface-2)", color: "var(--text-secondary)" },
};

function parseEvidenceLine(raw: unknown): EvidenceLine | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.at !== "string" || typeof obj.message !== "string") return null;
  const stream = obj.stream === "stderr" || obj.stream === "tty" ? obj.stream : "stdout";
  const level = typeof obj.level === "string" && LEVELS.includes(obj.level as LogLevel)
    ? (obj.level as LogLevel)
    : "INFO";
  return { at: obj.at, stream, level, message: obj.message };
}

export function ServiceLiveLogs({
  hub,
  projectId,
  bindingId,
  services,
  initialService,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  services: string[];
  initialService?: string;
}) {
  const [service, setService] = useState(() =>
    initialService && services.includes(initialService) ? initialService : services[0] ?? "",
  );
  const [tail, setTail] = useState<number>(200);
  const [lines, setLines] = useState<EvidenceLine[]>([]);
  const [sourceKind, setSourceKind] = useState<"live_node" | "stored_evidence" | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [logGap, setLogGap] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  const [following, setFollowing] = useState(false);
  const [streamStatus, setStreamStatus] = useState<"idle" | "connecting" | "live" | "closed" | "error">("idle");
  const [lastHeartbeat, setLastHeartbeat] = useState<string | null>(null);

  const [streamFilter, setStreamFilter] = useState<"all" | LogStream>("all");
  const [levelFilter, setLevelFilter] = useState<"ALL" | LogLevel>("ALL");
  const [keyword, setKeyword] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);

  const subIdRef = useRef("");
  const boxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!services.length) {
      setService("");
      return;
    }
    if (!service || !services.includes(service)) {
      setService(initialService && services.includes(initialService) ? initialService : services[0]);
    }
  }, [services, initialService, service]);

  // 一次性拉取最近 tail 行（非实时跟踪模式）
  useEffect(() => {
    if (!service || following || !hub.generation) return;
    let active = true;
    setLoading(true);
    setError("");
    const route = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}/services/${encodeURIComponent(service)}/logs?tail=${tail}&follow=false`;
    void hub.query<ServiceLogTailResponse>(route, () => active)
      .then(data => {
        if (!active) return;
        setLines(data.lines ?? []);
        setSourceKind(data.source ?? null);
        setTruncated(Boolean(data.truncated));
        setLogGap(Boolean(data.log_gap));
      })
      .catch(reason => {
        if (!sessionChanged(reason) && active) setError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [projectId, bindingId, service, tail, following, hub.generation, reload]);

  // 实时日志 SSE 订阅
  useEffect(() => {
    if (!following || !service || !hub.generation) {
      if (!following) setStreamStatus("idle");
      return;
    }
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    const subscriptionId = crypto.randomUUID();
    subIdRef.current = subscriptionId;
    setError("");
    setLines([]);
    setTruncated(false);
    setLogGap(false);
    setSourceKind("live_node");
    setStreamStatus("connecting");

    const handleNotice = (notice: ServiceLogsStreamNotice) => {
      if (cancelled || notice.subscription_id !== subIdRef.current) return;
      if (notice.kind === "log") {
        const line = parseEvidenceLine(notice.data);
        if (!line) return;
        setStreamStatus("live");
        setLines(prev => {
          const next = [...prev, line];
          return next.length > MAX_DISPLAY_LINES ? next.slice(next.length - MAX_DISPLAY_LINES) : next;
        });
      } else if (notice.kind === "heartbeat") {
        setStreamStatus("live");
        setLastHeartbeat(new Date().toISOString());
      } else if (notice.kind === "closed") {
        subIdRef.current = "";
        setStreamStatus("closed");
        setFollowing(false);
      } else if (notice.kind === "error") {
        subIdRef.current = "";
        setStreamStatus("error");
        setFollowing(false);
        const code = typeof notice.data === "object" && notice.data !== null && "code" in notice.data
          ? String((notice.data as { code?: unknown }).code ?? "service_logs_unavailable")
          : "service_logs_unavailable";
        setError(code);
      }
    };

    void listen<ServiceLogsStreamNotice>("service-logs:event", event => handleNotice(event.payload))
      .then(stop => {
        if (cancelled) {
          stop();
          return;
        }
        unlisten = stop;
        return hub.subscribeServiceLogs({
          projectId,
          bindingId,
          service,
          tail,
          subscriptionId,
        });
      })
      .catch(reason => {
        if (cancelled) return;
        subIdRef.current = "";
        setStreamStatus("error");
        setFollowing(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      });

    return () => {
      cancelled = true;
      subIdRef.current = "";
      unlisten?.();
      hub.unsubscribeServiceLogs();
    };
  }, [following, projectId, bindingId, service, tail, hub.generation]);

  const filteredLines = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return lines.filter(line => {
      if (streamFilter !== "all" && line.stream !== streamFilter) return false;
      const lvl = line.level ?? "INFO";
      if (levelFilter !== "ALL" && lvl !== levelFilter) return false;
      if (q && !line.message.toLowerCase().includes(q) && !lvl.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [lines, streamFilter, levelFilter, keyword]);

  useEffect(() => {
    if (autoScroll && boxRef.current) {
      boxRef.current.scrollTop = boxRef.current.scrollHeight;
    }
  }, [filteredLines.length, autoScroll]);

  if (!services.length) {
    return (
      <EmptyState
        icon={<IconTerminal size={20} />}
        title="暂无可查看日志的服务"
        description="环境完成部署并上报运行服务后，可在这里拉取日志或开启实时跟踪。"
      />
    );
  }

  return (
    <section className="ch-card" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <IconTerminal size={15} />
          <h3 className="ch-section-title">服务容器日志</h3>
          {following ? (
            <StatusBadge
              value={streamStatus === "live" ? "live" : "connecting"}
              label={streamStatus === "live" ? "实时跟踪中" : "正在连接日志流…"}
            />
          ) : streamStatus === "closed" ? (
            <StatusBadge value="stopped" label="日志流已结束" />
          ) : sourceKind ? (
            <span className="ch-code-tag">
              {sourceKind === "live_node" ? "节点实时拉取" : "Hub 归档日志"}
            </span>
          ) : null}
          {lastHeartbeat && following && (
            <span className="ch-muted" style={{ fontSize: 11 }}>
              心跳 {formatLocalTime(lastHeartbeat).slice(11)}
            </span>
          )}
        </div>

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            variant={following ? "danger" : "primary"}
            disabled={!service || !hub.generation}
            onClick={() => setFollowing(prev => !prev)}
          >
            {following ? <IconStop size={12} /> : <IconPlay size={12} />}
            <span>{following ? "暂停实时跟踪" : "开启实时跟踪"}</span>
          </ActionButton>
          {!following && (
            <ActionButton
              size="sm"
              disabled={loading || !service}
              onClick={() => setReload(n => n + 1)}
            >
              <IconRefresh size={12} />
              <span>{loading ? "拉取中…" : "刷新日志"}</span>
            </ActionButton>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={lines.length === 0}
            onClick={() => setLines([])}
          >
            清空显示
          </button>
        </div>
      </div>

      <div className="ch-form-row" style={{ alignItems: "end" }}>
        <label className="ch-field">
          <span className="ch-field-label">服务</span>
          <select
            className="ch-select ch-input-mono"
            value={service}
            onChange={e => {
              setFollowing(false);
              setService(e.target.value);
            }}
          >
            {services.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
        </label>

        <label className="ch-field">
          <span className="ch-field-label">初始行数</span>
          <select
            className="ch-select"
            value={tail}
            onChange={e => setTail(Number(e.target.value))}
          >
            {TAIL_OPTIONS.map(n => <option key={n} value={n}>最近 {n} 行</option>)}
          </select>
        </label>

        <label className="ch-field">
          <span className="ch-field-label">输出流</span>
          <select
            className="ch-select"
            value={streamFilter}
            onChange={e => setStreamFilter(e.target.value as "all" | LogStream)}
          >
            {STREAMS.map(s => <option key={s} value={s}>{s === "all" ? "全部流" : s}</option>)}
          </select>
        </label>

        <label className="ch-field">
          <span className="ch-field-label">日志级别</span>
          <select
            className="ch-select"
            value={levelFilter}
            onChange={e => setLevelFilter(e.target.value as "ALL" | LogLevel)}
          >
            {LEVELS.map(lvl => <option key={lvl} value={lvl}>{lvl === "ALL" ? "全部级别" : lvl}</option>)}
          </select>
        </label>
      </div>

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
        <div className="ch-search-box" style={{ flex: "1 1 240px", maxWidth: 420 }}>
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            value={keyword}
            onChange={e => setKeyword(e.target.value)}
            placeholder="按关键词筛选日志内容…"
          />
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            显示 {filteredLines.length} / {lines.length} 行
          </span>
          <label className="ch-check" style={{ fontSize: 12 }}>
            <input type="checkbox" checked={autoScroll} onChange={e => setAutoScroll(e.target.checked)} />
            <span>自动滚底</span>
          </label>
        </div>
      </div>

      {error && <ErrorNotice code={error} prefix="读取服务日志失败" />}

      {(truncated || logGap) && (
        <Callout tone="warn">
          {logGap && "部分时段存在日志缺口。"}
          {truncated && "日志已按长度上限截断，可缩小筛选范围或开启实时跟踪。"}
        </Callout>
      )}

      <div
        ref={boxRef}
        className="ch-pre ch-mono"
        style={{
          maxHeight: 460,
          minHeight: 180,
          overflow: "auto",
          padding: 10,
          fontSize: 12,
          lineHeight: 1.55,
          display: "flex",
          flexDirection: "column",
          gap: 3,
        }}
      >
        {loading && !lines.length ? (
          <span className="ch-muted">正在拉取 {service} 日志…</span>
        ) : filteredLines.length === 0 ? (
          <span className="ch-muted">
            {lines.length === 0
              ? following ? "等待新日志到达…" : "暂无日志记录。"
              : "没有符合当前筛选条件的日志行。"}
          </span>
        ) : (
          filteredLines.map((line, index) => {
            const lvl: LogLevel = line.level ?? "INFO";
            const style = LEVEL_STYLES[lvl] ?? LEVEL_STYLES.OTHER;
            return (
              <div
                key={`${line.at}-${index}`}
                style={{
                  display: "flex",
                  alignItems: "baseline",
                  gap: 8,
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                }}
              >
                <span className="ch-muted" style={{ flexShrink: 0, fontSize: 11 }}>
                  {formatLocalTime(line.at)}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    fontSize: 10,
                    padding: "0 5px",
                    borderRadius: 4,
                    background: "var(--surface-2)",
                    color: line.stream === "stderr" ? "var(--danger-fg)" : "var(--text-muted)",
                  }}
                >
                  {line.stream}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    fontSize: 10,
                    fontWeight: 600,
                    padding: "0 5px",
                    borderRadius: 4,
                    background: style.bg,
                    color: style.color,
                  }}
                >
                  {lvl}
                </span>
                <span style={{ flex: 1, minWidth: 0 }}>{line.message}</span>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
