import type {
  ApiProtocol, BudgetCurrency, CustomModelSpec, MissingCachePolicy, PricingBasis, ReasoningEffort,
  ResponseModelMatch,
} from "../types";
import { IconClose } from "./Icons";
import { ReasoningEffortSelect, ServiceTierSelect } from "./ServiceTierField";

const TIER_RE = /^[a-z0-9_-]{1,48}$/;
const MULT_RE = /^(0|[1-9][0-9]{0,6})(\.[0-9]{1,8})?$/;

export interface ModelDraft {
  key: string;
  model_id: string;
  display_name: string;
  context_window_tokens: number;
  max_output_tokens: number;
  response_model_match: ResponseModelMatch;
  default_reasoning_effort: "" | ReasoningEffort;
  default_service_tier: string;
  pricing_basis: PricingBasis;
  currency: BudgetCurrency;
  token_unit: number;
  input_rate: string;
  output_rate: string;
  cached_input_rate: string;
  cache_write_rate: string;
  enable_long_context: boolean;
  long_context_threshold_tokens: number;
  long_input_rate: string;
  long_output_rate: string;
  long_cached_input_rate: string;
  long_cache_write_rate: string;
  missing_cache_policy: MissingCachePolicy;
  service_tier_multipliers_text: string;
}

export function formatTierMultipliers(multipliers?: Record<string, string>): string {
  if (!multipliers) return "";
  return Object.entries(multipliers).map(([k, v]) => `${k}=${v}`).join(", ");
}

export function parseTierMultipliers(
  text: string,
): { ok: true; value: Record<string, string> } | { ok: false; error: string } {
  const result: Record<string, string> = {};
  const trimmed = text.trim();
  if (!trimmed) return { ok: true, value: result };
  for (const part of trimmed.split(/[,\n;]+/)) {
    const entry = part.trim();
    if (!entry) continue;
    const eq = entry.indexOf("=");
    if (eq <= 0 || eq === entry.length - 1) {
      return { ok: false, error: `档位倍率项「${entry}」格式无效，请使用 档位=倍率（如 ultrafast=3）` };
    }
    const rawTier = entry.slice(0, eq).trim().toLowerCase();
    const tier = rawTier === "default" ? "standard" : rawTier;
    const mult = entry.slice(eq + 1).trim();
    if (!TIER_RE.test(tier) || tier === "auto") {
      return { ok: false, error: `档位名称「${rawTier}」无效（不支持 auto，仅允许小写字母/数字/_/-）` };
    }
    if (!MULT_RE.test(mult) || Number(mult) <= 0) {
      return { ok: false, error: `档位「${tier}」的倍率「${mult}」必须是大于 0 的数字` };
    }
    result[tier] = mult;
  }
  return { ok: true, value: result };
}

export function createEmptyModelDraft(key: string): ModelDraft {
  return {
    key,
    model_id: "",
    display_name: "",
    context_window_tokens: 128000,
    max_output_tokens: 16384,
    response_model_match: "prefix",
    default_reasoning_effort: "",
    default_service_tier: "",
    pricing_basis: "custom",
    currency: "USD",
    token_unit: 1000000,
    input_rate: "1.0",
    output_rate: "4.0",
    cached_input_rate: "",
    cache_write_rate: "",
    enable_long_context: false,
    long_context_threshold_tokens: 272000,
    long_input_rate: "",
    long_output_rate: "",
    long_cached_input_rate: "",
    long_cache_write_rate: "",
    missing_cache_policy: "flat_input_rate",
    service_tier_multipliers_text: "",
  };
}

export function specToDraft(spec: CustomModelSpec, key: string): ModelDraft {
  const p = spec.pricing;
  return {
    key,
    model_id: spec.model_id,
    display_name: spec.display_name ?? "",
    context_window_tokens: spec.context_window_tokens,
    max_output_tokens: spec.max_output_tokens,
    response_model_match: spec.response_model_match,
    default_reasoning_effort: spec.default_reasoning_effort ?? "",
    default_service_tier: spec.default_service_tier ?? "",
    pricing_basis: p.basis,
    currency: p.currency,
    token_unit: p.token_unit,
    input_rate: p.short?.input_rate ?? "0",
    output_rate: p.short?.output_rate ?? "0",
    cached_input_rate: p.short?.cached_input_rate ?? "",
    cache_write_rate: p.short?.cache_write_rate ?? "",
    enable_long_context: Boolean(p.long && p.long_context_threshold_tokens),
    long_context_threshold_tokens: p.long_context_threshold_tokens ?? 272000,
    long_input_rate: p.long?.input_rate ?? "",
    long_output_rate: p.long?.output_rate ?? "",
    long_cached_input_rate: p.long?.cached_input_rate ?? "",
    long_cache_write_rate: p.long?.cache_write_rate ?? "",
    missing_cache_policy: p.missing_cache_policy,
    service_tier_multipliers_text: formatTierMultipliers(p.service_tier_multipliers),
  };
}

export function draftToSpec(draft: ModelDraft): CustomModelSpec {
  const priced = draft.pricing_basis === "custom" || draft.pricing_basis === "official_snapshot";
  const parsedMultipliers = priced ? parseTierMultipliers(draft.service_tier_multipliers_text) : { ok: true as const, value: {} };
  return {
    model_id: draft.model_id.trim(),
    display_name: draft.display_name.trim() || null,
    context_window_tokens: Number(draft.context_window_tokens),
    max_output_tokens: Number(draft.max_output_tokens),
    response_model_match: draft.response_model_match,
    default_reasoning_effort: draft.default_reasoning_effort || null,
    default_service_tier: draft.default_service_tier.trim().toLowerCase() || null,
    pricing: {
      basis: draft.pricing_basis,
      currency: draft.currency,
      token_unit: Number(draft.token_unit) || 1000000,
      short: priced ? {
        input_rate: draft.input_rate.trim(),
        output_rate: draft.output_rate.trim(),
        cached_input_rate: draft.cached_input_rate.trim() || null,
        cache_write_rate: draft.cache_write_rate.trim() || null,
      } : null,
      long_context_threshold_tokens: priced && draft.enable_long_context
        ? Number(draft.long_context_threshold_tokens)
        : null,
      long: priced && draft.enable_long_context ? {
        input_rate: draft.long_input_rate.trim(),
        output_rate: draft.long_output_rate.trim(),
        cached_input_rate: draft.long_cached_input_rate.trim() || null,
        cache_write_rate: draft.long_cache_write_rate.trim() || null,
      } : null,
      missing_cache_policy: draft.missing_cache_policy,
      service_tier_multipliers: parsedMultipliers.ok ? parsedMultipliers.value : {},
    },
  };
}

const TIER_MULT_PRESETS = [
  { label: "+ standard=1", pair: "standard=1" },
  { label: "+ flex=0.5", pair: "flex=0.5" },
  { label: "+ priority=2", pair: "priority=2" },
  { label: "+ ultrafast=3", pair: "ultrafast=3" },
];

export function ModelItemEditor({
  draft,
  index,
  apiProtocol,
  isDefault,
  canRemove,
  onChange,
  onSetDefault,
  onRemove,
}: {
  draft: ModelDraft;
  index: number;
  apiProtocol?: ApiProtocol;
  isDefault: boolean;
  canRemove: boolean;
  onChange: (next: ModelDraft) => void;
  onSetDefault: () => void;
  onRemove: () => void;
}) {
  const update = (patch: Partial<ModelDraft>) => onChange({ ...draft, ...patch });
  const priced = draft.pricing_basis === "custom" || draft.pricing_basis === "official_snapshot";

  const appendTierPreset = (pair: string) => {
    const [tier] = pair.split("=");
    const current = draft.service_tier_multipliers_text.trim();
    const parts = current ? current.split(/[,\n;]+/).map(s => s.trim()).filter(Boolean) : [];
    const filtered = parts.filter(item => item.split("=")[0]?.trim().toLowerCase() !== tier);
    update({ service_tier_multipliers_text: [...filtered, pair].join(", ") });
  };

  const advancedHints: string[] = [
    `上下文 ${Math.round(draft.context_window_tokens / 1000)}k / 输出 ${Math.round(draft.max_output_tokens / 1000)}k`,
  ];
  if (priced && (draft.cached_input_rate.trim() || draft.cache_write_rate.trim())) advancedHints.push("已设缓存价");
  if (priced && draft.enable_long_context) advancedHints.push("长上下文阶梯");
  if (priced && draft.service_tier_multipliers_text.trim()) advancedHints.push("档位倍率");
  if (draft.default_reasoning_effort) advancedHints.push(`推理 ${draft.default_reasoning_effort}`);
  if (draft.default_service_tier.trim()) advancedHints.push(`档位 ${draft.default_service_tier.trim()}`);
  if (draft.response_model_match !== "prefix") advancedHints.push(`匹配 ${draft.response_model_match}`);

  return (
    <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <strong style={{ fontSize: 12 }}>模型 #{index + 1}</strong>
          <button
            type="button"
            className={`ch-preset-btn ${isDefault ? "active" : ""}`}
            onClick={onSetDefault}
          >
            {isDefault ? "默认模型" : "设为该配置默认"}
          </button>
        </div>
        {canRemove && (
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-sm"
            onClick={onRemove}
            aria-label={`移除模型 #${index + 1}`}
          >
            <IconClose size={12} />
            <span>移除</span>
          </button>
        )}
      </div>

      <div className="ch-form-row-3">
        <label className="ch-field">
          <span className="ch-field-label">模型 ID（发送给接口的名称）</span>
          <input
            className="ch-input ch-input-mono"
            value={draft.model_id}
            onChange={e => update({ model_id: e.target.value })}
            required
            placeholder="例如 deepseek-chat / claude-sonnet-4-6"
            pattern="[A-Za-z0-9][A-Za-z0-9._:/-]*"
          />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">定价方式</span>
          <select
            className="ch-select"
            value={draft.pricing_basis}
            onChange={e => update({ pricing_basis: e.target.value as PricingBasis })}
          >
            <option value="custom">自定义单价（每百万 Token）</option>
            <option value="free">免费 / 本地自部署（费用为 0）</option>
            <option value="unpriced">不配置价格（费用待核对）</option>
            <option value="official_snapshot">官方价格表</option>
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">计价币种</span>
          <select
            className="ch-select"
            value={draft.currency}
            onChange={e => update({ currency: e.target.value as BudgetCurrency })}
            disabled={!priced}
          >
            <option value="USD">USD（美元）</option>
            <option value="CNY">CNY（人民币）</option>
          </select>
        </label>
      </div>

      {priced && (
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">输入单价（{draft.currency} / 1M tok）</span>
            <input
              className="ch-input ch-input-mono"
              value={draft.input_rate}
              onChange={e => update({ input_rate: e.target.value })}
              required
              inputMode="decimal"
              pattern="(0|[1-9][0-9]{0,12})(\.[0-9]{1,8})?"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">输出单价（{draft.currency} / 1M tok）</span>
            <input
              className="ch-input ch-input-mono"
              value={draft.output_rate}
              onChange={e => update({ output_rate: e.target.value })}
              required
              inputMode="decimal"
              pattern="(0|[1-9][0-9]{0,12})(\.[0-9]{1,8})?"
            />
          </label>
        </div>
      )}

      <details className="ch-disclosure">
        <summary>
          <span>高级计费与兼容参数（{advancedHints.join(" · ")}）</span>
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <div className="ch-form-row-3">
            <label className="ch-field">
              <span className="ch-field-label">显示名称（可选）</span>
              <input
                className="ch-input"
                value={draft.display_name}
                onChange={e => update({ display_name: e.target.value })}
                placeholder="留空则展示模型 ID"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">上下文窗口（Token）</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={1024}
                max={100000000}
                value={draft.context_window_tokens}
                onChange={e => update({ context_window_tokens: Number(e.target.value) })}
                required
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">最大输出上限（Token）</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={1}
                max={1000000}
                value={draft.max_output_tokens}
                onChange={e => update({ max_output_tokens: Number(e.target.value) })}
                required
              />
            </label>
          </div>

          <div className="ch-form-row">
            <ReasoningEffortSelect
              label="单模型默认推理强度（可选，覆盖配置级）"
              value={draft.default_reasoning_effort}
              onChange={next => update({ default_reasoning_effort: next })}
              emptyLabel="继承配置级设置"
            />
            <ServiceTierSelect
              label="单模型默认服务档位（可选，覆盖配置级）"
              value={draft.default_service_tier}
              onChange={next => update({ default_service_tier: next })}
              apiProtocol={apiProtocol}
              emptyLabel="继承配置级设置"
            />
          </div>

          {priced ? (
            <>
              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">缓存命中输入单价（可选）</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={draft.cached_input_rate}
                    onChange={e => update({ cached_input_rate: e.target.value })}
                    placeholder="留空则不单独折算缓存读"
                    inputMode="decimal"
                  />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">缓存写入单价（可选）</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={draft.cache_write_rate}
                    onChange={e => update({ cache_write_rate: e.target.value })}
                    placeholder="留空则按普通输入费率"
                    inputMode="decimal"
                  />
                </label>
              </div>

              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">响应模型名匹配策略</span>
                  <select
                    className="ch-select"
                    value={draft.response_model_match}
                    onChange={e => update({ response_model_match: e.target.value as ResponseModelMatch })}
                  >
                    <option value="prefix">前缀/后缀兼容（推荐，适配带日期后缀）</option>
                    <option value="exact">严格一致</option>
                    <option value="any">不限制（适配聚合中转路由）</option>
                  </select>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">缺少缓存分项时的计费策略</span>
                  <select
                    className="ch-select"
                    value={draft.missing_cache_policy}
                    onChange={e => update({ missing_cache_policy: e.target.value as MissingCachePolicy })}
                  >
                    <option value="flat_input_rate">按普通输入单价计费（推荐，适配兼容接口）</option>
                    <option value="strict">严格模式（缺缓存分项时标记为待核对）</option>
                  </select>
                </label>
              </div>

              <label className="ch-field">
                <span className="ch-field-label">
                  <span>各服务档位费率倍率（可选，留空表示全档位 1×）</span>
                  <span className="ch-preset-row">
                    {TIER_MULT_PRESETS.map(p => (
                      <button
                        key={p.pair}
                        type="button"
                        className="ch-preset-btn"
                        onClick={() => appendTierPreset(p.pair)}
                      >
                        {p.label}
                      </button>
                    ))}
                  </span>
                </span>
                <input
                  className="ch-input ch-input-mono"
                  value={draft.service_tier_multipliers_text}
                  onChange={e => update({ service_tier_multipliers_text: e.target.value })}
                  placeholder="例如 standard=1, flex=0.5, priority=2, ultrafast=3"
                />
              </label>

              <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
                <input
                  type="checkbox"
                  checked={draft.enable_long_context}
                  onChange={e => update({ enable_long_context: e.target.checked })}
                />
                <span>启用长上下文阶梯定价</span>
              </label>

              {draft.enable_long_context && (
                <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingLeft: 12, borderLeft: "2px solid var(--border-subtle)" }}>
                  <label className="ch-field">
                    <span className="ch-field-label">长上下文阈值（超过该输入 Token 触发长档位）</span>
                    <input
                      className="ch-input ch-input-mono"
                      type="number"
                      min={1}
                      value={draft.long_context_threshold_tokens}
                      onChange={e => update({ long_context_threshold_tokens: Number(e.target.value) })}
                      required
                    />
                  </label>
                  <div className="ch-form-row">
                    <label className="ch-field">
                      <span className="ch-field-label">长上下文输入单价</span>
                      <input
                        className="ch-input ch-input-mono"
                        value={draft.long_input_rate}
                        onChange={e => update({ long_input_rate: e.target.value })}
                        required
                        inputMode="decimal"
                      />
                    </label>
                    <label className="ch-field">
                      <span className="ch-field-label">长上下文输出单价</span>
                      <input
                        className="ch-input ch-input-mono"
                        value={draft.long_output_rate}
                        onChange={e => update({ long_output_rate: e.target.value })}
                        required
                        inputMode="decimal"
                      />
                    </label>
                  </div>
                  <div className="ch-form-row">
                    <label className="ch-field">
                      <span className="ch-field-label">长上下文缓存读单价（可选）</span>
                      <input
                        className="ch-input ch-input-mono"
                        value={draft.long_cached_input_rate}
                        onChange={e => update({ long_cached_input_rate: e.target.value })}
                        inputMode="decimal"
                      />
                    </label>
                    <label className="ch-field">
                      <span className="ch-field-label">长上下文缓存写单价（可选）</span>
                      <input
                        className="ch-input ch-input-mono"
                        value={draft.long_cache_write_rate}
                        onChange={e => update({ long_cache_write_rate: e.target.value })}
                        inputMode="decimal"
                      />
                    </label>
                  </div>
                </div>
              )}
            </>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">响应模型名匹配策略</span>
              <select
                className="ch-select"
                value={draft.response_model_match}
                onChange={e => update({ response_model_match: e.target.value as ResponseModelMatch })}
              >
                <option value="prefix">前缀/后缀兼容（推荐，适配带日期后缀）</option>
                <option value="exact">严格一致</option>
                <option value="any">不限制（适配聚合中转路由）</option>
              </select>
            </label>
          )}
        </div>
      </details>
    </div>
  );
}
