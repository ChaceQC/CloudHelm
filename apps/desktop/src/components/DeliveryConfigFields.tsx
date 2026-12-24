import { useState } from "react";
import { codeOf } from "../api";
import { formatBytes, shortenId } from "../lib/format";
import type {
  DeliverySummaryItem, EnvironmentConfigFileRef, EnvironmentConfigFileView,
  EnvironmentSecretView, Json, ResourceVector,
} from "../types";
import type { Hub } from "../useHub";
import { bytesToBase64 } from "./EnvironmentSecretsPanel";
import { ErrorNotice, StatusBadge } from "./Primitives";

export type ParamSlotSpec = {
  services: string[];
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

export type SecretSlotSpec = {
  services: string[];
  kind: "env" | "file";
  target: string;
  mode?: "0400" | "0440";
};

export type ConfigFileSlotSpec = {
  services: string[];
  target: string;
  mode?: "0400" | "0440" | "0444";
  required?: boolean;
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
  hub,
  projectId,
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
  configFileContract,
  hubSecrets,
  hubConfigFiles,
  paramValues,
  setParamValues,
  secretValues,
  setSecretValues,
  configFileValues,
  setConfigFileValues,
  resources,
  setResources,
  capacity,
  current,
  refresh,
  onInputsCreated,
}: {
  hub: Hub;
  projectId: string;
  environments: DeliverySummaryItem[];
  releases: DeliverySummaryItem[];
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
  secretContract: Record<string, SecretSlotSpec>;
  configFileContract: Record<string, ConfigFileSlotSpec>;
  hubSecrets: EnvironmentSecretView[];
  hubConfigFiles: EnvironmentConfigFileView[];
  paramValues: Record<string, string>;
  setParamValues: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  secretValues: Record<string, string>;
  setSecretValues: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  configFileValues: Record<string, EnvironmentConfigFileRef>;
  setConfigFileValues: React.Dispatch<React.SetStateAction<Record<string, EnvironmentConfigFileRef>>>;
  resources: ResourceVector | null;
  setResources: React.Dispatch<React.SetStateAction<ResourceVector | null>>;
  capacity?: ResourceVector;
  current: boolean;
  refresh: () => void;
  onInputsCreated: () => void;
}) {
  const [quickSecretSlot, setQuickSecretSlot] = useState<string | null>(null);
  const [quickSecretText, setQuickSecretText] = useState("");
  const [quickSecretMultiline, setQuickSecretMultiline] = useState(false);
  const [quickSecretFileB64, setQuickSecretFileB64] = useState("");
  const [quickSecretFilename, setQuickSecretFilename] = useState("");
  const [quickConfigSlot, setQuickConfigSlot] = useState<string | null>(null);
  const [quickConfigText, setQuickConfigText] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);
  const [quickError, setQuickError] = useState("");

  const activeSecrets = hubSecrets.filter(item => !item.revoked_at);
  const basePath = bindingId
    ? `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`
    : "";

  const handleQuickSecretSave = async (slotName: string, kind: "env" | "file") => {
    if (!basePath || quickBusy) return;
    setQuickError("");
    setQuickBusy(true);
    try {
      const body = kind === "env"
        ? { name: slotName, kind: "env", value: quickSecretText }
        : { name: slotName, kind: "file", content_base64: quickSecretFileB64, filename: quickSecretFilename || undefined };
      const created = await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
      setSecretValues(prev => ({ ...prev, [slotName]: created.secret_ref }));
      setQuickSecretSlot(null);
      setQuickSecretText("");
      setQuickSecretMultiline(false);
      setQuickSecretFileB64("");
      setQuickSecretFilename("");
      onInputsCreated();
    } catch (reason) {
      setQuickError(codeOf(reason));
    } finally {
      setQuickBusy(false);
    }
  };

  const handleQuickConfigSave = async (slotName: string) => {
    if (!basePath || quickBusy) return;
    setQuickError("");
    setQuickBusy(true);
    try {
      const created = await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
        slot_name: slotName,
        content_utf8: quickConfigText,
      });
      setConfigFileValues(prev => ({
        ...prev,
        [slotName]: { file_version_id: created.file_version_id, content_sha256: created.content_sha256 },
      }));
      setQuickConfigSlot(null);
      setQuickConfigText("");
      onInputsCreated();
    } catch (reason) {
      setQuickError(codeOf(reason));
    } finally {
      setQuickBusy(false);
    }
  };

  return (
    <>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">目标环境绑定</span>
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
          <span className="ch-field-label">依据 Release</span>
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
          <span className="ch-field-label">预期当前配置修订</span>
          <input className="ch-input ch-input-mono" type="number" min={0} value={expectedCfgRev} onChange={e => setExpectedCfgRev(e.target.value)} required />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">新配置修订 ID</span>
          <input className="ch-input ch-input-mono" value={configRevId} onChange={e => setConfigRevId(e.target.value)} required placeholder="例如 cfg-staging-r1" />
        </label>
      </div>

      {envDetail && (
        <div className="ch-card-subtle" style={{ flexDirection: "row", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <span>目标观察：<StatusBadge value={String(envDetail.observation_status ?? "missing")} /></span>
          <span>当前配置修订：r{String(envDetail.config_revision ?? 0)}</span>
          <span>Hub 托管密钥 {activeSecrets.length} 项</span>
          <span>配置文件 {hubConfigFiles.length} 项</span>
        </div>
      )}

      <div className="ch-card-subtle">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <strong>本环境资源配额（可按单机多环境自定义拆分）</strong>
          <div className="ch-btn-group">
            {capacity && (
              <>
                <button
                  className="ch-btn ch-btn-sm"
                  type="button"
                  onClick={() => setResources({
                    memory_mib: Math.max(1, Math.floor(capacity.memory_mib / 2)),
                    cpu_millicores: Math.max(50, Math.floor(capacity.cpu_millicores / 2)),
                    disk_bytes: Math.max(1024 * 1024, Math.floor(capacity.disk_bytes / 2)),
                    pids: Math.max(1, Math.floor(capacity.pids / 2)),
                    heavy_slots: 0,
                    preview_slots: 0,
                  })}
                >
                  50% 配额
                </button>
                <button
                  className="ch-btn ch-btn-sm"
                  type="button"
                  onClick={() => setResources({ ...capacity, heavy_slots: 0, preview_slots: 0 })}
                >
                  按整机上限
                </button>
              </>
            )}
            <button className="ch-btn ch-btn-sm" type="button" onClick={refresh}>刷新节点状态</button>
          </div>
        </div>
        {capacity && (
          <span className="ch-muted" style={{ fontSize: 12 }}>
            目标节点总容量：内存 {capacity.memory_mib} MiB · CPU {capacity.cpu_millicores / 1000} 核 · 磁盘 {formatBytes(capacity.disk_bytes)} · PID {capacity.pids}
            {capacity.heavy_slots > 0 ? ` · 重执行槽 ${capacity.heavy_slots}` : ""}
            {capacity.preview_slots > 0 ? ` · 预览槽 ${capacity.preview_slots}` : ""}
          </span>
        )}
        {resources && (
          <>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">内存配额 (MiB)</span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={1}
                  max={capacity?.memory_mib}
                  value={resources.memory_mib}
                  onChange={e => {
                    const value = Math.max(0, Math.trunc(Number(e.target.value) || 0));
                    setResources(prev => prev ? { ...prev, memory_mib: value } : prev);
                  }}
                  required
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">
                  CPU 配额 (mCore · {(resources.cpu_millicores / 1000).toFixed(2)} 核)
                </span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={50}
                  step={50}
                  max={capacity?.cpu_millicores}
                  value={resources.cpu_millicores}
                  onChange={e => {
                    const value = Math.max(0, Math.trunc(Number(e.target.value) || 0));
                    setResources(prev => prev ? { ...prev, cpu_millicores: value } : prev);
                  }}
                  required
                />
              </label>
            </div>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">
                  磁盘配额 (MiB · {formatBytes(resources.disk_bytes)})
                </span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={1}
                  max={capacity ? Math.max(1, Math.floor(capacity.disk_bytes / (1024 * 1024))) : undefined}
                  value={Math.floor(resources.disk_bytes / (1024 * 1024))}
                  onChange={e => {
                    const mib = Math.max(0, Math.trunc(Number(e.target.value) || 0));
                    const nextBytes = capacity
                      ? Math.min(mib * 1024 * 1024, capacity.disk_bytes)
                      : mib * 1024 * 1024;
                    setResources(prev => prev ? { ...prev, disk_bytes: nextBytes } : prev);
                  }}
                  required
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">进程数上限 (PIDs)</span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={1}
                  max={capacity?.pids}
                  value={resources.pids}
                  onChange={e => {
                    const value = Math.max(0, Math.trunc(Number(e.target.value) || 0));
                    setResources(prev => prev ? { ...prev, pids: value } : prev);
                  }}
                  required
                />
              </label>
            </div>
          </>
        )}
        <span className="ch-field-hint">
          {current
            ? "同一目标节点可同时运行多个环境，所有环境的资源配额之和不能超过节点总容量。"
            : "等待绑定的执行器上报当前状态。请检查节点回连，再刷新。"}
        </span>
      </div>

      {Object.keys(paramContract).length > 0 && (
        <div className="ch-card-subtle">
          <span className="ch-field-label">Release 定义的参数项</span>
          {Object.entries(paramContract).map(([slotName, slot]) => {
            const value = paramValues[slotName] ?? "";
            const onChange = (next: string) => setParamValues(p => ({ ...p, [slotName]: next }));
            return (
              <label className="ch-field" key={slotName}>
                <span className="ch-field-label">
                  <span className="ch-mono">{slotName}</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{slot.services.join("、")} · {slot.target} · {slotHint(slot)}</span>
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
          <span className="ch-field-label">Hub 托管的环境密钥</span>
          {Object.entries(secretContract).map(([slotName, slot]) => {
            const matching = activeSecrets.filter(item => item.kind === slot.kind);
            const openQuick = quickSecretSlot === slotName;
            return (
              <div className="ch-field" key={slotName}>
                <div className="ch-section-head">
                  <span className="ch-field-label">
                    <span className="ch-mono">{slotName}</span>
                    <span className="ch-code-tag">{slot.kind === "env" ? "环境变量" : "机密文件"}</span>
                    <span className="ch-muted" style={{ fontSize: 11 }}>{slot.services.join("、")} · {slot.target}</span>
                  </span>
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => {
                      setQuickSecretSlot(openQuick ? null : slotName);
                      setQuickSecretText("");
                      setQuickSecretMultiline(false);
                      setQuickSecretFileB64("");
                      setQuickSecretFilename("");
                      setQuickError("");
                    }}
                  >
                    {openQuick ? "收起" : slot.kind === "env" ? "去录入" : "去上传"}
                  </button>
                </div>
                <select
                  className="ch-select ch-input-mono"
                  value={secretValues[slotName] ?? ""}
                  onChange={e => setSecretValues(p => ({ ...p, [slotName]: e.target.value }))}
                  required
                >
                  <option value="">
                    {matching.length ? "选择 Hub 已登记的版本" : "暂无该类型密钥，点右侧按钮录入"}
                  </option>
                  {matching.map(item => (
                    <option key={item.secret_version_id} value={item.secret_ref}>
                      {item.name} v{item.version}{item.filename ? ` (${item.filename})` : ""} · {item.secret_ref}
                    </option>
                  ))}
                </select>
                {openQuick && (
                  <div className="ch-card-subtle" style={{ marginTop: 6, gap: 8 }}>
                    {slot.kind === "env" ? (
                      <>
                        <label className="ch-check" style={{ fontSize: 12 }}>
                          <input
                            type="checkbox"
                            checked={quickSecretMultiline}
                            onChange={e => setQuickSecretMultiline(e.target.checked)}
                          />
                          <span>多行文本（证书 / 私钥）</span>
                        </label>
                        {quickSecretMultiline ? (
                          <textarea
                            className="ch-textarea ch-input-mono"
                            rows={4}
                            autoComplete="off"
                            spellCheck={false}
                            value={quickSecretText}
                            onChange={e => setQuickSecretText(e.target.value)}
                            placeholder={`粘贴 ${slotName} 的多行内容（如 PEM 证书或私钥）`}
                          />
                        ) : (
                          <input
                            className="ch-input ch-input-mono"
                            type="password"
                            autoComplete="off"
                            value={quickSecretText}
                            onChange={e => setQuickSecretText(e.target.value)}
                            placeholder={`输入 ${slotName} 的值`}
                          />
                        )}
                      </>
                    ) : (
                      <input
                        className="ch-input"
                        type="file"
                        onChange={async e => {
                          const file = e.target.files?.[0];
                          if (!file) return;
                          if (file.size === 0 || file.size > 262_144) {
                            setQuickError("environment_secret_too_large");
                            return;
                          }
                          setQuickError("");
                          setQuickSecretFileB64(bytesToBase64(new Uint8Array(await file.arrayBuffer())));
                          setQuickSecretFilename(file.name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 255));
                        }}
                      />
                    )}
                    <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-primary"
                        disabled={quickBusy || (slot.kind === "env" ? !quickSecretText : !quickSecretFileB64)}
                        onClick={() => void handleQuickSecretSave(slotName, slot.kind)}
                      >
                        {quickBusy ? "保存中…" : "保存并选用"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {Object.keys(configFileContract).length > 0 && (
        <div className="ch-card-subtle">
          <span className="ch-field-label">Hub 托管的环境配置文件</span>
          {Object.entries(configFileContract).map(([slotName, slot]) => {
            const matching = hubConfigFiles.filter(item => item.slot_name === slotName);
            const list = matching.length > 0 ? matching : hubConfigFiles;
            const currentId = configFileValues[slotName]?.file_version_id ?? "";
            const openQuick = quickConfigSlot === slotName;
            return (
              <div className="ch-field" key={slotName}>
                <div className="ch-section-head">
                  <span className="ch-field-label">
                    <span className="ch-mono">{slotName}</span>
                    <span className="ch-muted" style={{ fontSize: 11 }}>
                      {slot.services.join("、")} · {slot.target} ({slot.mode ?? "0444"}){slot.required === false ? " · 可选" : ""}
                    </span>
                  </span>
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => {
                      setQuickConfigSlot(openQuick ? null : slotName);
                      setQuickConfigText("");
                      setQuickError("");
                    }}
                  >
                    {openQuick ? "收起" : "去上传"}
                  </button>
                </div>
                <select
                  className="ch-select ch-input-mono"
                  value={currentId}
                  onChange={e => {
                    const picked = hubConfigFiles.find(item => item.file_version_id === e.target.value);
                    setConfigFileValues(prev => {
                      const next = { ...prev };
                      if (!picked) {
                        delete next[slotName];
                      } else {
                        next[slotName] = {
                          file_version_id: picked.file_version_id,
                          content_sha256: picked.content_sha256,
                        };
                      }
                      return next;
                    });
                  }}
                  required={slot.required !== false}
                >
                  <option value="">
                    {list.length ? "选择配置文件版本" : "暂无配置文件，点右侧按钮上传"}
                  </option>
                  {list.map(item => (
                    <option key={item.file_version_id} value={item.file_version_id}>
                      {item.slot_name} v{item.version} ({formatBytes(item.size_bytes)}) · {item.file_version_id}
                    </option>
                  ))}
                </select>
                {openQuick && (
                  <div className="ch-card-subtle" style={{ marginTop: 6, gap: 8 }}>
                    <input
                      className="ch-input"
                      type="file"
                      onChange={async e => {
                        const file = e.target.files?.[0];
                        if (!file) return;
                        if (file.size > 65_536) {
                          setQuickError("environment_config_file_too_large");
                          return;
                        }
                        setQuickError("");
                        setQuickConfigText(await file.text());
                      }}
                    />
                    <textarea
                      className="ch-textarea ch-input-mono"
                      rows={4}
                      value={quickConfigText}
                      onChange={e => setQuickConfigText(e.target.value)}
                      placeholder="输入或导入 UTF-8 配置文本"
                    />
                    <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-primary"
                        disabled={quickBusy}
                        onClick={() => void handleQuickConfigSave(slotName)}
                      >
                        {quickBusy ? "保存中…" : "保存并选用"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {quickError && <ErrorNotice code={quickError} prefix="快捷保存失败" />}
    </>
  );
}
