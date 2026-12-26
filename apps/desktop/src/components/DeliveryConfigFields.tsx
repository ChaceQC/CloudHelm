import { useMemo, useState } from "react";
import { codeOf } from "../api";
import { formatBytes, formatRelativeTime, shortenId } from "../lib/format";
import { useHubTime } from "../lib/hubTime";
import type {
  DeliverySummaryItem, EnvironmentConfigFileRef, EnvironmentConfigFileView,
  EnvironmentSecretView, EnvironmentView, ReleaseListItem, ResourceVector,
  TargetListItemView, Task,
} from "../types";
import type { Hub } from "../useHub";
import { DeploymentResourceFields } from "./DeploymentResourceFields";
import { bytesToBase64 } from "./EnvironmentSecretsPanel";
import { Callout, ErrorNotice, StatusBadge } from "./Primitives";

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

function formatReleaseOption(
  relObj: DeliverySummaryItem,
  relDetail: ReleaseListItem | undefined,
  taskTitleMap: Map<string, string>,
  nowMs: number,
): string {
  const seq = relDetail?.sequence_number != null ? `#${relDetail.sequence_number}` : "";
  const taskId = typeof relDetail?.value.task_id === "string" ? relDetail.value.task_id : "";
  const title = relDetail?.task_title
    || relObj.task_title
    || (taskId ? taskTitleMap.get(taskId) : undefined)
    || shortenId(relObj.object_id, 14, 6);
  const shortCommit = typeof relDetail?.value.source_commit === "string"
    ? relDetail.value.source_commit.slice(0, 8)
    : "";
  const createdAt = relDetail?.created_at ?? relObj.created_at;
  const relTime = createdAt ? formatRelativeTime(createdAt, nowMs)?.text : "";
  const parts = [seq ? `${seq} ${title}` : title];
  if (shortCommit) parts.push(shortCommit);
  if (relTime) parts.push(relTime);
  return parts.join(" · ");
}

export function DeliveryConfigFields({
  hub,
  projectId,
  environments,
  envDetails = [],
  releases,
  releaseItems = [],
  selectedTarget = null,
  bindingId,
  setBindingId,
  releaseId,
  setReleaseId,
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
  current,
  refresh,
  onInputsCreated,
}: {
  hub: Hub;
  projectId: string;
  environments: DeliverySummaryItem[];
  envDetails?: EnvironmentView[];
  releases: DeliverySummaryItem[];
  releaseItems?: ReleaseListItem[];
  selectedTarget?: TargetListItemView | null;
  bindingId: string;
  setBindingId: (v: string) => void;
  releaseId: string;
  setReleaseId: (v: string) => void;
  expectedCfgRev?: string;
  setExpectedCfgRev?: (v: string) => void;
  configRevId?: string;
  setConfigRevId?: (v: string) => void;
  envDetail: EnvironmentView | null;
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
  setResources: (value: ResourceVector | null) => void;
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
  const [quickFileWarning, setQuickFileWarning] = useState("");

  const nowMs = useHubTime(60_000);
  const envDetailMap = useMemo(
    () => new Map(envDetails.map(item => [item.object_id, item])),
    [envDetails],
  );
  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );
  const taskTitleMap = useMemo(
    () => new Map<string, string>((hub.tasks ?? []).map((t: Task) => [t.task_id, t.declaration.title])),
    [hub.tasks],
  );

  const activeSecrets = hubSecrets.filter(item => !item.revoked_at);
  const basePath = bindingId
    ? `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`
    : "";

  const handleQuickSecretSave = async (slotName: string, kind: "env" | "file") => {
    if (!basePath || quickBusy) return;
    setQuickError("");
    setQuickFileWarning("");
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
    setQuickFileWarning("");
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
          <span className="ch-field-label">目标环境</span>
          <select className="ch-select" value={bindingId} onChange={e => setBindingId(e.target.value)} required>
            {environments.length === 0 && <option value="">请先绑定目标环境</option>}
            {environments.map(env => {
              const detail = envDetailMap.get(env.object_id);
              const envName = detail?.value.environment_id ?? env.environment_id ?? shortenId(env.object_id, 14, 4);
              const targetName = detail?.value.target_id ?? env.target_id ?? "未绑定节点";
              return (
                <option key={env.object_id} value={env.object_id}>
                  {envName} · {targetName}
                </option>
              );
            })}
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">依据版本 (Release)</span>
          <select className="ch-select" value={releaseId} onChange={e => setReleaseId(e.target.value)} required>
            <option value="">{releases.length ? "请选择要发布的版本" : "请先创建 Release"}</option>
            {releases.map(rel => (
              <option key={rel.object_id} value={rel.object_id}>
                {formatReleaseOption(rel, releaseMap.get(rel.object_id), taskTitleMap, nowMs)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {selectedTarget && selectedTarget.heartbeat_status !== "online" && (
        <Callout
          tone="warn"
          title={selectedTarget.heartbeat_status === "never_observed" ? "目标节点尚未上报心跳" : "目标节点心跳过期，可能已离线"}
        >
          节点「{selectedTarget.target_id}」当前未在线，暂无法确认节点最新状态。请先检查节点 Remote Agent 连接后点「刷新节点状态」。
        </Callout>
      )}

      {envDetail && (
        <div className="ch-card-subtle" style={{ flexDirection: "row", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <span>节点观察：<StatusBadge value={String(envDetail.observation_status ?? "missing")} /></span>
          <span>当前配置修订：r{String(envDetail.config_revision ?? 0)}</span>
          <span>已托管密钥 {activeSecrets.length} 项</span>
          <span>配置文件 {hubConfigFiles.length} 项</span>
        </div>
      )}

      <DeploymentResourceFields
        value={resources}
        onChange={setResources}
        availableCapacity={envDetail?.available_capacity ?? null}
      />
      <div className="ch-section-head">
        <span className="ch-field-hint">
          {current ? "同一节点上的多个环境共享可用资源。" : "请确认节点在线后刷新节点状态。"}
        </span>
        <button className="ch-btn ch-btn-sm" type="button" onClick={refresh}>刷新节点状态</button>
      </div>

      {Object.keys(paramContract).length > 0 && (
        <div className="ch-card-subtle">
          <span className="ch-field-label">版本声明的运行参数</span>
          {Object.entries(paramContract).map(([slotName, slot]) => {
            const value = paramValues[slotName] ?? "";
            const onChange = (next: string) => setParamValues(p => ({ ...p, [slotName]: next }));
            return (
              <label className="ch-field" key={slotName}>
                <span className="ch-field-label">
                  <span className="ch-mono">{slotName}</span>
                  <span className="ch-muted" style={{ fontSize: 12 }}>{slot.services.join("、")} · {slot.target} · {slotHint(slot)}</span>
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
                    <span className="ch-muted" style={{ fontSize: 12 }}>{slot.services.join("、")} · {slot.target}</span>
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
                      setQuickFileWarning("");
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
                          if (file.size === 0) {
                            setQuickFileWarning("文件内容为空，不能上传空文件");
                            setQuickError("");
                            setQuickSecretFileB64("");
                            setQuickSecretFilename("");
                            return;
                          }
                          if (file.size > 262_144) {
                            setQuickFileWarning("");
                            setQuickError("environment_secret_too_large");
                            setQuickSecretFileB64("");
                            setQuickSecretFilename("");
                            return;
                          }
                          setQuickFileWarning("");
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
                    <span className="ch-muted" style={{ fontSize: 12 }}>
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
                      setQuickFileWarning("");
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
                        if (file.size === 0) {
                          setQuickFileWarning("文件内容为空，不能上传空文件");
                          setQuickError("");
                          return;
                        }
                        if (file.size > 65_536) {
                          setQuickFileWarning("");
                          setQuickError("environment_config_file_too_large");
                          return;
                        }
                        setQuickFileWarning("");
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

      {quickFileWarning && <Callout tone="danger">{quickFileWarning}</Callout>}
      {quickError && <ErrorNotice code={quickError} prefix="快捷保存失败" />}
    </>
  );
}
