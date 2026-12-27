import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId } from "../../lib/format";
import { effectiveModelDefaults, reasoningEffortLabel, serviceTierLabel } from "../../lib/modelOptions";
import { ROLE_LABELS, statusInfo } from "../../lib/status";
import type { ModelConfigView, ReasoningEffort } from "../../types";
import { IconChevronDown } from "../Icons";
import { Callout } from "../Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "../ServiceTierField";

export function ResumableSpecialistSelect({
  role,
  sessions,
  selectedSessionId,
  onSelectSession,
}: {
  role: "reviewer" | "verifier";
  sessions: AgentSummary["sessions"];
  selectedSessionId: string;
  onSelectSession: (next: string) => void;
}) {
  if (sessions.length === 0) return null;
  return (
    <label className="ch-field">
      <span className="ch-field-label">会话启动方式（支持继续已有{ROLE_LABELS[role]}会话）</span>
      <select className="ch-select" value={selectedSessionId} onChange={e => onSelectSession(e.target.value)}>
        <option value="">新建{ROLE_LABELS[role]}会话</option>
        {sessions.map(s => (
          <option key={s.session_id} value={s.session_id}>
            继续 {shortenId(s.session_id, 10, 4)}（{statusInfo(s.state).label} · {s.policy?.model_name ?? ""}）
          </option>
        ))}
      </select>
    </label>
  );
}

export function SpecialistModelConfigPickers({
  availableConfigs,
  selectedConfig,
  selectedModel,
  onSelectConfig,
  onSelectModel,
}: {
  availableConfigs: ModelConfigView[];
  selectedConfig: ModelConfigView | null;
  selectedModel: ModelConfigView["models"][number] | null;
  onSelectConfig: (configId: string, defaultModelName?: string) => void;
  onSelectModel: (modelId: string) => void;
}) {
  return (
    <>
      <label className="ch-field">
        <span className="ch-field-label">模型配置</span>
        <select
          className="ch-select"
          value={selectedConfig?.config_id ?? ""}
          onChange={e => {
            const next = availableConfigs.find(c => c.config_id === e.target.value);
            onSelectConfig(e.target.value, next?.default_model_name);
          }}
        >
          {availableConfigs.map(cfg => <option key={cfg.config_id} value={cfg.config_id}>{cfg.display_name}</option>)}
        </select>
      </label>
      <label className="ch-field">
        <span className="ch-field-label">模型</span>
        <select className="ch-select" value={selectedModel?.model_id ?? ""} onChange={e => onSelectModel(e.target.value)}>
          {(selectedConfig?.models ?? []).map(m => <option key={m.model_id} value={m.model_id}>{m.display_name || m.model_id}</option>)}
        </select>
      </label>
    </>
  );
}

export function SpecialistModelAdvancedFields({
  selectedConfig,
  selectedModel,
  currency,
  currencyMismatch,
  advancedHasError,
  maxOutputLimit,
  maxTokensText,
  onMaxTokensChange,
  reasoningEffort,
  onReasoningEffortChange,
  serviceTier,
  onServiceTierChange,
}: {
  selectedConfig: ModelConfigView | null;
  selectedModel: ModelConfigView["models"][number] | null;
  currency: string;
  currencyMismatch: boolean;
  advancedHasError: boolean;
  maxOutputLimit: number;
  maxTokensText: string;
  onMaxTokensChange: (next: string) => void;
  reasoningEffort: "" | ReasoningEffort;
  onReasoningEffortChange: (next: "" | ReasoningEffort) => void;
  serviceTier: string;
  onServiceTierChange: (next: string) => void;
}) {
  const modelDefaults = effectiveModelDefaults(selectedConfig, selectedModel);

  return (
    <>
      {currencyMismatch && (
        <Callout tone="warn">
          所选模型计价币种（{selectedModel?.pricing.currency}）与当前任务预算币种（{currency}）不一致，请改选同币种、免费或未定价模型。
        </Callout>
      )}
      <details className="ch-disclosure" open={advancedHasError || undefined}>
        <summary>
          <span>高级模型参数（推理强度 · 档位 · Token 上限 {maxTokensText || "—"}）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <div className="ch-form-row">
            <ReasoningEffortSelect
              label="推理强度"
              value={reasoningEffort}
              onChange={onReasoningEffortChange}
              emptyLabel={`跟随默认（当前：${reasoningEffortLabel(modelDefaults.reasoningEffort)}）`}
            />
            <ServiceTierSelect
              label="服务档位"
              value={serviceTier}
              onChange={onServiceTierChange}
              apiProtocol={selectedConfig?.api_protocol}
              emptyLabel={`跟随默认（当前：${serviceTierLabel(modelDefaults.serviceTier)}）`}
            />
          </div>
          <label className="ch-field">
            <span className="ch-field-label">输出 Token 上限（≤ {maxOutputLimit.toLocaleString()}）</span>
            <input
              className="ch-input ch-input-mono"
              type="text"
              inputMode="numeric"
              value={maxTokensText}
              onChange={e => onMaxTokensChange(e.target.value.replace(/[^\d]/g, ""))}
              onBlur={() => {
                if (!maxTokensText.trim()) onMaxTokensChange(String(Math.min(8192, maxOutputLimit)));
              }}
            />
          </label>
        </div>
      </details>
    </>
  );
}
