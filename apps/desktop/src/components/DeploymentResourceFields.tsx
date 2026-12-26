import type { ResourceVector } from "../types";

const MIB = 1024 * 1024;
const EMPTY_QUOTA: ResourceVector = {
  cpu_millicores: 0, memory_mib: 0, disk_bytes: 0, pids: 0, heavy_slots: 0, preview_slots: 0,
};
const ROWS = [
  [["cpu_millicores", "CPU（毫核）"], ["memory_mib", "内存（MiB）"]],
  [["disk_bytes", "磁盘（MiB）"], ["pids", "进程数上限"]],
] as const;

export function DeploymentResourceFields({
  value, onChange, availableCapacity, disabled = false, optional = false, title = "环境资源配额",
}: {
  value: ResourceVector | null;
  onChange: (value: ResourceVector | null) => void;
  availableCapacity?: ResourceVector | null;
  disabled?: boolean;
  optional?: boolean;
  title?: string;
}) {
  const resources = value ?? EMPTY_QUOTA;
  return (
    <div className="ch-card-subtle">
      <strong>{title}</strong>
      <span className="ch-field-hint">
        1000 毫核为 1 核，1024 MiB 为 1 GiB。{optional && "可全部留空，设置时请填全四项。"}
      </span>
      {availableCapacity === null && <span className="ch-muted">暂时无法确认此环境的可分配额度。</span>}
      {ROWS.map(row => (
        <div className="ch-form-row" key={row[0][0]}>
          {row.map(([field, label]) => {
            const unit = field === "disk_bytes" ? MIB : 1;
            const limit = availableCapacity ? availableCapacity[field] / unit : undefined;
            return (
              <label className="ch-field" key={field}>
                <span className="ch-field-label">{label}</span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={1 / unit}
                  max={limit}
                  step={field === "disk_bytes" ? "any" : 1}
                  required={!optional || !!value}
                  disabled={disabled}
                  value={resources[field] / unit || ""}
                  onChange={e => {
                    const amount = Number(e.target.value);
                    const next = { ...resources, [field]: field === "disk_bytes" ? Math.round(amount * MIB) : amount };
                    onChange(optional && !Object.values(next).some(Boolean) ? null : next);
                  }}
                />
                {limit !== undefined && <span className="ch-field-hint">当前可分配 {limit}</span>}
              </label>
            );
          })}
        </div>
      ))}
    </div>
  );
}
