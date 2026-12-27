import { useRef, useState } from "react";
import { codeOf } from "../api";
import { useUxMode } from "../lib/uxMode";
import "../styles/ops-settings.css";
import type { RemoteBootstrapResult, SshProbeResult } from "../types";
import type { Hub } from "../useHub";
import { IconCheck, IconChevronDown, IconFolder, IconRefresh, IconServer } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

type FlowView = "credentials" | "probe_install";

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
  const { isExpert } = useUxMode();
  const [view, setView] = useState<FlowView>("credentials");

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
  const hasAdvancedOverrides = targetId !== "remote-prod-1"
    || connectionMode !== "ssh_reverse_tunnel"
    || hubRemoteUrl.trim() !== ""
    || tunnelRemotePort !== "19443"
    || tunnelLocalPort !== "19443"
    || storageMode !== "loopback_ext4"
    || existingMountRoot !== "/var/lib/cloudhelm-remote"
    || hubCaPem.trim() !== ""
    || memoryGib !== "2"
    || cpuCores !== "2"
    || diskGib !== "8"
    || pids !== "512";

  const isDirty = !result && (
    host.trim() !== ""
    || port !== "22"
    || username !== "root"
    || authMode !== "private_key"
    || privateKey !== ""
    || passphrase !== ""
    || password !== ""
    || sudoPassword !== ""
    || probe !== null
    || fingerprintConfirmed
    || hasAdvancedOverrides
  );

  const memoryMib = Math.round(Number(memoryGib) * 1024);
  const cpuMillicores = Math.round(Number(cpuCores) * 1000);
  const diskNumber = Number(diskGib);
  const pidsNumber = Number(pids);

  const hostReason = hub.whyCannot("project.manage")
    ?? (!host.trim() || !isValidPort(port) ? "请填写 SSH 主机和有效端口（1–65535）" : undefined);

  const loginReadyReason = hostReason
    ?? (!probe ? "请先获取并核对远端主机指纹" : undefined)
    ?? (!fingerprintConfirmed ? "请先勾选确认远端主机指纹" : undefined)
    ?? (!username.trim() || !(authMode === "private_key" ? privateKey.trim() : password)
      ? "请填写 SSH 登录用户名与认证凭据"
      : undefined);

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
      ? "请在高级存储与网络设置中填写有效的隧道端口（1024–65535）"
      : undefined);

  const storageReason = storageMode === "existing_mount" && !existingMountRoot.trim()
    ? "请在高级存储与网络设置中填写已有挂载点的绝对路径"
    : undefined;

  const probeEnvReason = loginReadyReason ?? quotaReason ?? networkReason ?? storageReason;
  const checksPassed = Boolean(system && system.checks.every(item => item.passed));
  const bootstrapDisabledReason = probeEnvReason
    ?? (!system ? "请等待环境探测完成或点击「重新探测环境」" : undefined)
    ?? (!checksPassed ? "存在未通过的环境检查项，修复后请重新探测" : undefined)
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
    ...(connectionMode === "direct_https"
      ? { hub_remote_url: hubRemoteUrl.trim() }
      : {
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

  const handleProbe = async (mode: "host" | "environment") => {
    setError("");
    setSystem(null);
    setProbing(true);
    if (mode === "host") {
      setProbe(null);
      setFingerprintConfirmed(false);
    }
    try {
      const res = await hub.submitSecret<SshProbeResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/ssh-probe`,
        mode === "host" ? { host: host.trim(), port: Number(port) } : installationInput(),
      );
      if (mode === "host") setProbe(res);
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

  const enterProbeAndInstall = () => {
    if (loginReadyReason) return;
    setError("");
    setView("probe_install");
    if (!system && !probeEnvReason) {
      void handleProbe("environment");
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isBusy || result) return;
    if (view === "credentials") {
      enterProbeAndInstall();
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

  const activeVisualStep: 1 | 2 | 3 = view === "credentials" ? 1 : checksPassed ? 3 : 2;
  const wizardSteps = [
    { id: 1 as const, title: "填写主机与登录信息", sub: host.trim() ? `${username || "root"}@${host.trim()}:${port}` : "主机地址与 SSH 认证", done: !loginReadyReason },
    { id: 2 as const, title: "一键自动探测环境", sub: system ? (checksPassed ? "探测全部通过" : "存在待处理项") : "校验系统与 Docker", done: checksPassed },
    { id: 3 as const, title: "使用推荐默认配置安装", sub: hasAdvancedOverrides ? "按自定义高级配置安装" : "默认隔离存储与安全隧道", done: Boolean(result) },
  ];

  return (
    <ModalShell
      title="接入远端节点（SSH 自动引导）"
      titleId="ch-ssh-bootstrap-title"
      size="lg"
      asForm
      onSubmit={handleSubmit}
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
            {view === "probe_install" && (
              <button
                type="button"
                className="ch-btn"
                disabled={isBusy}
                onClick={() => { setError(""); setView("credentials"); }}
              >
                返回修改登录信息
              </button>
            )}
            <button type="button" className="ch-btn" onClick={requestClose} disabled={isBusy}>取消</button>
            {view === "credentials" ? (
              <ActionButton
                type="submit"
                variant="primary"
                disabled={isBusy || !!loginReadyReason}
                disabledReason={loginReadyReason}
              >
                一键自动探测环境
              </ActionButton>
            ) : (
              <ActionButton
                type="submit"
                variant="primary"
                disabled={isBusy || !!bootstrapDisabledReason}
                disabledReason={bootstrapDisabledReason}
              >
                {submitting
                  ? "正在安装并登记节点（最多 5 分钟）…"
                  : hasAdvancedOverrides
                    ? "按当前配置开始安装"
                    : "使用推荐默认配置安装"}
              </ActionButton>
            )}
          </>
        )
      )}
    >
      {result ? (
        <div className="ch-stack-md">
          {result.steps.some(s => s.step === "reverse_tunnel_check" && s.status === "failed") ? (
            <Callout tone="warn" title="节点已登记，隧道待重连">请在服务器节点详情页查看断线原因并重新连接。</Callout>
          ) : (
            <Callout tone="success" title="远端节点已安装并完成登记">
              远端服务已启动并完成登记，现在可以直接绑定发布环境。如需在目标机直接构建，请管理员在 Hub 运行 connect-runner 完成构建配置。
            </Callout>
          )}
          <KeyValueGrid
            items={[
              { label: "目标节点 ID", value: <IdChip value={result.target_id} /> },
              { label: "安装标识", value: <IdChip value={result.installation_id} /> },
              { label: "执行器实例", value: <IdChip value={result.executor_instance} /> },
              { label: "当前版本", value: <span className="ch-mono">版本 {result.generation}</span> },
              { label: "回连地址", value: <span className="ch-mono">{result.hub_url_configured}</span> },
              { label: "托管单元", value: <span className="ch-mono">{result.service_unit} / {result.docker_unit}</span> },
            ]}
          />
          <div className="ch-card-subtle ch-stack-xs">
            <strong>引导执行步骤明细</strong>
            {result.steps.map(s => (
              <div key={s.step} className="ch-row ch-row-wrap">
                <StatusBadge value={s.status === "ok" ? "passed" : s.status === "skipped" ? "skipped" : "failed"} label={s.status} />
                <span className="ch-mono">{s.step}</span>
                <span className="ch-muted">{s.detail}</span>
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div className="ch-form-stack">
          <div className="ch-wizard-steps" role="list" aria-label="接入远端节点流程">
            {wizardSteps.map(item => {
              const isActive = activeVisualStep === item.id;
              const isCompleted = item.done && !isActive;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`ch-wizard-step${isActive ? " active" : ""}${isCompleted ? " done" : ""}`}
                  disabled={isBusy || (item.id > 1 && !!loginReadyReason)}
                  onClick={() => {
                    if (isBusy) return;
                    if (item.id === 1) { setError(""); setView("credentials"); }
                    else if (!loginReadyReason) enterProbeAndInstall();
                  }}
                >
                  <span className="ch-wizard-num">{isCompleted ? <IconCheck size={12} /> : item.id}</span>
                  <span className="ch-min-w-0">
                    <div className="ch-wizard-title">{item.title}</div>
                    <div className="ch-wizard-sub ch-truncate">{item.sub}</div>
                  </span>
                </button>
              );
            })}
          </div>

          <fieldset className="ch-form-stack" style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }} disabled={isBusy}>
            {view === "credentials" ? (
              <>
                <p className="ch-field-hint">
                  填写服务器 SSH 连接信息并核对首次主机指纹，随后自动探测目标机环境。登录凭据仅用于本次安装，不会持久保存。
                </p>

                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 主机 IP / 域名</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={host}
                      onChange={e => { setHost(e.target.value); invalidateHost(); }}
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
                      onChange={e => { setPort(e.target.value); invalidateHost(); }}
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
                        <span>我已核对主机指纹无误，允许 Hub 连接并探测该服务器。</span>
                      </label>
                    </>
                  ) : (
                    <span className="ch-field-hint">先点击右侧「获取主机指纹」确认服务器身份，避免连接到错误主机。</span>
                  )}
                </div>

                <div className="ch-form-row-3">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 登录用户</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={username}
                      onChange={e => { setUsername(e.target.value); invalidateEnvironment(); }}
                      required
                      placeholder="root 或具备 sudo 的账户"
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">认证方式</span>
                    <select
                      className="ch-select"
                      value={authMode}
                      onChange={e => { setAuthMode(e.target.value as "private_key" | "password"); invalidateEnvironment(); }}
                    >
                      <option value="private_key">SSH 私钥（推荐）</option>
                      <option value="password">SSH 密码</option>
                    </select>
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">sudo 密码（可选）</span>
                    <input
                      className="ch-input"
                      type="password"
                      value={sudoPassword}
                      onChange={e => { setSudoPassword(e.target.value); invalidateEnvironment(); }}
                      placeholder="root 或免密请留空"
                    />
                  </label>
                </div>

                {authMode === "private_key" ? (
                  <div className="ch-form-row">
                    <div className="ch-field">
                      <div className="ch-file-row">
                        <span className="ch-field-label">SSH 私钥 PEM</span>
                        <div className="ch-inline-actions">
                          <input ref={keyFileRef} type="file" hidden onChange={e => void handleImportKeyFile(e)} />
                          <button type="button" className="ch-btn ch-btn-xs" onClick={() => keyFileRef.current?.click()}>
                            <IconFolder size={12} />
                            <span>选择私钥文件</span>
                          </button>
                          {keyFileName && <span className="ch-code-tag" title={keyFileName}>已载入：{keyFileName}</span>}
                        </div>
                      </div>
                      <textarea
                        className="ch-textarea ch-input-mono"
                        rows={3}
                        value={privateKey}
                        onChange={e => { setPrivateKey(e.target.value); setKeyFileName(""); invalidateEnvironment(); }}
                        placeholder="选择本机私钥文件，或直接粘贴 -----BEGIN OPENSSH PRIVATE KEY-----"
                        required
                      />
                    </div>
                    <label className="ch-field">
                      <span className="ch-field-label">私钥口令 Passphrase（可选）</span>
                      <input
                        className="ch-input"
                        type="password"
                        value={passphrase}
                        onChange={e => { setPassphrase(e.target.value); invalidateEnvironment(); }}
                        placeholder="无口令私钥请留空"
                      />
                      <span className="ch-field-hint">私钥仅在内存用于本次安装，完成后自动清空。</span>
                    </label>
                  </div>
                ) : (
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 登录密码</span>
                    <input
                      className="ch-input"
                      type="password"
                      value={password}
                      onChange={e => { setPassword(e.target.value); invalidateEnvironment(); }}
                      required
                    />
                  </label>
                )}
              </>
            ) : (
              <>
                <div className="ch-card-subtle ch-form-stack">
                  <div className="ch-section-head">
                    <strong>远端环境自动探测</strong>
                    <ActionButton
                      type="button"
                      size="sm"
                      disabled={!!probeEnvReason || isBusy}
                      disabledReason={probeEnvReason}
                      onClick={() => void handleProbe("environment")}
                    >
                      <IconRefresh size={12} />
                      <span>{probing ? "正在探测远端环境…" : system ? "重新探测" : "立即探测"}</span>
                    </ActionButton>
                  </div>

                  {probing && !system ? (
                    <Callout tone="info">正在通过 SSH 检查目标主机的系统权限、Docker、systemd 与磁盘空间…</Callout>
                  ) : system ? (
                    <>
                      <div className="ch-row ch-row-wrap">
                        <strong>{system.os_pretty_name}</strong>
                        <span className="ch-code-inline">{system.arch}</span>
                        <span className="ch-muted">可用磁盘 {formatGib(system.free_disk_bytes)}</span>
                      </div>
                      <div className="ch-stack-xs">
                        {system.checks.map(item => (
                          <div className="ch-row ch-row-wrap" key={item.key}>
                            <StatusBadge value={item.passed ? "passed" : "failed"} label={item.passed ? "通过" : "未通过"} />
                            <span>{item.detail}</span>
                          </div>
                        ))}
                      </div>
                    </>
                  ) : (
                    <span className="ch-field-hint">
                      {probeEnvReason ?? "配置已调整，请点击右上角「立即探测」核对安装条件。"}
                    </span>
                  )}
                </div>

                <div className="ch-card-subtle ch-stack-xs">
                  <div className="ch-row-between ch-row-wrap">
                    <strong>{hasAdvancedOverrides ? "当前安装配置摘要（已自定义高级项）" : "将使用推荐默认配置自动安装"}</strong>
                    <span className="ch-code-tag">节点 ID：{targetId || "未填"}</span>
                  </div>
                  <KeyValueGrid
                    items={[
                      { label: "目标主机", value: <span className="ch-mono">{username}@{host.trim()}:{port}</span> },
                      { label: "网络回连", value: connectionMode === "direct_https" ? `直连 HTTPS（${hubRemoteUrl.trim() || "未填"}）` : "自动建立安全反向隧道（推荐）" },
                      { label: "节点配额", value: <span className="ch-mono">{cpuCores} 核 CPU · {memoryGib} GiB 内存 · {diskGib} GiB 磁盘</span> },
                      { label: "存储隔离", value: storageMode === "loopback_ext4" ? "自动创建定容隔离存储" : `已有挂载点（${existingMountRoot}）` },
                    ]}
                  />
                </div>

                <details className="ch-expert-section" open={isExpert || hasAdvancedOverrides}>
                  <summary>
                    <span>高级存储与网络设置（可选 · 存储方式、隧道端口、工作目录与资源配额）</span>
                    <IconChevronDown size={14} />
                  </summary>
                  <div className="ch-expert-section-body">
                    <div className="ch-form-row">
                      <label className="ch-field">
                        <span className="ch-field-label">目标节点 ID</span>
                        <input
                          className="ch-input ch-input-mono"
                          value={targetId}
                          onChange={e => { setTargetId(e.target.value); setError(""); }}
                          required
                          placeholder="remote-prod-1"
                        />
                        <span className="ch-field-hint">修改节点 ID 不会清空已通过的环境探测结果。</span>
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">存储配额方式</span>
                        <select
                          className="ch-select"
                          value={storageMode}
                          onChange={e => { setStorageMode(e.target.value as "loopback_ext4" | "existing_mount"); invalidateEnvironment(); }}
                        >
                          <option value="loopback_ext4">自动创建定容 ext4 loopback 镜像挂载（推荐）</option>
                          <option value="existing_mount">复用目标机已有独立挂载点</option>
                        </select>
                      </label>
                    </div>

                    {storageMode === "existing_mount" && (
                      <label className="ch-field">
                        <span className="ch-field-label">自定义挂载点 / 工作目录绝对路径</span>
                        <input
                          className="ch-input ch-input-mono"
                          value={existingMountRoot}
                          onChange={e => { setExistingMountRoot(e.target.value); invalidateEnvironment(); }}
                          required
                          placeholder="/var/lib/cloudhelm-remote"
                        />
                      </label>
                    )}

                    <div className="ch-quota-grid">
                      <label className="ch-field">
                        <span className="ch-field-label">内存上限 (GiB)</span>
                        <input className="ch-input ch-input-mono" type="number" min={0.25} step="0.25" value={memoryGib} onChange={e => { setMemoryGib(e.target.value); invalidateEnvironment(); }} required />
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">CPU 核数 (核)</span>
                        <input className="ch-input ch-input-mono" type="number" min={0.25} step="0.25" value={cpuCores} onChange={e => { setCpuCores(e.target.value); invalidateEnvironment(); }} required />
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">磁盘配额 (GiB)</span>
                        <input className="ch-input ch-input-mono" type="number" min={1} step="0.5" value={diskGib} onChange={e => { setDiskGib(e.target.value); invalidateEnvironment(); }} required />
                      </label>
                      <label className="ch-field">
                        <span className="ch-field-label">进程数上限 (PIDs)</span>
                        <input className="ch-input ch-input-mono" type="number" min={64} step={1} value={pids} onChange={e => { setPids(e.target.value); invalidateEnvironment(); }} required />
                      </label>
                    </div>

                    <label className="ch-field">
                      <span className="ch-field-label">回连 Hub 模式</span>
                      <select
                        className="ch-select"
                        value={connectionMode}
                        onChange={e => { setConnectionMode(e.target.value as "direct_https" | "ssh_reverse_tunnel"); invalidateEnvironment(); }}
                      >
                        <option value="ssh_reverse_tunnel">SSH 反向隧道（推荐，适合 Hub 无公网 IP）</option>
                        <option value="direct_https">直连 HTTPS Hub（远端可直接访问 Hub 地址）</option>
                      </select>
                    </label>

                    {connectionMode === "direct_https" ? (
                      <label className="ch-field">
                        <span className="ch-field-label">Hub 远端通道 HTTPS 地址</span>
                        <input
                          className="ch-input ch-input-mono"
                          type="url"
                          value={hubRemoteUrl}
                          onChange={e => { setHubRemoteUrl(e.target.value); invalidateEnvironment(); }}
                          required
                          placeholder="https://hub.example.com:19443"
                        />
                        <span className="ch-field-hint">填写目标机可访问且在证书覆盖范围内的地址；127.0.0.1 指向目标机自身。</span>
                      </label>
                    ) : (
                      <div className="ch-form-row">
                        <label className="ch-field">
                          <span className="ch-field-label">远端回环监听端口</span>
                          <input className="ch-input ch-input-mono" type="number" min={1024} max={65535} value={tunnelRemotePort} onChange={e => { setTunnelRemotePort(e.target.value); invalidateEnvironment(); }} required />
                        </label>
                        <label className="ch-field">
                          <span className="ch-field-label">本机 Hub 远端通道端口</span>
                          <input className="ch-input ch-input-mono" type="number" min={1024} max={65535} value={tunnelLocalPort} onChange={e => { setTunnelLocalPort(e.target.value); invalidateEnvironment(); }} required />
                        </label>
                      </div>
                    )}

                    <label className="ch-field">
                      <span className="ch-field-label">自定义 Hub CA 证书（PEM，可选）</span>
                      <textarea
                        className="ch-textarea ch-input-mono"
                        rows={2}
                        value={hubCaPem}
                        onChange={e => { setHubCaPem(e.target.value); invalidateEnvironment(); }}
                        placeholder="留空自动读取 Hub 侧 CLOUDHELM_REMOTE_CA_FILE"
                      />
                    </label>
                  </div>
                </details>

                {submitting && (
                  <Callout tone="info" title="正在由 Hub 自动安装并登记远端节点">
                    正在上传运行包、配置隔离存储与守护服务、签发凭据并验证回连通道（视网络与主机性能通常需要 1–5 分钟，请勿关闭窗口）。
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
