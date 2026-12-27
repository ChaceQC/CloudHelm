import type { RefObject } from "react";
import { formatBytes } from "../../lib/format";
import { IconPlus } from "../Icons";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import type {
  ConfigSlotSuggestion,
  RotatingSecretState,
  SecretSlotSuggestion,
} from "./useEnvironmentSecrets";

export function SecretEditorForm({
  bindingId,
  formRef,
  inputRef,
  textareaRef,
  fileInputRef,
  secretKind,
  secretName,
  secretValue,
  secretMultiline,
  secretFileBase64,
  secretFilename,
  secretFileSize,
  rotatingSecret,
  secretSlots,
  activeSecretNames,
  saving,
  submitDisabled,
  manageDisabledReason,
  error,
  onKindChange,
  onNameChange,
  onValueChange,
  onMultilineChange,
  onFileChange,
  onApplySlot,
  onCancelRotate,
  onSubmit,
}: {
  bindingId: string;
  formRef: RefObject<HTMLFormElement | null>;
  inputRef: RefObject<HTMLInputElement | null>;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  fileInputRef: RefObject<HTMLInputElement | null>;
  secretKind: "env" | "file";
  secretName: string;
  secretValue: string;
  secretMultiline: boolean;
  secretFileBase64: string;
  secretFilename: string;
  secretFileSize: number;
  rotatingSecret: RotatingSecretState | null;
  secretSlots: SecretSlotSuggestion[];
  activeSecretNames: Set<string>;
  saving: boolean;
  submitDisabled: boolean;
  manageDisabledReason?: string;
  error: string;
  onKindChange: (next: "env" | "file") => void;
  onNameChange: (next: string) => void;
  onValueChange: (next: string) => void;
  onMultilineChange: (next: boolean) => void;
  onFileChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onApplySlot: (slot: SecretSlotSuggestion) => void;
  onCancelRotate: () => void;
  onSubmit: (e: React.FormEvent) => void;
}) {
  const secretListId = `env-secret-slots-${bindingId}`;
  return (
    <form ref={formRef} className="ch-form-stack ch-section" onSubmit={onSubmit}>
      <div className="ch-section-head">
        <strong>{rotatingSecret ? `轮换密钥：${rotatingSecret.name}` : "新增或轮换密钥"}</strong>
        {rotatingSecret && (
          <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={onCancelRotate}>
            取消轮换
          </button>
        )}
      </div>

      {rotatingSecret && (
        <Callout tone="info">
          正在为 <span className="ch-code-inline">{rotatingSecret.name}</span> 上传新版本（当前最新版本 v{rotatingSecret.currentVersion}）。提交后仅新增待用版本，不影响当前线上运行；需在「运行配置」选用并完成部署后生效。
        </Callout>
      )}

      {secretSlots.length > 0 && (
        <div className="ch-field">
          <span className="ch-field-label">当前版本声明的密钥槽位（点击快速填入，也可手填自定义名）</span>
          <div className="ch-slot-chips">
            {secretSlots.map(slot => {
              const configured = activeSecretNames.has(slot.name);
              const selected = secretName.trim() === slot.name;
              return (
                <button
                  key={slot.name}
                  type="button"
                  className={`ch-slot-chip${selected ? " active" : ""}`}
                  title={`类型：${slot.kind === "env" ? "环境变量" : "机密文件"}；目标：${slot.target || "—"}${slot.services.length ? `；服务：${slot.services.join("、")}` : ""}`}
                  onClick={() => onApplySlot(slot)}
                >
                  <span>{slot.name}</span>
                  <span className="ch-muted">{slot.kind === "env" ? "env" : "file"}</span>
                  <span>{configured ? "✓" : "缺"}</span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">密钥类型</span>
          <select
            className="ch-select"
            value={secretKind}
            onChange={e => onKindChange(e.target.value as "env" | "file")}
          >
            <option value="env">环境变量（文本）</option>
            <option value="file">机密文件（证书 / 密钥文件，≤ 256 KiB）</option>
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">密钥名称</span>
          <input
            className="ch-input ch-input-mono"
            list={secretSlots.length > 0 ? secretListId : undefined}
            value={secretName}
            onChange={e => onNameChange(e.target.value)}
            placeholder={secretKind === "env" ? "例如 OPENAI_API_KEY" : "例如 tls_cert"}
            required
          />
          {secretSlots.length > 0 && (
            <datalist id={secretListId}>
              {secretSlots.map(s => (
                <option key={s.name} value={s.name}>
                  {s.kind === "env" ? "环境变量" : "机密文件"}{s.services.length ? ` · ${s.services.join("/")}` : ""}
                </option>
              ))}
            </datalist>
          )}
        </label>
      </div>

      {secretKind === "env" ? (
        <div className="ch-field">
          <div className="ch-section-head">
            <span className="ch-field-label">密钥值（提交后立即清空）</span>
            <label className="ch-check">
              <input
                type="checkbox"
                checked={secretMultiline}
                onChange={e => onMultilineChange(e.target.checked)}
              />
              <span>多行文本（证书 / 私钥）</span>
            </label>
          </div>
          {secretMultiline ? (
            <textarea
              ref={textareaRef}
              className="ch-textarea ch-input-mono"
              rows={5}
              autoComplete="off"
              spellCheck={false}
              value={secretValue}
              onChange={e => onValueChange(e.target.value)}
              placeholder="粘贴多行环境变量密钥（如 PEM 证书或私钥）"
              required
            />
          ) : (
            <input
              ref={inputRef}
              className="ch-input ch-input-mono"
              type="password"
              autoComplete="off"
              value={secretValue}
              onChange={e => onValueChange(e.target.value)}
              placeholder={rotatingSecret ? `输入 ${rotatingSecret.name} 的新值` : "输入环境变量密钥值"}
              required
            />
          )}
          <span className="ch-field-hint">支持单行密码或多行文本，禁止空值与空字节。</span>
        </div>
      ) : (
        <label className="ch-field">
          <span className="ch-field-label">选择机密文件（非空，≤ 256 KiB）</span>
          <input
            ref={fileInputRef}
            className="ch-input"
            type="file"
            onChange={onFileChange}
            required={!secretFileBase64}
          />
          {secretFilename && (
            <span className="ch-field-hint">已选文件：{secretFilename}（{formatBytes(secretFileSize)}）</span>
          )}
        </label>
      )}

      {error && <ErrorNotice code={error} prefix="保存密钥失败" />}

      <div className="ch-row-end">
        <ActionButton
          type="submit"
          size="sm"
          variant="primary"
          disabled={submitDisabled}
          disabledReason={manageDisabledReason}
        >
          <IconPlus size={12} />
          <span>{saving ? "加密保存中…" : rotatingSecret ? "保存轮换版本" : "保存新版本"}</span>
        </ActionButton>
      </div>
    </form>
  );
}

export function ConfigFileEditorForm({
  bindingId,
  formRef,
  textareaRef,
  fileInputRef,
  slotName,
  configText,
  configSlots,
  configuredSlotNames,
  canManage,
  saving,
  manageDisabledReason,
  error,
  onSlotNameChange,
  onConfigTextChange,
  onFileChange,
  onApplySlot,
  onSubmit,
}: {
  bindingId: string;
  formRef: RefObject<HTMLFormElement | null>;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  fileInputRef: RefObject<HTMLInputElement | null>;
  slotName: string;
  configText: string;
  configSlots: ConfigSlotSuggestion[];
  configuredSlotNames: Set<string>;
  canManage: boolean;
  saving: boolean;
  manageDisabledReason?: string;
  error: string;
  onSlotNameChange: (next: string) => void;
  onConfigTextChange: (next: string) => void;
  onFileChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onApplySlot: (slot: ConfigSlotSuggestion) => void;
  onSubmit: (e: React.FormEvent) => void;
}) {
  const configListId = `env-config-slots-${bindingId}`;
  return (
    <form ref={formRef} className="ch-form-stack ch-section" onSubmit={onSubmit}>
      <strong>上传或更新配置文件</strong>

      {configSlots.length > 0 && (
        <div className="ch-field">
          <span className="ch-field-label">当前版本声明的配置文件槽位（点击快速填入，也可手填自定义槽位）</span>
          <div className="ch-slot-chips">
            {configSlots.map(slot => {
              const configured = configuredSlotNames.has(slot.name);
              const selected = slotName.trim() === slot.name;
              return (
                <button
                  key={slot.name}
                  type="button"
                  className={`ch-slot-chip${selected ? " active" : ""}`}
                  title={`挂载路径：${slot.target || "—"}${slot.services.length ? `；服务：${slot.services.join("、")}` : ""}${slot.required ? "（必填）" : "（可选）"}`}
                  onClick={() => onApplySlot(slot)}
                >
                  <span>{slot.name}</span>
                  <span>{configured ? "✓" : slot.required ? "缺" : "选"}</span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">槽位名称</span>
          <input
            className="ch-input ch-input-mono"
            list={configSlots.length > 0 ? configListId : undefined}
            value={slotName}
            onChange={e => onSlotNameChange(e.target.value)}
            placeholder="例如 app_config"
            required
          />
          {configSlots.length > 0 && (
            <datalist id={configListId}>
              {configSlots.map(s => (
                <option key={s.name} value={s.name}>
                  {s.target || "配置文件"}{s.services.length ? ` · ${s.services.join("/")}` : ""}
                </option>
              ))}
            </datalist>
          )}
        </label>
        <label className="ch-field">
          <span className="ch-field-label">从本地文件载入（可选，非空且 ≤ 64 KiB）</span>
          <input ref={fileInputRef} className="ch-input" type="file" onChange={onFileChange} />
        </label>
      </div>

      <label className="ch-field">
        <span className="ch-field-label">配置文件内容（UTF-8）</span>
        <textarea
          ref={textareaRef}
          className="ch-textarea ch-input-mono"
          rows={5}
          value={configText}
          onChange={e => onConfigTextChange(e.target.value)}
          placeholder="在此编辑配置文件内容，或通过上方选择本地文件导入"
        />
      </label>

      {error && <ErrorNotice code={error} prefix="保存配置文件失败" />}

      <div className="ch-row-end">
        <ActionButton
          type="submit"
          size="sm"
          variant="primary"
          disabled={!canManage || saving || !slotName.trim()}
          disabledReason={manageDisabledReason}
        >
          <IconPlus size={12} />
          <span>{saving ? "保存中…" : "保存配置文件版本"}</span>
        </ActionButton>
      </div>
    </form>
  );
}
