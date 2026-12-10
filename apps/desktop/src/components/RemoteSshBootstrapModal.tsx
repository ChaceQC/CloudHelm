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
  const [fingerprintConfirmed, setFingerprintConfirmed] = useState(false);
  const [probing, setProbing] = useState(false);

  const [connectionMode, setConnectionMode] = useState<"direct_https" | "ssh_reverse_tunnel">("ssh_reverse_tunnel");
  const [hubRemoteUrl, setHubRemoteUrl] = useState("https://127.0.0.1:19443");
  const [hubCaPem, setHubCaPem] = useState("");
  const [tunnelRemotePort, setTunnelRemotePort] = useState("19443");
  const [tunnelLocalPort, setTunnelLocalPort] = useState("19443");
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

  const buildSshCreds = () => {
    const body: Record<string, unknown> = {
      host: host.trim(),
      port: Number(port) || 22,
      username: username.trim(),
      auth_mode: authMode,
    };
    if (authMode === "private_key") {
      body.private_key = privateKey;
      if (passphrase) body.passphrase = passphrase;
    } else {
      body.password = password;
    }
    if (sudoPassword) body.sudo_password = sudoPassword;
    return body;
  };

  const hasAuthInput = authMode === "private_key" ? Boolean(privateKey.trim()) : Boolean(password);

  const handleProbe = async () => {
    if (!host.trim()) return;
    setError("");
    setProbing(true);
    setProbe(null);
    setFingerprintConfirmed(false);
    try {
      const payload: Record<string, unknown> = {
        host: host.trim(),
        port: Number(port) || 22,
      };
      if (username.trim() && hasAuthInput) {
        Object.assign(payload, buildSshCreds());
      }
      const res = await hub.submitSecret<SshProbeResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/ssh-probe`,
        payload,
      );
      setProbe(res);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setProbing(false);
    }
  };

  const handleBootstrap = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!probe || !fingerprintConfirmed) return;
    setError("");
    setSubmitting(true);
    try {
      const diskBytes = Math.max(128 * 1024 * 1024, Math.round(Number(diskGib) * (1024 ** 3)));
      const payload: Record<string, unknown> = {
        ...buildSshCreds(),
        target_id: targetId.trim(),
        expected_host_key_sha256: probe.host_key_sha256,
        connection_mode: connectionMode,
        storage_mode: storageMode,
        resources: {
          memory_mib: Number(memoryMib),
          cpu_millicores: Number(cpuMillicores),
          disk_bytes: diskBytes,
          pids: Number(pids),
        },
        credential_lifetime_days: 90,
      };
      if (connectionMode === "direct_https") {
        payload.hub_remote_url = hubRemoteUrl.trim();
      } else {
        payload.reverse_tunnel_remote_port = Number(tunnelRemotePort) || 19443;
        payload.reverse_tunnel_local_port = Number(tunnelLocalPort) || 19443;
      }
      if (hubCaPem.trim()) payload.hub_ca_pem = hubCaPem.trim();
      if (storageMode === "existing_mount") payload.existing_mount_root = existingMountRoot.trim();

      const res = await hub.submitSecret<RemoteBootstrapResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/bootstrap-ssh`,
        payload,
      );
      setResult(res);
      setPrivateKey("");
      setPassphrase("");
      setPassword("");
      setSudoPassword("");
      onBootstrapped(res);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSubmitting(false);
    }
  };

  const bootstrapDisabledReason = hub.whyCannot("project.manage")
    ?? (!host.trim() || !username.trim() || !hasAuthInput ? "请先填写 SSH 连接主机、用户名与认证凭据" : undefined)
    ?? (!probe ? "请先点击「探测主机指纹与环境」获取并核对 SHA-256 指纹" : undefined)
    ?? (!fingerprintConfirmed ? "请先勾选确认远端主机 SHA-256 指纹一致" : undefined)
    ?? (!targetId.trim() ? "请填写目标节点 ID" : undefined);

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
              SSH 私钥、密码与 sudo 密码仅经受控秘密路由直达 Hub 内存并立即擦除，绝不写入本机 SQLite、数据库或审计日志。
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={probing || submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {result ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <Callout tone="success" title="远端节点已自动部署并完成受控登记">
                Remote Agent 已在目标机以 systemd 托管运行，且 Hub 已直接通过物理证明采集其安装与执行器身份入库。
              </Callout>
              <KeyValueGrid
                items={[
                  { label: "目标 ID", value: <IdChip value={result.target_id} /> },
                  { label: "安装标识", value: <IdChip value={result.installation_id} /> },
                  { label: "执行器实例", value: <IdChip value={result.executor_instance} /> },
                  { label: "当前代次", value: <span className="ch-mono">gen {result.generation}</span> },
                  { label: "回连地址", value: <span className="ch-mono">{result.hub_url_configured}</span> },
                  { label: "托管单元", value: <span className="ch-mono">{result.service_unit} / {result.docker_unit}</span> },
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
            <>
              <div className="ch-form-row-3">
                <label className="ch-field">
                  <span className="ch-field-label">目标节点 ID (`target_id`)</span>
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
                    <span className="ch-field-label">SSH 私钥 PEM（仅本次请求驻留内存）</span>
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

              <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div className="ch-section-head">
                  <strong style={{ fontSize: 12 }}>步骤 1 · 强制探测并核验主机 SSH 指纹（防 MITM）</strong>
                  <ActionButton size="sm" disabled={probing || submitting || !host.trim()} onClick={() => void handleProbe()}>
                    <IconServer size={12} />
                    <span>{probing ? "正在探测…" : "探测主机指纹与环境"}</span>
                  </ActionButton>
                </div>
                {probe && (
                  <>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                      <span className="ch-code-tag">{probe.host_key_type}</span>
                      <IdChip value={probe.host_key_sha256} label="SHA-256 指纹" />
                    </div>
                    {probe.system_probe && (
                      <KeyValueGrid
                        items={[
                          { label: "操作系统 / 架构", value: `${probe.system_probe.os_pretty_name} (${probe.system_probe.arch})` },
                          { label: "cgroup v2 / systemd", value: `${probe.system_probe.cgroup_v2 ? "是" : "否"} / ${probe.system_probe.systemd_active ? "运行中" : "未运行"}` },
                          { label: "dockerd / iptables", value: `${probe.system_probe.dockerd_present ? "已安装" : "缺失"} / ${probe.system_probe.iptables_present ? "已安装" : "缺失"}` },
                          { label: "权限与可用磁盘", value: `${probe.system_probe.privilege_mode} · 空闲 ${formatGib(probe.system_probe.free_disk_bytes)}` },
                        ]}
                      />
                    )}
                    <label className="ch-check">
                      <input type="checkbox" checked={fingerprintConfirmed} onChange={e => setFingerprintConfirmed(e.target.checked)} />
                      <span>我已核对目标主机真实公钥指纹与上述 SHA-256 一致，授权 Hub 执行自动引导安装</span>
                    </label>
                  </>
                )}
              </div>

              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">步骤 2 · 回连 Hub 模式</span>
                  <select className="ch-select" value={connectionMode} onChange={e => setConnectionMode(e.target.value as "direct_https" | "ssh_reverse_tunnel")}>
                    <option value="ssh_reverse_tunnel">SSH 反向隧道（适合本机 WSL 无公网固定 IP）</option>
                    <option value="direct_https">直连 HTTPS Hub（远端可直接访问 Hub 地址）</option>
                  </select>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">有界存储方式</span>
                  <select className="ch-select" value={storageMode} onChange={e => setStorageMode(e.target.value as "loopback_ext4" | "existing_mount")}>
                    <option value="loopback_ext4">自动创建定容 ext4 loopback 镜像挂载（推荐）</option>
                    <option value="existing_mount">复用目标机已有独立挂载点</option>
                  </select>
                </label>
              </div>

              {connectionMode === "direct_https" ? (
                <label className="ch-field">
                  <span className="ch-field-label">Hub 远端通道 HTTPS 地址 (`hub_remote_url`)</span>
                  <input className="ch-input ch-input-mono" value={hubRemoteUrl} onChange={e => setHubRemoteUrl(e.target.value)} required placeholder="https://192.168.1.10:19443" />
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
                <span className="ch-field-label">自定义 Hub CA PEM（留空自动复用 Hub 服务端已配置 CA）</span>
                <textarea className="ch-textarea ch-input-mono" rows={2} value={hubCaPem} onChange={e => setHubCaPem(e.target.value)} placeholder="留空自动读取 Hub 侧 CLOUDHELM_REMOTE_CA_FILE" />
              </label>

              {error && <ErrorNotice code={error} prefix="SSH 探测或引导失败" />}
            </>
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
