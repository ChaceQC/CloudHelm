import { useEffect, useMemo, useState } from "react";
import { codeOf } from "../api";
import { formatBytes } from "../lib/format";
import type {
  EnvironmentConfigFileListView, EnvironmentConfigFileRef, EnvironmentConfigFileView,
  EnvironmentSecretListView, EnvironmentSecretView,
  MissingConfigFileSlot, MissingParameterSlot, MissingSecretSlot,
  PrepareDeploymentResult, RegistryImageSource,
} from "../types";
import type { Hub } from "../useHub";
import { bytesToBase64 } from "./EnvironmentSecretsPanel";
import { ActionButton, ErrorNotice } from "./Primitives";

export function MissingConfigForm({
  hub,
  projectId,
  bindingId,
  releaseId,
  missingParameters,
  missingSecretSlots,
  missingConfigFiles = [],
  registrySources,
  allowDatabaseRestart = false,
  disabledReason,
  submitLabel = "保存并生成计划",
  onPrepared,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  releaseId: string;
  missingParameters: MissingParameterSlot[];
  missingSecretSlots: MissingSecretSlot[] | undefined;
  missingConfigFiles?: MissingConfigFileSlot[];
  registrySources?: RegistryImageSource[];
  allowDatabaseRestart?: boolean;
  disabledReason?: string;
  submitLabel?: string;
  onPrepared?: (result: PrepareDeploymentResult) => void;
}) {
  const secretSlots = missingSecretSlots ?? [];
  const configSlots = missingConfigFiles ?? [];
  const [params, setParams] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const slot of missingParameters) {
      init[slot.name] = slot.allowed_values?.[0] ?? (slot.kind === "boolean" ? "false" : "");
    }
    return init;
  });
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [configFiles, setConfigFiles] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [reloadInputs, setReloadInputs] = useState(0);

  const [quickSecretSlot, setQuickSecretSlot] = useState<string | null>(null);
  const [quickSecretText, setQuickSecretText] = useState("");
  const [quickSecretMultiline, setQuickSecretMultiline] = useState(false);
  const [quickSecretFileB64, setQuickSecretFileB64] = useState("");
  const [quickSecretFilename, setQuickSecretFilename] = useState("");
  const [quickConfigSlot, setQuickConfigSlot] = useState<string | null>(null);
  const [quickConfigText, setQuickConfigText] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const basePath = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`;

  useEffect(() => {
    if (!projectId || !bindingId) return;
    let active = true;
    void hub.query<EnvironmentSecretListView>(`${basePath}/secrets`, () => active)
      .then(data => { if (active) setHubSecrets(data.items.filter(item => !item.revoked_at)); })
      .catch(() => {});
    void hub.query<EnvironmentConfigFileListView>(`${basePath}/config-files`, () => active)
      .then(data => { if (active) setHubConfigFiles(data.items); })
      .catch(() => {});
    return () => { active = false; };
  }, [basePath, projectId, bindingId, reloadInputs]);

  const incomplete = useMemo(() => {
    for (const slot of missingParameters) {
      if (!(params[slot.name] ?? "").trim()) return `请填写参数 ${slot.name}`;
    }
    for (const slot of secretSlots) {
      if (!(secrets[slot.name] ?? "").trim()) return `请为密钥槽位 ${slot.name} 选择或录入密钥`;
    }
    for (const slot of configSlots) {
      if (!configFiles[slot.name]?.file_version_id) return `请为配置文件槽位 ${slot.name} 选择或上传文件`;
    }
    return undefined;
  }, [missingParameters, secretSlots, configSlots, params, secrets, configFiles]);

  const handleQuickSecretSave = async (slotName: string, kind: "env" | "file") => {
    if (quickBusy) return;
    setError("");
    setQuickBusy(true);
    try {
      const body = kind === "env"
        ? { name: slotName, kind: "env", value: quickSecretText }
        : { name: slotName, kind: "file", content_base64: quickSecretFileB64, filename: quickSecretFilename || undefined };
      const created = await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
      setSecrets(prev => ({ ...prev, [slotName]: created.secret_ref }));
      setQuickSecretSlot(null);
      setQuickSecretText("");
      setQuickSecretMultiline(false);
      setQuickSecretFileB64("");
      setQuickSecretFilename("");
      setReloadInputs(n => n + 1);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setQuickBusy(false);
    }
  };

  const handleQuickConfigSave = async (slotName: string) => {
    if (quickBusy) return;
    setError("");
    setQuickBusy(true);
    try {
      const created = await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
        slot_name: slotName,
        content_utf8: quickConfigText,
      });
      setConfigFiles(prev => ({
        ...prev,
        [slotName]: { file_version_id: created.file_version_id, content_sha256: created.content_sha256 },
      }));
      setQuickConfigSlot(null);
      setQuickConfigText("");
      setReloadInputs(n => n + 1);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setQuickBusy(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason || incomplete) return;
    setError("");
    setSubmitting(true);
    const route = `${basePath}/prepare-deployment`;
    const body: Record<string, unknown> = {
      release_id: releaseId,
      parameters: params,
      secret_refs: secrets,
      config_files: configFiles,
    };
    if (registrySources && registrySources.length > 0) {
      body.registry_sources = registrySources;
    }
    if (allowDatabaseRestart) {
      body.allow_database_restart = true;
    }
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok && outcome.receipt) {
      const result = outcome.receipt.result as unknown as PrepareDeploymentResult;
      if (result.outcome === "planned") {
        void hub.refreshInbox();
        onPrepared?.(result);
      } else if (result.outcome === "config_needed") {
        setError("仍有缺失的参数、密钥或配置文件，请检查后重试");
        onPrepared?.(result);
      } else {
        setError(result.code || "生成部署计划未通过");
      }
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <form className="ch-form-stack" onSubmit={handleSubmit}>
      <div className="ch-form-stack">
        {missingParameters.map(slot => (
          <label className="ch-field" key={slot.name}>
            <span className="ch-field-label">
              {slot.name} <span className="ch-muted">({slot.services.join("、")} · {slot.kind})</span>
            </span>
            {slot.allowed_values && slot.allowed_values.length > 0 ? (
              <select
                className="ch-select"
                value={params[slot.name] ?? ""}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                required
              >
                {slot.allowed_values.map(val => <option key={val} value={val}>{val}</option>)}
              </select>
            ) : slot.kind === "boolean" ? (
              <select
                className="ch-select"
                value={params[slot.name] ?? "false"}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                required
              >
                <option value="false">false</option>
                <option value="true">true</option>
              </select>
            ) : (
              <input
                className="ch-input ch-input-mono"
                type={slot.kind === "integer" ? "number" : "text"}
                min={slot.min_value ?? undefined}
                max={slot.max_value ?? undefined}
                value={params[slot.name] ?? ""}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                placeholder={slot.kind === "url" ? "https://..." : "请输入参数值"}
                required
              />
            )}
          </label>
        ))}

        {secretSlots.map(slot => {
          const matchingSecrets = hubSecrets.filter(item => item.kind === slot.kind);
          const fallbackRefs = slot.available_secret_refs ?? [];
          const openQuick = quickSecretSlot === slot.name;
          return (
            <div className="ch-field" key={slot.name}>
              <div className="ch-section-head">
                <span className="ch-field-label">
                  <span className="ch-mono">{slot.name}</span>
                  <span className="ch-code-tag">{slot.kind === "env" ? "环境变量" : "机密文件"}</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{slot.services.join("、")} · {slot.target}</span>
                </span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={!!disabledReason}
                  onClick={() => {
                    setQuickSecretSlot(openQuick ? null : slot.name);
                    setQuickSecretText("");
                    setQuickSecretMultiline(false);
                    setQuickSecretFileB64("");
                    setQuickSecretFilename("");
                    setError("");
                  }}
                >
                  {openQuick ? "收起" : slot.kind === "env" ? "去录入" : "去上传"}
                </button>
              </div>
              <select
                className="ch-select ch-input-mono"
                value={secrets[slot.name] ?? ""}
                onChange={e => setSecrets(prev => ({ ...prev, [slot.name]: e.target.value }))}
                required
              >
                <option value="">
                  {matchingSecrets.length || fallbackRefs.length ? "选择 Hub 已登记的密钥版本" : "尚未登记该类型密钥，点右侧按钮录入"}
                </option>
                {matchingSecrets.length > 0
                  ? matchingSecrets.map(item => (
                    <option key={item.secret_version_id} value={item.secret_ref}>
                      {item.name} v{item.version}{item.filename ? ` (${item.filename})` : ""} · {item.secret_ref}
                    </option>
                  ))
                  : fallbackRefs.map(ref => <option key={ref} value={ref}>{ref}</option>)}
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
                          placeholder={`粘贴 ${slot.name} 的多行内容（如 PEM 证书或私钥）`}
                        />
                      ) : (
                        <input
                          className="ch-input ch-input-mono"
                          type="password"
                          autoComplete="off"
                          value={quickSecretText}
                          onChange={e => setQuickSecretText(e.target.value)}
                          placeholder={`输入 ${slot.name} 的值`}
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
                          setError("environment_secret_too_large");
                          return;
                        }
                        setError("");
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
                      onClick={() => void handleQuickSecretSave(slot.name, slot.kind)}
                    >
                      {quickBusy ? "保存中…" : "保存并回填"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}

        {configSlots.map(slot => {
          const matchingFiles = hubConfigFiles.filter(item => item.slot_name === slot.name);
          const list = matchingFiles.length > 0 ? matchingFiles : hubConfigFiles;
          const openQuick = quickConfigSlot === slot.name;
          return (
            <div className="ch-field" key={slot.name}>
              <div className="ch-section-head">
                <span className="ch-field-label">
                  <span className="ch-mono">{slot.name}</span>
                  <span className="ch-code-tag">配置文件</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{slot.services.join("、")} · {slot.target}</span>
                </span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={!!disabledReason}
                  onClick={() => {
                    setQuickConfigSlot(openQuick ? null : slot.name);
                    setQuickConfigText("");
                    setError("");
                  }}
                >
                  {openQuick ? "收起" : "去上传"}
                </button>
              </div>
              <select
                className="ch-select ch-input-mono"
                value={configFiles[slot.name]?.file_version_id ?? ""}
                onChange={e => {
                  const picked = hubConfigFiles.find(item => item.file_version_id === e.target.value);
                  setConfigFiles(prev => {
                    const next = { ...prev };
                    if (!picked) {
                      delete next[slot.name];
                    } else {
                      next[slot.name] = {
                        file_version_id: picked.file_version_id,
                        content_sha256: picked.content_sha256,
                      };
                    }
                    return next;
                  });
                }}
                required
              >
                <option value="">{list.length ? "选择配置文件版本" : "尚未上传配置文件，点右侧按钮上传"}</option>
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
                        setError("environment_config_file_too_large");
                        return;
                      }
                      setError("");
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
                      onClick={() => void handleQuickConfigSave(slot.name)}
                    >
                      {quickBusy ? "保存中…" : "保存并回填"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {error && <ErrorNotice code={error} prefix="生成部署计划失败" />}

      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
        <ActionButton
          type="submit"
          size="sm"
          variant="primary"
          disabled={submitting || !!disabledReason || !!incomplete}
          disabledReason={disabledReason ?? incomplete}
        >
          {submitting ? "正在生成并预检…" : submitLabel}
        </ActionButton>
      </div>
    </form>
  );
}
