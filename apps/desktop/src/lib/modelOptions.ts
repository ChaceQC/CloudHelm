import type { CustomModelPricing, CustomModelSpec, ModelConfigView, ReasoningEffort } from "../types";

export const REASONING_EFFORT_OPTIONS: ReadonlyArray<{
  value: ReasoningEffort;
  label: string;
  shortLabel: string;
}> = [
  { value: "none", label: "none（关闭推理）", shortLabel: "关闭 (none)" },
  { value: "minimal", label: "minimal（极简推理）", shortLabel: "极简 (minimal)" },
  { value: "low", label: "low（快速低耗）", shortLabel: "低 (low)" },
  { value: "medium", label: "medium（均衡）", shortLabel: "中 (medium)" },
  { value: "high", label: "high（深度推理）", shortLabel: "高 (high)" },
  { value: "xhigh", label: "xhigh（超高推理）", shortLabel: "超高 (xhigh)" },
  { value: "max", label: "max（最高推理）", shortLabel: "最高 (max)" },
];

export const SERVICE_TIER_OPTIONS: ReadonlyArray<{
  value: string;
  label: string;
  shortLabel: string;
  responsesOnly?: boolean;
}> = [
  { value: "auto", label: "auto（自动路由）", shortLabel: "auto" },
  { value: "default", label: "default（标准 · 对应定价 standard）", shortLabel: "default (标准)" },
  { value: "flex", label: "flex（弹性低价）", shortLabel: "flex (弹性)" },
  { value: "priority", label: "priority（优先加速）", shortLabel: "priority (优先)" },
  { value: "fast", label: "fast（快速）", shortLabel: "fast (快速)" },
  { value: "ultrafast", label: "ultrafast（极速 · 仅 Responses API）", shortLabel: "ultrafast (极速)", responsesOnly: true },
  { value: "scale", label: "scale（规模档位）", shortLabel: "scale" },
];

export const KNOWN_SERVICE_TIER_VALUES = new Set(SERVICE_TIER_OPTIONS.map(item => item.value));

export function apiProtocolLabel(protocol?: string | null): string {
  if (protocol === "anthropic_messages") return "Anthropic Messages API";
  if (protocol === "openai_responses") return "Responses API";
  if (protocol === "openai_chat_completions") return "Chat Completions 兼容";
  return protocol ?? "未知协议";
}

export function apiProtocolShortLabel(protocol?: string | null): string {
  if (protocol === "anthropic_messages") return "Anthropic";
  if (protocol === "openai_responses") return "Responses";
  if (protocol === "openai_chat_completions") return "Chat";
  return protocol ?? "未知";
}

export function apiProtocolStreamLabel(protocol?: string | null): string {
  if (protocol === "anthropic_messages") return "Anthropic SSE";
  if (protocol === "openai_responses") return "Responses SSE";
  if (protocol === "openai_chat_completions") return "Chat SSE";
  return protocol ? `${protocol} SSE` : "SSE";
}

export function reasoningEffortLabel(value?: string | null): string {
  if (!value) return "模型默认";
  return REASONING_EFFORT_OPTIONS.find(item => item.value === value)?.shortLabel ?? value;
}

export function serviceTierLabel(value?: string | null): string {
  if (!value) return "不指定";
  return SERVICE_TIER_OPTIONS.find(item => item.value === value)?.shortLabel ?? value;
}

export function normalizePricingTier(value?: string | null): string | null {
  if (!value) return null;
  const trimmed = value.trim().toLowerCase();
  if (!trimmed) return null;
  return trimmed === "default" ? "standard" : trimmed;
}

export function effectiveModelDefaults(
  config: ModelConfigView | null,
  model: CustomModelSpec | null,
): { reasoningEffort: ReasoningEffort | null; serviceTier: string | null } {
  const reasoningEffort = model?.default_reasoning_effort ?? config?.request_options.reasoning_effort ?? null;
  const serviceTier = model?.default_service_tier ?? config?.request_options.service_tier ?? null;
  return { reasoningEffort, serviceTier };
}

export function describeEffectiveTierPricing(
  pricing: CustomModelPricing,
  requestedTier: string | null,
): { multiplier: string | null; isUnpricedTier: boolean; note: string | null } {
  if (pricing.basis === "free" || pricing.basis === "unpriced") {
    return { multiplier: null, isUnpricedTier: false, note: null };
  }
  const multipliers = pricing.service_tier_multipliers;
  const entries = Object.entries(multipliers);
  if (entries.length === 0) {
    return { multiplier: "1", isUnpricedTier: false, note: null };
  }
  const req = normalizePricingTier(requestedTier);
  if (req === null) {
    if (multipliers.standard) {
      return { multiplier: multipliers.standard, isUnpricedTier: false, note: null };
    }
    return {
      multiplier: null,
      isUnpricedTier: true,
      note: "该模型启用了分档位倍率但未定义 standard 档位，未指定服务档位时费用将标记为待核对。",
    };
  }
  if (req === "auto") {
    const maxVal = Math.max(...entries.map(([, v]) => Number(v) || 1));
    return {
      multiplier: String(maxVal),
      isUnpricedTier: false,
      note: `auto 档位实际计费将按上游响应返回的档位核算（最高档位倍率 ×${maxVal}）。`,
    };
  }
  if (multipliers[req]) {
    return {
      multiplier: multipliers[req],
      isUnpricedTier: false,
      note: multipliers[req] !== "1" ? `当前档位 ${requestedTier} 适用 ×${multipliers[req]} 费率倍率。` : null,
    };
  }
  return {
    multiplier: null,
    isUnpricedTier: true,
    note: `所选服务档位「${requestedTier}」未在定价倍率表中配置，费用将标记为待核对。`,
  };
}
