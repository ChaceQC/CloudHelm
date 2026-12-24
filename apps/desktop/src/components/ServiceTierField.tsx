import { useEffect, useState } from "react";
import {
  KNOWN_SERVICE_TIER_VALUES, REASONING_EFFORT_OPTIONS, SERVICE_TIER_OPTIONS,
} from "../lib/modelOptions";
import type { ApiProtocol, ReasoningEffort } from "../types";

export function ReasoningEffortSelect({
  label,
  value,
  onChange,
  emptyLabel,
  hint,
}: {
  label: string;
  value: "" | ReasoningEffort;
  onChange: (next: "" | ReasoningEffort) => void;
  emptyLabel: string;
  hint?: string;
}) {
  return (
    <label className="ch-field">
      <span className="ch-field-label">{label}</span>
      <select
        className="ch-select"
        value={value}
        onChange={e => onChange(e.target.value as "" | ReasoningEffort)}
      >
        <option value="">{emptyLabel}</option>
        {REASONING_EFFORT_OPTIONS.map(opt => (
          <option key={opt.value} value={opt.value}>{opt.label}</option>
        ))}
      </select>
      {hint && <span className="ch-field-hint">{hint}</span>}
    </label>
  );
}

export function ServiceTierSelect({
  label,
  value,
  onChange,
  emptyLabel,
  apiProtocol,
  hint,
}: {
  label: string;
  value: string;
  onChange: (next: string) => void;
  emptyLabel: string;
  apiProtocol?: ApiProtocol;
  hint?: string;
}) {
  const isKnownOrEmpty = value === "" || KNOWN_SERVICE_TIER_VALUES.has(value);
  const [customMode, setCustomMode] = useState(!isKnownOrEmpty);

  useEffect(() => {
    if (value !== "" && !KNOWN_SERVICE_TIER_VALUES.has(value)) {
      setCustomMode(true);
    }
  }, [value]);

  const selectValue = customMode ? "__custom__" : value;

  return (
    <label className="ch-field">
      <span className="ch-field-label">{label}</span>
      <select
        className="ch-select"
        value={selectValue}
        onChange={e => {
          const next = e.target.value;
          if (next === "__custom__") {
            setCustomMode(true);
            if (KNOWN_SERVICE_TIER_VALUES.has(value)) onChange("");
          } else {
            setCustomMode(false);
            onChange(next);
          }
        }}
      >
        <option value="">{emptyLabel}</option>
        {SERVICE_TIER_OPTIONS.map(opt => (
          <option key={opt.value} value={opt.value}>
            {opt.responsesOnly && apiProtocol !== undefined && apiProtocol !== "openai_responses"
              ? `${opt.value}（极速 · 通常仅 Responses 支持）`
              : opt.label}
          </option>
        ))}
        <option value="__custom__">自定义档位标识…</option>
      </select>
      {customMode && (
        <input
          className="ch-input ch-input-mono"
          style={{ marginTop: 4 }}
          value={value}
          onChange={e => onChange(e.target.value.toLowerCase())}
          pattern="[a-z0-9_-]{1,48}"
          maxLength={48}
          placeholder="小写字母/数字/_/-，例如 fast 或 batch"
        />
      )}
      {hint && <span className="ch-field-hint">{hint}</span>}
    </label>
  );
}
