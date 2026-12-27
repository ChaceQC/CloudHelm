import { useMemo, useState } from "react";
import { formatDuration } from "../../lib/format";
import {
  draftToSeconds,
  formatMemberLabel,
  formatNumberClean,
  UNIT_FACTORS,
  UNIT_LABELS,
  type DurationDraft,
  type DurationUnit,
  type MemberOption,
} from "./notificationUtils";

export function RecipientField({
  label,
  value,
  members,
  onChange,
}: {
  label: string;
  value: string;
  members: MemberOption[];
  onChange: (next: string) => void;
}) {
  const [manual, setManual] = useState(false);
  const hasMembers = members.length > 0;
  const knownIds = useMemo(() => new Set(members.map(m => m.userId)), [members]);
  const useSelect = hasMembers && !manual;

  return (
    <div className="ch-field">
      <span className="ch-field-label">{label}</span>
      <div className="ch-member-row">
        {useSelect ? (
          <select className="ch-select" value={value} onChange={e => onChange(e.target.value)} required>
            {value && !knownIds.has(value) && <option value={value}>当前值：{value}（自定义）</option>}
            {members.map(member => (
              <option key={member.userId} value={member.userId}>{formatMemberLabel(member)}</option>
            ))}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            required
            maxLength={64}
            value={value}
            onChange={e => onChange(e.target.value)}
            placeholder="输入接收人 ID，例如 alice"
            pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,63}"
            title="以字母或数字开头，可包含点、下划线和短横线"
          />
        )}
        {hasMembers && (
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => setManual(v => !v)}>
            {useSelect ? "手动输入" : "选成员"}
          </button>
        )}
      </div>
    </div>
  );
}

export function DurationField({
  label,
  draft,
  min,
  max,
  onChange,
}: {
  label: string;
  draft: DurationDraft;
  min: number;
  max: number;
  onChange: (next: DurationDraft) => void;
}) {
  const rawSeconds = draftToSeconds(draft);
  const roundedSeconds = rawSeconds == null ? null : Math.round(rawSeconds);

  const handleUnitChange = (nextUnit: DurationUnit) => {
    if (nextUnit === draft.unit) return;
    if (rawSeconds == null) {
      onChange({ amount: draft.amount, unit: nextUnit });
      return;
    }
    onChange({ amount: formatNumberClean(rawSeconds / UNIT_FACTORS[nextUnit]), unit: nextUnit });
  };

  return (
    <div className="ch-field">
      <span className="ch-field-label">{label}</span>
      <div className="ch-duration-row">
        <input
          className="ch-input"
          type="number"
          step={draft.unit === "s" ? 1 : "any"}
          min={0}
          required
          value={draft.amount}
          onChange={e => onChange({ ...draft, amount: e.target.value })}
        />
        <select
          className="ch-select"
          aria-label={`${label}单位`}
          value={draft.unit}
          onChange={e => handleUnitChange(e.target.value as DurationUnit)}
        >
          {(["s", "m", "h"] as const).map(u => <option key={u} value={u}>{UNIT_LABELS[u]}</option>)}
        </select>
      </div>
      <span className="ch-field-hint">
        {roundedSeconds != null ? `= ${roundedSeconds} 秒 · ` : ""}
        范围 {formatDuration(min)}～{formatDuration(max)}
      </span>
    </div>
  );
}
