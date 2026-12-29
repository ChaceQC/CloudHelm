import { listen } from "@tauri-apps/api/event";
import { type CSSProperties, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { formatLocalTime } from "../lib/format";
import type {
  EvidenceLine, LogLevel, LogStream, ServiceLogTailResponse, ServiceLogsStreamNotice,
} from "../types";
import type { Hub } from "../useHub";
import {
  IconCheck, IconChevronDown, IconCopy, IconPlay, IconRefresh, IconSearch, IconStop, IconTerminal,
} from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge } from "./Primitives";

const MAX_DISPLAY_LINES = 2000;
const TAIL_OPTIONS = [100, 200, 500, 1000] as const;
const LEVELS: readonly ("ALL" | LogLevel)[] = ["ALL", "DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OTHER"];
const STREAMS: readonly ("all" | LogStream)[] = ["all", "stdout", "stderr", "tty"];

const LEVEL_STYLES: Record<LogLevel, { bg: string; color: string }> = {
  DEBUG: { bg: "var(--term-badge-bg)", color: "var(--term-muted)" },
  INFO: { bg: "var(--term-info-bg)", color: "var(--term-info-fg)" },
  WARN: { bg: "var(--term-warn-bg)", color: "var(--term-warn-fg)" },
  ERROR: { bg: "var(--term-danger-bg)", color: "var(--term-danger-fg)" },
  FATAL: { bg: "var(--term-danger-bg)", color: "var(--term-danger-fg)" },
  OTHER: { bg: "var(--term-badge-bg)", color: "var(--term-badge-fg)" },
};

const TERMINAL_BOX_STYLE: CSSProperties = {
  maxHeight: 460,
  minHeight: 180,
  overflow: "auto",
  padding: 10,
  fontSize: 12,
  lineHeight: 1.55,
  borderRadius: "var(--radius-sm)",
  border: "1px solid var(--term-border)",
  background: "var(--term-bg)",
  color: "var(--term-fg)",
  display: "flex",
  flexDirection: "column",
  gap: 3,
};

const WRAP_ROW_STYLE: CSSProperties = {
  display: "flex",
  alignItems: "baseline",
  gap: 8,
  flexShrink: 0,
  whiteSpace: "pre-wrap",
  wordBreak: "break-word",
};

const NOWRAP_ROW_STYLE: CSSProperties = {
  display: "flex",
  alignItems: "baseline",
  gap: 8,
  flexShrink: 0,
  whiteSpace: "pre",
  width: "max-content",
  minWidth: "100%",
};

const TIME_STYLE: CSSProperties = { flexShrink: 0, fontSize: 12, color: "var(--term-muted)" };
const TAG_BASE_STYLE: CSSProperties = { flexShrink: 0, fontSize: 12, padding: "0 5px", borderRadius: 4 };
const WRAP_MSG_STYLE: CSSProperties = { flex: 1, minWidth: 0 };
const NOWRAP_MSG_STYLE: CSSProperties = { flex: "0 0 auto" };
const HIGHLIGHT_STYLE: CSSProperties = {
  background: "var(--term-highlight-bg)",
  color: "var(--term-highlight-fg)",
  borderRadius: 2,
  padding: "0 2px",
};
const SCROLL_BOTTOM_BTN_STYLE: CSSProperties = {
  position: "absolute",
  right: 16,
  bottom: 14,
  display: "inline-flex",
  alignItems: "center",
  gap: 5,
  height: 28,
  padding: "0 10px",
  borderRadius: "var(--radius-full)",
  border: "1px solid var(--term-border)",
  background: "var(--term-info-bg)",
  color: "var(--term-info-fg)",
  fontFamily: "var(--font-sans)",
  fontSize: 12,
  fontWeight: 500,
  cursor: "pointer",
  boxShadow: "var(--shadow-md)",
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

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightMessage(text: string, regex: RegExp | null): ReactNode {
  if (!regex) return text;
  const parts = text.split(regex);
  if (parts.length === 1) return text;
  return parts.map((part, index) => (
    index % 2 === 1 ? <mark key={index} style={HIGHLIGHT_STYLE}>{part}</mark> : part
  ));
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
  const [selectedService, setSelectedService] = useState(() =>
    initialService && services.includes(initialService) ? initialService : services[0] ?? "",
  );
  const service = services.length === 0
    ? ""
    : services.includes(selectedService)
      ? selectedService
      : (initialService && services.includes(initialService) ? initialService : services[0]);
  if (service !== selectedService) {
    setSelectedService(service);
  }

  const [tail, setTail] = useState<number>(200);
  const [httpTail, setHttpTail] = useState<number>(200);
  const [tailPendingNotice, setTailPendingNotice] = useState(false);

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
  const [wrapLines, setWrapLines] = useState(true);
  const [pinnedToBottom, setPinnedToBottom] = useState(true);
  const [copied, setCopied] = useState(false);

  // 切换服务或环境时立即清空旧日志与状态并进入 loading 态，避免残留闪烁
  const scopeKey = `${projectId}\0${bindingId}\0${service}`;
  const [activeScopeKey, setActiveScopeKey] = useState(scopeKey);
  if (scopeKey !== activeScopeKey) {
    setActiveScopeKey(scopeKey);
    setFollowing(false);
    setStreamStatus("idle");
    setLines([]);
    setError("");
    setSourceKind(null);
    setTruncated(false);
    setLogGap(false);
    setLastHeartbeat(null);
    setTailPendingNotice(false);
    setPinnedToBottom(true);
    setHttpTail(tail);
    setLoading(Boolean(service && hub.generation));
  }

  const subIdRef = useRef("");
  const boxRef = useRef<HTMLDivElement | null>(null);
  const followingRef = useRef(following);
  followingRef.current = following;
  const tailRef = useRef(tail);
  tailRef.current = tail;
  const streamTailRef = useRef(tail);

  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);

  // 一次性 HTTP 拉取最近 tail 行（不依赖 following，暂停实时跟踪时保留已有日志）
  useEffect(() => {
    if (!service || !hub.generation || followingRef.current) return;
    let active = true;
    setLoading(true);
    setError("");
    const route = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}/services/${encodeURIComponent(service)}/logs?tail=${httpTail}&follow=false`;
    void hub.query<ServiceLogTailResponse>(route, () => active && !followingRef.current)
      .then(data => {
        if (!active || followingRef.current) return;
        setLines(data.lines ?? []);
        setSourceKind(data.source ?? null);
        setTruncated(Boolean(data.truncated));
        setLogGap(Boolean(data.log_gap));
      })
      .catch(reason => {
        if (!sessionChanged(reason) && active && !followingRef.current) setError(codeOf(reason));
      })
      .finally(() => {
        if (active && !followingRef.current) setLoading(false);
      });
    return () => { active = false; };
  }, [projectId, bindingId, service, httpTail, hub.generation, reload]);

  // 实时日志 SSE 订阅（实时跟踪态修改 tail 不中断重连）
  useEffect(() => {
    if (!following || !service || !hub.generation) {
      if (!following) {
        setStreamStatus(prev => (prev === "closed" || prev === "error" ? prev : "idle"));
      }
      return;
    }
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    const subscriptionId = crypto.randomUUID();
    const initialTail = tailRef.current;
    streamTailRef.current = initialTail;
    subIdRef.current = subscriptionId;
    setLoading(false);
    setError("");
    setLines([]);
    setTruncated(false);
    setLogGap(false);
    setLastHeartbeat(null);
    setTailPendingNotice(false);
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
          tail: initialTail,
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
      hub.unsubscribeServiceLogs(subscriptionId);
    };
  }, [following, projectId, bindingId, service, hub.generation]);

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

  const highlightRegex = useMemo(() => {
    const q = keyword.trim();
    return q ? new RegExp(`(${escapeRegExp(q)})`, "i") : null;
  }, [keyword]);

  const lastLine = filteredLines[filteredLines.length - 1];

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    if (pinnedToBottom) {
      el.scrollTop = el.scrollHeight;
    } else if (el.scrollHeight - el.scrollTop - el.clientHeight < 24) {
      setPinnedToBottom(true);
    }
  }, [lastLine, filteredLines.length, pinnedToBottom, wrapLines]);

  const handleScroll = () => {
    const el = boxRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
  };

  const scrollToBottom = () => {
    const el = boxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    setPinnedToBottom(true);
  };

  const handleToggleFollowing = () => {
    if (following) {
      setFollowing(false);
      setStreamStatus("idle");
    } else {
      setTailPendingNotice(false);
      setPinnedToBottom(true);
      setLoading(false);
      setFollowing(true);
    }
  };

  const handleRefresh = () => {
    setTailPendingNotice(false);
    setStreamStatus("idle");
    setHttpTail(tail);
    setReload(n => n + 1);
  };

  const handleTailChange = (nextTail: number) => {
    setTail(nextTail);
    if (following) {
      setTailPendingNotice(nextTail !== streamTailRef.current);
    } else {
      setTailPendingNotice(false);
      setHttpTail(nextTail);
      setReload(n => n + 1);
    }
  };

  const handleCopyLogs = () => {
    if (filteredLines.length === 0) return;
    const text = filteredLines
      .map(line => `${formatLocalTime(line.at)} [${line.stream}] [${line.level ?? "INFO"}] ${line.message}`)
      .join("\n");
    void navigator.clipboard?.writeText(text).then(() => setCopied(true)).catch(() => {});
  };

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
    <section className="ch-card" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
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
            <span className="ch-muted" style={{ fontSize: 12 }}>
              心跳 {formatLocalTime(lastHeartbeat).slice(11)}
            </span>
          )}
        </div>

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            variant={following ? "danger" : "primary"}
            disabled={!service || !hub.generation}
            onClick={handleToggleFollowing}
          >
            {following ? <IconStop size={12} /> : <IconPlay size={12} />}
            <span>{following ? "暂停实时跟踪" : "开启实时跟踪"}</span>
          </ActionButton>
          {!following && (
            <ActionButton size="sm" disabled={loading || !service} onClick={handleRefresh}>
              <IconRefresh size={12} />
              <span>{loading ? "拉取中…" : "刷新日志"}</span>
            </ActionButton>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={filteredLines.length === 0}
            onClick={handleCopyLogs}
          >
            {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
            <span>{copied ? "已复制" : "复制当前日志"}</span>
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={lines.length === 0}
            onClick={() => {
              setLines([]);
              setPinnedToBottom(true);
            }}
          >
            清空显示
          </button>
        </div>
      </div>

      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <select
          className="ch-select ch-select-sm ch-input-mono"
          aria-label="服务"
          title="选择服务"
          style={{ width: "auto", minWidth: 112, maxWidth: 200 }}
          value={service}
          onChange={e => setSelectedService(e.target.value)}
        >
          {services.map(name => <option key={name} value={name}>{name}</option>)}
        </select>

        <select
          className="ch-select ch-select-sm"
          aria-label="初始行数"
          title="初始行数"
          style={{ width: "auto" }}
          value={tail}
          onChange={e => handleTailChange(Number(e.target.value))}
        >
          {TAIL_OPTIONS.map(n => <option key={n} value={n}>最近 {n} 行</option>)}
        </select>

        <select
          className="ch-select ch-select-sm"
          aria-label="输出流"
          title="输出流"
          style={{ width: "auto" }}
          value={streamFilter}
          onChange={e => setStreamFilter(e.target.value as "all" | LogStream)}
        >
          {STREAMS.map(s => <option key={s} value={s}>{s === "all" ? "全部流" : s}</option>)}
        </select>

        <select
          className="ch-select ch-select-sm"
          aria-label="日志级别"
          title="日志级别"
          style={{ width: "auto" }}
          value={levelFilter}
          onChange={e => setLevelFilter(e.target.value as "ALL" | LogLevel)}
        >
          {LEVELS.map(lvl => <option key={lvl} value={lvl}>{lvl === "ALL" ? "全部级别" : lvl}</option>)}
        </select>

        <div className="ch-search-box" style={{ flex: "1 1 180px", minWidth: 160 }}>
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            style={{ height: 28 }}
            value={keyword}
            onChange={e => setKeyword(e.target.value)}
            placeholder="搜索日志关键词…"
          />
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10, marginLeft: "auto" }}>
          <span className="ch-muted ch-tabular" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
            {filteredLines.length} / {lines.length} 行
          </span>
          <label className="ch-check" style={{ fontSize: 12, alignItems: "center", gap: 5, whiteSpace: "nowrap" }}>
            <input
              type="checkbox"
              style={{ marginTop: 0 }}
              checked={wrapLines}
              onChange={e => setWrapLines(e.target.checked)}
            />
            <span>自动换行</span>
          </label>
        </div>
      </div>

      {tailPendingNotice && (
        <div style={{ fontSize: 12, color: "var(--warn-fg)" }}>
          行数调整将在下次重连或刷新时生效
        </div>
      )}

      {error && <ErrorNotice code={error} prefix="读取服务日志失败" />}

      {(truncated || logGap) && (
        <Callout tone="warn">
          {logGap && "部分时段存在日志缺口。"}
          {truncated && "日志已按长度上限截断，可缩小筛选范围或开启实时跟踪。"}
        </Callout>
      )}

      <div style={{ position: "relative" }}>
        <div ref={boxRef} onScroll={handleScroll} className="ch-mono" style={TERMINAL_BOX_STYLE}>
          {loading && lines.length === 0 ? (
            <span style={{ color: "var(--term-muted)" }}>正在拉取 {service} 日志…</span>
          ) : filteredLines.length === 0 ? (
            <span style={{ color: "var(--term-muted)" }}>
              {lines.length === 0
                ? following ? "等待新日志到达…" : "暂无日志记录。"
                : "没有符合当前筛选条件的日志行。"}
            </span>
          ) : (
            filteredLines.map((line, index) => {
              const lvl: LogLevel = line.level ?? "INFO";
              const style = LEVEL_STYLES[lvl] ?? LEVEL_STYLES.OTHER;
              const isStderr = line.stream === "stderr";
              return (
                <div key={`${line.at}-${index}`} style={wrapLines ? WRAP_ROW_STYLE : NOWRAP_ROW_STYLE}>
                  <span style={TIME_STYLE}>{formatLocalTime(line.at)}</span>
                  <span
                    style={{
                      ...TAG_BASE_STYLE,
                      background: isStderr ? "var(--term-danger-bg)" : "var(--term-badge-bg)",
                      color: isStderr ? "var(--term-danger-fg)" : "var(--term-badge-fg)",
                    }}
                  >
                    {line.stream}
                  </span>
                  <span
                    style={{
                      ...TAG_BASE_STYLE,
                      fontWeight: 600,
                      background: style.bg,
                      color: style.color,
                    }}
                  >
                    {lvl}
                  </span>
                  <span style={wrapLines ? WRAP_MSG_STYLE : NOWRAP_MSG_STYLE}>
                    {highlightMessage(line.message, highlightRegex)}
                  </span>
                </div>
              );
            })
          )}
        </div>

        {!pinnedToBottom && filteredLines.length > 0 && (
          <button type="button" onClick={scrollToBottom} style={SCROLL_BOTTOM_BTN_STYLE}>
            <IconChevronDown size={13} />
            <span>回到底部</span>
          </button>
        )}
      </div>
    </section>
  );
}
