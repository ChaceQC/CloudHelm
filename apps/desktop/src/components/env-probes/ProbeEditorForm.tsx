import { useRef, useState, type FormEvent } from "react";
import { PROBE_SOURCE_LABELS } from "../../lib/status";
import type { ProbeHttpMethod, ProbeSettings, ProbeSource } from "../../types";
import type { Hub } from "../../useHub";
import { ActionButton, Callout, TimeText } from "../Primitives";
import { ProbeAdvancedFields } from "./ProbeAdvancedFields";
import {
  buildProbePayload,
  formatProbeError,
  initHeaderRows,
  initJsonAssertionRows,
  SOURCE_OPTIONS,
  trialResultHeadline,
  type HeaderRow,
  type JsonAssertionRow,
} from "./probeUtils";
import type { ProbeTrialFeedback } from "./useEnvironmentProbes";

export function ProbeEditorForm({
  hub,
  initial,
  lockKey = false,
  hasSavedPolicy = false,
  serviceOptions,
  busyKind,
  trialFeedback,
  onSave,
  onTrial,
  onRefreshTrial,
  onCancel,
}: {
  hub: Hub;
  initial?: ProbeSettings;
  lockKey?: boolean;
  hasSavedPolicy?: boolean;
  serviceOptions: string[];
  busyKind?: string;
  trialFeedback?: ProbeTrialFeedback;
  onSave: (payload: ProbeSettings) => Promise<{ ok: boolean; error?: unknown }>;
  onTrial: (payload: ProbeSettings) => Promise<{ ok: boolean; error?: unknown }>;
  onRefreshTrial?: () => void;
  onCancel?: () => void;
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
  const [saveError, setSaveError] = useState<unknown>(null);

  const isHttp = source.endsWith("_http");
  const isExternal = source.startsWith("external_");
  const listId = `probe-services-${probeKey || "new"}`;
  const saving = busyKind === "save";
  const trialing = busyKind === "trial";
  const submitting = Boolean(busyKind);

  const collectPayload = (): ProbeSettings | null => {
    const built = buildProbePayload({
      probeKey,
      source,
      service,
      port,
      method,
      path,
      statusesText,
      bodyContains,
      headerRows,
      jsonRows,
      externalUrl,
      intervalSec,
      timeoutSec,
      threshold,
      recoverySec,
      enabled,
    });
    if (built.error || !built.payload) {
      setValidationError(built.error ?? "探针配置不完整。");
      return null;
    }
    setValidationError("");
    return built.payload;
  };

  const handleSave = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const payload = collectPayload();
    if (!payload) return;
    setSaveError(null);
    const res = await onSave(payload);
    if (!res.ok && res.error) setSaveError(res.error);
  };

  const handleTrial = async () => {
    if (submitting) return;
    const payload = collectPayload();
    if (!payload) return;
    setSaveError(null);
    await onTrial(payload);
  };

  const resolvedSaveError = saveError ? formatProbeError(saveError) : null;
  const resolvedTrialError = trialFeedback?.status === "error" ? formatProbeError(trialFeedback.error) : null;
  const showUnsavedTrialHint = Boolean(
    trialFeedback
    && trialFeedback.status !== "idle"
    && trialFeedback.status !== "error"
    && (trialFeedback.unsaved || !hasSavedPolicy),
  );

  return (
    <form className="ch-form-stack" onSubmit={e => { void handleSave(e); }}>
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
          <input className="ch-input" type="number" required min={1} max={65535} value={port} onChange={e => setPort(e.target.value)} />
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
            <input className="ch-input ch-input-mono" required maxLength={256} value={path} onChange={e => setPath(e.target.value)} placeholder="/health" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">预期状态码（逗号分隔）</span>
            <input className="ch-input ch-input-mono" required value={statusesText} onChange={e => setStatusesText(e.target.value)} placeholder="200, 204" />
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
        <ProbeAdvancedFields
          bodyContains={bodyContains}
          headerRows={headerRows}
          jsonRows={jsonRows}
          onBodyContainsChange={setBodyContains}
          onAddHeader={() => {
            if (headerRows.length < 16) setHeaderRows(prev => [...prev, { id: nextRowId(), name: "", value: "" }]);
          }}
          onUpdateHeader={(id, patch) => setHeaderRows(prev => prev.map(r => (r.id === id ? { ...r, ...patch } : r)))}
          onRemoveHeader={id => setHeaderRows(prev => prev.filter(r => r.id !== id))}
          onAddJson={() => {
            if (jsonRows.length < 16) setJsonRows(prev => [...prev, { id: nextRowId(), path: "", type: "string", value: "" }]);
          }}
          onUpdateJson={(id, patch) => setJsonRows(prev => prev.map(r => (r.id === id ? { ...r, ...patch } : r)))}
          onRemoveJson={id => setJsonRows(prev => prev.filter(r => r.id !== id))}
        />
      )}

      <label className="ch-check">
        <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
        <span>启用此探针的定期巡检</span>
      </label>

      {trialFeedback && trialFeedback.status !== "idle" && (
        <div className="ch-stack-sm" aria-live="polite">
          {trialFeedback.status === "running" && (
            <Callout tone="info" title="正在执行一次性试跑…">
              正在按当前表单参数验证连通性与断言，不会自动保存配置。
            </Callout>
          )}
          {trialFeedback.status === "awaiting_result" && (
            <Callout
              tone="info"
              title="试跑已发起，正在等待目标节点回报结果…"
              action={onRefreshTrial ? (
                <button type="button" className="ch-btn ch-btn-sm" onClick={onRefreshTrial}>
                  立即刷新结果
                </button>
              ) : undefined}
            >
              机内探测由目标机上的 Remote Agent 执行，拿到回报后结果会自动显示在这里。
            </Callout>
          )}
          {(trialFeedback.status === "passed" || trialFeedback.status === "failed") && trialFeedback.trial?.result && (
            <Callout
              tone={trialFeedback.status === "passed" ? "success" : "danger"}
              title={trialResultHeadline(trialFeedback.trial.result)}
            >
              <span>探测发起时间：<TimeText value={trialFeedback.trial.created_at} /></span>
            </Callout>
          )}
          {trialFeedback.status === "expired" && (
            <Callout tone="warn" title="本次试跑超时未收到回报">
              目标节点在有效期内未返回探测结果，请确认节点在线后重新试跑。
            </Callout>
          )}
          {resolvedTrialError && (
            <Callout tone="danger" title={`试跑失败：${resolvedTrialError.title}`}>
              {resolvedTrialError.hint ?? "请核对地址、端口与服务状态后重试。"}
            </Callout>
          )}
          {showUnsavedTrialHint && (
            <Callout tone="warn" title="当前探针配置尚未保存">
              试跑仅用于验证配置，当前探针尚未保存，点击下方「保存并启用巡检」才会开始定期监测。
            </Callout>
          )}
        </div>
      )}

      {validationError && (
        <Callout tone="danger" title="配置填写有误">{validationError}</Callout>
      )}
      {resolvedSaveError && (
        <Callout tone="danger" title={`保存探针配置失败：${resolvedSaveError.title}`}>
          {resolvedSaveError.hint ?? "请核对探针参数后重试。"}
        </Callout>
      )}

      <div className="ch-btn-group">
        <ActionButton
          size="sm"
          type="submit"
          variant="primary"
          disabled={!hub.writable || submitting}
          disabledReason={hub.whyCannot()}
        >
          {saving ? "保存中…" : enabled ? "保存并启用巡检" : "保存探针配置（暂不启用）"}
        </ActionButton>
        <ActionButton
          size="sm"
          type="button"
          disabled={!hub.writable || submitting}
          disabledReason={hub.whyCannot()}
          onClick={() => { void handleTrial(); }}
        >
          {trialing ? "试跑中…" : "试跑一次"}
        </ActionButton>
        {onCancel && (
          <ActionButton size="sm" type="button" disabled={submitting} onClick={onCancel}>
            收起
          </ActionButton>
        )}
      </div>
    </form>
  );
}
