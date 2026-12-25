import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "./agent-contract.generated";
import { codeOf, sessionChanged } from "./api";
import { IconChevronDown, IconPlay, IconSliders } from "./components/Icons";
import { ModalShell } from "./components/ModalShell";
import { ActionButton, Callout, ErrorNotice } from "./components/Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "./components/ServiceTierField";
import { shortenId } from "./lib/format";
import {
  apiProtocolLabel, describeEffectiveTierPricing, effectiveModelDefaults, reasoningEffortLabel, serviceTierLabel,
} from "./lib/modelOptions";
import { statusInfo } from "./lib/status";
import type { ModelConfigCatalogView, ModelConfigView, ReasoningEffort } from "./types";
import type { Hub } from "./useHub";

const TOKEN_PRESETS = [8192, 32768, 64000, 128000];

function parsePositiveInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const num = Number(trimmed);
  return Number.isSafeInteger(num) && num >= 1 ? num : null;
}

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
  const [maxTokensText, setMaxTokensText] = useState("32768");
  const [maxTokensError, setMaxTokensError] = useState("");
  const [humanMessage, setHumanMessage] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [selectionTouched, setSelectionTouched] = useState(false);
  const [tokensTouched, setTokensTouched] = useState(false);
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

  const maxOutputLimit = selectedModel?.max_output_tokens ?? 1000000;

  useEffect(() => {
    if (!selectedModel) return;
    const parsed = parsePositiveInt(maxTokensText);
    if (parsed !== null && parsed > selectedModel.max_output_tokens) {
      setMaxTokensText(String(selectedModel.max_output_tokens));
      setMaxTokensError("");
    }
  }, [selectedModel?.model_id, selectedModel?.max_output_tokens]);

  const parsedMaxTokens = parsePositiveInt(maxTokensText);
  const maxTokensInvalid = parsedMaxTokens === null || parsedMaxTokens > maxOutputLimit;

  const validateMaxTokens = (raw: string): string => {
    const num = parsePositiveInt(raw);
    if (num === null) return "请输入大于 0 的整数";
    if (num > maxOutputLimit) return `不能超过当前模型上限 ${maxOutputLimit.toLocaleString()}`;
    return "";
  };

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

  const pricingSummary = useMemo(() => {
    if (!selectedModel) return "";
    const p = selectedModel.pricing;
    if (p.basis === "free") return "免费 / 本地模型";
    if (p.basis === "unpriced") return "未配置单价（仅记录调用次数）";
    const s = p.short;
    const multTag = tierPricingInfo?.multiplier && tierPricingInfo.multiplier !== "1"
      ? ` · 档位 ×${tierPricingInfo.multiplier}`
      : "";
    return s
      ? `入 ${s.input_rate} / 出 ${s.output_rate} ${p.currency} / 1M Token${multTag}`
      : `${p.currency}`;
  }, [selectedModel, tierPricingInfo?.multiplier]);

  const submitDisabledReason = submitting
    ? "正在提交启动请求"
    : !canAdvance
      ? (advanceDisabledReason ?? "当前状态无法启动新会话")
      : !workItemId
        ? "请先选择目标工作项"
        : !selectedConfig || !selectedModel
          ? "请先创建并启用至少一个项目级或全局模型配置"
          : currencyMismatch
            ? "模型定价币种与任务预算币种不一致"
            : serviceTierInvalid
              ? "高级选项中的自定义服务档位格式无效"
              : maxTokensInvalid
                ? `高级选项中的输出 Token 上限须为 1～${maxOutputLimit.toLocaleString()} 的整数`
                : undefined;

  const isDirty = humanMessage.trim() !== ""
    || reasoningEffort !== ""
    || serviceTier.trim() !== ""
    || tokensTouched
    || selectionTouched;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const tokenValidation = validateMaxTokens(maxTokensText);
    if (tokenValidation) {
      setMaxTokensError(tokenValidation);
      setAdvancedOpen(true);
      return;
    }
    if (serviceTierInvalid) {
      setAdvancedOpen(true);
      return;
    }
    if (submitting || !canAdvance || !workItemId || !selectedConfig || !selectedModel || currencyMismatch || parsedMaxTokens === null) {
      return;
    }
    setError("");
    setSubmitting(true);
    const body: Record<string, unknown> = {
      ...version,
      work_item_id: workItemId,
      max_output_tokens: parsedMaxTokens,
      model_config_id: selectedConfig.config_id,
      model_name: selectedModel.model_id,
    };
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

  const showWorkItemPicker = workItems.length > 1;
  const singleWorkItem = workItems.length === 1 ? workItems[0] : null;
  const advancedSummary = [
    `推理 ${reasoningEffortLabel(effectiveEffort)}`,
    `档位 ${serviceTierLabel(effectiveServiceTier)}`,
    `上限 ${parsedMaxTokens ? parsedMaxTokens.toLocaleString() : "待填"} tok`,
  ].join(" · ");

  return (
    <ModalShell
      title="新建开发会话"
      titleId="ch-launch-session-title"
      size="md"
      asForm
      onSubmit={handleSubmit}
      dirty={isDirty}
      busy={submitting}
      onClose={onClose}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!submitDisabledReason}
            disabledReason={submitDisabledReason}
          >
            <IconPlay size={12} />
            <span>{submitting ? "正在提交…" : "启动会话"}</span>
          </ActionButton>
        </>
      )}
    >
      {!canAdvance && (
        <Callout tone="warn" title="当前无法启动新会话">
          {advanceDisabledReason ?? "当前任务状态不允许推进，请待状态恢复后再试。"}
        </Callout>
      )}

      {showWorkItemPicker && (
        <label className="ch-field">
          <span className="ch-field-label">目标工作项</span>
          <select
            className="ch-select"
            value={workItemId}
            onChange={e => { setWorkItemId(e.target.value); setSelectionTouched(true); }}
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
      )}

      {singleWorkItem && (
        <div className="ch-muted" style={{ fontSize: 12 }}>
          目标工作项：<strong style={{ color: "var(--text-primary)" }}>{singleWorkItem.goal}</strong>
        </div>
      )}

      <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <strong style={{ fontSize: 12 }}>模型选择</strong>
          <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenModels}>
            <IconSliders size={12} />
            <span>管理模型配置</span>
          </button>
        </div>

        {catalogLoading ? (
          <span className="ch-muted">正在加载项目与全局模型目录…</span>
        ) : availableConfigs.length === 0 ? (
          <Callout tone="warn">
            当前没有已启用的模型配置，请点击右上角「管理模型配置」添加并启用模型。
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
                    setSelectionTouched(true);
                  }}
                >
                  {availableConfigs.map(cfg => (
                    <option key={cfg.config_id} value={cfg.config_id}>
                      [{cfg.scope_kind === "project" ? "项目级" : "全局"}] {cfg.display_name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="ch-field">
                <span className="ch-field-label">选用模型</span>
                <select
                  className="ch-select"
                  value={selectedModel?.model_id ?? ""}
                  onChange={e => { setSelectedModelName(e.target.value); setSelectionTouched(true); }}
                >
                  {(selectedConfig?.models ?? []).map(m => (
                    <option key={m.model_id} value={m.model_id}>
                      {m.display_name ? `${m.display_name} (${m.model_id})` : m.model_id}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {selectedModel && (
              <div className="ch-muted" style={{ fontSize: 12 }}>
                {pricingSummary}
              </div>
            )}

            {currencyMismatch && selectedModel && (
              <Callout tone="warn">
                所选模型按 <strong>{selectedModel.pricing.currency}</strong> 计价，但当前任务预算币种为 <strong>{currency}</strong>。请改选同币种/免费模型，或前往「模型配置」调整计价币种。
              </Callout>
            )}
          </>
        )}
      </div>

      <label className="ch-field">
        <span className="ch-field-label">本轮指令（可选，最多 4096 字）</span>
        <textarea
          className="ch-textarea"
          rows={4}
          maxLength={4096}
          placeholder="例如：优先排查接口分页逻辑；若遇到需要确认的架构权衡先汇报说明。"
          value={humanMessage}
          onChange={e => setHumanMessage(e.target.value)}
        />
      </label>

      <details
        className="ch-disclosure"
        open={advancedOpen || serviceTierInvalid || Boolean(maxTokensError)}
        onToggle={e => setAdvancedOpen((e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>
          <span>高级参数（{advancedSummary}）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <div className="ch-form-row">
            <ReasoningEffortSelect
              label="推理强度"
              value={reasoningEffort}
              onChange={setReasoningEffort}
              emptyLabel={`跟随默认（${reasoningEffortLabel(modelDefaults.reasoningEffort)}）`}
            />
            <ServiceTierSelect
              label="服务档位"
              value={serviceTier}
              onChange={setServiceTier}
              apiProtocol={selectedConfig?.api_protocol}
              emptyLabel={`跟随默认（${serviceTierLabel(modelDefaults.serviceTier)}）`}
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
                    className={`ch-preset-btn ${parsedMaxTokens === val ? "active" : ""}`}
                    onClick={() => {
                      setMaxTokensText(String(val));
                      setMaxTokensError("");
                      setTokensTouched(true);
                    }}
                  >
                    {val.toLocaleString()}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              type="text"
              inputMode="numeric"
              placeholder="例如 32768"
              value={maxTokensText}
              onChange={e => {
                setMaxTokensText(e.target.value);
                setTokensTouched(true);
                if (maxTokensError) setMaxTokensError(validateMaxTokens(e.target.value));
              }}
              onBlur={() => setMaxTokensError(validateMaxTokens(maxTokensText))}
            />
            {maxTokensError && (
              <span style={{ color: "var(--danger-fg)", fontSize: 12 }}>{maxTokensError}</span>
            )}
          </div>

          {selectedConfig && selectedModel && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <span className="ch-code-tag">{apiProtocolLabel(selectedConfig.api_protocol)}</span>
                <span className="ch-code-tag">配置 {selectedConfig.config_id} r{selectedConfig.revision}</span>
                <span className="ch-code-tag">模型上限 {selectedModel.max_output_tokens.toLocaleString()} tok</span>
              </div>
              <span className="ch-muted ch-mono" style={{ wordBreak: "break-all" }}>
                Endpoint：{selectedConfig.base_url}
              </span>
            </div>
          )}

          {selectedConfig && selectedConfig.api_protocol !== "openai_responses" && effectiveServiceTier === "ultrafast" && (
            <Callout tone="warn">
              当前配置使用 {apiProtocolLabel(selectedConfig.api_protocol)}，而 <strong>ultrafast</strong> 档位通常仅 OpenAI Responses API 支持，请确认目标端点兼容性。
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
        </div>
      </details>

      {error && <ErrorNotice code={error} prefix="启动未完成" />}
    </ModalShell>
  );
}
