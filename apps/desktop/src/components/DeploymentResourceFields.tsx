import type { ResourceVector } from "../types";

const MIB = 1024 * 1024;
const PHYSICAL_FIELDS = ["cpu_millicores", "memory_mib", "disk_bytes", "pids"] as const;

const EMPTY_QUOTA: ResourceVector = {
  cpu_millicores: 0,
  memory_mib: 0,
  disk_bytes: 0,
  pids: 0,
  heavy_slots: 0,
  preview_slots: 0,
};

const ROWS = [
  [["cpu_millicores", "CPU（毫核）"], ["memory_mib", "内存（MiB）"]],
  [["disk_bytes", "磁盘（MiB）"], ["pids", "进程数上限"]],
] as const;

function formatTrimmed(value: number, digits = 2): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(digits).replace(/\.?0+$/, "");
}

function formatResourceBrief(vec: ResourceVector): string {
  const cpu = `${formatTrimmed(vec.cpu_millicores / 1000, 2)} 核 (${vec.cpu_millicores}m)`;
  const mem = vec.memory_mib >= 1024
    ? `${formatTrimmed(vec.memory_mib / 1024, 2)} GiB (${vec.memory_mib} MiB)`
    : `${vec.memory_mib} MiB`;
  const diskMib = Math.ceil(vec.disk_bytes / MIB);
  const disk = diskMib >= 1024
    ? `${formatTrimmed(diskMib / 1024, 2)} GiB (${diskMib} MiB)`
    : `${diskMib} MiB`;
  return `CPU ${cpu} · 内存 ${mem} · 磁盘 ${disk} · 进程 ${vec.pids}`;
}

export function meetsMinimumResources(
  resources: ResourceVector | null | undefined,
  minimum: ResourceVector | null | undefined,
): boolean {
  if (!resources) return false;
  if (!minimum) return true;
  return PHYSICAL_FIELDS.every(key => resources[key] >= minimum[key]);
}

export function resourceVectorsEqual(
  a: ResourceVector | null | undefined,
  b: ResourceVector | null | undefined,
): boolean {
  if (!a || !b) return a === b;
  return PHYSICAL_FIELDS.every(key => a[key] === b[key]);
}

export function resolveDefaultResources({
  draft,
  saved,
  recommended,
  minimum,
  missingResources = false,
}: {
  draft: ResourceVector | null;
  saved: ResourceVector | null | undefined;
  recommended: ResourceVector | null | undefined;
  minimum: ResourceVector | null | undefined;
  missingResources?: boolean;
}): { value: ResourceVector | null; usingRecommended: boolean } {
  if (draft !== null) {
    return { value: draft, usingRecommended: false };
  }
  if (saved && !missingResources && meetsMinimumResources(saved, minimum)) {
    return { value: saved, usingRecommended: false };
  }
  const preferred = recommended ?? minimum ?? null;
  if (preferred) {
    return { value: preferred, usingRecommended: true };
  }
  return { value: saved ?? null, usingRecommended: false };
}

export function DeploymentResourceFields({
  value,
  onChange,
  availableCapacity,
  recommendedResources,
  minimumResources,
  isUsingRecommendedDefault = false,
  disabled = false,
  optional = false,
  title = "环境资源配额",
}: {
  value: ResourceVector | null;
  onChange: (value: ResourceVector | null) => void;
  availableCapacity?: ResourceVector | null;
  recommendedResources?: ResourceVector | null;
  minimumResources?: ResourceVector | null;
  isUsingRecommendedDefault?: boolean;
  disabled?: boolean;
  optional?: boolean;
  title?: string;
}) {
  const resources = value ?? EMPTY_QUOTA;
  const targetRecommended = recommendedResources ?? minimumResources ?? null;
  const matchesRecommended = Boolean(targetRecommended && value && resourceVectorsEqual(value, targetRecommended));
  const belowMinimum = Boolean(minimumResources && value && !meetsMinimumResources(value, minimumResources));

  return (
    <div className="ch-card-subtle">
      <div className="ch-row-between ch-row-wrap">
        <div className="ch-row ch-row-wrap">
          <strong>{title}</strong>
          {isUsingRecommendedDefault && targetRecommended && (
            <span className="ch-code-tag">已按节点推荐配额预填</span>
          )}
        </div>
        {targetRecommended && !matchesRecommended && !disabled && (
          <button
            type="button"
            className="ch-preset-btn"
            onClick={() => onChange({ ...targetRecommended })}
          >
            {minimumResources ? "恢复节点硬上限推荐值" : "填入节点推荐配额"}
          </button>
        )}
      </div>

      <span className="ch-field-hint">
        1000 毫核为 1 核，1024 MiB 为 1 GiB。{optional && "可全部留空，设置时请填全四项。"}
      </span>

      {minimumResources && (
        <div className="ch-field-hint">
          当前节点为单安装专用节点，固定硬上限为 {formatResourceBrief(minimumResources)}；各项申请配额不能低于节点硬上限。
        </div>
      )}

      {!minimumResources && recommendedResources && (
        <div className="ch-field-hint">
          节点推荐配额：{formatResourceBrief(recommendedResources)}。
        </div>
      )}

      {availableCapacity && (
        <div className="ch-field-hint">
          节点剩余可用额度：{formatResourceBrief(availableCapacity)}（CPU 支持同机多环境共享，内存/磁盘/进程按分配扣减）。
        </div>
      )}

      {availableCapacity === null && (
        <span className="ch-muted">暂时无法确认此环境的剩余可分配额度。</span>
      )}

      {belowMinimum && (
        <div className="ch-callout warn">
          <div className="ch-callout-body">
            当前填写的资源配额低于单安装节点的固定硬上限，提交会被节点拒收。可点击右上角「恢复节点硬上限推荐值」自动对齐。
          </div>
        </div>
      )}

      {ROWS.map(row => (
        <div className="ch-form-row" key={row[0][0]}>
          {row.map(([field, label]) => {
            const isDisk = field === "disk_bytes";
            const unit = isDisk ? MIB : 1;
            const rawVal = resources[field];
            const displayVal = rawVal ? (isDisk ? Math.round((rawVal / unit) * 100) / 100 : rawVal) : "";
            const limit = availableCapacity
              ? (isDisk ? Math.floor(availableCapacity[field] / unit) : availableCapacity[field])
              : undefined;
            const minLimit = minimumResources
              ? (isDisk ? Math.ceil(minimumResources[field] / unit) : minimumResources[field])
              : undefined;
            const fieldBelowMin = Boolean(minimumResources && value && rawVal < minimumResources[field]);
            const effectiveMax = limit !== undefined && minLimit !== undefined ? Math.max(limit, minLimit) : limit;

            return (
              <label className="ch-field" key={field}>
                <span className="ch-field-label">{label}</span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={minLimit ?? (1 / unit)}
                  max={effectiveMax}
                  step={isDisk ? "any" : 1}
                  required={!optional || !!value}
                  disabled={disabled}
                  value={displayVal}
                  onChange={e => {
                    const amount = Number(e.target.value);
                    const nextBytes = Number.isFinite(amount) && amount > 0
                      ? (isDisk ? Math.round(amount * MIB) : Math.round(amount))
                      : 0;
                    const next = { ...resources, [field]: nextBytes };
                    onChange(optional && !Object.values(next).some(Boolean) ? null : next);
                  }}
                />
                {(minLimit !== undefined || limit !== undefined) && (
                  <span className={fieldBelowMin ? "ch-valid-pill bad" : "ch-field-hint"}>
                    {minLimit !== undefined && `节点硬上限 ≥ ${minLimit}`}
                    {minLimit !== undefined && limit !== undefined && " · "}
                    {limit !== undefined && (
                      field === "cpu_millicores"
                        ? `单环境可用上限 ${limit}`
                        : `剩余可分配 ${limit}`
                    )}
                  </span>
                )}
              </label>
            );
          })}
        </div>
      ))}
    </div>
  );
}
