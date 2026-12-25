import { useRef, useState } from "react";
import { codeOf } from "../api";
import { IconCheck, IconFolder, IconRefresh, IconServer } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";
import type { RemoteBootstrapResult, SshProbeResult } from "../types";
import type { Hub } from "../useHub";
import "../styles/phase4-ops-settings.css";

type WizardStep = 1 | 2 | 3;

const MAX_KEY_FILE_BYTES = 256 * 1024;

function formatGib(bytes: number): string {
  return `${(bytes / (1024 ** 3)).toFixed(2)} GiB`;
}

function isValidPort(raw: string, min = 1): boolean {
  const n = Number(raw);
  return Number.isInteger(n) && n >= min && n <= 65535;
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
  const [step, setStep] = useState<WizardStep>(1);

  const [targetId, setTargetId] = useState("remote-prod-1");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("22");
  const [username, setUsername] = useState("root");
  const [authMode, setAuthMode] = useState<"private_key" | "password">("private_key");
  const [privateKey, setPrivateKey] = useState("");
  const [keyFileName, setKeyFileName] = useState("");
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
  const [storageMode, setStorageMode] = useState<"loopback_ext4" | "existing_mount">("loopback_ext4");
  const [existingMountRoot, setExistingMountRoot] = useState("/var/lib/cloudhelm-remote");
  const [memoryGib, setMemoryGib] = useState("2");
  const [cpuCores, setCpuCores] = useState("2");
  const [diskGib, setDiskGib] = useState("8");
  const [pids, setPids] = useState("512");

  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<RemoteBootstrapResult | null>(null);
  const [error, setError] = useState("");
  const keyFileRef = useRef<HTMLInputElement>(null);

  const isBusy = probing || submitting;
  const isDirty = !result && (
    targetId !== "remote-prod-1"
    || host.trim() !== ""
    || port !== "22"
    || username !== "root"
    || authMode !== "private_key"
    || privateKey !== ""
    || passphrase !== ""
    || password !== ""
    || sudoPassword !== ""
    || probe !== null
    || fingerprintConfirmed
    || connectionMode !== "ssh_reverse_tunnel"
    || hubRemoteUrl.trim() !== ""
    || hubCaPem.trim() !== ""
    || tunnelRemotePort !== "19443"
    || tunnelLocalPort !== "19443"
    || storageMode !== "loopback_ext4"
    || existingMountRoot !== "/var/lib/cloudhelm-remote"
    || memoryGib !== "2"
    || cpuCores !== "2"
    || diskGib !== "8"
    || pids !== "512"
  );

  const memoryMib = Math.round(Number(memoryGib) * 1024);
  const cpuMillicores = Math.round(Number(cpuCores) * 1000);
  const diskNumber = Number(diskGib);
  const pidsNumber = Number(pids);

  const hostReason = hub.whyCannot("project.manage")
    ?? (!host.trim() || !isValidPort(port) ? "请填写 SSH 主机和有效端口（1–65535）" : undefined);

  const step1NextReason = hostReason
    ?? (!probe ? "请先获取远端主机指纹" : undefined)
    ?? (!fingerprintConfirmed ? "请先勾选确认主机指纹" : undefined);

  const quotaReason = (!Number.isFinite(memoryMib) || memoryMib < 256)
    ? "内存上限至少为 0.25 GiB（256 MiB）"
    : (!Number.isFinite(cpuMillicores) || cpuMillicores < 250)
      ? "CPU 核数配额至少为 0.25 核"
      : (!Number.isFinite(diskNumber) || diskNumber < 1)
        ? "磁盘配额至少为 1 GiB"
        : (!Number.isInteger(pidsNumber) || pidsNumber < 64)
          ? "进程数上限需为不小于 64 的整数"
          : undefined;

  const networkReason = connectionMode === "direct_https"
    ? (!hubRemoteUrl.trim() ? "直连模式下请填写目标机可访问的 Hub HTTPS 地址" : undefined)
    : (!isValidPort(tunnelRemotePort, 1024) || !isValidPort(tunnelLocalPort, 1024)
      ? "请在高级选项中填写有效的反向隧道端口（1024–65535）"
      : undefined);

  const storageReason = storageMode === "existing_mount" && !existingMountRoot.trim()
    ? "请在高级选项中填写已有挂载点的绝对路径"
    : undefined;

  const checkReason = step1NextReason
    ?? (!username.trim() || !(authMode === "private_key" ? privateKey.trim() : password) ? "请填写 SSH 登录用户名与认证凭据" : undefined)
    ?? quotaReason
    ?? networkReason
    ?? storageReason;

  const bootstrapDisabledReason = checkReason
    ?? (!system ? "请先点击「检查安装环境」确认远端主机条件" : undefined)
    ?? (system?.checks.some(item => !item.passed) ? "存在未通过的检查项，修复后请重新检查" : undefined)
    ?? (!targetId.trim() ? "请填写目标节点 ID" : undefined);

  const invalidateHost = () => {
    setProbe(null);
    setFingerprintConfirmed(false);
    setSystem(null);
    setError("");
  };

  const invalidateEnvironment = () => {
    setSystem(null);
    setError("");
  };

  const handleImportKeyFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (file.size > MAX_KEY_FILE_BYTES) {
      setError("私钥文件过大（超过 256 KiB），请确认选择的是 SSH 私钥文件。");
      return;
    }
    try {
      const content = await file.text();
      if (!content.trim()) {
        setError("所选私钥文件为空，请重新选择或直接粘贴。");
        return;
      }
      setPrivateKey(content);
      setKeyFileName(file.name);
      invalidateEnvironment();
    } catch {
      setError("读取本机私钥文件失败，请改为手动粘贴。");
    }
  };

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
      memory_mib: memoryMib,
      cpu_millicores: cpuMillicores,
      disk_bytes: Math.round(diskNumber * 1024 ** 3),
      pids: pidsNumber,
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
    if (probing || submitting || result) return;
    if (step === 1) {
      if (!step1NextReason) setStep(2);
      return;
    }
    if (step === 2) {
      if (!checkReason) setStep(3);
      return;
    }
    if (bootstrapDisabledReason) return;
    setError("");
    setSubmitting(true);
    try {
      const res = await hub.submitSecret<RemoteBootstrapResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/bootstrap-ssh`,
        { ...installationInput(), target_id: targetId.trim(), credential_lifetime_days: 90 },
      );
      setResult(res);
      setPrivateKey("");
      setKeyFileName("");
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

  const step1Done = !step1NextReason;
  const step2Done = !checkReason;

  const wizardSteps: { id: WizardStep; title: string; sub: string; done: boolean; unlocked: boolean }[] = [
    { id: 1, title: "连接与核对指纹", sub: host.trim() ? `${host.trim()}:${port}` : "填写 SSH 主机", done: step1Done, unlocked: true },
    { id: 2, title: "凭据与资源配额", sub: `${memoryGib} GiB / ${cpuCores} 核 / ${diskGib} GiB`, done: step2Done, unlocked: step1Done },
    { id: 3, title: "环境检查与安装", sub: system ? "环境已检查" : "检查并登记节点", done: Boolean(result), unlocked: step1Done && step2Done },
  ];

  const hasAdvancedOverrides = targetId !== "remote-prod-1"
    || tunnelRemotePort !== "19443"
    || tunnelLocalPort !== "19443"
    || storageMode !== "loopback_ext4"
    || hubCaPem.trim() !== "";

  return (
    <ModalShell
      title="接入远端节点（SSH 自动引导）"
      titleId="ch-ssh-bootstrap-title"
      size="lg"
      asForm
      onSubmit={handleBootstrap}
      dirty={isDirty}
      busy={isBusy}
      onClose={close}
      footer={requestClose => (
        result ? (
          <button type="button" className="ch-btn ch-btn-primary" onClick={close}>
            <IconCheck size={13} />
            <span>完成并关闭</span>
          </button>
        ) : (
          <>
            {step > 1 && (
              <button
                type="button"
                className="ch-btn"
                disabled={isBusy}
                onClick={() => {
                  setError("");
                  setStep(prev => (prev === 3 ? 2 : 1));
                }}
              >
                上一步
              </button>
            )}
            <button type="button" className="ch-btn" onClick={requestClose} disabled={isBusy}>取消</button>
            {step === 1 && (
              <ActionButton
                type="button"
                variant="primary"
                disabled={isBusy || !!step1NextReason}
                disabledReason={step1NextReason}
                onClick={() => {
                  setError("");
                  setStep(2);
                }}
              >
                下一步：凭据与配额
              </ActionButton>
            )}
            {step === 2 && (
              <ActionButton
                type="button"
                variant="primary"
                disabled={isBusy || !!checkReason}
                disabledReason={checkReason}
                onClick={() => {
                  setError("");
                  setStep(3);
                }}
              >
                下一步：环境检查与安装
              </ActionButton>
            )}
            {step === 3 && (
              <ActionButton
                type="submit"
                variant="primary"
                disabled={isBusy || !!bootstrapDisabledReason}
                disabledReason={bootstrapDisabledReason}
              >
                {submitting ? "正在安装并登记节点（最多 5 分钟）…" : "开始安装并登记节点"}
              </ActionButton>
            )}
          </>
        )
      )}
    >
      {result ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {result.steps.some(s => s.step === "reverse_tunnel_check" && s.status === "failed")
            ? <Callout tone="warn" title="节点已登记，隧道待重连">请在部署节点的详情页查看断线原因并重新连接。</Callout>
            : (
              <Callout tone="success" title="远端节点已安装并完成登记">
                远端服务已启动并完成登记，请绑定环境并等待节点上报。如需在目标机直接构建，请管理员在 Hub 运行 connect-runner 完成构建配置。
              </Callout>
            )}
          <KeyValueGrid
            items={[
              { label: "目标 ID", value: <IdChip value={result.target_id} /> },
              { label: "安装标识", value: <IdChip value={result.installation_id} /> },
              { label: "执行器实例", value: <IdChip value={result.executor_instance} /> },
              { label: "当前版本", value: <span className="ch-mono">版本 {result.generation}</span> },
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
        <div className="ch-form-stack">
          <div className="ch-p4-wizard-steps" role="tablist" aria-label="接入远端节点步骤">
            {wizardSteps.map(item => {
              const isActive = step === item.id;
              const isCompleted = item.done && !isActive;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className={`ch-p4-wizard-step${isActive ? " active" : ""}${isCompleted ? " done" : ""}`}
                  disabled={isBusy || !item.unlocked}
                  onClick={() => {
                    if (!item.unlocked || isBusy) return;
                    setError("");
                    setStep(item.id);
                  }}
                >
                  <span className="ch-p4-wizard-num">
                    {isCompleted ? <IconCheck size={12} /> : item.id}
                  </span>
                  <span style={{ minWidth: 0 }}>
                    <div className="ch-p4-wizard-title">{item.title}</div>
                    <div className="ch-p4-wizard-sub ch-p4-truncate">{item.sub}</div>
                  </span>
                </button>
              );
            })}
          </div>

          <fieldset
            className="ch-form-stack"
            style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}
            disabled={isBusy}
          >
            {step === 1 && (
              <>
                <p className="ch-field-hint" style={{ margin: 0 }}>
                  先探测目标主机的 SSH 公钥指纹并人工核对；后续步骤填写的登录凭据仅用于本次环境检查和自动安装，不会持久保存。
                </p>

                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 主机 IP / 域名</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={host}
                      onChange={e => {
                        setHost(e.target.value);
                        invalidateHost();
                      }}
                      required
                      placeholder="192.168.1.50 或 prod-node.example.com"
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 端口</span>
                    <input
                      className="ch-input ch-input-mono"
                      type="number"
                      min={1}
                      max={65535}
                      value={port}
                      onChange={e => {
                        setPort(e.target.value);
                        invalidateHost();
                      }}
                      required
                    />
                  </label>
                </div>

                <div className="ch-card-subtle ch-form-stack">
                  <div className="ch-section-head">
                    <strong>主机指纹核验</strong>
                    <ActionButton
                      type="button"
                      size="sm"
                      disabled={!!hostReason || isBusy}
                      disabledReason={hostReason}
                      onClick={() => void handleProbe("host")}
                    >
                      <IconServer size={12} />
                      <span>{probing && !probe ? "正在获取指纹…" : probe ? "重新获取指纹" : "获取主机指纹"}</span>
                    </ActionButton>
                  </div>
                  {probe ? (
                    <>
                      <div className="ch-preset-row">
                        <span className="ch-code-tag">{probe.host_key_type}</span>
                        <IdChip value={probe.host_key_sha256} full />
                      </div>
                      <label className="ch-check">
                        <input
                          type="checkbox"
                          checked={fingerprintConfirmed}
                          onChange={e => setFingerprintConfirmed(e.target.checked)}
                        />
                        <span>我已通过服务器控制台或运维记录核对完整指纹，允许 Hub 登录检查。</span>
                      </label>
                    </>
                  ) : (
                    <span className="ch-field-hint">
                      点击右侧「获取主机指纹」，确认无误后进入下一步填写登录凭据与配额。
                    </span>
                  )}
                </div>
              </>
            )}

            {step === 2 && (
              <>
                <div className="ch-form-row-3">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 登录用户</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={username}
                      onChange={e => {
                        setUsername(e.target.value);
                        invalidateEnvironment();
                      }}
                      required
                      placeholder="root 或具备 sudo 的账户"
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">认证方式</span>
                    <select
                      className="ch-select"
                      value={authMode}
                      onChange={e => {
                        setAuthMode(e.target.value as "private_key" | "password");
                        invalidateEnvironment();
                      }}
                    >
                      <option value="private_key">SSH 私钥（推荐）</option>
                      <option value="password">SSH 密码</option>
                    </select>
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">sudo 密码（非 root 且非免密时填）</span>
                    <input
                      className="ch-input"
                      type="password"
                      value={sudoPassword}
                      onChange={e => {
                        setSudoPassword(e.target.value);
                        invalidateEnvironment();
                      }}
                      placeholder="留空表示 root 或 NOPASSWD"
                    />
                  </label>
                </div>

                {authMode === "private_key" ? (
                  <div className="ch-form-row">
                    <div className="ch-field">
                      <div className="ch-p4-file-row">
                        <span className="ch-field-label">SSH 私钥 PEM</span>
                        <div className="ch-p4-inline-actions">
                          <input
                            ref={keyFileRef}
                            type="file"
                            style={{ display: "none" }}
                            onChange={e => void handleImportKeyFile(e)}
                          />
                          <button
                            type="button"
                            className="ch-btn ch-p4-btn-xs"
                            onClick={() => keyFileRef.current?.click()}
                          >
                            <IconFolder size={12} />
                            <span>从本机选择私钥文件</span>
                          </button>
                          {keyFileName && (
                            <span className="ch-code-tag" title={keyFileName}>
                              已载入：{keyFileName}
                            </span>
                          )}
                        </div>
                      </div>
                      <textarea
                        className="ch-textarea ch-input-mono"
                        rows={3}
                        value={privateKey}
                        onChange={e => {
                          setPrivateKey(e.target.value);
                          setKeyFileName("");
                          invalidateEnvironment();
                        }}
                        placeholder="点击上方选择本机私钥文件，或直接粘贴 -----BEGIN OPENSSH PRIVATE KEY-----"
                        required
                      />
                    </div>
                    <label className="ch-field">
                      <span className="ch-field-label">私钥口令 Passphrase（可选）</span>
                      <input
                        className="ch-input"
                        type="password"
                        value={passphrase}
                        onChange={e => {
                          setPassphrase(e.target.value);
                          invalidateEnvironment();
                        }}
                        placeholder="无口令私钥请留空"
                      />
                      <span className="ch-field-hint">私钥文件在浏览器内存读取并仅用于本次连接，安装完成后立即清空。</span>
                    </label>
                  </div>
                ) : (
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 登录密码</span>
                    <input
                      className="ch-input"
                      type="password"
                      value={password}
                      onChange={e => {
                        setPassword(e.target.value);
                        invalidateEnvironment();
                      }}
                      required
                    />
                  </label>
                )}

                <div className="ch-card-subtle ch-form-stack">
                  <div className="ch-section-head">
                    <strong>节点资源配额</strong>
                    <span className="ch-field-hint">限制节点上部署容器的硬资源上限</span>
                  </div>
                  <div className="ch-p4-quota-grid">
                    <label className="ch-field">
                      <span className="ch-field-label">内存上限 (GiB)</span>
                      <input
                        className="ch-input ch-input-mono"
                        type="number"
                        min={0.25}
                        step="0.25"
                        value={memoryGib}
                        onChange={e => {
                          setMemoryGib(e.target.value);
                          invalidateEnvironment();
                        }}
                        required
                      />
                    </label>
                    <label className="ch-field">
                      <span className="ch-field-label">CPU 核数 (核)</span>
                      <input
                        className="ch-input ch-input-mono"
                        type="number"
                        min={0.25}
                        step="0.25"
                        value={cpuCores}
                        onChange={e => {
                          setCpuCores(e.target.value);
                          invalidateEnvironment();
                        }}
                        required
                      />
                    </label>
                    <label className="ch-field">
                      <span className="ch-field-label">磁盘配额 (GiB)</span>
                      <input
                        className="ch-input ch-input-mono"
                        type="number"
                        min={1}
                        step="0.5"
                        value={diskGib}
                        onChange={e => {
                          setDiskGib(e.target.value);
                          invalidateEnvironment();
                        }}
                        required
                      />
                    </label>
                    <label className="ch-field">
                      <span className="ch-field-label">进程数上限 (PIDs)</span>
                      <input
                        className="ch-input ch-input-mono"
                        type="number"
                        min={64}
                        step={1}
                        value={pids}
                        onChange={e => {
                          setPids(e.target.value);
                          invalidateEnvironment();
                        }}
                        required
                      />
                    </label>
                  </div>
                </div>

                <label className="ch-field">
                  <span className="ch-field-label">回连 Hub 模式</span>
                  <select
                    className="ch-select"
                    value={connectionMode}
                    onChange={e => {
                      setConnectionMode(e.target.value as "direct_https" | "ssh_reverse_tunnel");
                      invalidateEnvironment();
                    }}
                  >
                    <option value="ssh_reverse_tunnel">SSH 反向隧道（推荐，适合 Hub 所在机器没有公网 IP）</option>
                    <option value="direct_https">直连 HTTPS Hub（远端可直接访问 Hub 地址）</option>
                  </select>
                </label>

                {connectionMode === "direct_https" && (
                  <label className="ch-field">
                    <span className="ch-field-label">Hub 远端通道 HTTPS 地址</span>
                    <input
                      className="ch-input ch-input-mono"
                      type="url"
                      value={hubRemoteUrl}
                      onChange={e => {
                        setHubRemoteUrl(e.target.value);
                        invalidateEnvironment();
                      }}
                      required
                      placeholder="https://hub.example.com:19443"
                    />
                    <span className="ch-field-hint">请填写目标机能访问且在证书覆盖范围内的地址；127.0.0.1 会指向目标机自身。</span>
                  </label>
                )}

                <details className="ch-disclosure" open={hasAdvancedOverrides}>
                  <summary>
                    高级网络与连接选项（节点 ID：{targetId || "未填"} · 存储：{storageMode === "loopback_ext4" ? "自动创建 ext4 镜像" : "已有挂载点"}）
                  </summary>
                  <div className="ch-disclosure-body ch-form-stack">
                    <div className="ch-form-row">
                      <label className="ch-field">
                        <span className="ch-field-label">目标节点 ID</span>
                        <input
                          className="ch-input ch-input-mono"
                          value={targetId}
                          onChange={e => {
                            setTargetId(e.target.value);
                            setError("");
                          }}
                          required
                          placeholder="remote-prod-1"
                        />
                        <span className="ch-field-hint">可在第 3 步随时调整，修改节点 ID 不会清空已通过的环境检查。</span>
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">存储配额方式</span>
                        <select
                          className="ch-select"
                          value={storageMode}
                          onChange={e => {
                            setStorageMode(e.target.value as "loopback_ext4" | "existing_mount");
                            invalidateEnvironment();
                          }}
                        >
                          <option value="loopback_ext4">自动创建定容 ext4 loopback 镜像挂载（推荐）</option>
                          <option value="existing_mount">复用目标机已有独立挂载点</option>
                        </select>
                      </label>
                    </div>

                    {connectionMode === "ssh_reverse_tunnel" && (
                      <div className="ch-form-row">
                        <label className="ch-field">
                          <span className="ch-field-label">远端回环监听端口</span>
                          <input
                            className="ch-input ch-input-mono"
                            type="number"
                            min={1024}
                            max={65535}
                            value={tunnelRemotePort}
                            onChange={e => {
                              setTunnelRemotePort(e.target.value);
                              invalidateEnvironment();
                            }}
                            required
                          />
                        </label>
                        <label className="ch-field">
                          <span className="ch-field-label">本机 Hub 远端通道端口</span>
                          <input
                            className="ch-input ch-input-mono"
                            type="number"
                            min={1024}
                            max={65535}
                            value={tunnelLocalPort}
                            onChange={e => {
                              setTunnelLocalPort(e.target.value);
                              invalidateEnvironment();
                            }}
                            required
                          />
                        </label>
                      </div>
                    )}

                    {storageMode === "existing_mount" && (
                      <label className="ch-field">
                        <span className="ch-field-label">已有独立挂载点绝对路径</span>
                        <input
                          className="ch-input ch-input-mono"
                          value={existingMountRoot}
                          onChange={e => {
                            setExistingMountRoot(e.target.value);
                            invalidateEnvironment();
                          }}
                          required
                          placeholder="/var/lib/cloudhelm-remote"
                        />
                      </label>
                    )}

                    <label className="ch-field">
                      <span className="ch-field-label">自定义 Hub CA 证书（PEM，可选）</span>
                      <textarea
                        className="ch-textarea ch-input-mono"
                        rows={2}
                        value={hubCaPem}
                        onChange={e => {
                          setHubCaPem(e.target.value);
                          invalidateEnvironment();
                        }}
                        placeholder="留空自动读取 Hub 侧 CLOUDHELM_REMOTE_CA_FILE"
                      />
                    </label>
                  </div>
                </details>
              </>
            )}

            {step === 3 && (
              <>
                <KeyValueGrid
                  items={[
                    { label: "目标主机", value: <span className="ch-mono">{username}@{host.trim()}:{port}</span> },
                    { label: "认证方式", value: authMode === "private_key" ? (keyFileName ? `SSH 私钥（${keyFileName}）` : "SSH 私钥") : "SSH 密码" },
                    { label: "回连模式", value: connectionMode === "direct_https" ? `直连 HTTPS（${hubRemoteUrl.trim()}）` : `SSH 反向隧道（${tunnelRemotePort} → ${tunnelLocalPort}）` },
                    { label: "资源配额", value: <span className="ch-mono">{memoryGib} GiB 内存 · {cpuCores} 核 CPU · {diskGib} GiB 磁盘 · {pids} PIDs</span> },
                  ]}
                />

                <label className="ch-field">
                  <span className="ch-field-label">目标节点 ID（登记后在平台中的唯一标识）</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={targetId}
                    onChange={e => {
                      setTargetId(e.target.value);
                      setError("");
                    }}
                    required
                    placeholder="remote-prod-1"
                  />
                  <span className="ch-field-hint">修改节点 ID 不会清空下方已通过的环境检查结果。</span>
                </label>

                <div className="ch-card-subtle ch-form-stack">
                  <div className="ch-section-head">
                    <strong>远端安装环境检查</strong>
                    <ActionButton
                      type="button"
                      size="sm"
                      disabled={!!checkReason || isBusy}
                      disabledReason={checkReason}
                      onClick={() => void handleProbe("environment")}
                    >
                      <IconRefresh size={12} />
                      <span>{probing ? "正在检查远端环境…" : system ? "重新检查" : "检查安装环境"}</span>
                    </ActionButton>
                  </div>
                  {system ? (
                    <>
                      <div style={{ fontSize: 12.5 }}>
                        <strong>{system.os_pretty_name}</strong> · <span className="ch-mono">{system.arch}</span> · 可用磁盘 {formatGib(system.free_disk_bytes)}
                      </div>
                      {system.checks.map(item => (
                        <div className="ch-preset-row" key={item.key}>
                          <StatusBadge value={item.passed ? "passed" : "failed"} label={item.passed ? "通过" : "未通过"} />
                          <span>{item.detail}</span>
                        </div>
                      ))}
                    </>
                  ) : (
                    <span className="ch-field-hint">
                      {checkReason ?? "点击右上角「检查安装环境」，验证系统权限、Docker 与 systemd 依赖、存储配额和网络回连条件。"}
                    </span>
                  )}
                </div>

                {submitting && (
                  <Callout tone="info" title="正在由 Hub 自动安装并登记远端节点">
                    正在依次上传运行包、配置存储配额与守护服务、签发凭据并验证回连通道（视网络与主机性能通常需要 1–5 分钟，请勿关闭窗口）。
                  </Callout>
                )}
              </>
            )}

            {error && <ErrorNotice code={error} prefix="SSH 检查或安装失败" />}
          </fieldset>
        </div>
      )}
    </ModalShell>
  );
}
