import { useEffect, useState } from "react";
import { codeOf } from "../api";
import { IconCheck, IconClose, IconServer } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";
import type { RemoteBootstrapResult, SshProbeResult } from "../types";
import type { Hub } from "../useHub";

function formatGib(bytes: number): string {
  return `${(bytes / (1024 ** 3)).toFixed(2)} GiB`;
}

export function RemoteSshBootstrapModal({
  hub,
  projectId,
  onBootstrapped,
  close,
}: {
  hub: Hub;
  projectId: string;
  onBootstrapped: (result: RemoteBootstrapResult) => void;
  close: () => void;
}) {
  const [targetId, setTargetId] = useState("remote-prod-1");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("22");
  const [username, setUsername] = useState("root");
  const [authMode, setAuthMode] = useState<"private_key" | "password">("private_key");
  const [privateKey, setPrivateKey] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [password, setPassword] = useState("");
  const [sudoPassword, setSudoPassword] = useState("");

  const [probe, setProbe] = useState<SshProbeResult | null>(null);
  const [system, setSystem] = useState<SshProbeResult["system_probe"]>(null);
  const [fingerprintConfirmed, setFingerprintConfirmed] = useState(false);
  const [probing, setProbing] = useState(false);

  const [connectionMode, setConnectionMode] = useState<"direct_https" | "ssh_reverse_tunnel">("ssh_reverse_tunnel");
  const [hubRemoteUrl, setHubRemoteUrl] = useState("");
  const [hubCaPem, setHubCaPem] = useState("");
  const [tunnelRemotePort, setTunnelRemotePort] = useState("19443");
  const [tunnelLocalPort, setTunnelLocalPort] = useState("19443");
  const [site, setSite] = useState(false);
  const [sitePort, setSitePort] = useState("58120");
  const [storageMode, setStorageMode] = useState<"loopback_ext4" | "existing_mount">("loopback_ext4");
  const [existingMountRoot, setExistingMountRoot] = useState("/var/lib/cloudhelm-remote");
  const [memoryMib, setMemoryMib] = useState("2048");
  const [cpuMillicores, setCpuMillicores] = useState("2000");
  const [diskGib, setDiskGib] = useState("8");
  const [pids, setPids] = useState("512");

  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<RemoteBootstrapResult | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !probing && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [probing, submitting, close]);

  const hostReason = hub.whyCannot("project.manage")
    ?? (!host.trim() || !Number.isInteger(+port) || +port < 1 || +port > 65535 ? "请填写 SSH 主机和有效端口" : undefined);
  const checkReason = hostReason
    ?? (!probe || !fingerprintConfirmed ? "请先获取并核对主机指纹" : undefined)
    ?? (!username.trim() || !(authMode === "private_key" ? privateKey.trim() : password) ? "请填写 SSH 登录信息" : undefined)
    ?? (connectionMode === "direct_https" && !hubRemoteUrl.trim() ? "请填写目标机可访问的 Hub HTTPS 地址" : undefined);
  const bootstrapDisabledReason = checkReason
    ?? (site && (!Number.isInteger(+sitePort) || +sitePort < 1 || +sitePort > 65535) ? "请填写有效的站点端口" : undefined)
    ?? (!system ? "请先检查安装环境" : undefined)
    ?? (system?.checks.some(item => !item.passed) ? "请修复未通过的检查项，然后重新检查" : undefined)
    ?? (!targetId.trim() ? "请填写目标节点 ID" : undefined);

  const installationInput = () => ({
    host: host.trim(),
    port: Number(port),
    username: username.trim(),
    auth_mode: authMode,
    ...(authMode === "private_key" ? { private_key: privateKey, passphrase: passphrase || undefined } : { password }),
    sudo_password: sudoPassword || undefined,
    expected_host_key_sha256: probe?.host_key_sha256,
    connection_mode: connectionMode,
    ...(connectionMode === "direct_https" ? { hub_remote_url: hubRemoteUrl.trim() } : {
      reverse_tunnel_remote_port: Number(tunnelRemotePort),
      reverse_tunnel_local_port: Number(tunnelLocalPort),
    }),
    hub_ca_pem: hubCaPem.trim() || undefined,
    storage_mode: storageMode,
    existing_mount_root: storageMode === "existing_mount" ? existingMountRoot.trim() : undefined,
    resources: {
      memory_mib: Number(memoryMib),
      cpu_millicores: Number(cpuMillicores),
      disk_bytes: Math.round(Number(diskGib) * 1024 ** 3),
      pids: Number(pids),
    },
  });

  const handleProbe = async (stage: "host" | "environment") => {
    setError("");
    setSystem(null);
    setProbing(true);
    if (stage === "host") {
      setProbe(null);
      setFingerprintConfirmed(false);
    }
    try {
      const res = await hub.submitSecret<SshProbeResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/ssh-probe`,
        stage === "host" ? { host: host.trim(), port: Number(port) } : installationInput(),
      );
      if (stage === "host") setProbe(res);
      else if (res.fingerprint_verified && res.host_key_sha256 === probe?.host_key_sha256) setSystem(res.system_probe);
      else setError("ssh_host_key_mismatch");
    } catch (reason) {
      const code = codeOf(reason);
      setError(code);
      if (code === "ssh_host_key_mismatch") {
        setProbe(null);
        setFingerprintConfirmed(false);
      }
    } finally {
      setProbing(false);
    }
  };

  const handleBootstrap = async (e: React.FormEvent) => {
    e.preventDefault();
    if (bootstrapDisabledReason || probing || submitting) return;
    setError("");
    setSubmitting(true);
    try {
      const res = await hub.submitSecret<RemoteBootstrapResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/bootstrap-ssh`,
        { ...installationInput(), target_id: targetId.trim(), credential_lifetime_days: 90,
          site_port: site ? Number(sitePort) : null },
      );
      setResult(res);
      setPrivateKey("");
      setPassphrase("");
      setPassword("");
      setSudoPassword("");
      onBootstrapped(res);
    } catch (reason) {
      setSystem(null);
      setError(codeOf(reason));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-ssh-bootstrap-title"
      onClick={e => { if (e.target === e.currentTarget && !probing && !submitting) close(); }}
    >
      <form className="ch-modal" style={{ width: "min(720px, 100%)" }} onSubmit={handleBootstrap}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-ssh-bootstrap-title" className="ch-modal-title">SSH 自动引导安装远端节点</h2>
            <span className="ch-field-hint">
              获取指纹时只发送主机和端口。核对后，登录凭据仅用于本次环境检查和安装，不会写入本地 SQLite 或审计日志。
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={probing || submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {result ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {result.steps.some(step => step.step === "reverse_tunnel_check" && step.status === "failed")
                ? <Callout tone="warn" title="节点已登记，隧道待重连">请在远端节点页查看断线原因并重新连接。</Callout>
                : <Callout tone="success" title="远端节点已安装并完成登记">
                Remote Agent 已在目标机以 systemd 托管运行，Hub 已自动采集并保存其安装标识与执行器信息。
                请绑定环境并等待节点上报。桌面 L3 还需管理员在 Hub 运行 connect-runner，完成目标机构建配置后再提交需求。
              </Callout>}
              <KeyValueGrid
                items={[
                  { label: "目标 ID", value: <IdChip value={result.target_id} /> },
                  { label: "安装标识", value: <IdChip value={result.installation_id} /> },
                  { label: "执行器实例", value: <IdChip value={result.executor_instance} /> },
                  { label: "当前版本", value: <span className="ch-mono">版本 {result.generation}</span> },
                  { label: "回连地址", value: <span className="ch-mono">{result.hub_url_configured}</span> },
                  { label: "托管单元", value: <span className="ch-mono">{result.service_unit} / {result.docker_unit}</span> },
                  ...Object.entries(result.secret_refs).map(([slot, ref]) => ({
                    label: slot, value: <IdChip value={ref} full />,
                  })),
                ]}
              />
              <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <strong style={{ fontSize: 12 }}>引导执行步骤明细</strong>
                {result.steps.map(s => (
                  <div key={s.step} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
                    <StatusBadge value={s.status === "ok" ? "passed" : s.status === "skipped" ? "skipped" : "failed"} label={s.status} />
                    <span className="ch-mono">{s.step}</span>
                    <span className="ch-muted">{s.detail}</span>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <fieldset className="ch-form-stack" style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}
              disabled={probing || submitting} onChange={() => { setSystem(null); setError(""); }}>
              <div className="ch-form-row-3">
                <label className="ch-field">
                  <span className="ch-field-label">目标节点 ID</span>
                  <input className="ch-input ch-input-mono" value={targetId} onChange={e => setTargetId(e.target.value)} required placeholder="remote-prod-1" />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">SSH 主机 IP / 域名</span>
                  <input className="ch-input ch-input-mono" value={host} onChange={e => { setHost(e.target.value); setProbe(null); setFingerprintConfirmed(false); }} required placeholder="192.168.1.50" />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">SSH 端口</span>
                  <input className="ch-input ch-input-mono" type="number" min={1} max={65535} value={port} onChange={e => { setPort(e.target.value); setProbe(null); setFingerprintConfirmed(false); }} required />
                </label>
              </div>

              <div className="ch-card-subtle ch-form-stack">
                <div className="ch-section-head">
                  <strong>1 · 核对 SSH 主机指纹</strong>
                  <ActionButton type="button" size="sm" disabled={!!hostReason} disabledReason={hostReason}
                    onClick={() => void handleProbe("host")}>
                    <IconServer size={12} />
                    {probing && !probe ? "正在获取…" : "获取主机指纹"}
                  </ActionButton>
                </div>
                {probe && (
                  <>
                    <div className="ch-preset-row">
                      <span className="ch-code-tag">{probe.host_key_type}</span>
                      <IdChip value={probe.host_key_sha256} full />
                    </div>
                    <label className="ch-check">
                      <input type="checkbox" checked={fingerprintConfirmed} onChange={e => setFingerprintConfirmed(e.target.checked)} />
                      <span>我已通过服务器控制台或管理员核对完整指纹，允许 Hub 登录检查。</span>
                    </label>
                  </>
                )}
              </div>

              <strong>2 · 填写登录信息和安装配置</strong>
              <div className="ch-form-row-3">
                <label className="ch-field">
                  <span className="ch-field-label">SSH 登录用户</span>
                  <input className="ch-input ch-input-mono" value={username} onChange={e => setUsername(e.target.value)} required placeholder="root 或具备 sudo 的账户" />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">认证方式</span>
                  <select className="ch-select" value={authMode} onChange={e => setAuthMode(e.target.value as "private_key" | "password")}>
                    <option value="private_key">SSH 私钥（推荐）</option>
                    <option value="password">SSH 密码</option>
                  </select>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">sudo 密码（非 root 且非免密时填）</span>
                  <input className="ch-input" type="password" value={sudoPassword} onChange={e => setSudoPassword(e.target.value)} placeholder="留空表示 root 或 NOPASSWD" />
                </label>
              </div>

              {authMode === "private_key" ? (
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 私钥 PEM</span>
                    <textarea className="ch-textarea ch-input-mono" rows={3} value={privateKey} onChange={e => setPrivateKey(e.target.value)} placeholder="-----BEGIN OPENSSH PRIVATE KEY-----" required />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">私钥口令 Passphrase（可选）</span>
                    <input className="ch-input" type="password" value={passphrase} onChange={e => setPassphrase(e.target.value)} placeholder="无口令私钥请留空" />
                  </label>
                </div>
              ) : (
                <label className="ch-field">
                  <span className="ch-field-label">SSH 登录密码</span>
                  <input className="ch-input" type="password" value={password} onChange={e => setPassword(e.target.value)} required />
                </label>
              )}

              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">回连 Hub 模式</span>
                  <select className="ch-select" value={connectionMode} onChange={e => setConnectionMode(e.target.value as "direct_https" | "ssh_reverse_tunnel")}>
                    <option value="ssh_reverse_tunnel">SSH 反向隧道（适合本机 WSL 无公网 IP）</option>
                    <option value="direct_https">直连 HTTPS Hub（远端可直接访问 Hub 地址）</option>
                  </select>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">存储配额方式</span>
                  <select className="ch-select" value={storageMode} onChange={e => setStorageMode(e.target.value as "loopback_ext4" | "existing_mount")}>
                    <option value="loopback_ext4">自动创建定容 ext4 loopback 镜像挂载（推荐）</option>
                    <option value="existing_mount">复用目标机已有独立挂载点</option>
                  </select>
                </label>
              </div>

              {connectionMode === "direct_https" ? (
                <label className="ch-field">
                  <span className="ch-field-label">Hub 远端通道 HTTPS 地址</span>
                  <input className="ch-input ch-input-mono" type="url" value={hubRemoteUrl} onChange={e => setHubRemoteUrl(e.target.value)} required placeholder="https://hub.example.com:19443" />
                  <span className="ch-field-hint">使用目标机能访问且在证书内的地址。127.0.0.1 指向目标机自身。</span>
                </label>
              ) : (
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">远端回环监听端口 (`reverse_tunnel_remote_port`)</span>
                    <input className="ch-input ch-input-mono" type="number" min={1024} max={65535} value={tunnelRemotePort} onChange={e => setTunnelRemotePort(e.target.value)} required />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">本机 Hub 远端通道端口 (`reverse_tunnel_local_port`)</span>
                    <input className="ch-input ch-input-mono" type="number" min={1024} max={65535} value={tunnelLocalPort} onChange={e => setTunnelLocalPort(e.target.value)} required />
                  </label>
                </div>
              )}

              <label className="ch-field">
                <span className="ch-field-label">部署应用</span>
                <select className="ch-select" value={site ? "site" : "notes"} onChange={e => setSite(e.target.value === "site")}>
                  <option value="notes">便签项目 · PostgreSQL</option>
                  <option value="site">静态站点或 Node 双服务 · 无数据库</option>
                </select>
              </label>
              {site && <label className="ch-field">
                <span className="ch-field-label">站点在目标机的回环端口（与 Compose 的宿主端口一致）</span>
                <input className="ch-input" type="number" min={1} max={65535} value={sitePort}
                  onChange={e => setSitePort(e.target.value)} required />
              </label>}
              {storageMode === "existing_mount" && (
                <label className="ch-field">
                  <span className="ch-field-label">已有独立挂载点绝对路径 (`existing_mount_root`)</span>
                  <input className="ch-input ch-input-mono" value={existingMountRoot} onChange={e => setExistingMountRoot(e.target.value)} required placeholder="/var/lib/cloudhelm-remote" />
                </label>
              )}

              <div className="ch-form-row-3">
                <label className="ch-field">
                  <span className="ch-field-label">内存硬上限 (MiB)</span>
                  <input className="ch-input ch-input-mono" type="number" min={256} value={memoryMib} onChange={e => setMemoryMib(e.target.value)} required />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">CPU 核数配额 (millicores)</span>
                  <input className="ch-input ch-input-mono" type="number" min={250} value={cpuMillicores} onChange={e => setCpuMillicores(e.target.value)} required />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">磁盘硬配额 (GiB) / PIDs</span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input className="ch-input ch-input-mono" type="number" min={1} step="0.5" value={diskGib} onChange={e => setDiskGib(e.target.value)} required />
                    <input className="ch-input ch-input-mono" type="number" min={64} value={pids} onChange={e => setPids(e.target.value)} required />
                  </div>
                </label>
              </div>

              <label className="ch-field">
                <span className="ch-field-label">当前 Hub 实例的 CA 证书（PEM）</span>
                <textarea className="ch-textarea ch-input-mono" rows={2} value={hubCaPem} onChange={e => setHubCaPem(e.target.value)} placeholder="留空自动读取 Hub 侧 CLOUDHELM_REMOTE_CA_FILE" />
              </label>

              <div className="ch-card-subtle ch-form-stack">
                <div className="ch-section-head">
                  <strong>3 · 检查安装环境</strong>
                  <ActionButton type="button" size="sm" disabled={!!checkReason} disabledReason={checkReason}
                    onClick={e => { if (e.currentTarget.form?.reportValidity()) void handleProbe("environment"); }}>
                    {probing && probe ? "正在检查…" : system ? "重新检查" : "检查安装环境"}
                  </ActionButton>
                </div>
                {system ? (
                  <>
                    <span>{system.os_pretty_name} · {system.arch} · 可用磁盘 {formatGib(system.free_disk_bytes)}</span>
                    {system.checks.map(item => (
                      <div className="ch-preset-row" key={item.key}>
                        <StatusBadge value={item.passed ? "passed" : "failed"} label={item.passed ? "通过" : "未通过"} />
                        <span>{item.detail}</span>
                      </div>
                    ))}
                  </>
                ) : (
                  <span className="ch-field-hint">{checkReason ?? "只读检查权限、系统、安装依赖、存储和 HTTPS 通道。修改配置后请重新检查。"}</span>
                )}
              </div>

              {error && <ErrorNotice code={error} prefix="SSH 检查或安装失败" />}
            </fieldset>
          )}
        </div>

        <div className="ch-modal-foot">
          {result ? (
            <button type="button" className="ch-btn ch-btn-primary" onClick={close}>
              <IconCheck size={13} />
              <span>完成并关闭</span>
            </button>
          ) : (
            <>
              <button type="button" className="ch-btn" onClick={close} disabled={probing || submitting}>取消</button>
              <ActionButton
                type="submit"
                variant="primary"
                disabled={probing || submitting || !!bootstrapDisabledReason}
                disabledReason={bootstrapDisabledReason}
              >
                {submitting ? "正在打包并引导远端节点（最多 5 分钟）…" : "开始由 Hub 自动安装并登记"}
              </ActionButton>
            </>
          )}
        </div>
      </form>
    </div>
  );
}
