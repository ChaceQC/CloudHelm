import { useEffect, useMemo, useRef, useState } from "react";
import {
  apiProtocolShortLabel,
  REASONING_EFFORT_OPTIONS,
  SERVICE_TIER_OPTIONS,
} from "../../lib/modelOptions";
import type {
  AgentSessionMetrics,
  ModelConfigCatalogView,
  ModelConfigView,
  ReasoningEffort,
  SessionModelOverride,
  TaskAgentPolicySummary,
} from "../../types";
import { IconChevronDown, IconSliders } from "../Icons";
import {
  formatCacheHitRate,
  formatContextAndTps,
  formatDurationMs,
  formatTokenCount,
} from "./sessionFormatters";
import type { ActiveRequestMeta } from "./sessionStreamReducer";

export interface ComposerModelPopoverProps {
  modelCatalog?: ModelConfigCatalogView | null;
  sessionPolicy?: TaskAgentPolicySummary | null;
  currentRequest?: ActiveRequestMeta | null;
  override: SessionModelOverride | null;
  onChangeOverride: (next: SessionModelOverride | null) => void;
  metrics?: AgentSessionMetrics | null;
  disabled?: boolean;
}

interface FlatModelChoice {
  key: string;
  configId: string;
  modelName: string;
  label: string;
  protocol: ModelConfigView["api_protocol"];
  scopeLabel: string;
}

export function ComposerModelPopover({
  modelCatalog,
  sessionPolicy,
  currentRequest,
  override,
  onChangeOverride,
  metrics,
  disabled = false,
}: ComposerModelPopoverProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [metricsOpen, setMetricsOpen] = useState(false);
  const menuAnchorRef = useRef<HTMLDivElement | null>(null);
  const triggerBtnRef = useRef<HTMLButtonElement | null>(null);

  const choices = useMemo<FlatModelChoice[]>(() => {
    if (!modelCatalog) return [];
    const list: FlatModelChoice[] = [];
    const appendPool = (configs: readonly ModelConfigView[], scopeLabel: string) => {
      for (const cfg of configs) {
        if (!cfg.enabled) continue;
        const models = cfg.models.length > 0
          ? cfg.models.map(m => ({ id: m.model_id, display: m.display_name || m.model_id }))
          : [{ id: cfg.default_model_name, display: cfg.default_model_name }];
        for (const m of models) {
          list.push({
            key: `${cfg.config_id}::${m.id}`,
            configId: cfg.config_id,
            modelName: m.id,
            label: `${m.display}（${cfg.display_name} · ${apiProtocolShortLabel(cfg.api_protocol)}）`,
            protocol: cfg.api_protocol,
            scopeLabel,
          });
        }
      }
    };
    appendPool(modelCatalog.project_configs, "项目");
    appendPool(modelCatalog.global_configs, "全局");
    return list;
  }, [modelCatalog]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (menuAnchorRef.current && !menuAnchorRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setMenuOpen(false);
        triggerBtnRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [menuOpen]);

  const baseConfigId = sessionPolicy?.model_config_id ?? modelCatalog?.effective_default?.config_id ?? null;
  const baseModelName = currentRequest?.modelName
    ?? sessionPolicy?.model_name
    ?? modelCatalog?.effective_default?.model_name
    ?? "默认模型";
  const baseEffort = currentRequest?.reasoningEffort ?? sessionPolicy?.reasoning_effort ?? null;
  const baseTier = currentRequest?.serviceTier ?? sessionPolicy?.service_tier ?? null;

  const activeConfigId = override?.model_config_id ?? baseConfigId;
  const activeModelName = override?.model_name ?? baseModelName;
  const activeEffort = override?.reasoning_effort ?? baseEffort;
  const activeTier = override?.service_tier ?? baseTier;

  const activeChoice = choices.find(c => c.configId === activeConfigId && c.modelName === activeModelName)
    ?? choices.find(c => c.configId === activeConfigId)
    ?? null;
  const activeProtocol = activeChoice?.protocol ?? currentRequest?.apiProtocol ?? sessionPolicy?.api_protocol ?? null;

  const emitPatch = (patch: Partial<SessionModelOverride>) => {
    const next: SessionModelOverride = {
      model_config_id: override?.model_config_id ?? null,
      model_name: override?.model_name ?? null,
      reasoning_effort: override?.reasoning_effort ?? null,
      service_tier: override?.service_tier ?? null,
      max_output_tokens: override?.max_output_tokens ?? null,
      ...patch,
    };
    const isCleared =
      next.model_config_id === null
      && next.model_name === null
      && next.reasoning_effort === null
      && next.service_tier === null
      && next.max_output_tokens === null;
    onChangeOverride(isCleared ? null : next);
  };

  const formattedMetrics = useMemo(() => formatContextAndTps(metrics), [metrics]);
  const hasDetailedMetrics = Boolean(
    metrics
    && (
      metrics.input_tokens != null
      || metrics.output_tokens != null
      || metrics.cached_input_tokens != null
      || metrics.ttft_ms != null
      || metrics.generation_ms != null
      || metrics.context_tokens != null
    ),
  );

  const chipTitle = activeEffort ? `${activeModelName} · ${activeEffort}` : activeModelName;
  const selectedKey = activeConfigId && activeModelName ? `${activeConfigId}::${activeModelName}` : "";

  return (
    <div className="ch-composer-bar-left">
      <div ref={menuAnchorRef} className="ch-popover-anchor">
        <button
          ref={triggerBtnRef}
          type="button"
          className={`ch-composer-chip${override ? " is-modified" : ""}`}
          disabled={disabled}
          aria-expanded={menuOpen}
          aria-haspopup="dialog"
          title="切选后续请求的模型与推理参数"
          onClick={() => setMenuOpen(v => !v)}
        >
          <IconSliders size={14} />
          <span className="ch-truncate" style={{ maxWidth: 180 }}>{chipTitle}</span>
          <IconChevronDown size={14} />
        </button>

        {menuOpen && (
          <div className="ch-conv-popover" role="dialog" aria-label="模型与推理参数覆盖">
            <div className="ch-row-between">
              <strong style={{ fontSize: "var(--text-xs)" }}>后续消息模型参数</strong>
              {override && (
                <button
                  type="button"
                  className="ch-btn ch-btn-xs ch-btn-ghost"
                  onClick={() => onChangeOverride(null)}
                >
                  恢复默认
                </button>
              )}
            </div>

            {choices.length > 0 && (
              <label className="ch-field">
                <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>模型</span>
                <select
                  className="ch-select ch-select-sm"
                  value={selectedKey}
                  onChange={e => {
                    const val = e.target.value;
                    if (!val) {
                      emitPatch({ model_config_id: null, model_name: null });
                      return;
                    }
                    const found = choices.find(c => c.key === val);
                    if (found) {
                      emitPatch({
                        model_config_id: found.configId,
                        model_name: found.modelName,
                      });
                    }
                  }}
                >
                  <option value="">沿用会话默认（{baseModelName}）</option>
                  {choices.map(item => (
                    <option key={item.key} value={item.key}>
                      [{item.scopeLabel}] {item.label}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <label className="ch-field">
              <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>推理强度</span>
              <select
                className="ch-select ch-select-sm"
                value={override?.reasoning_effort ?? ""}
                onChange={e => {
                  const val = e.target.value as ReasoningEffort | "";
                  emitPatch({ reasoning_effort: val || null });
                }}
              >
                <option value="">沿用默认{baseEffort ? `（${baseEffort}）` : ""}</option>
                {REASONING_EFFORT_OPTIONS.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </label>

            <label className="ch-field">
              <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>服务档位</span>
              <select
                className="ch-select ch-select-sm"
                value={override?.service_tier ?? ""}
                onChange={e => {
                  const val = e.target.value;
                  emitPatch({ service_tier: val || null });
                }}
              >
                <option value="">沿用默认{baseTier ? `（${baseTier}）` : ""}</option>
                {SERVICE_TIER_OPTIONS.filter(
                  opt => !opt.responsesOnly || activeProtocol === "openai_responses",
                ).map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </label>

            <span className="ch-field-hint">
              仅在修改后随下次消息发送覆盖参数，无需新建会话。
            </span>
          </div>
        )}
      </div>

      <div
        className="ch-popover-anchor"
        onMouseEnter={() => { if (hasDetailedMetrics) setMetricsOpen(true); }}
        onMouseLeave={() => setMetricsOpen(false)}
      >
        <button
          type="button"
          className={`ch-metric-trigger${formattedMetrics.tone !== "normal" ? ` ${formattedMetrics.tone}` : ""}`}
          aria-label={`上下文与速度：${formattedMetrics.compact}`}
          onFocus={() => { if (hasDetailedMetrics) setMetricsOpen(true); }}
          onBlur={() => setMetricsOpen(false)}
        >
          <span>{formattedMetrics.compact}</span>
        </button>

        {metricsOpen && hasDetailedMetrics && (
          <div className="ch-conv-popover" role="tooltip" style={{ minWidth: 250 }}>
            <strong style={{ fontSize: "var(--text-xs)" }}>本轮上下文与生成指标</strong>
            {formattedMetrics.ratioPercent !== null && (
              <div
                role="progressbar"
                aria-label="上下文占用比例"
                aria-valuenow={formattedMetrics.ratioPercent}
                aria-valuemin={0}
                aria-valuemax={100}
                style={{
                  height: 6,
                  borderRadius: "var(--radius-full)",
                  background: "var(--border-subtle)",
                  overflow: "hidden",
                }}
              >
                <div
                  style={{
                    height: "100%",
                    width: `${Math.min(100, formattedMetrics.ratioPercent)}%`,
                    background: formattedMetrics.tone === "danger"
                      ? "var(--danger-dot)"
                      : formattedMetrics.tone === "warn"
                        ? "var(--warn-dot)"
                        : "var(--accent)",
                  }}
                />
              </div>
            )}
            <div className="ch-metric-grid">
              <div className="ch-metric-cell">
                <span className="ch-metric-label">输入 Token</span>
                <span className="ch-metric-value">{formatTokenCount(metrics?.input_tokens)}</span>
              </div>
              <div className="ch-metric-cell">
                <span className="ch-metric-label">缓存命中 / 命中率</span>
                <span className="ch-metric-value">
                  {formatTokenCount(metrics?.cached_input_tokens)} · {formatCacheHitRate(metrics)}
                </span>
              </div>
              <div className="ch-metric-cell">
                <span className="ch-metric-label">输出 Token</span>
                <span className="ch-metric-value">{formatTokenCount(metrics?.output_tokens)}</span>
              </div>
              <div className="ch-metric-cell">
                <span className="ch-metric-label">首字耗时 (TTFT)</span>
                <span className="ch-metric-value">{formatDurationMs(metrics?.ttft_ms)}</span>
              </div>
              <div className="ch-metric-cell">
                <span className="ch-metric-label">生成耗时</span>
                <span className="ch-metric-value">{formatDurationMs(metrics?.generation_ms)}</span>
              </div>
              <div className="ch-metric-cell">
                <span className="ch-metric-label">生成速率</span>
                <span className="ch-metric-value">
                  {metrics?.output_tps != null ? `${metrics.output_tps.toFixed(1)} tok/s` : "—"}
                </span>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
