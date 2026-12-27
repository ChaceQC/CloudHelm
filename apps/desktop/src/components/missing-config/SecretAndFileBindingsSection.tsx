import { useState } from "react";
import { formatBytes } from "../../lib/format";
import type {
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentSecretView,
  MissingConfigFileSlot,
  MissingSecretSlot,
} from "../../types";
import { bytesToBase64 } from "../EnvironmentSecretsPanel";

export function SecretAndFileBindingsSection({
  secretSlots,
  configSlots,
  hubSecrets,
  hubConfigFiles,
  secrets,
  configFiles,
  disabledReason,
  quickBusy,
  onSelectSecret,
  onSelectConfigFile,
  onQuickSaveSecret,
  onQuickSaveConfigFile,
  onError,
}: {
  secretSlots: MissingSecretSlot[];
  configSlots: MissingConfigFileSlot[];
  hubSecrets: EnvironmentSecretView[];
  hubConfigFiles: EnvironmentConfigFileView[];
  secrets: Record<string, string>;
  configFiles: Record<string, EnvironmentConfigFileRef>;
  disabledReason?: string;
  quickBusy: boolean;
  onSelectSecret: (slotName: string, secretRef: string) => void;
  onSelectConfigFile: (slotName: string, picked: EnvironmentConfigFileView | undefined) => void;
  onQuickSaveSecret: (
    slotName: string,
    kind: "env" | "file",
    payload: { text: string; fileB64: string; filename: string },
  ) => Promise<boolean>;
  onQuickSaveConfigFile: (slotName: string, contentUtf8: string) => Promise<boolean>;
  onError: (code: string) => void;
}) {
  const [quickSecretSlot, setQuickSecretSlot] = useState<string | null>(null);
  const [quickSecretText, setQuickSecretText] = useState("");
  const [quickSecretMultiline, setQuickSecretMultiline] = useState(false);
  const [quickSecretFileB64, setQuickSecretFileB64] = useState("");
  const [quickSecretFilename, setQuickSecretFilename] = useState("");
  const [quickConfigSlot, setQuickConfigSlot] = useState<string | null>(null);
  const [quickConfigText, setQuickConfigText] = useState("");

  const resetQuickSecret = () => {
    setQuickSecretSlot(null);
    setQuickSecretText("");
    setQuickSecretMultiline(false);
    setQuickSecretFileB64("");
    setQuickSecretFilename("");
  };

  return (
    <>
      {secretSlots.map(slot => {
        const matchingSecrets = hubSecrets.filter(item => item.kind === slot.kind);
        const fallbackRefs = slot.available_secret_refs ?? [];
        const selectedSecretRef = secrets[slot.name] ?? "";
        const hasSelectedSecretOption = !selectedSecretRef || (
          matchingSecrets.length > 0
            ? matchingSecrets.some(item => item.secret_ref === selectedSecretRef)
            : fallbackRefs.includes(selectedSecretRef)
        );
        const openQuick = quickSecretSlot === slot.name;

        return (
          <div className="ch-field" key={slot.name}>
            <div className="ch-section-head">
              <span className="ch-field-label">
                <span className="ch-row ch-row-wrap">
                  <span className="ch-mono">{slot.name}</span>
                  <span className="ch-code-tag">{slot.kind === "env" ? "环境变量" : "机密文件"}</span>
                  <span className="ch-muted">{slot.services.join("、")} · {slot.target}</span>
                </span>
              </span>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={!!disabledReason}
                onClick={() => {
                  if (openQuick) resetQuickSecret();
                  else {
                    setQuickSecretSlot(slot.name);
                    setQuickSecretText("");
                    setQuickSecretMultiline(false);
                    setQuickSecretFileB64("");
                    setQuickSecretFilename("");
                  }
                  onError("");
                }}
              >
                {openQuick ? "收起" : slot.kind === "env" ? "去录入" : "去上传"}
              </button>
            </div>
            <select
              className="ch-select ch-input-mono"
              value={selectedSecretRef}
              onChange={e => onSelectSecret(slot.name, e.target.value)}
              required
            >
              <option value="">
                {matchingSecrets.length || fallbackRefs.length ? "选择 Hub 已登记的密钥版本" : "尚未登记该类型密钥，点右侧按钮录入"}
              </option>
              {!hasSelectedSecretOption && <option value={selectedSecretRef}>{selectedSecretRef}</option>}
              {matchingSecrets.length > 0
                ? matchingSecrets.map(item => (
                  <option key={item.secret_version_id} value={item.secret_ref}>
                    {item.name} v{item.version}{item.filename ? ` (${item.filename})` : ""} · {item.secret_ref}
                  </option>
                ))
                : fallbackRefs.map(ref => <option key={ref} value={ref}>{ref}</option>)}
            </select>
            {openQuick && (
              <div className="ch-card-subtle ch-stack-sm ch-mt-xs">
                {slot.kind === "env" ? (
                  <>
                    <label className="ch-check">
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
                        onError("environment_secret_too_large");
                        return;
                      }
                      onError("");
                      setQuickSecretFileB64(bytesToBase64(new Uint8Array(await file.arrayBuffer())));
                      setQuickSecretFilename(file.name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 255));
                    }}
                  />
                )}
                <div className="ch-row-end">
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm ch-btn-primary"
                    disabled={quickBusy || (slot.kind === "env" ? !quickSecretText : !quickSecretFileB64)}
                    onClick={async () => {
                      const ok = await onQuickSaveSecret(slot.name, slot.kind, {
                        text: quickSecretText,
                        fileB64: quickSecretFileB64,
                        filename: quickSecretFilename,
                      });
                      if (ok) resetQuickSecret();
                    }}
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
        const selectedFileId = configFiles[slot.name]?.file_version_id ?? "";
        const hasSelectedFileOption = !selectedFileId || list.some(item => item.file_version_id === selectedFileId);
        const openQuick = quickConfigSlot === slot.name;

        return (
          <div className="ch-field" key={slot.name}>
            <div className="ch-section-head">
              <span className="ch-field-label">
                <span className="ch-row ch-row-wrap">
                  <span className="ch-mono">{slot.name}</span>
                  <span className="ch-code-tag">配置文件</span>
                  <span className="ch-muted">{slot.services.join("、")} · {slot.target}</span>
                </span>
              </span>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={!!disabledReason}
                onClick={() => {
                  setQuickConfigSlot(openQuick ? null : slot.name);
                  setQuickConfigText("");
                  onError("");
                }}
              >
                {openQuick ? "收起" : "去上传"}
              </button>
            </div>
            <select
              className="ch-select ch-input-mono"
              value={selectedFileId}
              onChange={e => onSelectConfigFile(
                slot.name,
                hubConfigFiles.find(item => item.file_version_id === e.target.value),
              )}
              required
            >
              <option value="">{list.length ? "选择配置文件版本" : "尚未上传配置文件，点右侧按钮上传"}</option>
              {!hasSelectedFileOption && <option value={selectedFileId}>{selectedFileId}</option>}
              {list.map(item => (
                <option key={item.file_version_id} value={item.file_version_id}>
                  {item.slot_name} v{item.version} ({formatBytes(item.size_bytes)}) · {item.file_version_id}
                </option>
              ))}
            </select>
            {openQuick && (
              <div className="ch-card-subtle ch-stack-sm ch-mt-xs">
                <input
                  className="ch-input"
                  type="file"
                  onChange={async e => {
                    const file = e.target.files?.[0];
                    if (!file) return;
                    if (file.size > 65_536) {
                      onError("environment_config_file_too_large");
                      return;
                    }
                    onError("");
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
                <div className="ch-row-end">
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm ch-btn-primary"
                    disabled={quickBusy}
                    onClick={async () => {
                      const ok = await onQuickSaveConfigFile(slot.name, quickConfigText);
                      if (ok) {
                        setQuickConfigSlot(null);
                        setQuickConfigText("");
                      }
                    }}
                  >
                    {quickBusy ? "保存中…" : "保存并回填"}
                  </button>
                </div>
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}
