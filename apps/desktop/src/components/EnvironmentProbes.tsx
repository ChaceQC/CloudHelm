import { useRef, useState, type FormEvent } from "react";
import { formatDuration } from "../lib/format";
import { PROBE_GAP_REASON_LABELS, PROBE_SOURCE_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/deploy.css";
import type {
  NotificationOverviewView,
  ProbeEntryView,
  ProbeHttpMethod,
  ProbeOverviewView,
  ProbePolicyRevision,
  ProbeReason,
  ProbeResult,
  ProbeSettings,
  ProbeSource,
  ProbeTrial,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { DriftSummary } from "./DriftSummary";
import { IconChevronDown, IconPlus, IconTrash } from "./Icons";
import { NotificationPolicy } from "./NotificationPolicy";
import { ActionButton, Callout, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

function extractBindingId(route: string): string {
  const match = /\/environments\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

const PROBE_REASONS: Record<ProbeReason, string> = {
  ok: "检查通过",
  http_status: "HTTP 状态码不符",
  assertion_failed: "响应内容未通过断言",
  timeout: "请求超时",
  unreachable: "连接失败",
  too_large: "响应体积超限",
  invalid_response: "响应格式异常",
  tcp_refused: "TCP 端口拒绝连接",
};

const SOURCE_OPTIONS: readonly ProbeSource[] = [
  "internal_http",
  "external_http",
  "internal_tcp",
  "external_tcp",
];

type JsonAssertionType = "string" | "number" | "boolean" | "null";

interface HeaderRow {
  id: number;
  name: string;
  value: string;
}

interface JsonAssertionRow {
  id: number;
  path: string;
  type: JsonAssertionType;
  value: string;
}

export function resultText(result: ProbeResult): string {
  const status = result.status_code === null ? "" : `HTTP ${result.status_code} · `;
  return `${status}${result.duration_ms} ms · ${PROBE_REASONS[result.reason] ?? result.reason}`;
}

export function settingsText(settings: ProbeSettings): string {
  if (settings.kind === "tcp" || settings.source.endsWith("_tcp")) {
    const target = settings.external_url ?? `${settings.service}:${settings.port}`;
    return `TCP ${target}`;
  }
  const statuses = settings.expected_statuses?.length ? settings.expected_statuses.join("/") : "200";
  const target = settings.external_url
    ? `${settings.external_url}${settings.path && settings.path !== "/" ? settings.path : ""}`
    : `${settings.service}:${settings.port}${settings.path ?? "/"}`;
  const extras: string[] = [];
  if (settings.body_contains) extras.push(`包含「${settings.body_contains}」`);
  const headerCount = settings.headers ? Object.keys(settings.headers).length : 0;
  if (headerCount > 0) extras.push(`${headerCount} 个自定义请求头`);
  const assertionCount = settings.json_assertions ? Object.keys(settings.json_assertions).length : 0;
  if (assertionCount > 0) extras.push(`${assertionCount} 项 JSON 断言`);
  return `${settings.method ?? "GET"} ${target} · 状态 ${statuses}${extras.length ? ` · ${extras.join(" · ")}` : ""}`;
}

function initHeaderRows(headers: Record<string, string> | undefined, nextId: () => number): HeaderRow[] {
  if (!headers) return [];
  return Object.entries(headers).map(([name, value]) => ({
    id: nextId(),
    name,
    value,
  }));
}

function initJsonAssertionRows(
  assertions: Record<string, string | number | boolean | null> | null | undefined,
  nextId: () => number,
): JsonAssertionRow[] {
  if (!assertions) return [];
  return Object.entries(assertions).map(([path, rawValue]) => {
    if (rawValue === null) {
      return { id: nextId(), path, type: "null", value: "" };
    }
    if (typeof rawValue === "boolean") {
      return { id: nextId(), path, type: "boolean", value: rawValue ? "true" : "false" };
    }
    if (typeof rawValue === "number") {
      return { id: nextId(), path, type: "number", value: String(rawValue) };
    }
    return { id: nextId(), path, type: "string", value: String(rawValue) };
  });
}

function buildHeadersPayload(rows: HeaderRow[]): { value?: Record<string, string>; error?: string } {
  const result: Record<string, string> = {};
  for (const row of rows) {
    const name = row.name.trim();
    const val = row.value.trim();
    if (!name && !val) continue;
    if (!name) return { error: "存在未填写名称的自定义请求头，请补全或删除该行。" };
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(name)) {
      return { error: `请求头名称不合法（仅允许字母、数字、下划线和短横线）：${name}` };
    }
    if (Object.prototype.hasOwnProperty.call(result, name)) {
      return { error: `存在重复的请求头名称：${name}` };
    }
    result[name] = val;
  }
  if (Object.keys(result).length > 16) return { error: "最多配置 16 个自定义请求头。" };
  return { value: result };
}

function buildJsonAssertionsPayload(
  rows: JsonAssertionRow[],
): { value?: Record<string, string | number | boolean | null> | null; error?: string } {
  const result: Record<string, string | number | boolean | null> = {};
  for (const row of rows) {
    const fieldPath = row.path.trim();
    const rawVal = row.value.trim();
    if (!fieldPath && !rawVal && row.type === "string") continue;
    if (!fieldPath) return { error: "存在未填写字段路径的 JSON 断言，请补全或删除该行。" };
    if (!/^[A-Za-z0-9_.-]{1,128}$/.test(fieldPath)) {
      return { error: `JSON 断言字段路径无效（例如 status 或 data.ready）：${fieldPath}` };
    }
    if (Object.prototype.hasOwnProperty.call(result, fieldPath)) {
      return { error: `存在重复的 JSON 断言路径：${fieldPath}` };
    }
    if (row.type === "null") {
      result[fieldPath] = null;
    } else if (row.type === "boolean") {
      result[fieldPath] = row.value === "true";
    } else if (row.type === "number") {
      if (!rawVal) return { error: `JSON 断言「${fieldPath}」请填写期望数字。` };
      const parsed = Number(rawVal);
      if (!Number.isFinite(parsed)) {
        return { error: `JSON 断言「${fieldPath}」的数字格式无效：${rawVal}` };
      }
      result[fieldPath] = parsed;
    } else {
      result[fieldPath] = row.value;
    }
  }
  const keys = Object.keys(result);
  if (keys.length > 16) return { error: "最多配置 16 项 JSON 断言。" };
  return { value: keys.length > 0 ? result : null };
}

function parseStatusesText(text: string): { value?: number[]; error?: string } {
  const parts = text.split(/[,\s，]+/).map(s => s.trim()).filter(Boolean);
  if (!parts.length) return { error: "请至少填写一个预期 HTTP 状态码（例如 200）。" };
  const codes: number[] = [];
  for (const part of parts) {
    const num = Number(part);
    if (!Number.isInteger(num) || num < 100 || num > 599) {
      return { error: `HTTP 状态码必须在 100 至 599 之间：${part}` };
    }
    if (!codes.includes(num)) codes.push(num);
  }
  if (codes.length > 16) return { error: "最多配置 16 个预期状态码。" };
  return { value: codes };
}

function ProbeForm({
  hub,
  route,
  bindingId,
  initial,
  lockKey,
  serviceOptions,
  onSaved,
}: {
  hub: Hub;
  route: string;
  bindingId: string;
  initial?: ProbeSettings;
  lockKey?: boolean;
  serviceOptions: string[];
  onSaved: () => void;
}) {
  const rowIdRef = useRef(1);
  const nextRowId = () => rowIdRef.current++;

  const [probeKey, setProbeKey] = useState(initial?.probe_key ?? "");
  const [source, setSource] = useState<ProbeSource>(initial?.source ?? "internal_http");
  const [service, setService] = useState(initial?.service ?? serviceOptions[0] ?? "");
  const [port, setPort] = useState(String(initial?.port ?? 8080));
  const [method, setMethod] = useState<ProbeHttpMethod>(initial?.method ?? "GET");
  const [path, setPath] = useState(initial?.path ?? "/health");
  const [statusesText, setStatusesText] = useState((initial?.expected_statuses ?? [200]).join(", "));
  const [bodyContains, setBodyContains] = useState(initial?.body_contains ?? "");
  const [headerRows, setHeaderRows] = useState<HeaderRow[]>(() => initHeaderRows(initial?.headers, nextRowId));
  const [jsonRows, setJsonRows] = useState<JsonAssertionRow[]>(() =>
    initJsonAssertionRows(initial?.json_assertions, nextRowId),
  );
  const [externalUrl, setExternalUrl] = useState(initial?.external_url ?? "");
  const [intervalSec, setIntervalSec] = useState(String(initial?.interval_seconds ?? 60));
  const [timeoutSec, setTimeoutSec] = useState(String(initial?.timeout_seconds ?? 5));
  const [threshold, setThreshold] = useState(String(initial?.failure_threshold ?? 3));
  const [recoverySec, setRecoverySec] = useState(String(initial?.recovery_seconds ?? 60));
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [validationError, setValidationError] = useState("");
  const submitAction = useCommandAction(hub);

  const isHttp = source.endsWith("_http");
  const isExternal = source.startsWith("external_");
  const listId = `probe-services-${probeKey || "new"}`;
  const saving = submitAction.isRunning("save");
  const trialing = submitAction.isRunning("trial");
  const submitting = submitAction.running;

  const advancedCount =
    (bodyContains.trim() ? 1 : 0)
    + headerRows.filter(r => r.name.trim() || r.value.trim()).length
    + jsonRows.filter(r => r.path.trim() || r.value.trim() || r.type === "null").length;

  const buildPayload = (): { payload?: ProbeSettings; error?: string } => {
    const key = probeKey.trim();
    const svc = service.trim();
    if (!key) return { error: "请填写探针标识（probe_key）。" };
    if (!svc) return { error: "请填写目标服务名。" };

    const portNum = Number(port);
    const intNum = Number(intervalSec);
    const toNum = Number(timeoutSec);
    const failNum = Number(threshold);
    const recNum = Number(recoverySec);
    if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
      return { error: "端口必须为 1 至 65535 的整数。" };
    }
    if (!Number.isInteger(intNum) || intNum < 15 || intNum > 3600) {
      return { error: "探测间隔必须为 15 至 3600 秒的整数。" };
    }
    if (!Number.isInteger(toNum) || toNum < 1 || toNum > 30) {
      return { error: "超时时间必须为 1 至 30 秒的整数。" };
    }
    if (!Number.isInteger(failNum) || failNum < 1 || failNum > 10) {
      return { error: "连续失败阈值必须为 1 至 10 的整数。" };
    }
    if (!Number.isInteger(recNum) || recNum < intNum || recNum > 3600) {
      return { error: "恢复观察窗口（秒）不能短于探测间隔，且不超过 3600 秒。" };
    }
    if (isExternal && !externalUrl.trim()) {
      return {
        error: isHttp
          ? "机外 HTTP 探测请填写 http(s):// 地址。"
          : "机外 TCP 探测请填写 tcp://主机:端口 地址。",
      };
    }

    let expectedStatuses: number[] = [200];
    let headers: Record<string, string> = {};
    let jsonAssertions: Record<string, string | number | boolean | null> | null = null;
    if (isHttp) {
      if (!path.trim().startsWith("/")) {
        return { error: "HTTP 探测路径必须以 / 开头。" };
      }
      const parsedStatuses = parseStatusesText(statusesText);
      if (parsedStatuses.error) return { error: parsedStatuses.error };
      expectedStatuses = parsedStatuses.value!;

      const parsedHeaders = buildHeadersPayload(headerRows);
      if (parsedHeaders.error) return { error: parsedHeaders.error };
      headers = parsedHeaders.value!;

      const parsedJson = buildJsonAssertionsPayload(jsonRows);
      if (parsedJson.error) return { error: parsedJson.error };
      jsonAssertions = parsedJson.value ?? null;
    }

    return {
      payload: {
        probe_key: key,
        source,
        kind: isHttp ? "http" : "tcp",
        service: svc,
        port: portNum,
        path: isHttp ? path.trim() : null,
        method: isHttp ? method : "GET",
        headers: isHttp ? headers : {},
        expected_statuses: expectedStatuses,
        body_contains: isHttp && bodyContains.trim() ? bodyContains.trim() : null,
        json_assertions: isHttp ? jsonAssertions : null,
        external_url: isExternal ? externalUrl.trim() : null,
        interval_seconds: intNum,
        timeout_seconds: toNum,
        failure_threshold: failNum,
        recovery_seconds: recNum,
        enabled,
      },
    };
  };

  const executeAction = async (actionKind: "save" | "trial") => {
    if (submitting) return;
    const built = buildPayload();
    if (built.error || !built.payload) {
      setValidationError(built.error ?? "探针配置不完整。");
      return;
    }
    setValidationError("");
    const cmdLockKey = `env:${bindingId || "unknown"}:probe:${built.payload.probe_key}:${actionKind}`;
    const outcome = await submitAction.run(
      actionKind === "save" ? route : `${route}/trials`,
      built.payload as unknown as Record<string, unknown>,
      "POST",
      { lockKey: cmdLockKey, actionKey: actionKind },
    );
    if (outcome.ok) {
      onSaved();
    }
  };

  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void executeAction("save");
  };

  const addHeaderRow = () => {
    if (headerRows.length >= 16) return;
    setHeaderRows(prev => [...prev, { id: nextRowId(), name: "", value: "" }]);
  };

  const updateHeaderRow = (id: number, patch: Partial<Omit<HeaderRow, "id">>) => {
    setHeaderRows(prev => prev.map(row => (row.id === id ? { ...row, ...patch } : row)));
  };

  const removeHeaderRow = (id: number) => {
    setHeaderRows(prev => prev.filter(row => row.id !== id));
  };

  const addJsonRow = () => {
    if (jsonRows.length >= 16) return;
    setJsonRows(prev => [...prev, { id: nextRowId(), path: "", type: "string", value: "" }]);
  };

  const updateJsonRow = (id: number, patch: Partial<Omit<JsonAssertionRow, "id">>) => {
    setJsonRows(prev => prev.map(row => (row.id === id ? { ...row, ...patch } : row)));
  };

  const removeJsonRow = (id: number) => {
    setJsonRows(prev => prev.filter(row => row.id !== id));
  };

  const displayError = validationError || submitAction.error;

  return (
    <form className="ch-form-stack" onSubmit={handleFormSubmit}>
      <div className="ch-kv-grid">
        <label className="ch-field">
          <span className="ch-field-label">探针标识（probe_key）</span>
          <input
            className="ch-input ch-input-mono"
            required
            maxLength={64}
            disabled={lockKey}
            value={probeKey}
            onChange={e => setProbeKey(e.target.value)}
            placeholder="例如 api-health 或 db-tcp"
          />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">探测方式</span>
          <select className="ch-select" value={source} onChange={e => setSource(e.target.value as ProbeSource)}>
            {SOURCE_OPTIONS.map(opt => (
              <option key={opt} value={opt}>{PROBE_SOURCE_LABELS[opt]}</option>
            ))}
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">目标服务</span>
          <input
            className="ch-input ch-input-mono"
            list={listId}
            required
            maxLength={63}
            value={service}
            onChange={e => setService(e.target.value)}
            placeholder="例如 api、web 或 postgres"
          />
          <datalist id={listId}>
            {serviceOptions.map(s => <option key={s} value={s} />)}
          </datalist>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">目标端口</span>
          <input
            className="ch-input"
            type="number"
            required
            min={1}
            max={65535}
            value={port}
            onChange={e => setPort(e.target.value)}
          />
        </label>
      </div>

      {isExternal && (
        <label className="ch-field">
          <span className="ch-field-label">机外探测地址</span>
          <input
            className="ch-input ch-input-mono"
            required
            maxLength={512}
            value={externalUrl}
            onChange={e => setExternalUrl(e.target.value)}
            placeholder={isHttp ? "https://app.example.com" : "tcp://203.0.113.10:5432"}
          />
        </label>
      )}

      {isHttp && (
        <div className="ch-kv-grid">
          <label className="ch-field">
            <span className="ch-field-label">HTTP 方法</span>
            <select className="ch-select" value={method} onChange={e => setMethod(e.target.value as ProbeHttpMethod)}>
              <option value="GET">GET</option>
              <option value="HEAD">HEAD</option>
            </select>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">请求路径</span>
            <input
              className="ch-input ch-input-mono"
              required
              maxLength={256}
              value={path}
              onChange={e => setPath(e.target.value)}
              placeholder="/health"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">预期状态码（逗号分隔）</span>
            <input
              className="ch-input ch-input-mono"
              required
              value={statusesText}
              onChange={e => setStatusesText(e.target.value)}
              placeholder="200, 204"
            />
          </label>
        </div>
      )}

      <div className="ch-kv-grid">
        <label className="ch-field">
          <span className="ch-field-label">探测间隔（秒，15～3600）</span>
          <input className="ch-input" type="number" required min={15} max={3600} value={intervalSec} onChange={e => setIntervalSec(e.target.value)} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">超时（秒，1～30）</span>
          <input className="ch-input" type="number" required min={1} max={30} value={timeoutSec} onChange={e => setTimeoutSec(e.target.value)} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">连续失败阈值（次，1～10）</span>
          <input className="ch-input" type="number" required min={1} max={10} value={threshold} onChange={e => setThreshold(e.target.value)} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">恢复观察窗口（秒，≥ 间隔）</span>
          <input className="ch-input" type="number" required min={15} max={3600} value={recoverySec} onChange={e => setRecoverySec(e.target.value)} />
        </label>
      </div>

      {isHttp && (
        <details className="ch-disclosure" open={advancedCount > 0}>
          <summary>
            <span>
              高级断言（{advancedCount > 0 ? `已配置 ${advancedCount} 项` : "可选：响应文本 / 请求头 / JSON 字段"}）
            </span>
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack">
            <label className="ch-field">
              <span className="ch-field-label">响应包含文本（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                value={bodyContains}
                onChange={e => setBodyContains(e.target.value)}
                placeholder="留空则不检查正文关键字"
              />
            </label>

            <div className="ch-field">
              <div className="ch-section-head">
                <span className="ch-field-label">自定义请求头（{headerRows.length}/16）</span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={headerRows.length >= 16}
                  onClick={addHeaderRow}
                >
                  <IconPlus size={12} />
                  <span>添加请求头</span>
                </button>
              </div>
              {headerRows.length === 0 ? (
                <span className="ch-field-hint">未配置自定义请求头，可按需添加（如 X-Probe-Source）。</span>
              ) : (
                <div className="ch-kv-editor">
                  {headerRows.map(row => (
                    <div key={row.id} className="ch-kv-row">
                      <input
                        className="ch-input ch-input-mono"
                        aria-label="请求头名称"
                        maxLength={64}
                        value={row.name}
                        onChange={e => updateHeaderRow(row.id, { name: e.target.value })}
                        placeholder="请求头名称，例如 X-Probe-Source"
                      />
                      <input
                        className="ch-input ch-input-mono"
                        aria-label="请求头值"
                        maxLength={256}
                        value={row.value}
                        onChange={e => updateHeaderRow(row.id, { value: e.target.value })}
                        placeholder="请求头值，例如 cloudhelm"
                      />
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-ghost"
                        title="删除该请求头"
                        onClick={() => removeHeaderRow(row.id)}
                      >
                        <IconTrash size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="ch-field">
              <div className="ch-section-head">
                <span className="ch-field-label">JSON 字段断言（{jsonRows.length}/16）</span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={jsonRows.length >= 16}
                  onClick={addJsonRow}
                >
                  <IconPlus size={12} />
                  <span>添加断言</span>
                </button>
              </div>
              {jsonRows.length === 0 ? (
                <span className="ch-field-hint">可按点号路径检查 JSON 响应字段，例如字段 status 等于文本 ok。</span>
              ) : (
                <div className="ch-kv-editor">
                  {jsonRows.map(row => (
                    <div key={row.id} className="ch-kv-row-typed">
                      <input
                        className="ch-input ch-input-mono"
                        aria-label="JSON 字段路径"
                        maxLength={128}
                        value={row.path}
                        onChange={e => updateJsonRow(row.id, { path: e.target.value })}
                        placeholder="字段路径，如 status 或 data.ok"
                      />
                      <select
                        className="ch-select"
                        aria-label="期望值类型"
                        value={row.type}
                        onChange={e => {
                          const nextType = e.target.value as JsonAssertionType;
                          updateJsonRow(row.id, {
                            type: nextType,
                            value: nextType === "boolean" ? "true" : nextType === "null" ? "" : row.value,
                          });
                        }}
                      >
                        <option value="string">文本</option>
                        <option value="number">数字</option>
                        <option value="boolean">布尔</option>
                        <option value="null">null</option>
                      </select>
                      {row.type === "null" ? (
                        <input
                          className="ch-input ch-input-mono"
                          value="null"
                          disabled
                          aria-label="期望值"
                        />
                      ) : row.type === "boolean" ? (
                        <select
                          className="ch-select ch-input-mono"
                          aria-label="期望布尔值"
                          value={row.value === "false" ? "false" : "true"}
                          onChange={e => updateJsonRow(row.id, { value: e.target.value })}
                        >
                          <option value="true">true</option>
                          <option value="false">false</option>
                        </select>
                      ) : (
                        <input
                          className="ch-input ch-input-mono"
                          type={row.type === "number" ? "number" : "text"}
                          step={row.type === "number" ? "any" : undefined}
                          aria-label="期望值"
                          value={row.value}
                          onChange={e => updateJsonRow(row.id, { value: e.target.value })}
                          placeholder={row.type === "number" ? "期望数字，如 0" : "期望文本，如 ok"}
                        />
                      )}
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-ghost"
                        title="删除该断言"
                        onClick={() => removeJsonRow(row.id)}
                      >
                        <IconTrash size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </details>
      )}

      <label className="ch-check" style={{ fontSize: 13 }}>
        <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
        <span>启用此探针的定期巡检</span>
      </label>

      {displayError && <ErrorNotice code={displayError} prefix="提交探针配置失败" />}

      <div className="ch-btn-group">
        <ActionButton
          size="sm"
          type="submit"
          variant="primary"
          disabled={!hub.writable || submitting}
          disabledReason={hub.whyCannot()}
        >
          {saving ? "保存中…" : "保存探针策略"}
        </ActionButton>
        <ActionButton
          size="sm"
          type="button"
          disabled={!hub.writable || submitting}
          disabledReason={hub.whyCannot()}
          onClick={() => void executeAction("trial")}
        >
          {trialing ? "试跑中…" : "试跑一次"}
        </ActionButton>
      </div>
    </form>
  );
}

function ProbeCard({
  hub,
  route,
  bindingId,
  entry,
  canManage,
  serviceOptions,
  onChanged,
}: {
  hub: Hub;
  route: string;
  bindingId: string;
  entry: ProbeEntryView;
  canManage: boolean;
  serviceOptions: string[];
  onChanged: () => void;
}) {
  const { probe_key, source, policy, trial, latest, coverage, available } = entry;
  const settings = policy?.settings ?? trial?.settings;
  const gapReason = entry.gap_reason ?? latest?.gap_reason ?? null;
  const samplerError = entry.last_sampler_error ?? latest?.sampler_error ?? null;
  const consecutiveGaps = entry.consecutive_gaps ?? 0;
  const hasGapOrSamplerIssue = Boolean(
    gapReason || entry.last_gap_at || consecutiveGaps > 0 || samplerError || latest?.gap_before,
  );
  const gapBadge = gapReason === "node_unreachable"
    ? { value: "warn", label: "节点失联" }
    : gapReason === "sampler_error" || Boolean(samplerError)
      ? { value: "failed", label: "采样器异常" }
      : gapReason
        ? { value: "stale", label: PROBE_GAP_REASON_LABELS[gapReason] ?? "存在漏采" }
        : consecutiveGaps > 0 || latest?.gap_before
          ? { value: "stale", label: "存在漏采" }
          : null;
  const gapTitle = gapReason === "node_unreachable"
    ? "目标节点失联导致漏采"
    : gapReason === "sampler_error" || Boolean(samplerError)
      ? "采样器执行异常"
      : gapReason
        ? `采样缺口 · ${PROBE_GAP_REASON_LABELS[gapReason] ?? gapReason}`
        : "检测到采样缺口";
  const gapTone = gapReason === "sampler_error" || Boolean(samplerError) ? "danger" : "warn";
  const [confirmDelete, setConfirmDelete] = useState(false);
  const cardAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);

  const trialLockKey = `env:${bindingId || "unknown"}:probe:${probe_key}:trial`;
  const toggleLockKey = `env:${bindingId || "unknown"}:probe:${probe_key}:toggle`;
  const deleteLockKey = `env:${bindingId || "unknown"}:probe:${probe_key}:delete`;

  const trialing = cardAction.isRunning(trialLockKey) || hub.isBusy(trialLockKey);
  const toggling = cardAction.isRunning(toggleLockKey) || hub.isBusy(toggleLockKey);
  const deleting = deleteAction.isRunning(deleteLockKey) || hub.isBusy(deleteLockKey);
  const anyBusy = trialing || toggling || deleting;

  const quickTrial = async () => {
    if (!settings || anyBusy) return;
    const outcome = await cardAction.run(
      `${route}/trials`,
      settings as unknown as Record<string, unknown>,
      "POST",
      { lockKey: trialLockKey, actionKey: trialLockKey },
    );
    if (outcome.ok) onChanged();
  };

  const toggleEnabled = async () => {
    if (!policy || anyBusy) return;
    const next: ProbeSettings = { ...policy.settings, enabled: !policy.settings.enabled };
    const outcome = await cardAction.run(
      route,
      next as unknown as Record<string, unknown>,
      "POST",
      { lockKey: toggleLockKey, actionKey: toggleLockKey },
    );
    if (outcome.ok) onChanged();
  };

  const deleteProbe = async () => {
    if (deleting) return;
    const outcome = await deleteAction.run(
      `${route}/${encodeURIComponent(probe_key)}/delete`,
      {},
      "POST",
      { lockKey: deleteLockKey, actionKey: deleteLockKey },
    );
    if (outcome.ok) {
      setConfirmDelete(false);
      onChanged();
    }
  };

  return (
    <div className="ch-card">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <h4 className="ch-section-title ch-mono">{probe_key}</h4>
          <span className="ch-code-tag">{PROBE_SOURCE_LABELS[source] ?? source}</span>
          {policy && !policy.settings.enabled && <StatusBadge value="disabled" label="已停用" />}
          {!available ? (
            <StatusBadge value="missing" label="入口未就绪" />
          ) : coverage === "stale" ? (
            <StatusBadge value="stale" label="结果已过期" />
          ) : latest ? (
            <StatusBadge value={latest.result.passed ? "passed" : "failed"} label={latest.result.passed ? "探测通过" : "探测失败"} />
          ) : (
            <StatusBadge value="missing" label={policy ? "等待首次探测" : "未保存策略"} />
          )}
          {gapBadge && <StatusBadge value={gapBadge.value} label={gapBadge.label} />}
        </div>

        {canManage && (
          <div className="ch-btn-group">
            {settings && (
              <ActionButton
                size="sm"
                disabled={!hub.writable || anyBusy}
                disabledReason={hub.whyCannot(undefined, trialLockKey)}
                onClick={() => void quickTrial()}
              >
                {trialing ? "试跑中…" : "试跑一次"}
              </ActionButton>
            )}
            {policy && (
              <ActionButton
                size="sm"
                disabled={!hub.writable || anyBusy}
                disabledReason={hub.whyCannot(undefined, toggleLockKey)}
                onClick={() => void toggleEnabled()}
              >
                {toggling ? "处理中…" : policy.settings.enabled ? "停用" : "启用"}
              </ActionButton>
            )}
            <ActionButton
              size="sm"
              variant="danger"
              disabled={!hub.writable || anyBusy}
              disabledReason={hub.whyCannot(undefined, deleteLockKey)}
              onClick={() => {
                deleteAction.clearError();
                setConfirmDelete(true);
              }}
            >
              <IconTrash size={12} />
              <span>删除</span>
            </ActionButton>
          </div>
        )}
      </div>

      {policy && (
        <div>
          <strong>策略 r{policy.revision} · {settingsText(policy.settings)}</strong>
          <p className="ch-muted" style={{ margin: "4px 0 0" }}>
            每 {formatDuration(policy.settings.interval_seconds)}一次 · 超时 {formatDuration(policy.settings.timeout_seconds)} ·
            连续失败 {policy.settings.failure_threshold} 次告警 · 恢复观察 {formatDuration(policy.settings.recovery_seconds)}
          </p>
        </div>
      )}

      {(latest || entry.next_scheduled_at || entry.last_success_at) && (
        <KeyValueGrid items={[
          ...(latest ? [{ label: `最近探测 #${latest.sequence}`, value: resultText(latest.result) }] : []),
          { label: "最后观测时间", value: <TimeText value={latest?.observed_at} fallback="暂无样本" /> },
          {
            label: "下次计划采样时间",
            value: <TimeText value={entry.next_scheduled_at} fallback={policy?.settings.enabled ? "等待调度" : "未调度"} />,
          },
          ...(latest?.scheduled_at ? [{ label: "最近计划采样时间", value: <TimeText value={latest.scheduled_at} /> }] : []),
          ...(latest ? [{ label: "Hub 收到时间", value: <TimeText value={latest.received_at} /> }] : []),
          { label: "最后成功时间", value: <TimeText value={entry.last_success_at} fallback="暂无数据" /> },
        ]} />
      )}

      {hasGapOrSamplerIssue && (
        <Callout tone={gapTone} title={gapTitle}>
          {gapReason === "node_unreachable" && (
            <div>目标节点未在计划窗口内响应，请检查节点连接状态；这与业务接口探测失败不同。</div>
          )}
          {(gapReason === "sampler_error" || Boolean(samplerError)) && (
            <div>采样器未能完成本次探测，请核对探针地址、网络或执行器日志；这不代表业务接口本身返回错误。</div>
          )}
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 12 }}>
            {gapReason && <span>漏采原因：{PROBE_GAP_REASON_LABELS[gapReason] ?? gapReason}</span>}
            {consecutiveGaps > 0 && <span>连续漏采：{consecutiveGaps} 次</span>}
            {entry.last_gap_at && <span>最近漏采：<TimeText value={entry.last_gap_at} /></span>}
            {latest?.gap_before && <span>最近样本前存在采样间隔</span>}
          </div>
          {samplerError && (
            <div className="ch-mono" style={{ fontSize: 12, marginTop: 4 }}>
              采样器报错：{samplerError}
            </div>
          )}
        </Callout>
      )}

      {trial && (
        <div className="ch-card-subtle">
          <div className="ch-btn-group"><strong>上次试跑</strong><TimeText value={trial.created_at} /></div>
          <p className="ch-muted" style={{ margin: "2px 0" }}>{settingsText(trial.settings)} · 超时 {formatDuration(trial.settings.timeout_seconds)}</p>
          {trial.result ? resultText(trial.result) : trial.expired ? "试跑已过期" : "已提交试跑，完成后会自动更新结果。"}
        </div>
      )}

      {cardAction.error && <ErrorNotice code={cardAction.error} prefix="探针操作失败" />}

      {canManage && (
        <details className="ch-disclosure" key={policy?.revision ?? trial?.trial_id}>
          <summary>{policy ? "编辑探针配置" : "配置探针策略"}<IconChevronDown size={14} /></summary>
          <div className="ch-disclosure-body">
            <ProbeForm
              hub={hub}
              route={route}
              bindingId={bindingId}
              initial={settings}
              lockKey
              serviceOptions={serviceOptions}
              onSaved={onChanged}
            />
          </div>
        </details>
      )}

      <ConfirmDialog
        open={confirmDelete}
        title={`删除探针「${probe_key}」？`}
        confirmLabel="确认删除"
        busy={deleting}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>删除后将停止该探针的定期健康检查，历史探测记录仍保留供排查。</p>
            {deleteAction.error && <ErrorNotice code={deleteAction.error} prefix="删除探针失败" />}
          </div>
        }
        onCancel={() => {
          if (!deleting) {
            setConfirmDelete(false);
            deleteAction.clearError();
          }
        }}
        onConfirm={() => { void deleteProbe(); }}
      />
    </div>
  );
}

export function EnvironmentProbes({
  hub,
  route,
  bindingId,
  reload,
  services = [],
}: {
  hub: Hub;
  route: string;
  bindingId?: string;
  reload: number;
  services?: string[];
}) {
  const [createOpen, setCreateOpen] = useState(false);
  const effectiveBindingId = bindingId || extractBindingId(route);
  const envRev = effectiveBindingId
    ? ((hub.domainRevs.environmentById[effectiveBindingId] ?? 0) + hub.domainRevs.environments)
    : hub.domainRevs.environments;
  const incidentRev = hub.domainRevs.incidents;
  const notificationRoute = route.replace(/\/probes$/, "/notification-policy");

  const probesQuery = useScopedQuery<ProbeOverviewView>({
    hub,
    route,
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${route}`,
    deps: [envRev, incidentRev, reload],
  });
  const notificationsQuery = useScopedQuery<NotificationOverviewView>({
    hub,
    route: notificationRoute,
    enabled: Boolean(notificationRoute),
    resetKey: `${hub.generation ?? ""}\0${notificationRoute}`,
    deps: [envRev, incidentRev, reload],
  });

  const data = probesQuery.data ?? null;
  const error = probesQuery.error;
  const notificationsData = notificationsQuery.data ?? null;

  const serviceOptions = Array.from(new Set([
    ...services,
    ...(data?.entries.map(e => e.policy?.settings.service ?? e.trial?.settings.service).filter((s): s is string => !!s) ?? []),
  ]));

  const reloadAll = () => {
    probesQuery.reload();
    notificationsQuery.reload();
  };

  return (
    <div className="ch-form-stack">
      {error ? (
        <ErrorNotice
          code={error}
          prefix="查询健康探针与版本核对结果失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={probesQuery.reload}>重试</button>}
        />
      ) : !data ? (
        <p className="ch-muted">正在查询健康探针和版本核对结果…</p>
      ) : (
        <>
          {probesQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={probesQuery.refreshError}
              prefix="后台刷新健康探针失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={probesQuery.reload}>重试</button>}
            />
          )}
          <div className="ch-section-head">
            <strong>已配置健康探针（{data.entries.length}）</strong>
            {data.can_manage && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!hub.writable}
                disabledReason={hub.whyCannot()}
                onClick={() => setCreateOpen(v => !v)}
              >
                <IconPlus size={12} />
                <span>{createOpen ? "收起表单" : "新增探针"}</span>
              </ActionButton>
            )}
          </div>

          {createOpen && data.can_manage && (
            <section className="ch-card">
              <h4 className="ch-section-title">新增健康探针</h4>
              <ProbeForm
                hub={hub}
                route={route}
                bindingId={effectiveBindingId}
                serviceOptions={serviceOptions}
                onSaved={() => {
                  setCreateOpen(false);
                  reloadAll();
                }}
              />
            </section>
          )}

          {data.entries.length === 0 ? (
            <div className="ch-card-subtle">
              <span className="ch-muted">当前环境还没有配置探针，点击右上角「新增探针」可为任意服务配置 HTTP 或 TCP 巡检。</span>
            </div>
          ) : (
            data.entries.map(entry => (
              <ProbeCard
                key={entry.probe_key}
                hub={hub}
                route={route}
                bindingId={effectiveBindingId}
                entry={entry}
                canManage={data.can_manage}
                serviceOptions={serviceOptions}
                onChanged={reloadAll}
              />
            ))
          )}

          <DriftSummary drift={data.drift} />
        </>
      )}

      {notificationsQuery.error ? (
        <ErrorNotice
          code={notificationsQuery.error}
          prefix="查询通知策略失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={notificationsQuery.reload}>重试</button>}
        />
      ) : !notificationsData ? (
        <p className="ch-muted">正在查询通知策略与告警渠道…</p>
      ) : (
        <>
          {notificationsQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={notificationsQuery.refreshError}
              prefix="后台刷新通知策略失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={notificationsQuery.reload}>重试</button>}
            />
          )}
          <NotificationPolicy
            hub={hub}
            route={notificationRoute}
            bindingId={effectiveBindingId}
            data={notificationsData}
            onChanged={reloadAll}
          />
        </>
      )}
    </div>
  );
}
