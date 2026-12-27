import type { MissingParameterSlot } from "../../types";

export function ParameterFieldsSection({
  slots,
  values,
  onChange,
}: {
  slots: MissingParameterSlot[];
  values: Record<string, string>;
  onChange: (name: string, value: string) => void;
}) {
  if (slots.length === 0) return null;

  return (
    <>
      {slots.map(slot => (
        <label className="ch-field" key={slot.name}>
          <span className="ch-field-label">
            <span>
              <span className="ch-mono">{slot.name}</span>{" "}
              <span className="ch-muted">({slot.services.join("、")} · {slot.kind})</span>
            </span>
          </span>
          {slot.allowed_values && slot.allowed_values.length > 0 ? (
            <select
              className="ch-select"
              value={values[slot.name] ?? ""}
              onChange={e => onChange(slot.name, e.target.value)}
              required
            >
              <option value="">请选择参数值…</option>
              {slot.allowed_values.map(val => <option key={val} value={val}>{val}</option>)}
            </select>
          ) : slot.kind === "boolean" ? (
            <select
              className="ch-select"
              value={values[slot.name] ?? ""}
              onChange={e => onChange(slot.name, e.target.value)}
              required
            >
              <option value="">请选择 true / false…</option>
              <option value="false">false</option>
              <option value="true">true</option>
            </select>
          ) : (
            <input
              className="ch-input ch-input-mono"
              type={slot.kind === "integer" ? "number" : "text"}
              min={slot.min_value ?? undefined}
              max={slot.max_value ?? undefined}
              value={values[slot.name] ?? ""}
              onChange={e => onChange(slot.name, e.target.value)}
              placeholder={slot.kind === "url" ? "https://..." : "请输入参数值"}
              required
            />
          )}
        </label>
      ))}
    </>
  );
}
