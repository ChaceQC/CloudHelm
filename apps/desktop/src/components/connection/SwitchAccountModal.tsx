import { useState } from "react";
import {
  accountAvatarBackground,
  accountInitial,
  isSavedSessionExpiredError,
} from "../../lib/accountVisuals";
import type { SavedAccount } from "../../types";
import type { Hub } from "../../useHub";
import { ModalShell } from "../ModalShell";
import { AuthCredentialsForm, AuthErrorCallout } from "./AuthCredentialsForm";

export interface SwitchAccountModalProps {
  open: boolean;
  hub: Hub;
  recentHubs: string[];
  onRecordRecentHub: (url: string) => void;
  onConnectedUrl: (url: string) => void;
  onClose: () => void;
}

export function SwitchAccountModal({
  open,
  hub,
  recentHubs,
  onRecordRecentHub,
  onConnectedUrl,
  onClose,
}: SwitchAccountModalProps) {
  const [switchError, setSwitchError] = useState<unknown>(null);
  const [switchingId, setSwitchingId] = useState<string | null>(null);
  const [prefill, setPrefill] = useState<{
    baseUrl?: string;
    username?: string;
    error?: unknown;
    version: number;
    focusPasswordSignal: number;
  }>({ version: 0, focusPasswordSignal: 0 });

  const otherAccounts = (hub.savedAccounts ?? []).filter(
    acc => acc.account_id !== hub.currentAccountId,
  );
  const connecting = hub.connection === "connecting" || switchingId !== null;

  const prefillForAccount = (account: SavedAccount, error: unknown = null) => {
    setSwitchError(null);
    setPrefill(prev => ({
      baseUrl: account.base_url,
      username: account.username ?? "",
      error,
      version: prev.version + 1,
      focusPasswordSignal: prev.focusPasswordSignal + 1,
    }));
  };

  const handleQuickSwitch = async (account: SavedAccount) => {
    if (!account.has_saved_session) {
      prefillForAccount(account, null);
      return;
    }
    setSwitchError(null);
    setSwitchingId(account.account_id);
    try {
      const res = await hub.loginSavedAccount(account.account_id);
      if (res.ok) {
        onRecordRecentHub(account.base_url);
        onConnectedUrl(account.base_url);
        onClose();
        return;
      }
      if (res.error && isSavedSessionExpiredError(res.error)) {
        prefillForAccount(account, res.error);
        return;
      }
      if (res.error) setSwitchError(res.error);
    } finally {
      setSwitchingId(null);
    }
  };

  const handleReturnToPicker = async () => {
    onClose();
    await hub.switchToLoginPicker();
  };

  return (
    <ModalShell
      open={open}
      size="md"
      title="切换账号"
      busy={connecting}
      onClose={() => {
        if (!connecting) {
          setSwitchError(null);
          onClose();
        }
      }}
    >
      <div className="ch-stack">
        {otherAccounts.length > 0 && (
          <div className="ch-stack-sm">
            <span className="ch-field-label">本机已保存的其他账号</span>
            <div className="ch-switch-account-list">
              {otherAccounts.map(acc => {
                const bg = accountAvatarBackground(acc.account_id || acc.user_id);
                const isThisBusy = switchingId === acc.account_id;
                return (
                  <div key={acc.account_id} className="ch-switch-account-row">
                    <span className="ch-qq-avatar ch-qq-avatar-sm" style={{ background: bg }}>
                      {accountInitial(acc.display_name, acc.username)}
                    </span>
                    <div className="ch-switch-account-info">
                      <div className="ch-switch-account-name">
                        <strong>{acc.display_name}</strong>
                        {acc.username && <span className="ch-muted">@{acc.username}</span>}
                      </div>
                      <div className="ch-switch-account-url ch-mono" title={acc.base_url}>
                        {acc.base_url}
                      </div>
                    </div>
                    <button
                      type="button"
                      className={`ch-btn ch-btn-sm${acc.has_saved_session ? " ch-btn-primary" : ""}`}
                      disabled={connecting}
                      onClick={() => { void handleQuickSwitch(acc); }}
                    >
                      {isThisBusy ? "切换中…" : acc.has_saved_session ? "一键切换" : "重新验证"}
                    </button>
                  </div>
                );
              })}
            </div>
            {switchError != null && <AuthErrorCallout error={switchError} prefix="切换账号失败" />}
          </div>
        )}

        <div className="ch-stack-sm" style={otherAccounts.length > 0 ? { borderTop: "1px solid var(--border-subtle)", paddingTop: 12 } : undefined}>
          {otherAccounts.length > 0 && <span className="ch-field-label">使用账号密码或配对码登录</span>}
          <AuthCredentialsForm
            hub={hub}
            recentHubs={recentHubs}
            onRecordRecentHub={onRecordRecentHub}
            initialBaseUrl={prefill.baseUrl}
            initialUsername={prefill.username}
            initialError={prefill.error}
            prefillVersion={prefill.version}
            focusPasswordSignal={prefill.focusPasswordSignal}
            onClearExternalError={() => setSwitchError(null)}
            onSuccess={cleanUrl => {
              onConnectedUrl(cleanUrl);
              onClose();
            }}
          />
        </div>

        <div className="ch-row-between" style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 12 }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>保留当前账号免密状态，回到登录选号界面</span>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={connecting}
            onClick={() => { void handleReturnToPicker(); }}
          >
            返回登录选号页
          </button>
        </div>
      </div>
    </ModalShell>
  );
}
