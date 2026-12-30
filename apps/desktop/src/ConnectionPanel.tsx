import { useState } from "react";
import { BackupViewer } from "./components/BackupViewer";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { AccountLoginView } from "./components/connection/AccountLoginView";
import { AuthErrorCallout } from "./components/connection/AuthCredentialsForm";
import { SwitchAccountModal } from "./components/connection/SwitchAccountModal";
import {
  IconActivity,
  IconCheck,
  IconCopy,
  IconDatabase,
  IconLink,
  IconRefresh,
  IconSearch,
} from "./components/Icons";
import { ModalShell } from "./components/ModalShell";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { useUxMode } from "./lib/uxMode";
import type { PairingCodeResult, SavedAccount } from "./types";
import type { Hub } from "./useHub";
import "./styles/ops-settings.css";

const RECENT_HUBS_KEY = "cloudhelm-recent-hubs";

function loadRecentHubs(): string[] {
  try {
    const raw = localStorage.getItem(RECENT_HUBS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item): item is string => typeof item === "string" && /^https?:\/\//i.test(item))
      .slice(0, 5);
  } catch {
    return [];
  }
}

function saveRecentHub(url: string): string[] {
  const clean = url.trim().replace(/\/+$/, "");
  if (!clean) return loadRecentHubs();
  const next = [clean, ...loadRecentHubs().filter(item => item !== clean)].slice(0, 5);
  try { localStorage.setItem(RECENT_HUBS_KEY, JSON.stringify(next)); } catch { /* ignore */ }
  return next;
}

export function ConnectionPanel({
  hub,
  nav,
  onConnectedOpenTasks,
  onOpenPermissions,
  initialReloginAccount,
  onConsumeReloginAccount,
}: {
  hub: Hub;
  nav?: AppNavigation;
  onConnectedOpenTasks?: () => void;
  onOpenPermissions?: () => void;
  initialReloginAccount?: SavedAccount | null;
  onConsumeReloginAccount?: () => void;
}) {
  const { isExpert } = useUxMode();
  const [recentHubs, setRecentHubs] = useState<string[]>(loadRecentHubs);
  const [connectedUrl, setConnectedUrl] = useState(() => recentHubs[0] ?? "");

  const [pairingIssued, setPairingIssued] = useState<PairingCodeResult | null>(null);
  const [issuingPairing, setIssuingPairing] = useState(false);
  const [pairingError, setPairingError] = useState<unknown>(null);
  const [copiedPairing, setCopiedPairing] = useState(false);

  const [pwdModalOpen, setPwdModalOpen] = useState(false);
  const [currentPwd, setCurrentPwd] = useState("");
  const [newPwd, setNewPwd] = useState("");
  const [confirmPwd, setConfirmPwd] = useState("");
  const [changingPwd, setChangingPwd] = useState(false);
  const [pwdError, setPwdError] = useState<unknown>(null);
  const [pwdSuccess, setPwdSuccess] = useState("");

  const [confirmRemoveAccount, setConfirmRemoveAccount] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [switchModalOpen, setSwitchModalOpen] = useState(false);
  const [backupModalOpen, setBackupModalOpen] = useState(false);

  const handleRecordRecentHub = (url: string) => {
    setRecentHubs(saveRecentHub(url));
  };

  const handleIssuePairing = async () => {
    setIssuingPairing(true);
    setPairingError(null);
    setCopiedPairing(false);
    try {
      const result = await hub.postRead<PairingCodeResult>("/api/auth/pairing-codes", {});
      setPairingIssued(result);
    } catch (reason) {
      setPairingError(reason);
    } finally {
      setIssuingPairing(false);
    }
  };

  const handleCopyPairing = () => {
    if (!pairingIssued?.pairing_code || !navigator.clipboard?.writeText) return;
    void navigator.clipboard.writeText(pairingIssued.pairing_code).then(() => {
      setCopiedPairing(true);
      setTimeout(() => setCopiedPairing(false), 1800);
    }).catch(() => {});
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwdError(null);
    if (!currentPwd || !newPwd) return;
    if (newPwd !== confirmPwd) {
      setPwdError("两次输入的新密码不一致，请重新核对。");
      return;
    }
    setChangingPwd(true);
    try {
      await hub.changePassword(currentPwd, newPwd);
      setCurrentPwd("");
      setNewPwd("");
      setConfirmPwd("");
      setPwdModalOpen(false);
      setPwdSuccess("登录密码已更新。");
    } catch (reason) {
      setPwdError(reason);
    } finally {
      setChangingPwd(false);
    }
  };

  const handleSignOut = async (removeAccount: boolean) => {
    if (disconnecting) return;
    setDisconnecting(true);
    try {
      setPairingIssued(null);
      setPwdSuccess("");
      await hub.disconnect(removeAccount);
    } finally {
      setDisconnecting(false);
      setConfirmRemoveAccount(false);
    }
  };

  const backupModal = (
    <ModalShell open={backupModalOpen} size="lg" title="离线备份与演练工具" onClose={() => setBackupModalOpen(false)}>
      <BackupViewer embedded />
    </ModalShell>
  );

  if (!hub.identity) {
    return (
      <>
        <AccountLoginView
          hub={hub}
          recentHubs={recentHubs}
          onRecordRecentHub={handleRecordRecentHub}
          onConnectedUrl={setConnectedUrl}
          onOpenBackup={() => setBackupModalOpen(true)}
          initialReloginAccount={initialReloginAccount}
          onConsumeReloginAccount={onConsumeReloginAccount}
        />
        {backupModal}
      </>
    );
  }

  const currentHubUrl = hub.currentHubUrl || connectedUrl || recentHubs[0] || "";
  const health = hub.stackHealth;

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>连接与账号</h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            管理当前登录账号、新设备配对码及 Hub 服务健康状态。
          </p>
        </div>
        {hub.overview && onConnectedOpenTasks && (
          <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={onConnectedOpenTasks}>
            返回工作台
          </button>
        )}
      </div>

      {pwdSuccess && (
        <Callout tone="success" title={pwdSuccess}>
          下次登录请使用新密码。
        </Callout>
      )}

      {/* 卡片 1：当前连接与账号安全 */}
      <section className="ch-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div className="ch-row">
            <h2 className="ch-section-title">当前会话与账号安全</h2>
            <StatusBadge value={hub.connection} />
          </div>
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setSwitchModalOpen(true)}>
              <IconLink size={12} />
              <span>切换账号</span>
            </button>
            {onOpenPermissions && hub.overview && (
              <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenPermissions}>
                <IconCheck size={12} />
                <span>我的权限 ({hub.availableActions.length})</span>
              </button>
            )}
          </div>
        </div>

        <KeyValueGrid
          items={[
            { label: "Hub 地址", value: <span className="ch-mono">{currentHubUrl || "—"}</span> },
            {
              label: "当前账号",
              value: (
                <span className="ch-row" style={{ gap: 6 }}>
                  <strong>{hub.identity.display_name}</strong>
                  {hub.identity.username && <span className="ch-muted">@{hub.identity.username}</span>}
                </span>
              ),
            },
            { label: "会话有效期", value: <TimeText value={hub.identity.expires_at} mode="countdown" /> },
            ...(hub.overview ? [
              { label: "当前项目", value: <strong>{hub.overview.project.name}</strong> },
              { label: "最近同步", value: <TimeText value={hub.overview.captured_at} /> },
            ] : []),
          ]}
        />

        <div className="ch-card-subtle ch-stack-sm">
          <div className="ch-row-between ch-row-wrap">
            <div>
              <strong style={{ fontSize: 13 }}>新设备快速登录 · 一次性配对码</strong>
              <p className="ch-muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
                生成短期一次性配对码，在另一台设备直接登录当前账号，使用一次后立即失效。
              </p>
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-primary"
              disabled={issuingPairing || !hub.connectedLive}
              onClick={() => void handleIssuePairing()}
            >
              {issuingPairing ? "生成中…" : pairingIssued ? "重新生成配对码" : "生成一次性配对码"}
            </button>
          </div>
          {pairingError != null && <AuthErrorCallout error={pairingError} prefix="生成配对码失败" />}
          {pairingIssued && (
            <div className="ch-row-between ch-row-wrap" style={{ paddingTop: 4, borderTop: "1px solid var(--border-subtle)" }}>
              <div className="ch-row ch-row-wrap">
                <span className="ch-code-inline ch-mono" style={{ fontSize: 15, fontWeight: 700, letterSpacing: "0.06em" }}>
                  {pairingIssued.pairing_code}
                </span>
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  有效期剩余 <TimeText value={pairingIssued.expires_at} mode="countdown" />
                </span>
              </div>
              <button type="button" className="ch-btn ch-btn-sm" onClick={handleCopyPairing}>
                {copiedPairing ? <IconCheck size={12} /> : <IconCopy size={12} />}
                <span>{copiedPairing ? "已复制" : "一键复制"}</span>
              </button>
            </div>
          )}
        </div>

        <div className="ch-row-between ch-row-wrap" style={{ paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={!hub.connectedLive}
              onClick={() => { setPwdError(null); setPwdSuccess(""); setPwdModalOpen(true); }}
            >
              修改登录密码
            </button>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setBackupModalOpen(true)}>
              <IconDatabase size={12} />
              <span>离线备份工具</span>
            </button>
          </div>
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" disabled={disconnecting} onClick={() => void handleSignOut(false)}>
              {disconnecting ? "退出中…" : "退出登录"}
            </button>
            <button type="button" className="ch-btn ch-btn-sm ch-btn-danger" disabled={disconnecting} onClick={() => setConfirmRemoveAccount(true)}>
              退出并移除本机账号
            </button>
          </div>
        </div>
      </section>

      {/* 卡片 2：Hub 服务健康状态 */}
      <section className="ch-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div className="ch-row">
            <h2 className="ch-section-title">Hub 服务健康状态</h2>
            {health && <StatusBadge value={health.status} />}
          </div>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
            <IconRefresh size={12} />
            <span>重新检查</span>
          </button>
        </div>

        {health ? (
          <>
            <KeyValueGrid
              items={[
                { label: "数据库", value: <StatusBadge value={health.database.ready ? "online" : "failed"} label={health.database.ready ? "就绪" : "未就绪"} /> },
                { label: "后台 Worker", value: <StatusBadge value={health.worker.online ? "online" : "stopped"} label={health.worker.online ? "在线" : "离线"} /> },
                { label: "控制面监测", value: health.hub_monitor_configured ? "已配置" : <span className="ch-status warn">未配置</span> },
                { label: "本机资源宿主", value: !health.resource_host.configured ? "未配置" : health.resource_host.reachable ? "已连通" : "不可达" },
                { label: "工程执行器", value: health.engineering_registered ? "已注册" : "未注册" },
                {
                  label: "远端节点",
                  value: health.remote_channel.stale_target_count > 0
                    ? `共 ${health.remote_channel.target_count} 台 · 在线 ${health.remote_channel.online_target_count} 台 · 超时 ${health.remote_channel.stale_target_count} 台`
                    : `共 ${health.remote_channel.target_count} 台 · 在线 ${health.remote_channel.online_target_count} 台`,
                },
                { label: "检查时间", value: <TimeText value={health.checked_at} /> },
              ]}
            />
            {health.warnings.length > 0 && (
              <Callout tone="warn" title={`服务运行提醒（${health.warnings.length} 项）`}>
                部分非核心组件存在配置或连接提醒，可展开下方「技术详情」查看具体诊断代码。
              </Callout>
            )}
          </>
        ) : (
          <p className="ch-muted" style={{ margin: 0 }}>暂无健康检查记录，点击右上角「重新检查」获取。</p>
        )}

        <details className="ch-disclosure" open={isExpert}>
          <summary><span>技术详情（会话标识、同步游标与服务端诊断码）</span></summary>
          <div className="ch-disclosure-body ch-form-stack">
            <KeyValueGrid
              items={[
                { label: "用户名", value: <span className="ch-mono">{hub.identity.username ?? "—"}</span> },
                { label: "用户 ID", value: <IdChip value={hub.identity.user_id} /> },
                { label: "会话 ID", value: <IdChip value={hub.identity.session_id} /> },
                ...(hub.overview ? [
                  { label: "权限修订", value: <span className="ch-mono">r{hub.overview.permission_revision}</span> },
                  { label: "同步流 ID", value: <IdChip value={hub.overview.stream_id} /> },
                  { label: "同步游标", value: <span className="ch-mono">#{hub.overview.cursor}</span> },
                ] : []),
                ...(health ? [
                  { label: "数据库版本", value: <span className="ch-mono">{health.database.business_revision ?? "—"} / {health.database.application_version ?? "—"}</span> },
                  { label: "Worker 锁状态", value: <span className="ch-code-inline">{health.worker.detail}</span> },
                ] : []),
              ]}
            />
            {health && health.warnings.length > 0 && (
              <div className="ch-field">
                <span className="ch-field-label">服务端告警代码</span>
                <div className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                  {health.warnings.map(code => <span className="ch-code-tag" key={code}>{code}</span>)}
                </div>
              </div>
            )}
          </div>
        </details>
      </section>

      {/* 卡片 3：诊断与运维工具 */}
      <section className="ch-card">
        <div className="ch-section-head">
          <div>
            <h2 className="ch-section-title">诊断与运维工具</h2>
            <p className="ch-muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
              按操作 ID 核对后台任务、查看同步事件流，或离线校验备份包。
            </p>
          </div>
        </div>
        <div className="ch-btn-group">
          {nav && hub.overview && (
            <>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openOperation()}>
                <IconSearch size={12} />
                <span>操作核对</span>
              </button>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDrawer({ kind: "events" })}>
                <IconActivity size={12} />
                <span>业务事件流</span>
              </button>
            </>
          )}
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => setBackupModalOpen(true)}>
            <IconDatabase size={12} />
            <span>离线备份工具</span>
          </button>
        </div>
      </section>

      <SwitchAccountModal
        open={switchModalOpen}
        hub={hub}
        recentHubs={recentHubs}
        onRecordRecentHub={handleRecordRecentHub}
        onConnectedUrl={setConnectedUrl}
        onClose={() => setSwitchModalOpen(false)}
      />

      <ModalShell
        open={pwdModalOpen}
        size="sm"
        title="修改登录密码"
        asForm
        onSubmit={e => void handleChangePassword(e)}
        busy={changingPwd}
        dirty={Boolean(currentPwd || newPwd || confirmPwd)}
        onClose={() => { if (!changingPwd) { setPwdModalOpen(false); setPwdError(null); } }}
        bodyClassName="ch-form-stack"
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={changingPwd} onClick={requestClose}>取消</button>
            <button type="submit" className="ch-btn ch-btn-primary" disabled={changingPwd || !currentPwd || !newPwd || !confirmPwd}>
              {changingPwd ? "保存中…" : "确认修改密码"}
            </button>
          </>
        )}
      >
        <label className="ch-field">
          <span className="ch-field-label">当前密码</span>
          <input className="ch-input" type="password" autoComplete="current-password" value={currentPwd} onChange={e => setCurrentPwd(e.target.value)} required />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">新密码</span>
          <input className="ch-input" type="password" autoComplete="new-password" value={newPwd} onChange={e => setNewPwd(e.target.value)} required />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">确认新密码</span>
          <input className="ch-input" type="password" autoComplete="new-password" value={confirmPwd} onChange={e => setConfirmPwd(e.target.value)} required />
        </label>
        <AuthErrorCallout error={pwdError} prefix="修改密码失败" />
      </ModalShell>

      {backupModal}

      <ConfirmDialog
        open={confirmRemoveAccount}
        title="退出并移除本机账号？"
        confirmLabel="确认退出并移除"
        danger
        busy={disconnecting}
        description={
          <p style={{ margin: 0 }}>
            将吊销当前服务端会话，并删除该账号在本机的保存记录与本地对话缓存；下次需重新输入账号密码或配对码登录。
          </p>
        }
        onCancel={() => { if (!disconnecting) setConfirmRemoveAccount(false); }}
        onConfirm={() => { void handleSignOut(true); }}
      />
    </div>
  );
}
