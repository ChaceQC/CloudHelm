import { useEffect, useMemo, useState } from "react";
import {
  accountAvatarBackground,
  accountInitial,
  formatShortHubHost,
  isSavedSessionExpiredError,
} from "../../lib/accountVisuals";
import type { SavedAccount } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconDatabase, IconLink, IconTrash } from "../Icons";
import { StatusBadge } from "../Primitives";
import { AuthCredentialsForm, AuthErrorCallout } from "./AuthCredentialsForm";

export interface AccountLoginViewProps {
  hub: Hub;
  recentHubs: string[];
  onRecordRecentHub: (url: string) => void;
  onConnectedUrl: (url: string) => void;
  onOpenBackup: () => void;
  initialReloginAccount?: SavedAccount | null;
  onConsumeReloginAccount?: () => void;
}

interface FormPrefillState {
  baseUrl?: string;
  username?: string;
  error?: unknown;
  version: number;
  focusPasswordSignal: number;
}

export function AccountLoginView({
  hub,
  recentHubs,
  onRecordRecentHub,
  onConnectedUrl,
  onOpenBackup,
  initialReloginAccount,
  onConsumeReloginAccount,
}: AccountLoginViewProps) {
  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [forceForm, setForceForm] = useState(false);
  const [cardError, setCardError] = useState<unknown>(null);
  const [updatingAutoLogin, setUpdatingAutoLogin] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<SavedAccount | null>(null);
  const [removing, setRemoving] = useState(false);
  const [formPrefill, setFormPrefill] = useState<FormPrefillState>({
    version: 0,
    focusPasswordSignal: 0,
  });

  const savedAccounts = hub.savedAccounts ?? [];
  const selectedAccount = useMemo(
    () => savedAccounts.find(acc => acc.account_id === selectedAccountId) ?? savedAccounts[0] ?? null,
    [savedAccounts, selectedAccountId],
  );

  const openPasswordFormForAccount = (account: SavedAccount, error: unknown = null) => {
    setCardError(null);
    setForceForm(true);
    setFormPrefill(prev => ({
      baseUrl: account.base_url,
      username: account.username ?? "",
      error,
      version: prev.version + 1,
      focusPasswordSignal: prev.focusPasswordSignal + 1,
    }));
  };

  useEffect(() => {
    if (!initialReloginAccount) return;
    setSelectedAccountId(initialReloginAccount.account_id);
    openPasswordFormForAccount(initialReloginAccount, null);
    onConsumeReloginAccount?.();
  }, [initialReloginAccount, onConsumeReloginAccount]);

  const connecting = hub.connection === "connecting";

  // 1. 冷启动自动登录加载态
  if (hub.autoLoggingInAccount) {
    const acc = hub.autoLoggingInAccount;
    const avatarBg = accountAvatarBackground(acc.account_id || acc.user_id);
    return (
      <div className="ch-connect-center">
        <section className="ch-auth-card ch-qq-card" style={{ marginBlock: "auto" }}>
          <div className="ch-row-between">
            <div className="ch-connect-brand">
              <span className="ch-brand-mark" style={{ width: 28, height: 28, fontSize: 14 }}>云</span>
              <span className="ch-brand-name">CloudHelm</span>
            </div>
            <StatusBadge value="connecting" label="自动登录中" />
          </div>

          <div className="ch-qq-primary">
            <div className="ch-qq-avatar-wrap is-loading">
              <span className="ch-qq-avatar ch-qq-avatar-lg" style={{ background: avatarBg }}>
                {accountInitial(acc.display_name, acc.username)}
              </span>
            </div>
            <div className="ch-qq-identity">
              <h1 className="ch-qq-display-name">{acc.display_name}</h1>
              {acc.username && <span className="ch-qq-username">@{acc.username}</span>}
              <span className="ch-qq-hub-pill ch-mono" title={acc.base_url}>{acc.base_url}</span>
            </div>
            <p className="ch-qq-auto-text">正在登录…</p>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => { void hub.cancelAutoLogin(); }}
            >
              取消
            </button>
          </div>
        </section>
      </div>
    );
  }

  const handleSavedAccountLogin = async (account: SavedAccount) => {
    if (!account.has_saved_session) {
      hub.clearError();
      openPasswordFormForAccount(account, null);
      return;
    }
    setCardError(null);
    const res = await hub.loginSavedAccount(account.account_id);
    if (res.ok) {
      onRecordRecentHub(account.base_url);
      onConnectedUrl(account.base_url);
      return;
    }
    if (res.error && isSavedSessionExpiredError(res.error)) {
      openPasswordFormForAccount(account, res.error);
      return;
    }
    if (res.error) {
      setCardError(res.error);
    }
  };

  const handleToggleAutoLogin = async (account: SavedAccount, enabled: boolean) => {
    if (!account.has_saved_session || updatingAutoLogin) return;
    setUpdatingAutoLogin(true);
    setCardError(null);
    try {
      await hub.setAccountAutoLogin(account.account_id, enabled);
    } catch (reason) {
      setCardError(reason);
    } finally {
      setUpdatingAutoLogin(false);
    }
  };

  const handleConfirmRemove = async () => {
    if (!removeTarget || removing) return;
    setRemoving(true);
    setCardError(null);
    try {
      await hub.removeSavedAccount(removeTarget.account_id, {
        revokeRemote: true,
        purgeCache: true,
      });
      setRemoveTarget(null);
    } catch (reason) {
      setCardError(reason);
      setRemoveTarget(null);
    } finally {
      setRemoving(false);
    }
  };

  const openOtherAccountForm = () => {
    setCardError(null);
    hub.clearError();
    setForceForm(true);
    setFormPrefill(prev => ({
      baseUrl: selectedAccount?.base_url ?? recentHubs[0] ?? "http://127.0.0.1:19080",
      username: "",
      error: null,
      version: prev.version + 1,
      focusPasswordSignal: prev.focusPasswordSignal,
    }));
  };

  const showForm = forceForm || savedAccounts.length === 0 || !selectedAccount;

  // 2. QQ 风格已保存账号主视图
  if (!showForm && selectedAccount) {
    const avatarBg = accountAvatarBackground(selectedAccount.account_id || selectedAccount.user_id);
    const displayedCardError = cardError ?? (hub.error || null);

    return (
      <div className="ch-connect-center">
        <section className="ch-auth-card ch-qq-card" style={{ marginBlock: "auto" }}>
          <div className="ch-row-between">
            <div className="ch-connect-brand">
              <span className="ch-brand-mark" style={{ width: 28, height: 28, fontSize: 14 }}>云</span>
              <span className="ch-brand-name">CloudHelm</span>
            </div>
            <StatusBadge value={hub.connection} />
          </div>

          <div className="ch-qq-primary">
            <div className="ch-qq-avatar-wrap">
              <span className="ch-qq-avatar ch-qq-avatar-lg" style={{ background: avatarBg }}>
                {accountInitial(selectedAccount.display_name, selectedAccount.username)}
              </span>
            </div>

            <div className="ch-qq-identity">
              <h1 className="ch-qq-display-name">{selectedAccount.display_name}</h1>
              {selectedAccount.username && (
                <span className="ch-qq-username">@{selectedAccount.username}</span>
              )}
              <span className="ch-qq-hub-pill ch-mono" title={selectedAccount.base_url}>
                {selectedAccount.base_url}
              </span>
            </div>

            {!selectedAccount.has_saved_session && (
              <p className="ch-qq-status-hint">登录已失效，需重新输入密码</p>
            )}

            {displayedCardError && (
              <div style={{ width: "100%" }}>
                <AuthErrorCallout error={displayedCardError} />
              </div>
            )}

            <button
              type="button"
              className="ch-btn ch-btn-primary ch-qq-login-btn"
              disabled={connecting}
              onClick={() => { void handleSavedAccountLogin(selectedAccount); }}
            >
              <IconLink size={14} />
              <span>
                {connecting
                  ? "登录中…"
                  : selectedAccount.has_saved_session
                    ? "登录"
                    : "重新验证登录"}
              </span>
            </button>

            <div className="ch-qq-options-row">
              <label
                className={`ch-check ch-auth-option${!selectedAccount.has_saved_session ? " is-disabled" : ""}`}
                title={!selectedAccount.has_saved_session ? "重新登录后可开启自动登录" : undefined}
              >
                <input
                  type="checkbox"
                  checked={selectedAccount.auto_login}
                  disabled={!selectedAccount.has_saved_session || updatingAutoLogin || connecting}
                  onChange={e => { void handleToggleAutoLogin(selectedAccount, e.target.checked); }}
                />
                <span>启动时自动登录</span>
              </label>

              <button
                type="button"
                className="ch-qq-text-btn danger"
                disabled={connecting || removing}
                onClick={() => setRemoveTarget(selectedAccount)}
              >
                <IconTrash size={12} />
                <span>移除此账号</span>
              </button>
            </div>
          </div>

          {savedAccounts.length > 1 && (
            <div className="ch-qq-switcher">
              <div className="ch-qq-switcher-label">切换已保存账号</div>
              <div className="ch-qq-account-strip" role="listbox" aria-label="已保存账号列表">
                {savedAccounts.map(acc => {
                  const active = acc.account_id === selectedAccount.account_id;
                  const bg = accountAvatarBackground(acc.account_id || acc.user_id);
                  return (
                    <button
                      key={acc.account_id}
                      type="button"
                      role="option"
                      aria-selected={active}
                      className={`ch-qq-account-chip${active ? " active" : ""}`}
                      onClick={() => {
                        setSelectedAccountId(acc.account_id);
                        setCardError(null);
                      }}
                    >
                      <span className="ch-qq-avatar ch-qq-avatar-sm" style={{ background: bg }}>
                        {accountInitial(acc.display_name, acc.username)}
                      </span>
                      <span className="ch-qq-chip-meta">
                        <span className="ch-qq-chip-name">{acc.display_name}</span>
                        <span className="ch-qq-chip-host ch-mono">{formatShortHubHost(acc.base_url)}</span>
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="ch-qq-footer">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={connecting}
              onClick={openOtherAccountForm}
            >
              使用其他账号登录
            </button>
            <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenBackup}>
              <IconDatabase size={12} />
              <span>离线备份工具</span>
            </button>
          </div>
        </section>

        <ConfirmDialog
          open={Boolean(removeTarget)}
          title="移除此本机账号？"
          confirmLabel="确认移除"
          danger
          busy={removing}
          description={
            <p style={{ margin: 0 }}>
              将移除 <strong>{removeTarget?.display_name}</strong> 在本机的保存记录，撤销对应服务端会话并清理本地对话缓存。
            </p>
          }
          onCancel={() => { if (!removing) setRemoveTarget(null); }}
          onConfirm={() => { void handleConfirmRemove(); }}
        />
      </div>
    );
  }

  // 3. 账号密码 / 配对码登录表单视图
  return (
    <div className="ch-connect-center">
      <section className="ch-auth-card" style={{ marginBlock: "auto" }}>
        {savedAccounts.length > 0 && (
          <div>
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-sm ch-qq-back-btn"
              onClick={() => {
                setForceForm(false);
                setCardError(null);
              }}
            >
              ← 返回已保存账号
            </button>
          </div>
        )}

        <div className="ch-row-between">
          <div className="ch-connect-brand">
            <span className="ch-brand-mark" style={{ width: 32, height: 32, fontSize: 15 }}>云</span>
            <div>
              <h1 className="ch-list-title" style={{ fontSize: 16 }}>登录 CloudHelm Hub</h1>
              <span className="ch-muted">连接后即可管理研发需求、Agent 与部署上线</span>
            </div>
          </div>
          <StatusBadge value={hub.connection} />
        </div>

        <AuthCredentialsForm
          hub={hub}
          recentHubs={recentHubs}
          onRecordRecentHub={onRecordRecentHub}
          initialBaseUrl={formPrefill.baseUrl}
          initialUsername={formPrefill.username}
          initialError={formPrefill.error}
          prefillVersion={formPrefill.version}
          focusPasswordSignal={formPrefill.focusPasswordSignal}
          onSuccess={cleanUrl => {
            onConnectedUrl(cleanUrl);
            setForceForm(false);
          }}
        />

        <div className="ch-row-between" style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 12 }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>离线核查服务端备份包？</span>
          <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenBackup}>
            <IconDatabase size={12} />
            <span>离线备份工具</span>
          </button>
        </div>
      </section>
    </div>
  );
}
