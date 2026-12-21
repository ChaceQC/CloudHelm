import { useMemo, useState } from "react";
import { BackupViewer } from "./components/BackupViewer";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconAlert, IconCheck, IconLink } from "./components/Icons";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { ACTION_META } from "./lib/status";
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
}: {
  hub: Hub;
  onConnectedOpenTasks?: () => void;
}) {
  const [recentHubs, setRecentHubs] = useState<string[]>(loadRecentHubs);
  const [base, setBase] = useState(() => recentHubs[0] ?? "http://127.0.0.1:19080");
  const [dev, setDevState] = useState(() => loadBoolPref(DEV_LOOPBACK_KEY, false));
  const [importCredential, setImportState] = useState(() => loadBoolPref(IMPORT_CRED_KEY, true));
  const [confirmForget, setConfirmForget] = useState(false);

  const setDev = (next: boolean) => {
    setDevState(next);
    saveBoolPref(DEV_LOOPBACK_KEY, next);
  };
  const setImport = (next: boolean) => {
    setImportState(next);
    saveBoolPref(IMPORT_CRED_KEY, next);
  };

  const needsLoopbackOptIn = isLoopbackHttp(base) && !dev;
  const connecting = hub.connection === "connecting";

  const handleConnect = (e: React.FormEvent) => {
    e.preventDefault();
    if (needsLoopbackOptIn) return;
    setRecentHubs(saveRecentHub(base));
    void hub.connect(base, importCredential, dev);
  };

  const permissionGroups = useMemo(() => {
    const actions = hub.snapshot?.available_actions ?? [];
    const groups = new Map<string, { code: string; label: string }[]>();
    for (const code of actions) {
      const meta = ACTION_META[code] ?? { label: code, group: "其他权限" };
      const list = groups.get(meta.group) ?? [];
      list.push({ code, label: meta.label });
      groups.set(meta.group, list);
    }
    return [...groups.entries()];
  }, [hub.snapshot?.available_actions]);

  const formBody = (
    <form className="ch-form-stack" onSubmit={handleConnect}>
      <div className="ch-field">
        <span className="ch-field-label">Hub 根地址</span>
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
            <span className="ch-field-hint">最近地址：</span>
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
          title="本机开发联调提示"
          action={
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => setDev(true)}>
              允许并启用
            </button>
          }
        >
          当前地址为本机回环 HTTP（WSL 联调），点击右侧按钮启用本机 HTTP 开发接口后即可连接；正式环境请使用 HTTPS。
        </Callout>
      )}

      <label className="ch-check">
        <input type="checkbox" checked={importCredential} onChange={e => setImport(e.target.checked)} />
        <div>
          <div>从本机文件导入会话凭据</div>
          <div className="ch-field-hint">通过系统文件选择器读取纯文本会话令牌文件并存入 Windows 凭据存储（com.cloudhelm.desktop）；已保存时可取消勾选直接复用。</div>
        </div>
      </label>

      <label className="ch-check">
        <input type="checkbox" checked={dev} onChange={e => setDev(e.target.checked)} />
        <div>
          <div>允许本机 HTTP 开发接口（仅 127.0.0.1 / [::1]）</div>
          <div className="ch-field-hint">仅用于本机 WSL 回环开发调试，正式环境请使用 HTTPS。</div>
        </div>
      </label>

      <div className="ch-btn-group" style={{ paddingTop: 4 }}>
        <button
          type="submit"
          className="ch-btn ch-btn-primary"
          disabled={connecting || needsLoopbackOptIn}
          title={needsLoopbackOptIn ? "请先勾选「允许本机 HTTP 开发接口」" : undefined}
        >
          <IconLink size={13} />
          <span>{connecting ? "正在验证凭据与连接…" : hub.identity ? "重新连接 / 切换 Hub" : "连接 Hub"}</span>
        </button>
        {hub.identity && (
          <>
            <button type="button" className="ch-btn" onClick={() => { void hub.disconnect(false); }}>断开连接</button>
            <button type="button" className="ch-btn ch-btn-danger" onClick={() => setConfirmForget(true)}>
              断开并删除本机凭据
            </button>
          </>
        )}
      </div>

      <p className="ch-field-hint">
        断开连接不会取消服务端任务；删除本机凭据仅清除 Windows 凭据存储中的记录，不会撤销服务端会话。历史 Hub 列表仅保存地址，不保存凭据。
      </p>
    </form>
  );

  // Centered onboarding view when not connected
  if (!hub.identity) {
    return (
      <div className="ch-connect-center">
        <section className="ch-connect-card" style={{ marginBlock: "auto" }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
            <div className="ch-connect-brand">
              <span className="ch-brand-mark" style={{ width: 32, height: 32, fontSize: 15 }}>云</span>
              <div>
                <h1 className="ch-list-title" style={{ fontSize: 16 }}>连接 CloudHelm Hub</h1>
                <span className="ch-muted">连接后即可管理项目任务、Agent 推进与远端部署</span>
              </div>
            </div>
            <StatusBadge value={hub.connection} />
          </div>

          <div className="ch-connect-steps" aria-label="连接上手步骤">
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">1</span>
              <div>
                <div className="ch-connect-step-title">填写 Hub 地址</div>
                <div className="ch-connect-step-desc">输入服务地址或点选最近记录</div>
              </div>
            </div>
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">2</span>
              <div>
                <div className="ch-connect-step-title">准备会话凭据</div>
                <div className="ch-connect-step-desc">首次导入令牌文件，后续自动复用</div>
              </div>
            </div>
            <div className="ch-connect-step">
              <span className="ch-connect-step-num">3</span>
              <div>
                <div className="ch-connect-step-title">连接并选项目</div>
                <div className="ch-connect-step-desc">进入任务工作台开始协作</div>
              </div>
            </div>
          </div>

          {formBody}
          <BackupViewer />
        </section>
      </div>
    );
  }

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>连接、会话与权限范围</h1>
          <p className="ch-muted">管理当前 Windows 桌面端的 Hub 连接状态、实时同步流与已获授动作清单。</p>
        </div>
        {hub.snapshot && onConnectedOpenTasks && (
          <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={onConnectedOpenTasks}>
            返回任务工作台
          </button>
        )}
      </div>

      <div className="ch-connect-grid">
        <section className="ch-card">
          <div className="ch-section-head">
            <h2 className="ch-section-title">Hub 连接设置</h2>
            <StatusBadge value={hub.connection} />
          </div>
          {formBody}
          <BackupViewer />
        </section>

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <section className="ch-card">
            <div className="ch-section-head">
              <h2 className="ch-section-title">当前已验证会话</h2>
              <span className="ch-code-tag">p1-hub-api-r21</span>
            </div>
            <KeyValueGrid
              items={[
                { label: "用户名称", value: <strong>{hub.identity.display_name}</strong> },
                { label: "用户 ID", value: <IdChip value={hub.identity.user_id} /> },
                { label: "会话 ID", value: <IdChip value={hub.identity.session_id} /> },
                { label: "会话有效期", value: <TimeText value={hub.identity.expires_at} mode="countdown" /> },
                ...(hub.snapshot ? [
                  { label: "当前项目", value: <strong>{hub.snapshot.project.name}</strong> },
                  { label: "权限修订", value: `r${hub.snapshot.project.permission_revision}` },
                  { label: "同步流", value: <IdChip value={hub.snapshot.stream_id} /> },
                  { label: "快照游标", value: <span className="ch-mono">#{hub.snapshot.cursor}</span> },
                  { label: "最近快照时间", value: <TimeText value={hub.snapshot.captured_at} /> },
                ] : []),
              ]}
            />
          </section>

          {hub.stackHealth && (
            <section className="ch-card">
              <div className="ch-section-head">
                <h2 className="ch-section-title">Hub 服务运行状态</h2>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <StatusBadge value={hub.stackHealth.status} />
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => { void hub.refreshStackHealth(); }}>
                    重新检查
                  </button>
                </div>
              </div>
              <KeyValueGrid
                items={[
                  {
                    label: "数据库状态",
                    value: hub.stackHealth.database.ready
                      ? `就绪 · ${hub.stackHealth.database.business_revision ?? "—"} (${hub.stackHealth.database.application_version ?? "—"})`
                      : "未就绪",
                  },
                  {
                    label: "后台 Worker",
                    value: <StatusBadge value={hub.stackHealth.worker.online ? "online" : "stopped"} label={hub.stackHealth.worker.online ? "在线" : `离线 (${hub.stackHealth.worker.detail})`} />,
                  },
                  {
                    label: "Hub API 独立监测",
                    value: hub.stackHealth.hub_monitor_configured
                      ? "已登记，监测进程是否在线请到监测端查看"
                      : <span className="ch-status warn">控制面故障通知未覆盖</span>,
                  },
                  {
                    label: "本机资源宿主 (ResourceHost)",
                    value: !hub.stackHealth.resource_host.configured
                      ? "未配置"
                      : hub.stackHealth.resource_host.reachable ? "已连通" : "不可达",
                  },
                  {
                    label: "工程执行器",
                    value: hub.stackHealth.engineering_registered ? "已注册" : "未注册（仅基础管理）",
                  },
                  {
                    label: "远端节点心跳",
                    value: `共 ${hub.stackHealth.remote_channel.target_count} 台 · 在线 ${hub.stackHealth.remote_channel.online_target_count} · 过期 ${hub.stackHealth.remote_channel.stale_target_count}`,
                  },
                  { label: "探测时间", value: <TimeText value={hub.stackHealth.checked_at} /> },
                ]}
              />
              {hub.stackHealth.warnings.length > 0 && (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {hub.stackHealth.warnings.map(code => <span className="ch-code-tag" key={code}>{code}</span>)}
                </div>
              )}
            </section>
          )}

          <section className="ch-card">
            <div className="ch-section-head">
              <h2 className="ch-section-title">
                <IconCheck size={15} style={{ color: "var(--success-fg)" }} />
                <span>当前项目已获授权限 ({hub.snapshot?.available_actions.length ?? 0})</span>
              </h2>
              <span className="ch-muted">按钮可用状态按当前权限计算，每次提交仍会由服务端校验</span>
            </div>

            {!hub.snapshot ? (
              <p className="ch-muted">尚未加载项目快照，请先在顶部选择或按 ID 打开项目。</p>
            ) : permissionGroups.length === 0 ? (
              <Callout tone="warn" title="当前项目无任何已授动作">
                请联系项目管理员核对当前账户的角色绑定与委托上限。
              </Callout>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {permissionGroups.map(([group, perms]) => (
                  <div key={group} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <span style={{ fontSize: 11, fontWeight: 600, color: "var(--text-muted)" }}>{group}</span>
                    <div className="ch-perm-grid">
                      {perms.map(p => (
                        <div className="ch-perm-item" key={p.code}>
                          <span className="ch-perm-name">{p.label}</span>
                          <span className="ch-perm-code">{p.code}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>

      <ConfirmDialog
        open={confirmForget}
        title="断开并删除本机保存的会话凭据？"
        confirmLabel="确认断开并删除"
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>将断开当前 Hub 连接，并从 Windows 凭据存储（com.cloudhelm.desktop）移除该 Hub 对应的已保存凭据条目。</p>
            <p className="ch-muted" style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <IconAlert size={13} />
              <span>注意：此操作不会撤销服务端会话，也不会取消正在进行的服务端任务。下次连接需重新导入凭据文件。</span>
            </p>
          </div>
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
