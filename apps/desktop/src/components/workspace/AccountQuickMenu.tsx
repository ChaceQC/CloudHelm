import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  accountAvatarBackground,
  accountInitial,
  formatShortHubHost,
} from "../../lib/accountVisuals";
import type { SavedAccount } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown, IconLink, IconSettings, IconStop } from "../Icons";

export interface AccountQuickMenuProps {
  hub: Hub;
  userName: string | null;
  collapsed: boolean;
  isOverlay: boolean;
  onOpenConnection: () => void;
  onQuickSwitchAccount?: (account: SavedAccount) => void | Promise<void>;
  onCloseOverlay: () => void;
}

interface PopoverCoords {
  left: number;
  bottom: number;
}

export function AccountQuickMenu({
  hub,
  userName,
  collapsed,
  isOverlay,
  onOpenConnection,
  onQuickSwitchAccount,
  onCloseOverlay,
}: AccountQuickMenuProps) {
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<PopoverCoords>({ left: 8, bottom: 52 });

  const displayName = userName ?? hub.identity?.display_name ?? "未连接";
  const username = hub.identity?.username ?? null;
  const hubUrl = hub.currentHubUrl || "";
  const avatarSeed = hub.currentAccountId || hub.identity?.user_id || displayName;
  const avatarBg = accountAvatarBackground(avatarSeed);
  const initial = accountInitial(displayName, username);

  const otherAccounts = useMemo(
    () => (hub.savedAccounts ?? [])
      .filter(acc => acc.account_id !== hub.currentAccountId)
      .slice(0, 4),
    [hub.savedAccounts, hub.currentAccountId],
  );

  const computeCoords = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    const menuWidth = 256;
    if (!rect) return { left: 8, bottom: 52 };
    if (collapsed) {
      return {
        left: Math.min(Math.max(8, Math.round(rect.right + 8)), Math.max(8, vw - menuWidth - 8)),
        bottom: Math.max(8, Math.round(vh - rect.bottom)),
      };
    }
    return {
      left: Math.min(Math.max(8, Math.round(rect.left)), Math.max(8, vw - menuWidth - 8)),
      bottom: Math.max(8, Math.round(vh - rect.top + 6)),
    };
  };

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (menuRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    const onResize = () => setCoords(computeCoords());
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onResize);
    };
  }, [open, collapsed]);

  const toggleMenu = () => {
    setOpen(prev => {
      const next = !prev;
      if (next) setCoords(computeCoords());
      return next;
    });
  };

  const closeAll = () => {
    setOpen(false);
    if (isOverlay) onCloseOverlay();
  };

  const handleSelectSavedAccount = (account: SavedAccount) => {
    closeAll();
    if (onQuickSwitchAccount) {
      void onQuickSwitchAccount(account);
      return;
    }
    if (account.has_saved_session) {
      void hub.loginSavedAccount(account.account_id);
    } else {
      void hub.switchToLoginPicker();
    }
  };

  const handleOpenSettings = () => {
    closeAll();
    onOpenConnection();
  };

  const handleSwitchOther = () => {
    closeAll();
    void hub.switchToLoginPicker();
  };

  const handleDisconnect = () => {
    closeAll();
    void hub.disconnect(false);
  };

  const popover = open && typeof document !== "undefined"
    ? createPortal(
      <div
        ref={menuRef}
        className="ch-ws-account-menu"
        role="menu"
        aria-label="账号快捷菜单"
        style={{ left: coords.left, bottom: coords.bottom }}
      >
        <div className="ch-ws-account-menu-head">
          <span className="ch-qq-avatar ch-qq-avatar-sm" style={{ background: avatarBg }}>
            {initial}
          </span>
          <div className="ch-ws-account-menu-current">
            <div className="ch-ws-account-menu-name">
              <strong>{displayName}</strong>
              {username && <span className="ch-muted">@{username}</span>}
            </div>
            {hubUrl && (
              <div className="ch-ws-account-menu-url ch-mono" title={hubUrl}>
                {hubUrl}
              </div>
            )}
          </div>
        </div>

        {otherAccounts.length > 0 && (
          <>
            <div className="ch-menu-sep" />
            <div className="ch-ws-account-menu-section">快速切换账号</div>
            {otherAccounts.map(acc => {
              const bg = accountAvatarBackground(acc.account_id || acc.user_id);
              return (
                <button
                  key={acc.account_id}
                  type="button"
                  role="menuitem"
                  className="ch-menu-item ch-ws-account-switch-item"
                  onClick={() => handleSelectSavedAccount(acc)}
                >
                  <span className="ch-qq-avatar ch-qq-avatar-xs" style={{ background: bg }}>
                    {accountInitial(acc.display_name, acc.username)}
                  </span>
                  <span className="ch-ws-account-switch-meta">
                    <span className="ch-ws-account-switch-name">{acc.display_name}</span>
                    <span className="ch-ws-account-switch-host ch-mono">
                      {formatShortHubHost(acc.base_url)}
                    </span>
                  </span>
                  {!acc.has_saved_session && (
                    <span className="ch-ws-account-expired-tag">需验证</span>
                  )}
                </button>
              );
            })}
          </>
        )}

        <div className="ch-menu-sep" />
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item"
          onClick={handleOpenSettings}
        >
          <IconSettings size={14} />
          <span>连接与账号设置</span>
        </button>
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item"
          onClick={handleSwitchOther}
        >
          <IconLink size={14} />
          <span>切换其他账号</span>
        </button>
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item danger"
          onClick={handleDisconnect}
        >
          <IconStop size={14} />
          <span>退出登录</span>
        </button>
      </div>,
      document.body,
    )
    : null;

  if (collapsed) {
    return (
      <>
        <button
          ref={triggerRef}
          type="button"
          className="ch-ws-icon-btn"
          aria-label="连接与账号"
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={toggleMenu}
        >
          <span className="ch-user-avatar ch-user-avatar-colored" style={{ background: avatarBg }}>
            {initial}
          </span>
        </button>
        {popover}
      </>
    );
  }

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`ch-user-pill${open ? " active" : ""}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggleMenu}
        title={userName ? `当前账号：${userName}（点击展开账号菜单）` : "连接 Hub"}
      >
        <span className="ch-user-avatar ch-user-avatar-colored" style={{ background: avatarBg }}>
          {initial}
        </span>
        <span className="ch-user-name">{displayName}</span>
        <IconChevronDown
          size={12}
          className={`ch-ws-account-chevron${open ? " open" : ""}`}
        />
      </button>
      {popover}
    </>
  );
}
