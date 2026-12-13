import { formatBytes, shortenId } from "../lib/format";
import type { DeliveryObject, Json, ResourceVector } from "../types";
import { StatusBadge } from "./Primitives";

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
  capacity,
  current,
  refresh,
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
  capacity?: ResourceVector;
  current: boolean;
  refresh: () => void;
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
            <option value="">{releases.length ? "请选择要发布的版本" : "请先创建 Release"}</option>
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
          <span>可用密钥引用 {availableSecretRefs.length} 项</span>
        </div>
      )}

      <div className="ch-card-subtle">
        <div className="ch-btn-group">
          <strong>目标节点的资源上限</strong>
          <button className="ch-btn ch-btn-sm" type="button" onClick={refresh}>刷新节点状态</button>
        </div>
        {capacity && <span>内存 {capacity.memory_mib} MiB · CPU {capacity.cpu_millicores / 1000} 核 · 磁盘 {formatBytes(capacity.disk_bytes)} · PID {capacity.pids}</span>}
        <span className="ch-field-hint">{current ? "已按当前节点登记的上限填写资源申请。" : "等待绑定的执行器上报当前状态。请检查节点回连，再刷新。"}</span>
      </div>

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
          <span className="ch-field-label">选择目标节点已登记的密钥版本</span>
          {Object.entries(secretContract).map(([slotName, slot]) => (
            <div className="ch-field" key={slotName}>
              <span className="ch-field-label">
                <span className="ch-mono">{slotName}</span>
                <span className="ch-muted" style={{ fontSize: 11 }}>{slot.service} · {slot.target}</span>
              </span>
              <select className="ch-select ch-input-mono" value={secretValues[slotName] ?? ""}
                onChange={e => setSecretValues(p => ({ ...p, [slotName]: e.target.value }))} required>
                <option value="">{availableSecretRefs.length ? "选择对应的版本化引用" : "节点尚未上报可用引用"}</option>
                {availableSecretRefs.map(ref => <option key={ref} value={ref}>{ref}</option>)}
              </select>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
