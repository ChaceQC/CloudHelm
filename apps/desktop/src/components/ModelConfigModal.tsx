import { useRef, useState } from "react";
import { codeOf } from "../api";
import { apiProtocolLabel } from "../lib/modelOptions";
import type {
  ApiProtocol, CustomModelSpec, ModelConfigTestResult, ModelConfigView, ModelSecretReceipt, ReasoningEffort,
} from "../types";
import type { Hub } from "../useHub";
import { IconPlus } from "./Icons";
import { ModalShell } from "./ModalShell";
import {
  createEmptyModelDraft, draftToSpec, ModelItemEditor, parseTierMultipliers, specToDraft, type ModelDraft,
} from "./ModelItemEditor";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "./ServiceTierField";
import "../styles/phase4-ops-settings.css";

type VendorKey = "claude" | "deepseek" | "openai" | "ollama";

const CONFIG_ID_RE = /^[a-z0-9][a-z0-9._-]{0,79}$/;

interface VendorPreset {
  key: VendorKey;
  title: string;
  subtitle: string;
  displayName: string;
  slug: string;
  apiProtocol: ApiProtocol;
  baseUrl: string;
  authMode: "secret_store" | "none";
  defaultModel: CustomModelSpec;
}

const VENDOR_PRESETS: VendorPreset[] = [
  {
    key: "claude",
    title: "Claude",
    subtitle: "Anthropic Messages",
    displayName: "Claude 官方接口",
    slug: "claude",
    apiProtocol: "anthropic_messages",
    baseUrl: "https://api.anthropic.com",
    authMode: "secret_store",
    defaultModel: {
      model_id: "claude-sonnet-4-6",
      display_name: "Claude Sonnet 4.6",
      context_window_tokens: 200000,
      max_output_tokens: 64000,
      response_model_match: "prefix",
      default_reasoning_effort: null,
      default_service_tier: null,
      pricing: {
        basis: "custom",
        currency: "USD",
        token_unit: 1000000,
        short: { input_rate: "3.0", output_rate: "15.0", cached_input_rate: "0.3", cache_write_rate: "3.75" },
        long_context_threshold_tokens: null,
        long: null,
        missing_cache_policy: "flat_input_rate",
        service_tier_multipliers: {},
      },
    },
  },
  {
    key: "deepseek",
    title: "DeepSeek",
    subtitle: "Chat Completions · CNY",
    displayName: "DeepSeek 官方接口",
    slug: "deepseek",
    apiProtocol: "openai_chat_completions",
    baseUrl: "https://api.deepseek.com/v1",
    authMode: "secret_store",
    defaultModel: {
      model_id: "deepseek-chat",
      display_name: "DeepSeek Chat",
      context_window_tokens: 128000,
      max_output_tokens: 8192,
      response_model_match: "prefix",
      default_reasoning_effort: null,
      default_service_tier: null,
      pricing: {
        basis: "custom",
        currency: "CNY",
        token_unit: 1000000,
        short: { input_rate: "2.0", output_rate: "8.0", cached_input_rate: "0.5", cache_write_rate: null },
        long_context_threshold_tokens: null,
        long: null,
        missing_cache_policy: "flat_input_rate",
        service_tier_multipliers: {},
      },
    },
  },
  {
    key: "openai",
    title: "OpenAI",
    subtitle: "Chat / Responses · USD",
    displayName: "OpenAI 官方接口",
    slug: "openai",
    apiProtocol: "openai_chat_completions",
    baseUrl: "https://api.openai.com/v1",
    authMode: "secret_store",
    defaultModel: {
      model_id: "gpt-4o",
      display_name: "GPT-4o",
      context_window_tokens: 128000,
      max_output_tokens: 16384,
      response_model_match: "prefix",
      default_reasoning_effort: null,
      default_service_tier: null,
      pricing: {
        basis: "custom",
        currency: "USD",
        token_unit: 1000000,
        short: { input_rate: "2.5", output_rate: "10.0", cached_input_rate: "1.25", cache_write_rate: null },
        long_context_threshold_tokens: null,
        long: null,
        missing_cache_policy: "flat_input_rate",
        service_tier_multipliers: {},
      },
    },
  },
  {
    key: "ollama",
    title: "Ollama",
    subtitle: "本机免密 · 0 费率",
    displayName: "本地 Ollama",
    slug: "ollama",
    apiProtocol: "openai_chat_completions",
    baseUrl: "http://127.0.0.1:11434/v1",
    authMode: "none",
    defaultModel: {
      model_id: "qwen2.5-coder:32b",
      display_name: "本地 Ollama / vLLM 模型",
      context_window_tokens: 131072,
      max_output_tokens: 16384,
      response_model_match: "any",
      default_reasoning_effort: null,
      default_service_tier: null,
      pricing: {
        basis: "free",
        currency: "CNY",
        token_unit: 1000000,
        short: null,
        long_context_threshold_tokens: null,
        long: null,
        missing_cache_policy: "flat_input_rate",
        service_tier_multipliers: {},
      },
    },
  },
];

const QUICK_TEMPLATES: { label: string; spec: CustomModelSpec }[] = [
  { label: "+ Claude Sonnet 4.6 (USD)", spec: VENDOR_PRESETS[0].defaultModel },
  {
    label: "+ Claude Opus 4.6 (USD)",
    spec: {
      model_id: "claude-opus-4-6",
      display_name: "Claude Opus 4.6",
      context_window_tokens: 200000,
      max_output_tokens: 64000,
      response_model_match: "prefix",
      default_reasoning_effort: null,
      default_service_tier: null,
      pricing: {
        basis: "custom",
        currency: "USD",
        token_unit: 1000000,
        short: { input_rate: "5.0", output_rate: "25.0", cached_input_rate: "0.5", cache_write_rate: "6.25" },
        long_context_threshold_tokens: null,
        long: null,
        missing_cache_policy: "flat_input_rate",
        service_tier_multipliers: {},
      },
    },
  },
  { label: "+ DeepSeek Chat (CNY)", spec: VENDOR_PRESETS[1].defaultModel },
  { label: "+ 本地免费模型 (0 费率)", spec: VENDOR_PRESETS[3].defaultModel },
];

function canonicalBaseUrlForCompare(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    const scheme = parsed.protocol.toLowerCase();
    const host = parsed.hostname.toLowerCase();
    const isDefaultPort = (scheme === "http:" && parsed.port === "80") || (scheme === "https:" && parsed.port === "443");
    const port = parsed.port && !isDefaultPort ? `:${parsed.port}` : "";
    const pathname = parsed.pathname.replace(/\/+$/, "");
    return `${scheme}//${host}${port}${pathname}`;
  } catch {
    return trimmed.replace(/\/+$/, "").toLowerCase();
  }
}

function generateConfigId(displayName: string, vendorSlug: string, suffix: string): string {
  const ascii = displayName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^[^a-z0-9]+/, "")
    .replace(/-+$/, "");
  if (ascii && CONFIG_ID_RE.test(ascii)) {
    return ascii.slice(0, 64);
  }
  const base = vendorSlug.toLowerCase().replace(/[^a-z0-9]+/g, "") || "model";
  return `${base}-${suffix}`.slice(0, 64);
}

export function ModelConfigModal({
  hub,
  scopeKind,
  projectId,
  projectName,
  existing,
  secretStoreReady,
  officialPresets,
  onSaved,
  onClose,
}: {
  hub: Hub;
  scopeKind: "global" | "project";
  projectId: string | null;
  projectName: string | null;
  existing: ModelConfigView | null;
  secretStoreReady: boolean;
  officialPresets: CustomModelSpec[];
  onSaved: () => void;
  onClose: () => void;
}) {
  const isEdit = existing !== null;
  const suffixRef = useRef<string>(Math.random().toString(16).slice(2, 6));

  const [selectedVendor, setSelectedVendor] = useState<VendorKey | null>(null);
  const [customConfigId, setCustomConfigId] = useState(existing?.config_id ?? "");
  const [configIdManual, setConfigIdManual] = useState(isEdit);
  const [displayName, setDisplayName] = useState(existing?.display_name ?? "");
  const [apiProtocol, setApiProtocol] = useState<ApiProtocol>(existing?.api_protocol ?? "openai_chat_completions");
  const [baseUrl, setBaseUrl] = useState(existing?.base_url ?? "https://api.openai.com/v1");
  const [authMode, setAuthMode] = useState<"secret_store" | "none">(
    existing?.auth_mode === "none" ? "none" : "secret_store",
  );
  const [apiKey, setApiKey] = useState("");
  const [stagedSecret, setStagedSecret] = useState<{
    configId: string;
    secretVersionId: string;
    keyHint: string;
  } | null>(null);
  const [sendStore, setSendStore] = useState<"omit" | "false" | "true">(
    existing?.request_options.send_openai_store === false
      ? "false"
      : existing?.request_options.send_openai_store === true
        ? "true"
        : "omit",
  );
  const [serviceTier, setServiceTier] = useState(existing?.request_options.service_tier ?? "");
  const [reasoningEffort, setReasoningEffort] = useState<"" | ReasoningEffort>(
    existing?.request_options.reasoning_effort ?? "",
  );
  const [temperature, setTemperature] = useState(
    existing?.request_options.temperature != null ? String(existing.request_options.temperature) : "",
  );
  const [extraHeadersText, setExtraHeadersText] = useState(
    existing && Object.keys(existing.request_options.extra_headers).length > 0
      ? JSON.stringify(existing.request_options.extra_headers, null, 2)
      : "",
  );
  const [verifyInference, setVerifyInference] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<ModelConfigTestResult | null>(null);
  const [models, setModels] = useState<ModelDraft[]>(() =>
    existing
      ? existing.models.map((spec, idx) => specToDraft(spec, `m-${idx}`))
      : [createEmptyModelDraft("m-0")],
  );
  const [defaultModelKey, setDefaultModelKey] = useState<string>(() => {
    if (!existing) return "m-0";
    const idx = existing.models.findIndex(item => item.model_id === existing.default_model_name);
    return `m-${idx >= 0 ? idx : 0}`;
  });
  const [enabled, setEnabled] = useState(existing?.enabled ?? true);
  const [setAsDefault, setSetAsDefault] = useState(existing?.is_scope_default ?? !isEdit);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const vendorSlug = selectedVendor ? VENDOR_PRESETS.find(v => v.key === selectedVendor)?.slug ?? "model" : "model";
  const effectiveConfigId = isEdit
    ? existing.config_id
    : (configIdManual ? customConfigId.trim() : generateConfigId(displayName, vendorSlug, suffixRef.current));

  const currentSnapshot = JSON.stringify({
    effectiveConfigId,
    displayName,
    apiProtocol,
    baseUrl,
    authMode,
    apiKey,
    sendStore,
    serviceTier,
    reasoningEffort,
    temperature,
    extraHeadersText,
    models,
    defaultModelKey,
    enabled,
    setAsDefault,
  });
  const initialSnapshotRef = useRef<string | null>(null);
  if (initialSnapshotRef.current === null) {
    initialSnapshotRef.current = currentSnapshot;
  }
  const isDirty = currentSnapshot !== initialSnapshotRef.current || stagedSecret !== null;
  const isBusy = submitting || testing;

  const canReuseSavedSecret = Boolean(
    isEdit
    && existing.auth_mode === "secret_store"
    && existing.has_secret
    && existing.secret_version_id
    && authMode === "secret_store",
  );
  const baseUrlMatchesSaved = canReuseSavedSecret
    && canonicalBaseUrlForCompare(baseUrl) === canonicalBaseUrlForCompare(existing!.base_url);
  const willReuseSavedSecretForTest = canReuseSavedSecret && !apiKey.trim() && baseUrlMatchesSaved;
  const testBlockedByChangedUrl = canReuseSavedSecret && !apiKey.trim() && !baseUrlMatchesSaved;
  const testDisabledReason = !baseUrl.trim()
    ? "请先填写 Base URL"
    : authMode === "secret_store" && !apiKey.trim() && !willReuseSavedSecretForTest
      ? (testBlockedByChangedUrl
        ? "已修改 Base URL，请重新输入 API Key 后再测试连通性"
        : "请先在上方填写 API Key 再测试连通性")
      : undefined;

  const applyVendorPreset = (preset: VendorPreset) => {
    setSelectedVendor(preset.key);
    setApiProtocol(preset.apiProtocol);
    setBaseUrl(preset.baseUrl);
    setAuthMode(preset.authMode);
    setTestResult(null);
    setError("");
    const knownNames = new Set(VENDOR_PRESETS.map(v => v.displayName));
    if (!displayName.trim() || knownNames.has(displayName.trim())) {
      setDisplayName(preset.displayName);
    }
    const vendorModel = preset.key === "openai" && officialPresets.length > 0
      ? officialPresets[0]
      : preset.defaultModel;
    const presetModelIds = new Set([
      ...VENDOR_PRESETS.map(v => v.defaultModel.model_id),
      ...officialPresets.map(p => p.model_id),
    ]);
    setModels(prev => {
      const canReplace = prev.length === 1 && (!prev[0].model_id.trim() || presetModelIds.has(prev[0].model_id.trim()));
      if (!canReplace) return prev;
      const nextKey = `m-${Date.now()}`;
      setDefaultModelKey(nextKey);
      return [specToDraft(vendorModel, nextKey)];
    });
  };

  const addModel = (spec?: CustomModelSpec) => {
    const nextKey = `m-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
    const nextDraft = spec ? specToDraft(spec, nextKey) : createEmptyModelDraft(nextKey);
    setModels(prev => {
      const onlyEmpty = prev.length === 1 && !prev[0].model_id.trim();
      if (onlyEmpty && spec) {
        setDefaultModelKey(nextKey);
        return [nextDraft];
      }
      return [...prev, nextDraft];
    });
  };

  const parseExtraHeaders = (): { ok: true; value: Record<string, string> } | { ok: false; error: string } => {
    const extraHeaders: Record<string, string> = {};
    if (!extraHeadersText.trim()) return { ok: true, value: extraHeaders };
    try {
      const parsed = JSON.parse(extraHeadersText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return { ok: false, error: "自定义请求头必须是 JSON 对象" };
      }
      for (const [k, v] of Object.entries(parsed)) {
        if (typeof v !== "string") return { ok: false, error: `请求头 ${k} 的值必须为字符串` };
        extraHeaders[k] = v;
      }
      return { ok: true, value: extraHeaders };
    } catch (reason) {
      return { ok: false, error: `自定义请求头 JSON 无效：${codeOf(reason)}` };
    }
  };

  const buildRequestOptions = (
    extraHeaders: Record<string, string>,
    override?: { reasoningEffort?: "" | ReasoningEffort; serviceTier?: string },
  ) => {
    const parsedTemp = temperature.trim() === "" ? null : Number(temperature.trim());
    const effTier = (override?.serviceTier ?? serviceTier).trim().toLowerCase() || null;
    const effEffort = (override?.reasoningEffort ?? reasoningEffort) || null;
    return {
      send_openai_store: apiProtocol === "openai_responses"
        ? (sendStore === "omit" ? null : sendStore === "true")
        : null,
      service_tier: effTier,
      reasoning_effort: effEffort,
      temperature: parsedTemp !== null && Number.isFinite(parsedTemp) ? parsedTemp : null,
      extra_headers: extraHeaders,
    };
  };

  const handleTestConnectivity = async () => {
    setError("");
    setTestResult(null);
    if (testDisabledReason) {
      setTestResult({
        ok: false,
        code: testBlockedByChangedUrl ? "model_test_base_url_changed_requires_api_key" : "model_test_api_key_required",
        http_status: null,
        latency_ms: 0,
        api_protocol: apiProtocol,
        model_found: null,
        discovered_model_count: null,
        resolved_model: null,
        observed_service_tier: null,
        message: testDisabledReason,
      });
      return;
    }
    const hdr = parseExtraHeaders();
    if (!hdr.ok) {
      setError(hdr.error);
      return;
    }
    const defaultDraft = models.find(item => item.key === defaultModelKey) ?? models[0];
    const targetModel = defaultDraft?.model_id.trim() || null;
    if (verifyInference && !targetModel) {
      setError("发送推理探测前请先填写默认模型 ID");
      return;
    }
    const probeEffort = defaultDraft?.default_reasoning_effort || reasoningEffort;
    const probeTier = (defaultDraft?.default_service_tier || serviceTier).trim().toLowerCase();
    if (probeTier && !/^[a-z0-9_-]{1,48}$/.test(probeTier)) {
      setError("服务档位标识仅允许小写字母、数字、下划线或短横线");
      return;
    }
    const baseRoute = scopeKind === "project" && projectId
      ? `/api/projects/${encodeURIComponent(projectId)}/model-configs`
      : "/api/model-configs";
    setTesting(true);
    try {
      const payload: Record<string, unknown> = {
        api_protocol: apiProtocol,
        base_url: baseUrl.trim(),
        auth_mode: authMode,
        api_key: authMode === "secret_store" && apiKey.trim() ? apiKey.trim() : null,
        model_name: targetModel,
        request_options: buildRequestOptions(hdr.value, {
          reasoningEffort: probeEffort,
          serviceTier: probeTier,
        }),
        verify_inference: verifyInference,
        timeout_seconds: 10,
      };
      if (willReuseSavedSecretForTest && existing) {
        payload.config_id = existing.config_id;
        payload.secret_version_id = existing.secret_version_id;
      }
      const result = await hub.submitSecret<ModelConfigTestResult>(`${baseRoute}/test`, payload);
      setTestResult(result);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setTesting(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");

    const trimmedConfigId = effectiveConfigId.trim();
    if (!trimmedConfigId || !CONFIG_ID_RE.test(trimmedConfigId)) {
      setError("配置 ID 无效（须以小写字母或数字开头，仅允许小写字母、数字、.、_、-）");
      return;
    }

    const hdr = parseExtraHeaders();
    if (!hdr.ok) {
      setError(hdr.error);
      return;
    }
    const extraHeaders = hdr.value;
    if (temperature.trim() !== "") {
      const val = Number(temperature.trim());
      if (!Number.isFinite(val) || val < 0 || val > 2) {
        setError("采样温度须在 0.0～2.0 之间");
        return;
      }
    }
    if (serviceTier.trim() && !/^[a-z0-9_-]{1,48}$/.test(serviceTier.trim().toLowerCase())) {
      setError("配置级服务档位标识仅允许小写字母、数字、下划线或短横线");
      return;
    }
    for (const draft of models) {
      if (draft.default_service_tier.trim() && !/^[a-z0-9_-]{1,48}$/.test(draft.default_service_tier.trim().toLowerCase())) {
        setError(`模型「${draft.model_id || "未命名"}」的默认服务档位标识无效`);
        return;
      }
      if (draft.pricing_basis === "custom" || draft.pricing_basis === "official_snapshot") {
        const parsed = parseTierMultipliers(draft.service_tier_multipliers_text);
        if (!parsed.ok) {
          setError(`模型「${draft.model_id || "未命名"}」：${parsed.error}`);
          return;
        }
      }
    }

    const specs = models.map(draftToSpec);
    if (specs.some(item => !item.model_id)) {
      setError("每个模型条目都必须填写有效的模型 ID");
      return;
    }
    const defaultDraft = models.find(item => item.key === defaultModelKey) ?? models[0];
    const defaultModelName = defaultDraft.model_id.trim();

    const baseRoute = scopeKind === "project" && projectId
      ? `/api/projects/${encodeURIComponent(projectId)}/model-configs`
      : "/api/model-configs";

    setSubmitting(true);
    try {
      let secretVersionId: string | null = null;
      if (authMode === "secret_store") {
        const trimmedKey = apiKey.trim();
        if (trimmedKey) {
          const receipt = await hub.submitSecret<ModelSecretReceipt>(`${baseRoute}/secrets`, {
            config_id: trimmedConfigId,
            api_key: trimmedKey,
          });
          secretVersionId = receipt.secret_version_id;
          setStagedSecret({
            configId: trimmedConfigId,
            secretVersionId: receipt.secret_version_id,
            keyHint: receipt.key_hint,
          });
          setApiKey("");
        } else if (stagedSecret && stagedSecret.configId === trimmedConfigId) {
          secretVersionId = stagedSecret.secretVersionId;
        } else if (existing?.auth_mode === "secret_store" && existing.secret_version_id) {
          secretVersionId = existing.secret_version_id;
        } else {
          setError("model_secret_required");
          setSubmitting(false);
          return;
        }
      }

      const outcome = await hub.command(baseRoute, {
        config_id: trimmedConfigId,
        expected_revision: existing ? existing.revision : null,
        display_name: displayName.trim(),
        api_protocol: apiProtocol,
        base_url: baseUrl.trim(),
        auth_mode: authMode,
        secret_version_id: authMode === "secret_store" ? secretVersionId : null,
        request_options: buildRequestOptions(extraHeaders),
        models: specs,
        default_model_name: defaultModelName,
        enabled,
        set_as_default: enabled && setAsDefault,
      });
      setSubmitting(false);
      if (outcome.ok) {
        setStagedSecret(null);
        onSaved();
        onClose();
      } else if (outcome.error) {
        setError(outcome.error);
      }
    } catch (reason) {
      setSubmitting(false);
      setError(codeOf(reason));
    }
  };

  const advancedSummaryParts = [
    apiProtocolLabel(apiProtocol),
    `ID: ${effectiveConfigId || "自动生成"}`,
  ];
  if (reasoningEffort) advancedSummaryParts.push(`推理 ${reasoningEffort}`);
  if (temperature.trim()) advancedSummaryParts.push(`温度 ${temperature.trim()}`);
  if (serviceTier.trim()) advancedSummaryParts.push(`档位 ${serviceTier.trim()}`);
  if (extraHeadersText.trim()) advancedSummaryParts.push("自定义请求头");

  return (
    <ModalShell
      title={isEdit ? `编辑模型配置 · ${existing.display_name}` : "新建模型配置"}
      titleId="ch-model-config-title"
      size="lg"
      asForm
      onSubmit={handleSubmit}
      dirty={isDirty}
      busy={isBusy}
      onClose={onClose}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={isBusy}>取消</button>
          <ActionButton type="submit" variant="primary" disabled={isBusy}>
            <span>{submitting ? "正在保存…" : "保存配置"}</span>
          </ActionButton>
        </>
      )}
    >
      <p className="ch-field-hint" style={{ margin: 0 }}>
        作用域：{scopeKind === "project" ? `项目级（${projectName ?? projectId} · 优先于全局）` : "全局（所有项目默认继承）"}
        {isEdit ? ` · 配置 ID ${existing.config_id} · r${existing.revision}` : ""}
      </p>

      {/* 1. 厂商快捷预设 */}
      {!isEdit && (
        <div className="ch-field">
          <span className="ch-field-label">快捷选择常用厂商（自动填充协议、地址与默认模型）</span>
          <div className="ch-p4-vendor-grid">
            {VENDOR_PRESETS.map(preset => (
              <button
                key={preset.key}
                type="button"
                className={`ch-p4-vendor-card${selectedVendor === preset.key ? " active" : ""}`}
                onClick={() => applyVendorPreset(preset)}
              >
                <span className="ch-p4-vendor-name">{preset.title}</span>
                <span className="ch-p4-vendor-meta">{preset.subtitle}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* 2. 显示名称 + 3. Base URL */}
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">显示名称</span>
          <input
            className="ch-input"
            value={displayName}
            onChange={e => setDisplayName(e.target.value)}
            required
            maxLength={160}
            placeholder="例如 DeepSeek 官方接口 / 公司中转站"
          />
          {!isEdit && (
            <span className="ch-field-hint">
              配置 ID 将自动生成为 <span className="ch-code-inline">{effectiveConfigId}</span>（可在下方高级选项中修改）。
            </span>
          )}
        </label>
        <label className="ch-field">
          <span className="ch-field-label">Base URL</span>
          <input
            className="ch-input ch-input-mono"
            value={baseUrl}
            onChange={e => {
              setBaseUrl(e.target.value);
              setTestResult(null);
            }}
            required
            maxLength={512}
            placeholder="https://api.deepseek.com/v1 或 http://127.0.0.1:11434/v1"
          />
          <span className="ch-field-hint">支持 https:// 或本机 http:// 地址，不含用户名、密码和查询参数。</span>
        </label>
      </div>

      {/* 4. API Key（附轻量认证方式切换） */}
      <div className="ch-field">
        <div className="ch-field-label">
          <span>{authMode === "secret_store" ? "API Key（加密保存，不回显）" : "认证方式（当前为免密本地模型）"}</span>
          <div className="ch-preset-row">
            <button
              type="button"
              className={`ch-preset-btn${authMode === "secret_store" ? " active" : ""}`}
              onClick={() => setAuthMode("secret_store")}
            >
              使用 API Key
            </button>
            <button
              type="button"
              className={`ch-preset-btn${authMode === "none" ? " active" : ""}`}
              onClick={() => setAuthMode("none")}
            >
              免密本地模型
            </button>
          </div>
        </div>

        {authMode === "secret_store" ? (
          <>
            <input
              className="ch-input ch-input-mono"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={e => setApiKey(e.target.value)}
              required={
                !(stagedSecret && stagedSecret.configId === effectiveConfigId)
                && (!isEdit || existing?.auth_mode !== "secret_store")
              }
              placeholder={
                stagedSecret && stagedSecret.configId === effectiveConfigId
                  ? `已暂存本次加密密钥（${stagedSecret.keyHint}），留空可直接重试保存`
                  : existing?.auth_mode === "secret_store" && existing.key_hint
                    ? `留空则沿用已存密钥（${existing.key_hint}），填写则更换新密钥`
                    : "粘贴供应商或中转站 API Key"
              }
            />
            {stagedSecret && stagedSecret.configId === effectiveConfigId && (
              <span className="ch-field-hint">
                新密钥已暂存（{stagedSecret.keyHint}），修正表单后可直接重试保存。
              </span>
            )}
            {!secretStoreReady && (
              <Callout tone="warn">
                当前服务端尚未配置 <code>CLOUDHELM_MODEL_SECRET_KEY_FILE</code>，保存加密 Key 将被拒绝；请先配置该主密钥文件，或切换为免密本地模型。
              </Callout>
            )}
          </>
        ) : (
          <span className="ch-field-hint">适合本机或内网 Ollama、vLLM 等无需 API Key 的模型服务。</span>
        )}
      </div>

      {/* 5. 模型 ID 与单价 */}
      <div className="ch-section" style={{ gap: 10 }}>
        <div className="ch-section-head" style={{ flexWrap: "wrap", gap: 6 }}>
          <strong style={{ fontSize: 13 }}>模型与单价 ({models.length})</strong>
          <div className="ch-preset-row">
            {officialPresets.map(preset => (
              <button
                key={preset.model_id}
                type="button"
                className="ch-preset-btn"
                onClick={() => addModel(preset)}
              >
                + 官方 {preset.model_id}
              </button>
            ))}
            {QUICK_TEMPLATES.map(tpl => (
              <button
                key={tpl.label}
                type="button"
                className="ch-preset-btn"
                onClick={() => addModel(tpl.spec)}
              >
                {tpl.label}
              </button>
            ))}
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => addModel()}>
              <IconPlus size={12} />
              <span>新增模型</span>
            </button>
          </div>
        </div>

        {models.map((draft, idx) => (
          <ModelItemEditor
            key={draft.key}
            draft={draft}
            index={idx}
            apiProtocol={apiProtocol}
            isDefault={draft.key === defaultModelKey}
            canRemove={models.length > 1}
            onChange={next => setModels(prev => prev.map(item => (item.key === draft.key ? next : item)))}
            onSetDefault={() => setDefaultModelKey(draft.key)}
            onRemove={() => {
              setModels(prev => {
                const remaining = prev.filter(item => item.key !== draft.key);
                if (draft.key === defaultModelKey && remaining[0]) {
                  setDefaultModelKey(remaining[0].key);
                }
                return remaining;
              });
            }}
          />
        ))}
      </div>

      {/* 高级接口与兼容参数（折叠） */}
      <details className="ch-disclosure">
        <summary>
          <span>高级接口与兼容参数（{advancedSummaryParts.join(" · ")}）</span>
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">配置 ID（小写字母/数字/._-）</span>
              <input
                className="ch-input ch-input-mono"
                value={isEdit ? existing.config_id : (configIdManual ? customConfigId : effectiveConfigId)}
                onChange={e => {
                  setConfigIdManual(true);
                  setCustomConfigId(e.target.value);
                  if (stagedSecret && stagedSecret.configId !== e.target.value.trim()) setStagedSecret(null);
                }}
                required
                disabled={isEdit}
                pattern="[a-z0-9][a-z0-9._-]{0,79}"
                placeholder="自动生成，也可按需自定义"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">调用协议</span>
              <select
                className="ch-select"
                value={apiProtocol}
                onChange={e => {
                  const next = e.target.value as ApiProtocol;
                  setApiProtocol(next);
                  if (!isEdit) {
                    if (next === "anthropic_messages" && baseUrl.trim() === "https://api.openai.com/v1") {
                      setBaseUrl("https://api.anthropic.com");
                    } else if (next !== "anthropic_messages" && baseUrl.trim() === "https://api.anthropic.com") {
                      setBaseUrl("https://api.openai.com/v1");
                    }
                  }
                }}
              >
                <option value="openai_chat_completions">OpenAI Chat Completions 兼容（/chat/completions，推荐）</option>
                <option value="openai_responses">OpenAI Responses API（/responses）</option>
                <option value="anthropic_messages">Anthropic Messages API (/v1/messages)</option>
              </select>
            </label>
          </div>

          <div className="ch-form-row">
            <ReasoningEffortSelect
              label="配置级默认推理强度（可选）"
              value={reasoningEffort}
              onChange={setReasoningEffort}
              emptyLabel="不发送（使用模型默认）"
            />
            <label className="ch-field">
              <span className="ch-field-label">采样温度（0.0～2.0，可选）</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={0}
                max={2}
                step={0.1}
                value={temperature}
                onChange={e => setTemperature(e.target.value)}
                placeholder="留空不发送"
              />
            </label>
          </div>

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">Responses 协议响应存储设置</span>
              <select
                className="ch-select"
                value={sendStore}
                disabled={apiProtocol !== "openai_responses"}
                onChange={e => setSendStore(e.target.value as "omit" | "false" | "true")}
              >
                <option value="omit">不发送（最大兼容，推荐）</option>
                <option value="false">发送 false</option>
                <option value="true">发送 true</option>
              </select>
              {apiProtocol !== "openai_responses" && (
                <span className="ch-field-hint">
                  仅 OpenAI Responses API 支持 store 参数；当前为 {apiProtocolLabel(apiProtocol)}，保存时不会发送此项。
                </span>
              )}
            </label>
            <ServiceTierSelect
              label="配置级默认服务档位（可选）"
              value={serviceTier}
              onChange={setServiceTier}
              apiProtocol={apiProtocol}
              emptyLabel="不发送（最大兼容）"
            />
          </div>

          <label className="ch-field">
            <span className="ch-field-label">附加非敏感请求头（JSON 对象，禁止 Authorization/Cookie）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={3}
              value={extraHeadersText}
              onChange={e => setExtraHeadersText(e.target.value)}
              placeholder='例如 {"HTTP-Referer": "https://example.com", "X-Title": "CloudHelm"}'
            />
          </label>
        </div>
      </details>

      {/* 连通性测试卡片 */}
      <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
            <input
              type="checkbox"
              checked={verifyInference}
              onChange={e => setVerifyInference(e.target.checked)}
            />
            <span>同时测试流式推理响应（否则仅检查模型列表）</span>
          </label>
          <ActionButton
            type="button"
            size="sm"
            disabled={testing || submitting || Boolean(testDisabledReason)}
            disabledReason={testDisabledReason}
            onClick={() => void handleTestConnectivity()}
          >
            <span>{testing ? "探测中…" : "测试连通性"}</span>
          </ActionButton>
        </div>
        {willReuseSavedSecretForTest && existing && (
          <span className="ch-field-hint">
            未输入新密钥且 Base URL 未改动，点击「测试连通性」将直接复用已存密钥（{existing.key_hint ?? "***"}）进行探测。
          </span>
        )}
        {testBlockedByChangedUrl && (
          <span className="ch-field-hint" style={{ color: "var(--warn-fg)" }}>
            已修改 Base URL，出于安全考虑需重新输入 API Key 后再测试连通性。
          </span>
        )}
        {testResult && (
          <Callout
            tone={testResult.ok ? "info" : "warn"}
            title={`${testResult.ok ? "连通成功" : "探测未通过"} · ${testResult.latency_ms}ms${testResult.http_status ? ` · HTTP ${testResult.http_status}` : ""}${testResult.observed_service_tier ? ` · 档位 ${testResult.observed_service_tier}` : ""}`}
          >
            <span>{testResult.message}</span>
          </Callout>
        )}
      </div>

      <div style={{ display: "flex", alignItems: "center", gap: 18, flexWrap: "wrap", fontSize: 13 }}>
        <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
          <span>启用该配置</span>
        </label>
        <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <input
            type="checkbox"
            checked={enabled && setAsDefault}
            disabled={!enabled}
            onChange={e => setSetAsDefault(e.target.checked)}
          />
          <span>设为{scopeKind === "project" ? "本项目" : "全局"}默认配置</span>
        </label>
      </div>

      {error && <ErrorNotice code={error} prefix="保存失败" />}
    </ModalShell>
  );
}
