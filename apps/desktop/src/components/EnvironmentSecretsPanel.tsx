import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { formatBytes } from "../lib/format";
import type {
  EnvironmentConfigFileListView, EnvironmentConfigFileView,
  EnvironmentSecretListView, EnvironmentSecretView,
} from "../types";
import type { Hub } from "../useHub";
import { IconPlus, IconRefresh } from "./Icons";
import { ActionButton, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const MAX_SECRET_BYTES = 262_144;
const MAX_CONFIG_FILE_BYTES = 65_536;

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function EnvironmentSecretsPanel({
  hub,
  projectId,
  bindingId,
  onChanged,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  onChanged?: () => void;
}) {
  const [secrets, setSecrets] = useState<EnvironmentSecretView[]>([]);
  const [configFiles, setConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);

  // Add/rotate secret form
  const [secretKind, setSecretKind] = useState<"env" | "file">("env");
  const [secretName, setSecretName] = useState("");
  const [secretValue, setSecretValue] = useState("");
  const [secretMultiline, setSecretMultiline] = useState(false);
  const [secretFileBase64, setSecretFileBase64] = useState("");
  const [secretFilename, setSecretFilename] = useState("");
  const [secretFileSize, setSecretFileSize] = useState(0);
  const [savingSecret, setSavingSecret] = useState(false);
  const [secretError, setSecretError] = useState("");
  const [revokingId, setRevokingId] = useState("");
  const secretFileInputRef = useRef<HTMLInputElement | null>(null);

  // Add/update config file form
  const [slotName, setSlotName] = useState("");
  const [configText, setConfigText] = useState("");
  const [savingConfig, setSavingConfig] = useState(false);
  const [configError, setConfigError] = useState("");
  const configFileInputRef = useRef<HTMLInputElement | null>(null);

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const basePath = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError("");
    void Promise.all([
      hub.query<EnvironmentSecretListView>(`${basePath}/secrets`, () => active),
      hub.query<EnvironmentConfigFileListView>(`${basePath}/config-files`, () => active),
    ])
      .then(([secRes, cfgRes]) => {
        if (!active) return;
        setSecrets(secRes.items);
        setConfigFiles(cfgRes.items);
      })
      .catch(reason => {
        if (!sessionChanged(reason) && active) setLoadError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [basePath, hub.generation, reload]);

  const handleSelectSecretFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setSecretError("");
    const file = e.target.files?.[0];
    if (!file) {
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      return;
    }
    if (file.size === 0 || file.size > MAX_SECRET_BYTES) {
      setSecretError("environment_secret_too_large");
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
      return;
    }
    const buf = await file.arrayBuffer();
    setSecretFileBase64(bytesToBase64(new Uint8Array(buf)));
    setSecretFilename(file.name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 255) || "secret.bin");
    setSecretFileSize(file.size);
  };

  const handleSelectConfigFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setConfigError("");
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > MAX_CONFIG_FILE_BYTES) {
      setConfigError("environment_config_file_too_large");
      if (configFileInputRef.current) configFileInputRef.current.value = "";
      return;
    }
    const text = await file.text();
    setConfigText(text);
    if (!slotName.trim()) {
      const inferred = file.name.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 64);
      if (inferred) setSlotName(inferred);
    }
  };

  const handleSaveSecret = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || savingSecret) return;
    setSecretError("");
    const name = secretName.trim();
    if (!name) return;
    const body = secretKind === "env"
      ? { name, kind: "env", value: secretValue }
      : { name, kind: "file", content_base64: secretFileBase64, filename: secretFilename || undefined };
    setSavingSecret(true);
    try {
      await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
      setSecretName("");
      setSecretValue("");
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
      setReload(n => n + 1);
      onChanged?.();
    } catch (reason) {
      setSecretError(codeOf(reason));
    } finally {
      setSavingSecret(false);
    }
  };

  const handleRevokeSecret = async (secretVersionId: string) => {
    if (!canManage || revokingId) return;
    setSecretError("");
    setRevokingId(secretVersionId);
    try {
      await hub.submitSecret<EnvironmentSecretView>(
        `${basePath}/secrets/${encodeURIComponent(secretVersionId)}/revoke`,
        {},
      );
      setReload(n => n + 1);
      onChanged?.();
    } catch (reason) {
      setSecretError(codeOf(reason));
    } finally {
      setRevokingId("");
    }
  };

  const handleSaveConfigFile = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || savingConfig) return;
    setConfigError("");
    const slot = slotName.trim();
    if (!slot) return;
    setSavingConfig(true);
    try {
      await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
        slot_name: slot,
        content_utf8: configText,
      });
      setSlotName("");
      setConfigText("");
      if (configFileInputRef.current) configFileInputRef.current.value = "";
      setReload(n => n + 1);
      onChanged?.();
    } catch (reason) {
      setConfigError(codeOf(reason));
    } finally {
      setSavingConfig(false);
    }
  };

  const secretSubmitDisabled = !canManage
    || savingSecret
    || !secretName.trim()
    || (secretKind === "env" ? !secretValue : !secretFileBase64);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="ch-section-head">
        <strong>Hub 托管的密钥与配置文件</strong>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={loading}
          onClick={() => setReload(n => n + 1)}
        >
          <IconRefresh size={12} />
          <span>刷新</span>
        </button>
      </div>

      {loadError && <ErrorNotice code={loadError} prefix="读取环境密钥或配置文件失败" />}

      <section className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div className="ch-section-head">
          <strong>环境密钥（{secrets.length}）</strong>
          <span className="ch-muted" style={{ fontSize: 12 }}>每次更新生成新版本，旧版本保持可追溯</span>
        </div>

        {secrets.length === 0 ? (
          <span className="ch-muted" style={{ fontSize: 12 }}>当前环境还没有登记密钥。</span>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {secrets.map(item => (
              <div
                key={item.secret_version_id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  flexWrap: "wrap",
                  padding: "8px 10px",
                  borderRadius: 8,
                  border: "1px solid var(--border-subtle)",
                }}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span className="ch-mono" style={{ fontWeight: 600 }}>{item.name}</span>
                    <span className="ch-code-tag">v{item.version}</span>
                    <span className="ch-code-tag">{item.kind === "env" ? "环境变量" : "机密文件"}</span>
                    {item.filename && <span className="ch-mono ch-muted" style={{ fontSize: 12 }}>{item.filename}</span>}
                    <StatusBadge
                      value={item.revoked_at ? "failed" : "passed"}
                      label={item.revoked_at ? "已撤销" : "可用"}
                    />
                  </div>
                  <div className="ch-muted" style={{ fontSize: 11, display: "flex", gap: 10, flexWrap: "wrap" }}>
                    <span className="ch-mono">{item.secret_ref}</span>
                    <span>{formatBytes(item.size_bytes)}</span>
                    <span className="ch-mono">{item.content_sha256.slice(0, 19)}…</span>
                    <span><TimeText value={item.created_at} /></span>
                  </div>
                </div>
                {!item.revoked_at && (
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={!canManage || revokingId === item.secret_version_id}
                    disabledReason={manageDisabledReason}
                    onClick={() => void handleRevokeSecret(item.secret_version_id)}
                  >
                    {revokingId === item.secret_version_id ? "撤销中…" : "撤销"}
                  </ActionButton>
                )}
              </div>
            ))}
          </div>
        )}

        <form className="ch-form-stack" onSubmit={handleSaveSecret} style={{ paddingTop: 8, borderTop: "1px solid var(--border-subtle)" }}>
          <strong style={{ fontSize: 13 }}>新增或轮换密钥</strong>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">密钥类型</span>
              <select
                className="ch-select"
                value={secretKind}
                onChange={e => {
                  const next = e.target.value as "env" | "file";
                  setSecretKind(next);
                  setSecretValue("");
                  setSecretFileBase64("");
                  setSecretFilename("");
                  setSecretFileSize(0);
                  setSecretError("");
                  if (secretFileInputRef.current) secretFileInputRef.current.value = "";
                }}
              >
                <option value="env">环境变量（文本）</option>
                <option value="file">机密文件（证书 / 密钥文件，≤ 256 KiB）</option>
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">密钥名称</span>
              <input
                className="ch-input ch-input-mono"
                value={secretName}
                onChange={e => setSecretName(e.target.value)}
                placeholder={secretKind === "env" ? "例如 OPENAI_API_KEY" : "例如 tls_cert"}
                required
              />
            </label>
          </div>

          {secretKind === "env" ? (
            <div className="ch-field">
              <div className="ch-section-head">
                <span className="ch-field-label">密钥值（提交后立即清空）</span>
                <label className="ch-check" style={{ fontSize: 12 }}>
                  <input
                    type="checkbox"
                    checked={secretMultiline}
                    onChange={e => setSecretMultiline(e.target.checked)}
                  />
                  <span>多行文本（证书 / 私钥）</span>
                </label>
              </div>
              {secretMultiline ? (
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={5}
                  autoComplete="off"
                  spellCheck={false}
                  value={secretValue}
                  onChange={e => setSecretValue(e.target.value)}
                  placeholder="粘贴多行环境变量密钥（如 PEM 证书或私钥）"
                  required
                />
              ) : (
                <input
                  className="ch-input ch-input-mono"
                  type="password"
                  autoComplete="off"
                  value={secretValue}
                  onChange={e => setSecretValue(e.target.value)}
                  placeholder="输入环境变量密钥值"
                  required
                />
              )}
              <span className="ch-field-hint">支持单行密码或多行文本，仅禁止空值与空字节。</span>
            </div>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">选择机密文件（≤ 256 KiB）</span>
              <input
                ref={secretFileInputRef}
                className="ch-input"
                type="file"
                onChange={e => void handleSelectSecretFile(e)}
                required={!secretFileBase64}
              />
              {secretFilename && (
                <span className="ch-field-hint">
                  已选文件：{secretFilename}（{formatBytes(secretFileSize)}）
                </span>
              )}
            </label>
          )}

          {secretError && <ErrorNotice code={secretError} prefix="保存密钥失败" />}

          <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              size="sm"
              variant="primary"
              disabled={secretSubmitDisabled}
              disabledReason={manageDisabledReason}
            >
              <IconPlus size={12} />
              <span>{savingSecret ? "加密保存中…" : "保存新版本"}</span>
            </ActionButton>
          </div>
        </form>
      </section>

      <section className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div className="ch-section-head">
          <strong>环境配置文件（{configFiles.length}）</strong>
          <span className="ch-muted" style={{ fontSize: 12 }}>非机密 UTF-8 文本，最大 64 KiB，按槽位挂载为只读文件</span>
        </div>

        {configFiles.length === 0 ? (
          <span className="ch-muted" style={{ fontSize: 12 }}>当前环境还没有上传配置文件。</span>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {configFiles.map(item => (
              <details
                key={item.file_version_id}
                style={{
                  padding: "8px 10px",
                  borderRadius: 8,
                  border: "1px solid var(--border-subtle)",
                }}
              >
                <summary style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span className="ch-mono" style={{ fontWeight: 600 }}>{item.slot_name}</span>
                  <span className="ch-code-tag">v{item.version}</span>
                  <span className="ch-mono ch-muted" style={{ fontSize: 11 }}>{item.file_version_id}</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{formatBytes(item.size_bytes)}</span>
                  <span className="ch-mono ch-muted" style={{ fontSize: 11 }}>{item.content_sha256.slice(0, 19)}…</span>
                  <span className="ch-muted" style={{ fontSize: 11 }}><TimeText value={item.created_at} /></span>
                </summary>
                <pre
                  className="ch-mono"
                  style={{
                    margin: "8px 0 0",
                    padding: 8,
                    borderRadius: 6,
                    background: "var(--surface-0)",
                    fontSize: 11,
                    maxHeight: 200,
                    overflow: "auto",
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {item.content_utf8}
                </pre>
              </details>
            ))}
          </div>
        )}

        <form className="ch-form-stack" onSubmit={handleSaveConfigFile} style={{ paddingTop: 8, borderTop: "1px solid var(--border-subtle)" }}>
          <strong style={{ fontSize: 13 }}>上传或更新配置文件</strong>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">槽位名称</span>
              <input
                className="ch-input ch-input-mono"
                value={slotName}
                onChange={e => setSlotName(e.target.value)}
                placeholder="例如 app_config"
                required
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">从本地文件载入（可选，≤ 64 KiB）</span>
              <input
                ref={configFileInputRef}
                className="ch-input"
                type="file"
                onChange={e => void handleSelectConfigFile(e)}
              />
            </label>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">配置文件内容（UTF-8）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={5}
              value={configText}
              onChange={e => setConfigText(e.target.value)}
              placeholder="在此编辑配置文件内容，或通过上方选择本地文件导入"
            />
          </label>

          {configError && <ErrorNotice code={configError} prefix="保存配置文件失败" />}

          <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              size="sm"
              variant="primary"
              disabled={!canManage || savingConfig || !slotName.trim()}
              disabledReason={manageDisabledReason}
            >
              <IconPlus size={12} />
              <span>{savingConfig ? "保存中…" : "保存配置文件版本"}</span>
            </ActionButton>
          </div>
        </form>
      </section>
    </div>
  );
}
