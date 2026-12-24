import { useEffect, useState } from "react";
import { BackupViewer } from "./components/BackupViewer";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconCheck, IconClose, IconDatabase, IconLink, IconRefresh } from "./components/Icons";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import type { Hub } from "./useHub";

const RECENT_HUBS_KEY = "cloudhelm-recent-hubs";
const DEV_LOOPBACK_KEY = "cloudhelm-dev-loopback";
const IMPORT_CRED_KEY = "cloudhelm-import-credential";

function loadBoolPref(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    if (raw === "1") return true;
    if (raw === "0") return false;
  } catch { /* ignore */ }
  return fallback;
}

function saveBoolPref(key: string, value: boolean): void {
  try { localStorage.setItem(key, value ? "1" : "0"); } catch { /* ignore */ }
}

function loadRecentHubs(): string[] {
  try {
    const raw = localStorage.getItem(RECENT_HUBS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === "string" && /^https?:\/\//i.test(item)).slice(0, 5);
  } catch {
    return [];
  }
}

function saveRecentHub(url: string): string[] {
  const clean = url.trim().replace(/\/+$/, "");
  const next = [clean, ...loadRecentHubs().filter(item => item !== clean)].slice(0, 5);
  try { localStorage.setItem(RECENT_HUBS_KEY, JSON.stringify(next)); } catch { /* ignore */ }
  return next;
}

function isLoopbackHttp(value: string): boolean {
  const trimmed = value.trim().toLowerCase();
  return trimmed.startsWith("http://127.0.0.1") || trimmed.startsWith("http://[::1]");
}

export function ConnectionPanel({
  hub,
  onConnectedOpenTasks,
  onOpenPermissions,
}: {
  hub: Hub;
  onConnectedOpenTasks?: () => void;
  onOpenPermissions?: () => void;
}) {
  const [recentHubs, setRecentHubs] = useState<string[]>(loadRecentHubs);
  const [base, setBase] = useState(() => recentHubs[0] ?? "http://127.0.0.1:19080");
  const [dev, setDevState] = useState(() => loadBoolPref(DEV_LOOPBACK_KEY, false));
  const [importCredential, setImportState] = useState(() => loadBoolPref(IMPORT_CRED_KEY, true));
  const [confirmForget, setConfirmForget] = useState(false);
  const [editModalOpen, setEditModalOpen] = useState(false);
  const [backupModalOpen, setBackupModalOpen] = useState(false);

  const setDev = (next: boolean) => {
    setDevState(next);
    saveBoolPref(DEV_LOOPBACK_KEY, next);
  };
  const setImport = (next: boolean) => {
    setImportState(next);
    saveBoolPref(IMPORT_CRED_KEY, next);
  };

  useEffect(() => {
    if (!editModalOpen && !backupModalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (backupModalOpen) setBackupModalOpen(false);
      else if (editModalOpen && hub.connection !== "connecting") setEditModalOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [editModalOpen, backupModalOpen, hub.connection]);

  const needsLoopbackOptIn = isLoopbackHttp(base) && !dev;
  const connecting = hub.connection === "connecting";

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    if (needsLoopbackOptIn) return;
    setRecentHubs(saveRecentHub(base));
    await hub.connect(base, importCredential, dev);
    if (editModalOpen) setEditModalOpen(false);
  };

  const connectForm = (
    <form className="ch-form-stack" onSubmit={e => void handleConnect(e)}>
      <div className="ch-field">
        <span className="ch-field-label">Hub 地址</span>
        <input
          className="ch-input ch-input-mono"
          type="url"
          value={base}
          onChange={e => setBase(e.target.value)}
          required
          spellCheck={false}
          placeholder="https://hub.example.com 或 http://127.0.0.1:19080"
        />
        {recentHubs.length > 0 && (
          <div className="ch-preset-row">
            <span className="ch-field-hint">最近：</span>
            {recentHubs.map(url => (
              <button
                key={url}
                type="button"
                className={`ch-preset-btn ch-mono ${base === url ? "active" : ""}`}
                onClick={() => setBase(url)}
              >
                {url}
              </button>
            ))}
          </div>
        )}
      </div>

      {needsLoopbackOptIn && (
        <Callout
          tone="info"
          title="本机 HTTP 地址"
          action={
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => setDev(true)}>
              允许并启用
            </button>
          }
        >
          允许本机 HTTP 后即可连接；正式环境请使用 HTTPS。
        </Callout>
      )}

      <label className="ch-check">
        <input type="checkbox" checked={importCredential} onChange={e => setImport(e.target.checked)} />
        <div>
          <div>从本地文件导入会话凭据</div>
          <div className="ch-field-hint">读取令牌文件并存入 Windows 凭据管理器；已保存时可取消勾选直接复用。</div>
        </div>
      </label>

      <label className="ch-check">
        <input type="checkbox" checked={dev} onChange={e => setDev(e.target.checked)} />
        <div>
          <div>允许本机 HTTP 连接（127.0.0.1 / [::1]）</div>
          <div className="ch-field-hint">仅用于本机调试。</div>
        </div>
      </label>

      <div className="ch-btn-group" style={{ paddingTop: 4 }}>
        <button
          type="submit"
          className="ch-btn ch-btn-primary"
          disabled={connecting || needsLoopbackOptIn}
          title={needsLoopbackOptIn ? "请先勾选「允许本机 HTTP 连接」" : undefined}
        >
          <IconLink size={13} />
          <span>{connecting ? "连接中…" : hub.identity ? "重新连接" : "连接 Hub"}</span>
        </button>
        {editModalOpen && (
          <button type="button" className="ch-btn" disabled={connecting} onClick={() => setEditModalOpen(false)}>
            取消
          </button>
        )}
      </div>
    </form>
  );

  const backupModal = backupModalOpen && (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="离线备份与演练查看"
      onClick={e => { if (e.target === e.currentTarget) setBackupModalOpen(false); }}
    >
      <div className="ch-modal">
        <div className="ch-modal-head">
          <h2 className="ch-modal-title">离线备份与演练工具</h2>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="关闭"
            onClick={() => setBackupModalOpen(false)}
          >
            <IconClose size={15} />
          </button>
        </div>
        <div className="ch-modal-body">
          <BackupViewer embedded />
        </div>
      </div>
    </div>
  );

  if (!hub.identity) {
    return (
      <div className="ch-connect-center">
        <section className="ch-connect-card" style={{ marginBlock: "auto" }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
            <div className="ch-connect-brand">
              <span className="ch-brand-mark" style={{ width: 32, height: 32, fontSize: 15 }}>云</span>
              <div>
                <h1 className="ch-list-title" style={{ fontSize: 16 }}>连接 CloudHelm Hub</h1>
                <span className="ch-muted">连接后即可管理研发任务、Agent 与远端发布</span>
              </div>
            </div>
            <StatusBadge value={hub.connection} />
          </div>

          <div className="ch-connect-steps" aria-label="连接步骤">
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">1</span>
              <div>
                <div className="ch-connect-step-title">填写地址</div>
                <div className="ch-connect-step-desc">输入 Hub 地址或选历史记录</div>
              </div>
            </div>
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">2</span>
              <div>
                <div className="ch-connect-step-title">验证凭据</div>
                <div className="ch-connect-step-desc">首次导入令牌，后续自动复用</div>
              </div>
            </div>
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">3</span>
              <div>
                <div className="ch-connect-step-title">进入工作区</div>
                <div className="ch-connect-step-desc">选择项目开始协作</div>
              </div>
            </div>
          </div>

          {connectForm}

          <div style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="ch-muted" style={{ fontSize: 12 }}>离线排查服务端备份？</span>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setBackupModalOpen(true)}>
              <IconDatabase size={12} />
              <span>离线备份工具</span>
            </button>
          </div>
        </section>
        {backupModal}
      </div>
    );
  }

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>连接与服务状态</h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            查看当前 Hub 会话和服务健康状态。
          </p>
        </div>
        <div className="ch-btn-group">
          {hub.snapshot && onConnectedOpenTasks && (
            <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={onConnectedOpenTasks}>
              返回待办总览
            </button>
          )}
        </div>
      </div>

      {/* Card 1: Current Connection & Session */}
      <section className="ch-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <h2 className="ch-section-title">当前连接与会话</h2>
            <StatusBadge value={hub.connection} />
          </div>
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setEditModalOpen(true)}>
              <IconLink size={12} />
              <span>修改连接地址</span>
            </button>
            {onOpenPermissions && hub.snapshot && (
              <button type="button" className="ch-btn ch-btn-sm" onClick={onOpenPermissions}>
                <IconCheck size={12} />
                <span>权限明细 ({hub.snapshot.available_actions.length})</span>
              </button>
            )}
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setBackupModalOpen(true)}>
              <IconDatabase size={12} />
              <span>离线备份工具</span>
            </button>
          </div>
        </div>

        <KeyValueGrid
          items={[
            { label: "当前用户", value: <strong>{hub.identity.display_name}</strong> },
            { label: "用户 ID", value: <IdChip value={hub.identity.user_id} /> },
            { label: "会话 ID", value: <IdChip value={hub.identity.session_id} /> },
            { label: "会话有效期", value: <TimeText value={hub.identity.expires_at} mode="countdown" /> },
            ...(hub.snapshot ? [
              { label: "当前项目", value: <strong>{hub.snapshot.project.name}</strong> },
              { label: "权限修订", value: <span className="ch-mono">r{hub.snapshot.project.permission_revision}</span> },
              { label: "同步流", value: <IdChip value={hub.snapshot.stream_id} /> },
              { label: "同步游标", value: <span className="ch-mono">#{hub.snapshot.cursor}</span> },
              { label: "最近同步", value: <TimeText value={hub.snapshot.captured_at} /> },
            ] : []),
          ]}
        />

        <div className="ch-btn-group" style={{ paddingTop: 4, borderTop: "1px solid var(--border-subtle)" }}>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.disconnect(false); }}>
            断开连接
          </button>
          <button type="button" className="ch-btn ch-btn-sm ch-btn-danger" onClick={() => setConfirmForget(true)}>
            断开并删除本机凭据
          </button>
        </div>
      </section>

      {/* Card 2: Hub Service Health */}
      <section className="ch-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <h2 className="ch-section-title">Hub 服务健康状态</h2>
            {hub.stackHealth && <StatusBadge value={hub.stackHealth.status} />}
          </div>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
            <IconRefresh size={12} />
            <span>重新检查</span>
          </button>
        </div>

        {hub.stackHealth ? (
          <>
            <KeyValueGrid
              items={[
                {
                  label: "数据库",
                  value: hub.stackHealth.database.ready
                    ? `就绪 · ${hub.stackHealth.database.business_revision ?? "—"} (${hub.stackHealth.database.application_version ?? "—"})`
                    : "未就绪",
                },
                {
                  label: "后台 Worker",
                  value: (
                    <StatusBadge
                      value={hub.stackHealth.worker.online ? "online" : "stopped"}
                      label={hub.stackHealth.worker.online ? "在线" : `离线 (${hub.stackHealth.worker.detail})`}
                    />
                  ),
                },
                {
                  label: "控制面独立监测",
                  value: hub.stackHealth.hub_monitor_configured
                    ? "已配置"
                    : <span className="ch-status warn">未配置</span>,
                },
                {
                  label: "本机资源宿主",
                  value: !hub.stackHealth.resource_host.configured
                    ? "未配置"
                    : hub.stackHealth.resource_host.reachable ? "已连通" : "不可达",
                },
                {
                  label: "工程执行器",
                  value: hub.stackHealth.engineering_registered ? "已注册" : "未注册",
                },
                {
                  label: "远端节点心跳",
                  value: `共 ${hub.stackHealth.remote_channel.target_count} 台 · 在线 ${hub.stackHealth.remote_channel.online_target_count} · 过期 ${hub.stackHealth.remote_channel.stale_target_count}`,
                },
                { label: "检查时间", value: <TimeText value={hub.stackHealth.checked_at} /> },
              ]}
            />
            {hub.stackHealth.warnings.length > 0 && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {hub.stackHealth.warnings.map(code => <span className="ch-code-tag" key={code}>{code}</span>)}
              </div>
            )}
          </>
        ) : (
          <p className="ch-muted" style={{ margin: 0 }}>暂无健康检查记录，点击右上角「重新检查」获取。</p>
        )}
      </section>

      {editModalOpen && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="修改连接地址"
          onClick={e => { if (e.target === e.currentTarget && !connecting) setEditModalOpen(false); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title">修改连接地址 / 切换 Hub</h2>
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                aria-label="关闭"
                disabled={connecting}
                onClick={() => setEditModalOpen(false)}
              >
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body">
              {connectForm}
            </div>
          </div>
        </div>
      )}

      {backupModal}

      <ConfirmDialog
        open={confirmForget}
        title="断开并删除本机凭据？"
        confirmLabel="确认断开并删除"
        description={
          <p style={{ margin: 0 }}>
            断开连接并移除本机保存的令牌，下次连接需重新导入。
          </p>
        }
        onCancel={() => setConfirmForget(false)}
        onConfirm={() => {
          setConfirmForget(false);
          void hub.disconnect(true);
        }}
      />
    </div>
  );
}
