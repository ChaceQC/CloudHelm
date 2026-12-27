import { useState } from "react";
import { codeOf, sessionChanged } from "../../api";
import type { GitCredentialView } from "../../types";
import type { Hub } from "../../useHub";
import { IconPlus } from "../Icons";
import { ActionButton, ErrorNotice, SegmentedControl } from "../Primitives";

export function CredentialPicker({
  hub,
  projectId,
  credentials,
  selectedId,
  onSelect,
  onReload,
  disabledReason,
}: {
  hub: Hub;
  projectId: string;
  credentials: GitCredentialView[];
  selectedId: string;
  onSelect: (id: string) => void;
  onReload: () => void;
  disabledReason?: string;
}) {
  const [creating, setCreating] = useState(false);
  const [kind, setKind] = useState<"https_basic" | "ssh_key">("https_basic");
  const [label, setLabel] = useState("");
  const [username, setUsername] = useState("");
  const [token, setToken] = useState("");
  const [privateKey, setPrivateKey] = useState("");
  const [knownHosts, setKnownHosts] = useState("");
  const [saving, setSaving] = useState(false);
  const [revokingId, setRevokingId] = useState("");
  const [credError, setCredError] = useState("");

  const activeCreds = credentials.filter(c => c.status === "active");

  const handleSave = async () => {
    setCredError("");
    setSaving(true);
    try {
      const body: Record<string, unknown> = kind === "https_basic"
        ? { kind, label: label.trim(), username: username.trim(), token }
        : {
            kind,
            label: label.trim(),
            private_key_pem: privateKey,
            ...(knownHosts.trim() ? { known_hosts: knownHosts.trim() } : {}),
          };
      const created = await hub.submitSecret<GitCredentialView>(
        `/api/projects/${encodeURIComponent(projectId)}/git-credentials`,
        body,
      );
      setLabel("");
      setUsername("");
      setToken("");
      setPrivateKey("");
      setKnownHosts("");
      setCreating(false);
      onSelect(created.credential_id);
      onReload();
    } catch (reason) {
      if (!sessionChanged(reason)) setCredError(codeOf(reason));
    } finally {
      setSaving(false);
    }
  };

  const handleRevoke = async (credentialId: string) => {
    setCredError("");
    setRevokingId(credentialId);
    try {
      await hub.submitSecret<GitCredentialView>(
        `/api/projects/${encodeURIComponent(projectId)}/git-credentials/${encodeURIComponent(credentialId)}/revoke`,
        {},
      );
      if (selectedId === credentialId) onSelect("");
      onReload();
    } catch (reason) {
      if (!sessionChanged(reason)) setCredError(codeOf(reason));
    } finally {
      setRevokingId("");
    }
  };

  const canSave = kind === "https_basic"
    ? !!(label.trim() && username.trim() && token)
    : !!(label.trim() && privateKey.trim());

  return (
    <div className="ch-stack-sm">
      <div className="ch-field">
        <div className="ch-field-label">
          <span>访问凭据（私有仓库可选）</span>
          <div className="ch-btn-group">
            {selectedId && (
              <button
                type="button"
                className="ch-preset-btn"
                disabled={!!revokingId || !!disabledReason}
                onClick={() => void handleRevoke(selectedId)}
              >
                {revokingId === selectedId ? "撤销中…" : "撤销所选凭据"}
              </button>
            )}
            <button
              type="button"
              className="ch-preset-btn"
              onClick={() => { setCreating(v => !v); setCredError(""); }}
            >
              <IconPlus size={11} />
              <span>{creating ? "取消新增" : "新增凭据"}</span>
            </button>
          </div>
        </div>
        <select className="ch-select" value={selectedId} onChange={e => onSelect(e.target.value)}>
          <option value="">公开仓库（不使用凭据）</option>
          {activeCreds.map(cred => (
            <option key={cred.credential_id} value={cred.credential_id}>
              [{cred.kind === "ssh_key" ? "SSH" : "HTTPS"}] {cred.label} · {cred.key_hint}
            </option>
          ))}
        </select>
      </div>

      {creating && (
        <div className="ch-card-subtle ch-stack-sm">
          <SegmentedControl
            ariaLabel="凭据类型"
            value={kind}
            onChange={setKind}
            options={[
              { value: "https_basic", label: "HTTPS 账号 / Token" },
              { value: "ssh_key", label: "SSH 私钥" },
            ]}
          />
          <label className="ch-field">
            <span className="ch-field-label">凭据名称</span>
            <input
              className="ch-input"
              value={label}
              onChange={e => setLabel(e.target.value)}
              placeholder="例如 GitHub 只读 Token"
            />
          </label>
          {kind === "https_basic" ? (
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">用户名</span>
                <input
                  className="ch-input ch-input-mono"
                  value={username}
                  onChange={e => setUsername(e.target.value)}
                  placeholder="git 或账号名"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">访问令牌（Token）</span>
                <input
                  type="password"
                  className="ch-input ch-input-mono"
                  value={token}
                  onChange={e => setToken(e.target.value)}
                  placeholder="加密存储，提交后不再回显"
                />
              </label>
            </div>
          ) : (
            <>
              <label className="ch-field">
                <span className="ch-field-label">SSH 私钥（PEM）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={4}
                  value={privateKey}
                  onChange={e => setPrivateKey(e.target.value)}
                  placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">known_hosts（可选，填写后校验主机指纹）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={2}
                  value={knownHosts}
                  onChange={e => setKnownHosts(e.target.value)}
                  placeholder="github.com ssh-ed25519 AAAAC3..."
                />
              </label>
            </>
          )}
          <div className="ch-row-end">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setCreating(false)} disabled={saving}>
              取消
            </button>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={saving || !!disabledReason || !canSave}
              disabledReason={disabledReason ?? (!canSave ? "请填写完整凭据信息" : undefined)}
              onClick={() => void handleSave()}
            >
              {saving ? "保存中…" : "加密保存凭据"}
            </ActionButton>
          </div>
        </div>
      )}
      {credError && <ErrorNotice code={credError} prefix="保存或撤销凭据失败" />}
    </div>
  );
}
