import { useEffect, useState, type FormEvent } from "react";
import { codeOf, sessionChanged } from "../api";
import { PROBE_SOURCE_LABELS } from "../lib/status";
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
import { ActionButton, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

/** 兼容旧子组件（IncidentDetailsSubsections）的窄 source 视图；新代码请直接使用 types.ts 的 ProbeEntryView */
export interface ProbeEntry extends Omit<ProbeEntryView, "source" | "policy" | "trial"> {
  source: "internal_http" | "external_http";
  policy: (Omit<ProbePolicyRevision, "settings"> & {
    settings: Omit<ProbeSettings, "source"> & { source: "internal_http" | "external_http" };
  }) | null;
  trial: (Omit<ProbeTrial, "settings"> & {
    settings: Omit<ProbeSettings, "source"> & { source: "internal_http" | "external_http" };
  }) | null;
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
  const assertionCount = settings.json_assertions ? Object.keys(settings.json_assertions).length : 0;
  if (assertionCount > 0) extras.push(`${assertionCount} 项 JSON 断言`);
  return `${settings.method ?? "GET"} ${target} · 状态 ${statuses}${extras.length ? ` · ${extras.join(" · ")}` : ""}`;
}

function formatHeadersText(headers: Record<string, string> | undefined): string {
  if (!headers) return "";
  return Object.entries(headers).map(([k, v]) => `${k}: ${v}`).join("\n");
}

function parseHeadersText(text: string): { value?: Record<string, string>; error?: string } {
  const result: Record<string, string> = {};
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const idx = line.indexOf(":");
    if (idx <= 0) return { error: `请求头格式有误（需为 Name: Value）：${line}` };
    const name = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(name)) {
      return { error: `请求头名称不合法：${name}` };
    }
    result[name] = val;
  }
  if (Object.keys(result).length > 16) return { error: "最多配置 16 个自定义请求头。" };
  return { value: result };
}

function parseJsonAssertionsText(
  text: string,
): { value?: Record<string, string | number | boolean | null> | null; error?: string } {
  const trimmed = text.trim();
  if (!trimmed) return { value: null };
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { error: "JSON 断言必须是一个对象，例如 {\"status\": \"ok\"}。" };
    }
    const obj = parsed as Record<string, unknown>;
    const entries = Object.entries(obj);
    if (entries.length > 16) return { error: "最多配置 16 项 JSON 断言。" };
    const cleaned: Record<string, string | number | boolean | null> = {};
    for (const [k, v] of entries) {
      if (!/^[A-Za-z0-9_.-]{1,128}$/.test(k)) {
        return { error: `JSON 断言路径无效：${k}` };
      }
      if (v !== null && !["string", "number", "boolean"].includes(typeof v)) {
        return { error: `JSON 断言值只支持字符串、数字、布尔或 null（键：${k}）。` };
      }
      cleaned[k] = v as string | number | boolean | null;
    }
    return { value: entries.length ? cleaned : null };
  } catch {
    return { error: "JSON 断言格式有误，请输入合法 JSON 对象，例如 {\"status\": \"ok\"}。" };
  }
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
  initial,
  lockKey,
  serviceOptions,
  onSaved,
}: {
  hub: Hub;
  route: string;
  initial?: ProbeSettings;
  lockKey?: boolean;
  serviceOptions: string[];
  onSaved: () => void;
}) {
  const [probeKey, setProbeKey] = useState(initial?.probe_key ?? "");
  const [source, setSource] = useState<ProbeSource>(initial?.source ?? "internal_http");
  const [service, setService] = useState(initial?.service ?? serviceOptions[0] ?? "");
  const [port, setPort] = useState(String(initial?.port ?? 8080));
  const [method, setMethod] = useState<ProbeHttpMethod>(initial?.method ?? "GET");
  const [path, setPath] = useState(initial?.path ?? "/health");
  const [statusesText, setStatusesText] = useState((initial?.expected_statuses ?? [200]).join(", "));
  const [headersText, setHeadersText] = useState(formatHeadersText(initial?.headers));
  const [bodyContains, setBodyContains] = useState(initial?.body_contains ?? "");
  const [jsonText, setJsonText] = useState(
    initial?.json_assertions ? JSON.stringify(initial.json_assertions, null, 2) : "",
  );
  const [externalUrl, setExternalUrl] = useState(initial?.external_url ?? "");
  const [intervalSec, setIntervalSec] = useState(String(initial?.interval_seconds ?? 60));
  const [timeoutSec, setTimeoutSec] = useState(String(initial?.timeout_seconds ?? 5));
  const [threshold, setThreshold] = useState(String(initial?.failure_threshold ?? 3));
  const [recoverySec, setRecoverySec] = useState(String(initial?.recovery_seconds ?? 60));
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [error, setError] = useState("");

  const isHttp = source.endsWith("_http");
  const isExternal = source.startsWith("external_");
  const listId = `probe-services-${probeKey || "new"}`;

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const save = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "save";
    const key = probeKey.trim();
    const svc = service.trim();
    if (!key) { setError("请填写探针标识（probe_key）。"); return; }
    if (!svc) { setError("请填写目标服务名。"); return; }

    const portNum = Number(port);
    const intNum = Number(intervalSec);
    const toNum = Number(timeoutSec);
    const failNum = Number(threshold);
    const recNum = Number(recoverySec);
    if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
      setError("端口必须为 1 至 65535 的整数。");
      return;
    }
    if (recNum < intNum) {
      setError("恢复观察窗口（秒）不能短于探测间隔（秒）。");
      return;
    }
    if (isExternal && !externalUrl.trim()) {
      setError(isHttp ? "机外 HTTP 探测请填写 http(s):// 地址。" : "机外 TCP 探测请填写 tcp://主机:端口 地址。");
      return;
    }

    let expectedStatuses: number[] = [200];
    let headers: Record<string, string> = {};
    let jsonAssertions: Record<string, string | number | boolean | null> | null = null;
    if (isHttp) {
      const parsedStatuses = parseStatusesText(statusesText);
      if (parsedStatuses.error) { setError(parsedStatuses.error); return; }
      expectedStatuses = parsedStatuses.value!;
      const parsedHeaders = parseHeadersText(headersText);
      if (parsedHeaders.error) { setError(parsedHeaders.error); return; }
      headers = parsedHeaders.value!;
      const parsedJson = parseJsonAssertionsText(jsonText);
      if (parsedJson.error) { setError(parsedJson.error); return; }
      jsonAssertions = parsedJson.value ?? null;
      if (!path.trim().startsWith("/")) {
        setError("HTTP 探测路径必须以 / 开头。");
        return;
      }
    }

    const payload: ProbeSettings = {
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
    };

    setError("");
    const outcome = await hub.command(save ? route : `${route}/trials`, payload as unknown as Record<string, unknown>);
    if (outcome.ok) {
      onSaved();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <form className="ch-form-stack" onSubmit={submit}>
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
        <>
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
          </div>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">自定义请求头（可选，每行 Name: Value）</span>
              <textarea
                className="ch-textarea ch-input-mono"
                rows={2}
                value={headersText}
                onChange={e => setHeadersText(e.target.value)}
                placeholder="X-Probe-Source: cloudhelm"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">JSON 字段断言（可选，JSON 对象）</span>
              <textarea
                className="ch-textarea ch-input-mono"
                rows={2}
                value={jsonText}
                onChange={e => setJsonText(e.target.value)}
                placeholder='{"status": "ok"}'
              />
            </label>
          </div>
        </>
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

      <label className="ch-check" style={{ fontSize: 13 }}>
        <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
        <span>启用此探针的定期巡检</span>
      </label>

      {error && <ErrorNotice code={error} prefix="提交探针配置失败" />}

      <div className="ch-btn-group">
        <ActionButton size="sm" type="submit" value="trial" disabled={!hub.writable} disabledReason={hub.whyCannot()}>
          试跑一次
        </ActionButton>
        <ActionButton size="sm" type="submit" value="save" variant="primary" disabled={!hub.writable} disabledReason={hub.whyCannot()}>
          保存探针策略
        </ActionButton>
      </div>
    </form>
  );
}

function ProbeCard({
  hub,
  route,
  entry,
  canManage,
  serviceOptions,
  onChanged,
}: {
  hub: Hub;
  route: string;
  entry: ProbeEntryView;
  canManage: boolean;
  serviceOptions: string[];
  onChanged: () => void;
}) {
  const { probe_key, source, policy, trial, latest, coverage, available } = entry;
  const settings = policy?.settings ?? trial?.settings;
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busyAction, setBusyAction] = useState<"trial" | "toggle" | "delete" | null>(null);
  const [actionError, setActionError] = useState("");

  const quickTrial = async () => {
    if (!settings) return;
    setActionError("");
    setBusyAction("trial");
    const outcome = await hub.command(`${route}/trials`, settings as unknown as Record<string, unknown>);
    setBusyAction(null);
    if (outcome.ok) onChanged();
    else if (outcome.error) setActionError(outcome.error);
  };

  const toggleEnabled = async () => {
    if (!policy) return;
    setActionError("");
    setBusyAction("toggle");
    const next: ProbeSettings = { ...policy.settings, enabled: !policy.settings.enabled };
    const outcome = await hub.command(route, next as unknown as Record<string, unknown>);
    setBusyAction(null);
    if (outcome.ok) onChanged();
    else if (outcome.error) setActionError(outcome.error);
  };

  const deleteProbe = async () => {
    setActionError("");
    setBusyAction("delete");
    const outcome = await hub.command(`${route}/${encodeURIComponent(probe_key)}/delete`, {});
    setBusyAction(null);
    setConfirmDelete(false);
    if (outcome.ok) onChanged();
    else if (outcome.error) setActionError(outcome.error);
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
            <StatusBadge value={latest.result.passed ? "passed" : "failed"} />
          ) : (
            <StatusBadge value="missing" label={policy ? "等待首次探测" : "未保存策略"} />
          )}
        </div>

        {canManage && (
          <div className="ch-btn-group">
            {settings && (
              <ActionButton
                size="sm"
                disabled={!hub.writable || busyAction !== null}
                disabledReason={hub.whyCannot()}
                onClick={() => void quickTrial()}
              >
                {busyAction === "trial" ? "试跑中…" : "试跑一次"}
              </ActionButton>
            )}
            {policy && (
              <ActionButton
                size="sm"
                disabled={!hub.writable || busyAction !== null}
                disabledReason={hub.whyCannot()}
                onClick={() => void toggleEnabled()}
              >
                {busyAction === "toggle" ? "处理中…" : policy.settings.enabled ? "停用" : "启用"}
              </ActionButton>
            )}
            <ActionButton
              size="sm"
              variant="danger"
              disabled={!hub.writable || busyAction !== null}
              disabledReason={hub.whyCannot()}
              onClick={() => setConfirmDelete(true)}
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
            每 {policy.settings.interval_seconds} 秒一次 · 超时 {policy.settings.timeout_seconds} 秒 ·
            连续失败 {policy.settings.failure_threshold} 次告警 · 恢复观察 {policy.settings.recovery_seconds} 秒
          </p>
        </div>
      )}

      {latest && (
        <KeyValueGrid items={[
          { label: `最近探测 #${latest.sequence}`, value: resultText(latest.result) },
          { label: "探测时间", value: <TimeText value={latest.observed_at} /> },
          { label: "Hub 收到时间", value: <TimeText value={latest.received_at} /> },
          { label: "最后成功时间", value: <TimeText value={entry.last_success_at} fallback="暂无数据" /> },
        ]} />
      )}

      {trial && (
        <div className="ch-card-subtle">
          <div className="ch-btn-group"><strong>上次试跑</strong><TimeText value={trial.created_at} /></div>
          <p className="ch-muted" style={{ margin: "2px 0" }}>{settingsText(trial.settings)} · 超时 {trial.settings.timeout_seconds} 秒</p>
          {trial.result ? resultText(trial.result) : trial.expired ? "试跑已过期" : "已提交试跑，完成后会自动更新结果。"}
        </div>
      )}

      {actionError && <ErrorNotice code={actionError} prefix="探针操作失败" />}

      {canManage && (
        <details className="ch-disclosure" key={policy?.revision ?? trial?.trial_id}>
          <summary>{policy ? "编辑探针配置" : "配置探针策略"}<IconChevronDown size={14} /></summary>
          <div className="ch-disclosure-body">
            <ProbeForm
              hub={hub}
              route={route}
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
        busy={busyAction === "delete"}
        description={<p style={{ margin: 0 }}>删除后将停止该探针的定期健康检查，历史探测记录仍保留供排查。</p>}
        onCancel={() => { if (!busyAction) setConfirmDelete(false); }}
        onConfirm={() => { void deleteProbe(); }}
      />
    </div>
  );
}

function useEnvironmentQuery<T>(hub: Hub, route: string, reload: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setError("");
    void hub.query<T>(route, () => active).then(setData).catch(reason => {
      if (!sessionChanged(reason)) { setData(null); setError(codeOf(reason)); }
    });
    return () => { active = false; };
  }, [route, hub.snapshot?.captured_at, reload]);

  return { data, error };
}

export function EnvironmentProbes({
  hub,
  route,
  reload,
  services = [],
}: {
  hub: Hub;
  route: string;
  reload: number;
  services?: string[];
}) {
  const [localReload, setLocalReload] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);
  const effectiveReload = reload + localReload;
  const notificationRoute = route.replace(/\/probes$/, "/notification-policy");
  const { data, error } = useEnvironmentQuery<ProbeOverviewView>(hub, route, effectiveReload);
  const notifications = useEnvironmentQuery<NotificationOverviewView>(hub, notificationRoute, effectiveReload);

  const serviceOptions = Array.from(new Set([
    ...services,
    ...(data?.entries.map(e => e.policy?.settings.service ?? e.trial?.settings.service).filter((s): s is string => !!s) ?? []),
  ]));

  return (
    <div className="ch-form-stack">
      {error ? (
        <ErrorNotice code={error} prefix="查询健康探针与版本核对结果失败" />
      ) : !data ? (
        <p className="ch-muted">正在查询健康探针和版本核对结果…</p>
      ) : (
        <>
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
                serviceOptions={serviceOptions}
                onSaved={() => {
                  setCreateOpen(false);
                  setLocalReload(n => n + 1);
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
                entry={entry}
                canManage={data.can_manage}
                serviceOptions={serviceOptions}
                onChanged={() => setLocalReload(n => n + 1)}
              />
            ))
          )}

          <DriftSummary drift={data.drift} />
        </>
      )}

      {notifications.error ? (
        <ErrorNotice code={notifications.error} prefix="查询通知策略失败" />
      ) : !notifications.data ? (
        <p className="ch-muted">正在查询通知策略与告警渠道…</p>
      ) : (
        <NotificationPolicy
          hub={hub}
          route={notificationRoute}
          data={notifications.data}
          onChanged={() => setLocalReload(n => n + 1)}
        />
      )}
    </div>
  );
}
