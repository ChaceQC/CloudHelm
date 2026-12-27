import { explainError } from "../../lib/status";
import type { ProbeReason, ProbeResult, ProbeSettings, ProbeSource } from "../../types";

export const PROBE_REASONS: Record<ProbeReason, string> = {
  ok: "检查通过",
  http_status: "HTTP 状态码不符",
  assertion_failed: "响应内容未通过断言",
  timeout: "请求超时",
  unreachable: "连接失败",
  too_large: "响应体积超限",
  invalid_response: "响应格式异常",
  tcp_refused: "TCP 端口拒绝连接",
};

export const SOURCE_OPTIONS: readonly ProbeSource[] = [
  "internal_http",
  "external_http",
  "internal_tcp",
  "external_tcp",
];

export type JsonAssertionType = "string" | "number" | "boolean" | "null";

export interface HeaderRow {
  id: number;
  name: string;
  value: string;
}

export interface JsonAssertionRow {
  id: number;
  path: string;
  type: JsonAssertionType;
  value: string;
}

export interface ProbeFormDraft {
  probeKey: string;
  source: ProbeSource;
  service: string;
  port: string;
  method: ProbeSettings["method"];
  path: string;
  statusesText: string;
  bodyContains: string;
  headerRows: HeaderRow[];
  jsonRows: JsonAssertionRow[];
  externalUrl: string;
  intervalSec: string;
  timeoutSec: string;
  threshold: string;
  recoverySec: string;
  enabled: boolean;
}

export function extractBindingId(route: string): string {
  const match = /\/environments\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

export function resultText(result: ProbeResult): string {
  const status = result.status_code === null ? "" : `HTTP ${result.status_code} · `;
  return `${status}${result.duration_ms} ms · ${PROBE_REASONS[result.reason] ?? result.reason}`;
}

export function trialResultHeadline(result: ProbeResult): string {
  const prefix = result.passed ? "试跑通过" : "试跑未通过";
  const statusPart = result.status_code === null ? "" : ` · HTTP ${result.status_code}`;
  const reasonPart = result.passed ? "" : ` · ${PROBE_REASONS[result.reason] ?? result.reason}`;
  return `${prefix}${statusPart} · ${result.duration_ms}ms${reasonPart}`;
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

export function initHeaderRows(
  headers: Record<string, string> | undefined,
  nextId: () => number,
): HeaderRow[] {
  if (!headers) return [];
  return Object.entries(headers).map(([name, value]) => ({ id: nextId(), name, value }));
}

export function initJsonAssertionRows(
  assertions: Record<string, string | number | boolean | null> | null | undefined,
  nextId: () => number,
): JsonAssertionRow[] {
  if (!assertions) return [];
  return Object.entries(assertions).map(([path, rawValue]) => {
    if (rawValue === null) return { id: nextId(), path, type: "null", value: "" };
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

export function buildProbePayload(draft: ProbeFormDraft): { payload?: ProbeSettings; error?: string } {
  const key = draft.probeKey.trim();
  const svc = draft.service.trim();
  if (!key) return { error: "请填写探针标识（probe_key）。" };
  if (!svc) return { error: "请填写目标服务名。" };

  const portNum = Number(draft.port);
  const intNum = Number(draft.intervalSec);
  const toNum = Number(draft.timeoutSec);
  const failNum = Number(draft.threshold);
  const recNum = Number(draft.recoverySec);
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

  const isHttp = draft.source.endsWith("_http");
  const isExternal = draft.source.startsWith("external_");
  if (isExternal && !draft.externalUrl.trim()) {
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
    if (!draft.path.trim().startsWith("/")) {
      return { error: "HTTP 探测路径必须以 / 开头。" };
    }
    const parsedStatuses = parseStatusesText(draft.statusesText);
    if (parsedStatuses.error) return { error: parsedStatuses.error };
    expectedStatuses = parsedStatuses.value!;

    const parsedHeaders = buildHeadersPayload(draft.headerRows);
    if (parsedHeaders.error) return { error: parsedHeaders.error };
    headers = parsedHeaders.value!;

    const parsedJson = buildJsonAssertionsPayload(draft.jsonRows);
    if (parsedJson.error) return { error: parsedJson.error };
    jsonAssertions = parsedJson.value ?? null;
  }

  return {
    payload: {
      probe_key: key,
      source: draft.source,
      kind: isHttp ? "http" : "tcp",
      service: svc,
      port: portNum,
      path: isHttp ? draft.path.trim() : null,
      method: isHttp ? draft.method : "GET",
      headers: isHttp ? headers : {},
      expected_statuses: expectedStatuses,
      body_contains: isHttp && draft.bodyContains.trim() ? draft.bodyContains.trim() : null,
      json_assertions: isHttp ? jsonAssertions : null,
      external_url: isExternal ? draft.externalUrl.trim() : null,
      interval_seconds: intNum,
      timeout_seconds: toNum,
      failure_threshold: failNum,
      recovery_seconds: recNum,
      enabled: draft.enabled,
    },
  };
}

export function formatProbeError(error: unknown): { title: string; hint?: string } {
  const notice = explainError(error);
  return notice.hint ? { title: notice.title, hint: notice.hint } : { title: notice.title };
}
