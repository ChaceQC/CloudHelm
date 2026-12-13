import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "./agent-contract.generated";
import { codeOf, sessionChanged } from "./api";
import { IconClose, IconPlay, IconSliders } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice } from "./components/Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "./components/ServiceTierField";
import { shortenId } from "./lib/format";
import {
  describeEffectiveTierPricing, effectiveModelDefaults, reasoningEffortLabel, serviceTierLabel,
} from "./lib/modelOptions";
import { statusInfo } from "./lib/status";
import type { ModelConfigCatalogView, ModelConfigView, ReasoningEffort } from "./types";
import type { Hub } from "./useHub";

const DURATION_PRESETS = [
  { label: "60 秒 · 快速", value: 60 },
  { label: "300 秒 · 标准", value: 300 },
  { label: "900 秒 · 深度", value: 900 },
];

const TOKEN_PRESETS = [4096, 16384, 64000, 128000];
const COST_PRESETS = ["0", "0.5", "1.0", "2.0", "4.0"];

export function AgentSessionModal({
  hub,
  projectId,
  runRoute,
  version,
  currency,
  workItems,
  canAdvance,
  advanceDisabledReason,
  onOpenModels,
  onClose,
}: {
  hub: Hub;
  projectId: string;
  runRoute: string;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  currency: string;
  workItems: AgentSummary["work_items"];
  canAdvance: boolean;
  advanceDisabledReason?: string;
  onOpenModels: () => void;
  onClose: () => void;
}) {
  const [workItemId, setWorkItemId] = useState(workItems[0]?.work_item_id ?? "");
  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [selectedConfigId, setSelectedConfigId] = useState("");
  const [selectedModelName, setSelectedModelName] = useState("");
  const [reasoningEffort, setReasoningEffort] = useState<"" | ReasoningEffort>("");
  const [serviceTier, setServiceTier] = useState("");
  const [maxDuration, setMaxDuration] = useState(300);
  const [maxTokens, setMaxTokens] = useState(16384);
  const [perRequestCost, setPerRequestCost] = useState("2.0");
  const [humanMessage, setHumanMessage] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setCatalogLoading(true);
    void hub.query<ModelConfigCatalogView>(
      `/api/projects/${encodeURIComponent(projectId)}/model-configs`,
      () => !cancelled,
    ).then(value => {
      if (cancelled) return;
      setCatalog(value);
      setCatalogLoading(false);
      if (value.effective_default) {
        setSelectedConfigId(value.effective_default.config_id);
        setSelectedModelName(value.effective_default.model_name);
      }
    }, reason => {
      if (!cancelled) {
        setCatalogLoading(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      }
    });
    return () => { cancelled = true; };
  }, [hub, projectId]);

  const availableConfigs = useMemo<ModelConfigView[]>(() => {
    if (!catalog) return [];
    return [
      ...catalog.project_configs.filter(item => item.enabled),
      ...catalog.global_configs.filter(item => item.enabled),
    ];
  }, [catalog]);

  const selectedConfig = useMemo(
    () => availableConfigs.find(item => item.config_id === selectedConfigId) ?? availableConfigs[0] ?? null,
    [availableConfigs, selectedConfigId],
  );

  const selectedModel = useMemo(
    () => selectedConfig?.models.find(item => item.model_id === selectedModelName) ?? selectedConfig?.models[0] ?? null,
    [selectedConfig, selectedModelName],
  );

  useEffect(() => {
    if (!selectedModel) return;
    if (maxTokens > selectedModel.max_output_tokens) {
      setMaxTokens(selectedModel.max_output_tokens);
    }
    if (selectedModel.pricing.basis === "free" && perRequestCost === "2.0") {
      setPerRequestCost("0");
    }
  }, [selectedModel?.model_id, selectedModel?.max_output_tokens, selectedModel?.pricing.basis]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, onClose]);

  const currencyMismatch = Boolean(
    selectedModel
    && (selectedModel.pricing.basis === "custom" || selectedModel.pricing.basis === "official_snapshot")
    && selectedModel.pricing.currency !== currency,
  );
  const modelDefaults = useMemo(
    () => effectiveModelDefaults(selectedConfig, selectedModel),
    [selectedConfig, selectedModel],
  );
  const effectiveEffort = reasoningEffort || modelDefaults.reasoningEffort;
  const trimmedServiceTier = serviceTier.trim().toLowerCase();
  const effectiveServiceTier = trimmedServiceTier || modelDefaults.serviceTier;
  const serviceTierInvalid = Boolean(trimmedServiceTier && !/^[a-z0-9_-]{1,48}$/.test(trimmedServiceTier));
  const tierPricingInfo = useMemo(
    () => (selectedModel ? describeEffectiveTierPricing(selectedModel.pricing, effectiveServiceTier) : null),
    [selectedModel, effectiveServiceTier],
  );
  const maxOutputLimit = selectedModel?.max_output_tokens ?? 1000000;
  const pricingSummary = useMemo(() => {
    if (!selectedModel) return "";
    const p = selectedModel.pricing;
    if (p.basis === "free") return "免费 / 本地模型（单次预留允许填 0）";
    if (p.basis === "unpriced") return "未配置单价（每笔请求将按单次预算上限预扣）";
    const s = p.short;
    const multTag = tierPricingInfo?.multiplier && tierPricingInfo.multiplier !== "1"
      ? ` · 档位 ×${tierPricingInfo.multiplier}`
      : "";
    return s
      ? `入 ${s.input_rate} / 出 ${s.output_rate} ${p.currency} / 1M Token（${p.basis === "custom" ? "自定义" : "官方价格表"}${multTag}）`
      : `${p.currency}`;
  }, [selectedModel, tierPricingInfo?.multiplier]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!workItemId || !selectedConfig || !selectedModel || currencyMismatch || serviceTierInvalid) return;
    setError("");
    setSubmitting(true);
    const body: Record<string, unknown> = {
      ...version,
      work_item_id: workItemId,
      max_duration_seconds: maxDuration,
      max_output_tokens: maxTokens,
      per_request_cost_upper_bound: perRequestCost.trim(),
    };
    if (selectedConfig) {
      body.model_config_id = selectedConfig.config_id;
    }
    if (selectedModel) {
      body.model_name = selectedModel.model_id;
    }
    if (reasoningEffort) {
      body.reasoning_effort = reasoningEffort;
    }
    if (trimmedServiceTier) {
      body.service_tier = trimmedServiceTier;
    }
    const trimmedMsg = humanMessage.trim();
    if (trimmedMsg) {
      body.human_message = trimmedMsg;
    }
    const outcome = await hub.command(runRoute, body);
    setSubmitting(false);
    if (outcome.ok) {
      onClose();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-launch-session-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) onClose(); }}
    >
      <form className="ch-modal" onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-launch-session-title" className="ch-modal-title">启动新 Agent Session</h2>
            <span className="ch-field-hint">可选项目级（优先）或全局模型配置与自定义模型，每次请求前都会校验预算。</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={onClose} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <label className="ch-field">
            <span className="ch-field-label">目标工作项</span>
            <select
              className="ch-select"
              value={workItemId}
              onChange={e => setWorkItemId(e.target.value)}
              required
            >
              <option value="" disabled>选择工作项</option>
              {workItems.map(item => (
                <option key={item.work_item_id} value={item.work_item_id}>
                  {item.goal}（{statusInfo(item.state).label} · {shortenId(item.work_item_id, 10, 4)}）
                </option>
              ))}
            </select>
          </label>

          <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <strong style={{ fontSize: 12 }}>模型配置与模型（项目级优先于全局）</strong>
              <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenModels}>
                <IconSliders size={12} />
                <span>管理模型配置</span>
              </button>
            </div>
            {catalogLoading ? (
              <span className="ch-muted">正在加载项目与全局模型目录…</span>
            ) : availableConfigs.length === 0 ? (
              <Callout tone="warn">
                当前尚无已启用的项目级或全局模型配置，请先点击右上角「管理模型配置」添加并启用模型配置。
              </Callout>
            ) : (
              <>
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">模型配置</span>
                    <select
                      className="ch-select"
                      value={selectedConfig?.config_id ?? ""}
                      onChange={e => {
                        const nextCfg = availableConfigs.find(item => item.config_id === e.target.value);
                        setSelectedConfigId(e.target.value);
                        if (nextCfg) setSelectedModelName(nextCfg.default_model_name);
                      }}
                    >
                      {availableConfigs.map(cfg => (
                        <option key={cfg.config_id} value={cfg.config_id}>
                          [{cfg.scope_kind === "project" ? "项目级·优先" : "全局"}] {cfg.display_name} ({cfg.config_id} r{cfg.revision})
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="ch-field">
                    <span className="ch-field-label">选用模型</span>
                    <select
                      className="ch-select"
                      value={selectedModel?.model_id ?? ""}
                      onChange={e => setSelectedModelName(e.target.value)}
                    >
                      {(selectedConfig?.models ?? []).map(m => (
                        <option key={m.model_id} value={m.model_id}>
                          {m.display_name ? `${m.display_name} (${m.model_id})` : m.model_id}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <div className="ch-form-row">
                  <ReasoningEffortSelect
                    label="推理强度（Reasoning Effort，本 Session 内生效）"
                    value={reasoningEffort}
                    onChange={setReasoningEffort}
                    emptyLabel={`跟随模型/配置默认（当前：${reasoningEffortLabel(modelDefaults.reasoningEffort)}）`}
                  />
                  <ServiceTierSelect
                    label="服务档位（Service Tier，本 Session 内生效）"
                    value={serviceTier}
                    onChange={setServiceTier}
                    apiProtocol={selectedConfig?.api_protocol}
                    emptyLabel={`跟随模型/配置默认（当前：${serviceTierLabel(modelDefaults.serviceTier)}）`}
                  />
                </div>

                {selectedConfig && selectedModel && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      <span className="ch-code-tag">
                        {selectedConfig.api_protocol === "openai_chat_completions" ? "Chat Completions 兼容" : "Responses API"}
                      </span>
                      <span className="ch-code-tag">上限 {selectedModel.max_output_tokens.toLocaleString()} tok</span>
                      <span className="ch-code-tag">推理：{reasoningEffortLabel(effectiveEffort)}</span>
                      <span className="ch-code-tag">档位：{serviceTierLabel(effectiveServiceTier)}</span>
                      <span className="ch-code-tag">{pricingSummary}</span>
                    </div>
                    <span className="ch-muted ch-mono" style={{ wordBreak: "break-all" }}>
                      端点：{selectedConfig.base_url}
                    </span>
                  </div>
                )}

                {selectedConfig?.api_protocol === "openai_chat_completions" && effectiveServiceTier === "ultrafast" && (
                  <Callout tone="warn">
                    当前所选配置使用 Chat Completions 协议，而 <strong>ultrafast</strong> 档位通常仅 OpenAI Responses API 支持，请确认目标端点兼容性。
                  </Callout>
                )}

                {tierPricingInfo?.note && (
                  <Callout tone={tierPricingInfo.isUnpricedTier ? "warn" : "info"}>
                    {tierPricingInfo.note}
                  </Callout>
                )}

                {serviceTierInvalid && (
                  <Callout tone="warn">
                    自定义服务档位仅允许小写字母、数字、下划线或短横线（1～48 字符）。
                  </Callout>
                )}

                {currencyMismatch && selectedModel && (
                  <Callout tone="warn">
                    所选模型按 <strong>{selectedModel.pricing.currency}</strong> 计价，但当前 Task 预算币种为 <strong>{currency}</strong>。请改选同币种/免费/未定价模型，或前往「模型配置」修改定价币种。
                  </Callout>
                )}
              </>
            )}
          </div>

          <div className="ch-field">
            <span className="ch-field-label">
              <span>单轮时长上限（秒）</span>
              <span className="ch-preset-row">
                {DURATION_PRESETS.map(p => (
                  <button
                    key={p.value}
                    type="button"
                    className={`ch-preset-btn ${maxDuration === p.value ? "active" : ""}`}
                    onClick={() => setMaxDuration(p.value)}
                  >
                    {p.label}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              type="number"
              min={1}
              max={86400}
              step={1}
              value={maxDuration}
              onChange={e => setMaxDuration(Number(e.target.value))}
              required
            />
          </div>

          <div className="ch-field">
            <span className="ch-field-label">
              <span>单轮输出 Token 上限（模型允许 ≤ {maxOutputLimit.toLocaleString()}）</span>
              <span className="ch-preset-row">
                {TOKEN_PRESETS.filter(val => val <= maxOutputLimit).map(val => (
                  <button
                    key={val}
                    type="button"
                    className={`ch-preset-btn ${maxTokens === val ? "active" : ""}`}
                    onClick={() => setMaxTokens(val)}
                  >
                    {val.toLocaleString()}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              type="number"
              min={1}
              max={maxOutputLimit}
              step={1}
              value={maxTokens}
              onChange={e => setMaxTokens(Number(e.target.value))}
              required
            />
          </div>

          <div className="ch-field">
            <span className="ch-field-label">
              <span>单次请求预留上限（{currency}）</span>
              <span className="ch-preset-row">
                {COST_PRESETS.filter(val => val !== "0" || selectedModel?.pricing.basis === "free").map(val => (
                  <button
                    key={val}
                    type="button"
                    className={`ch-preset-btn ${perRequestCost === val ? "active" : ""}`}
                    onClick={() => setPerRequestCost(val)}
                  >
                    {val} {currency}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              value={perRequestCost}
              onChange={e => setPerRequestCost(e.target.value)}
              required
              inputMode="decimal"
              pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
            />
            <span className="ch-field-hint">
              已配置自定义或官方单价的模型会按对应费率计算最坏情况预扣下限；免费模型可填 0；未定价模型按此上限逐笔预扣。
            </span>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">人类补充说明 / 初始指令（可选，≤ 4096 字）</span>
            <textarea
              className="ch-textarea"
              rows={3}
              maxLength={4096}
              placeholder="例如：优先排查接口分页逻辑；若遇到需要确认的架构权衡先汇报说明。"
              value={humanMessage}
              onChange={e => setHumanMessage(e.target.value)}
            />
            <span className="ch-field-hint">仅作为本轮上下文传入，不会突破权限、预算或工具允许范围。</span>
          </label>

          {error && <ErrorNotice code={error} prefix="启动未完成" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={onClose} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !canAdvance || !workItemId || !selectedConfig || !selectedModel || currencyMismatch || serviceTierInvalid}
            disabledReason={
              !selectedConfig || !selectedModel
                ? "请先创建并启用至少一个项目级或全局模型配置"
                : currencyMismatch
                  ? "模型定价币种与 Task 预算币种不匹配"
                  : serviceTierInvalid
                    ? "自定义服务档位标识格式无效"
                    : advanceDisabledReason
            }
          >
            <IconPlay size={12} />
            <span>{submitting ? "正在提交…" : "启动 Agent Run"}</span>
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
