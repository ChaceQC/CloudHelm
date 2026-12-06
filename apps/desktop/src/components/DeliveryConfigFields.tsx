import { formatBytes, shortenId } from "../lib/format";
import type { DeliveryObject, Json } from "../types";
import { StatusBadge } from "./Primitives";

const DISK_PRESETS = [
  { label: "512 MiB", bytes: 512 * 1024 * 1024 },
  { label: "1 GiB", bytes: 1024 * 1024 * 1024 },
  { label: "2 GiB", bytes: 2 * 1024 * 1024 * 1024 },
  { label: "4 GiB", bytes: 4 * 1024 * 1024 * 1024 },
];

export type ParamSlotSpec = {
  service: string;
  target: string;
  kind?: "enum" | "string" | "integer" | "boolean" | "url";
  allowed_values?: string[];
  pattern?: string;
  min_length?: number;
  max_length?: number;
  min_value?: number;
  max_value?: number;
  allowed_schemes?: string[];
  default?: string;
};

function slotHint(slot: ParamSlotSpec): string {
  const parts: string[] = [slot.kind ?? "enum"];
  if (slot.min_value != null || slot.max_value != null) {
    parts.push(`${slot.min_value ?? "-∞"}..${slot.max_value ?? "+∞"}`);
  }
  if (slot.allowed_schemes?.length) parts.push(slot.allowed_schemes.join("/"));
  if (slot.default != null) parts.push(`默认 ${slot.default}`);
  return parts.join(" · ");
}

export function DeliveryConfigFields({
  environments,
  releases,
  bindingId,
  setBindingId,
  releaseId,
  setReleaseId,
  expectedCfgRev,
  setExpectedCfgRev,
  configRevId,
  setConfigRevId,
  envDetail,
  paramContract,
  secretContract,
  availableSecretRefs,
  paramValues,
  setParamValues,
  secretValues,
  setSecretValues,
  extraParamsText,
  setExtraParamsText,
  extraSecretsText,
  setExtraSecretsText,
  memoryMib,
  setMemoryMib,
  cpuMillicores,
  setCpuMillicores,
  diskBytes,
  setDiskBytes,
  pids,
  setPids,
}: {
  environments: DeliveryObject[];
  releases: DeliveryObject[];
  bindingId: string;
  setBindingId: (v: string) => void;
  releaseId: string;
  setReleaseId: (v: string) => void;
  expectedCfgRev: string;
  setExpectedCfgRev: (v: string) => void;
  configRevId: string;
  setConfigRevId: (v: string) => void;
  envDetail: Json | null;
  paramContract: Record<string, ParamSlotSpec>;
  secretContract: Record<string, { service: string; target: string }>;
  availableSecretRefs: string[];
  paramValues: Record<string, string>;
  setParamValues: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  secretValues: Record<string, string>;
  setSecretValues: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  extraParamsText: string;
  setExtraParamsText: (v: string) => void;
  extraSecretsText: string;
  setExtraSecretsText: (v: string) => void;
  memoryMib: string;
  setMemoryMib: (v: string) => void;
  cpuMillicores: string;
  setCpuMillicores: (v: string) => void;
  diskBytes: string;
  setDiskBytes: (v: string) => void;
  pids: string;
  setPids: (v: string) => void;
}) {
  return (
    <>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">目标环境绑定 (`binding_id`)</span>
          <select className="ch-select ch-input-mono" value={bindingId} onChange={e => setBindingId(e.target.value)} required>
            {environments.length === 0 && <option value="">请先绑定目标环境</option>}
            {environments.map(env => (
              <option key={env.object_id} value={env.object_id}>
                {env.target_id ?? shortenId(env.object_id)} ({shortenId(env.object_id, 10, 4)})
              </option>
            ))}
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">依据 Release (`release_id`)</span>
          <select className="ch-select ch-input-mono" value={releaseId} onChange={e => setReleaseId(e.target.value)} required>
            {releases.length === 0 && <option value="">请先创建 Release</option>}
            {releases.map(rel => (
              <option key={rel.object_id} value={rel.object_id}>{shortenId(rel.object_id, 16, 6)}</option>
            ))}
          </select>
        </label>
      </div>

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">预期当前配置修订 (`expected_config_revision`)</span>
          <input className="ch-input ch-input-mono" type="number" min={0} value={expectedCfgRev} onChange={e => setExpectedCfgRev(e.target.value)} required />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">新配置修订 ID (`config_revision_id`)</span>
          <input className="ch-input ch-input-mono" value={configRevId} onChange={e => setConfigRevId(e.target.value)} required placeholder="例如 cfg-staging-r1" />
        </label>
      </div>

      {envDetail && (
        <div className="ch-card-subtle" style={{ flexDirection: "row", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <span>目标观察：<StatusBadge value={String(envDetail.observation_status ?? "missing")} /></span>
          <span>当前配置修订：r{String(envDetail.config_revision ?? 0)}</span>
          <span>可用 Secret 引用：{availableSecretRefs.length} 项</span>
        </div>
      )}

      {Object.keys(paramContract).length > 0 && (
        <div className="ch-card-subtle">
          <span className="ch-field-label">Release 声明的参数契约槽位</span>
          {Object.entries(paramContract).map(([slotName, slot]) => {
            const value = paramValues[slotName] ?? "";
            const onChange = (next: string) => setParamValues(p => ({ ...p, [slotName]: next }));
            return (
              <label className="ch-field" key={slotName}>
                <span className="ch-field-label">
                  <span className="ch-mono">{slotName}</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{slot.service} · {slot.target} · {slotHint(slot)}</span>
                </span>
                {slot.allowed_values && slot.allowed_values.length > 0 ? (
                  <select className="ch-select ch-input-mono" value={value} onChange={e => onChange(e.target.value)} required>
                    {slot.allowed_values.map(val => <option key={val} value={val}>{val}</option>)}
                  </select>
                ) : slot.kind === "boolean" ? (
                  <select className="ch-select ch-input-mono" value={value || "false"} onChange={e => onChange(e.target.value)} required>
                    <option value="true">true</option>
                    <option value="false">false</option>
                  </select>
                ) : slot.kind === "integer" ? (
                  <input
                    className="ch-input ch-input-mono"
                    type="number"
                    step={1}
                    min={slot.min_value}
                    max={slot.max_value}
                    value={value}
                    onChange={e => onChange(e.target.value)}
                    required={slot.default == null}
                  />
                ) : slot.kind === "url" ? (
                  <input
                    className="ch-input ch-input-mono"
                    type="url"
                    placeholder={`${slot.allowed_schemes?.[0] ?? "https"}://example.com`}
                    value={value}
                    onChange={e => onChange(e.target.value)}
                    required={slot.default == null}
                  />
                ) : (
                  <input
                    className="ch-input ch-input-mono"
                    minLength={slot.min_length}
                    maxLength={slot.max_length}
                    pattern={slot.pattern}
                    value={value}
                    onChange={e => onChange(e.target.value)}
                    required={slot.default == null}
                  />
                )}
              </label>
            );
          })}
        </div>
      )}

      {Object.keys(secretContract).length > 0 && (
        <div className="ch-card-subtle">
          <span className="ch-field-label">Release 声明的 Secret 引用槽位（仅填 `secret://name@vN`）</span>
          {Object.entries(secretContract).map(([slotName, slot]) => (
            <div className="ch-field" key={slotName}>
              <span className="ch-field-label">
                <span className="ch-mono">{slotName}</span>
                <span className="ch-muted" style={{ fontSize: 11 }}>{slot.service} · {slot.target}</span>
              </span>
              <input
                className="ch-input ch-input-mono"
                value={secretValues[slotName] ?? ""}
                onChange={e => setSecretValues(p => ({ ...p, [slotName]: e.target.value }))}
                required
                placeholder="secret://path@v1"
              />
              {availableSecretRefs.length > 0 && (
                <div className="ch-preset-row">
                  {availableSecretRefs.map(ref => (
                    <button
                      key={ref}
                      type="button"
                      className={`ch-preset-btn ch-mono ${secretValues[slotName] === ref ? "active" : ""}`}
                      onClick={() => setSecretValues(p => ({ ...p, [slotName]: ref }))}
                    >
                      {ref}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {Object.keys(paramContract).length === 0 && Object.keys(secretContract).length === 0 && (
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">运行参数 (`parameters` JSON)</span>
            <textarea className="ch-textarea ch-input-mono" rows={3} spellCheck={false} value={extraParamsText} onChange={e => setExtraParamsText(e.target.value)} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">Secret 引用 (`secret_refs` JSON)</span>
            <textarea className="ch-textarea ch-input-mono" rows={3} spellCheck={false} value={extraSecretsText} onChange={e => setExtraSecretsText(e.target.value)} />
          </label>
        </div>
      )}

      <div className="ch-card-subtle">
        <span className="ch-field-label">目标资源配额 (`resources`)</span>
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">内存 (MiB)</span>
            <input className="ch-input ch-input-mono" type="number" min={1} value={memoryMib} onChange={e => setMemoryMib(e.target.value)} required />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">CPU (millicores)</span>
            <input className="ch-input ch-input-mono" type="number" min={1} value={cpuMillicores} onChange={e => setCpuMillicores(e.target.value)} required />
          </label>
        </div>
        <div className="ch-form-row">
          <div className="ch-field">
            <div className="ch-field-label">
              <span>磁盘配额（字节 · {formatBytes(Number(diskBytes))}）</span>
              <div className="ch-preset-row">
                {DISK_PRESETS.map(p => (
                  <button key={p.label} type="button" className={`ch-preset-btn ${diskBytes === String(p.bytes) ? "active" : ""}`} onClick={() => setDiskBytes(String(p.bytes))}>
                    {p.label}
                  </button>
                ))}
              </div>
            </div>
            <input className="ch-input ch-input-mono" type="number" min={1} value={diskBytes} onChange={e => setDiskBytes(e.target.value)} required />
          </div>
          <label className="ch-field">
            <span className="ch-field-label">PIDs 上限</span>
            <input className="ch-input ch-input-mono" type="number" min={1} value={pids} onChange={e => setPids(e.target.value)} required />
          </label>
        </div>
      </div>
    </>
  );
}
