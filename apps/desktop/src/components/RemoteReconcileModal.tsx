import { useRef, useState } from "react";
import { codeOf } from "../api";
import { IconCheck, IconFolder, IconRefresh } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";
import type { RemoteReconcileExecutorResult, SshProbeResult, TargetListItemView } from "../types";
import type { Hub } from "../useHub";
import "../styles/phase4-ops-settings.css";

const MAX_KEY_FILE_BYTES = 256 * 1024;

export function RemoteReconcileModal({
  hub,
  projectId,
  target,
  onReconciled,
  close,
}: {
  hub: Hub;
  projectId: string;
  target: TargetListItemView;
  onReconciled: (result: RemoteReconcileExecutorResult) => void;
  close: () => void;
}) {
  const initialHost = target.display_host?.trim() ?? "";
  const initialPort = target.ssh_port ? String(target.ssh_port) : "22";
  const initialUsername = "root";

  const [host, setHost] = useState(initialHost);
  const [port, setPort] = useState(initialPort);
  const [username, setUsername] = useState(initialUsername);
  const [authMode, setAuthMode] = useState<"private_key" | "password">("private_key");
  const [privateKey, setPrivateKey] = useState("");
  const [keyFileName, setKeyFileName] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [password, setPassword] = useState("");
  const [sudoPassword, setSudoPassword] = useState("");
  const [restartIfStopped, setRestartIfStopped] = useState(true);
  const [probe, setProbe] = useState<SshProbeResult | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<RemoteReconcileExecutorResult | null>(null);
  const [error, setError] = useState("");
  const keyFileRef = useRef<HTMLInputElement>(null);

  const busy = probing || submitting;
  const dirty = !result && (
    host.trim() !== initialHost
    || port !== initialPort
    || username !== initialUsername
    || authMode !== "private_key"
    || privateKey !== ""
    || passphrase !== ""
    || password !== ""
    || sudoPassword !== ""
    || !restartIfStopped
    || probe !== null
    || confirmed
  );

  const hasAuth = authMode === "private_key" ? Boolean(privateKey.trim()) : Boolean(password);
  const validPort = Number.isInteger(Number(port)) && Number(port) >= 1 && Number(port) <= 65535;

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
      setError("");
    } catch {
      setError("读取本机私钥文件失败，请改为手动粘贴。");
    }
  };

  const handleProbe = async () => {
    if (!host.trim() || !validPort) return;
    setError("");
    setProbing(true);
    setProbe(null);
    setConfirmed(false);
    try {
      const res = await hub.submitSecret<SshProbeResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/ssh-probe`,
        { host: host.trim(), port: Number(port) },
      );
      setProbe(res);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setProbing(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (result || !probe || !confirmed || !validPort) return;
    setError("");
    setSubmitting(true);
    try {
      const body: Record<string, unknown> = {
        host: host.trim(),
        port: Number(port),
        username: username.trim(),
        auth_mode: authMode,
        expected_host_key_sha256: probe.host_key_sha256,
        expected_installation_id: target.installation_id,
        expected_generation: target.generation,
        restart_service_if_stopped: restartIfStopped,
      };
      if (authMode === "private_key") {
        body.private_key = privateKey;
        if (passphrase) body.passphrase = passphrase;
      } else {
        body.password = password;
      }
      if (sudoPassword) body.sudo_password = sudoPassword;

      const res = await hub.submitSecret<RemoteReconcileExecutorResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/${encodeURIComponent(target.target_id)}/reconcile-executor`,
        body,
      );
      setResult(res);
      setPrivateKey("");
      setKeyFileName("");
      setPassphrase("");
      setPassword("");
      setSudoPassword("");
      onReconciled(res);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSubmitting(false);
    }
  };

  const disabledReason = hub.whyCannot("project.manage")
    ?? (target.active_operation_count > 0 ? "请先核对原部署，等待节点确认停止后再重新登记" : undefined)
    ?? (!host.trim() || !validPort || !username.trim() || !hasAuth ? "请填写有效的 SSH 主机、端口、用户名与认证凭据" : undefined)
    ?? (!probe ? "请先探测远端主机 SSH 指纹" : undefined)
    ?? (!confirmed ? "请勾选确认 SSH 主机指纹" : undefined);

  return (
    <ModalShell
      size="md"
      title={`重启后重新登记节点 · ${target.target_id}`}
      asForm
      onSubmit={handleSubmit}
      busy={busy}
      dirty={dirty}
      onClose={close}
      footer={requestClose => (
        result ? (
          <button type="button" className="ch-btn ch-btn-primary" onClick={close}>
            <IconCheck size={13} />
            <span>完成并关闭</span>
          </button>
        ) : (
          <>
            <button type="button" className="ch-btn" onClick={requestClose} disabled={busy}>取消</button>
            <ActionButton type="submit" variant="primary" disabled={busy || !!disabledReason} disabledReason={disabledReason}>
              {submitting ? "正在核对并重新登记…" : "执行重新登记"}
            </ActionButton>
          </>
        )
      )}
    >
      {result ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <Callout tone="success" title="远端执行器已重新登记">
            请等待新执行器上报环境状态。若有已停止的部署仍占用环境，请回到「部署批准」核对原计划，按实际情况清理归档或申请恢复。
          </Callout>
          <KeyValueGrid
            items={[
              { label: "目标 ID", value: <IdChip value={result.target_id} /> },
              { label: "新版本", value: <span className="ch-mono">版本 {result.generation}</span> },
              { label: "原执行器实例", value: <IdChip value={result.previous_executor_instance} /> },
              { label: "新执行器实例", value: <IdChip value={result.executor_instance} /> },
            ]}
          />
        </div>
      ) : (
        <>
          <p className="ch-field-hint" style={{ margin: 0 }}>
            {initialHost
              ? `已自动预填该节点登记的主机与端口（${initialHost}:${initialPort}），请核对主机指纹并输入 SSH 凭据完成重新登记。`
              : "核对当前登记信息与远端执行记录，确认旧进程已停止后启动并登记新版本执行器。"}
          </p>

          <KeyValueGrid
            items={[
              { label: "已登记安装 ID", value: <IdChip value={target.installation_id} /> },
              { label: "当前版本 / 进行中操作", value: <span className="ch-mono">版本 {target.generation} · 进行中 {target.active_operation_count}</span> },
            ]}
          />

          <div className="ch-form-row-3">
            <label className="ch-field">
              <span className="ch-field-label">SSH 主机</span>
              <input
                className="ch-input ch-input-mono"
                value={host}
                onChange={e => {
                  setHost(e.target.value);
                  setProbe(null);
                  setConfirmed(false);
                }}
                required
                placeholder="192.168.1.50"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">端口</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={1}
                max={65535}
                value={port}
                onChange={e => {
                  setPort(e.target.value);
                  setProbe(null);
                  setConfirmed(false);
                }}
                required
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">用户名</span>
              <input
                className="ch-input ch-input-mono"
                value={username}
                onChange={e => setUsername(e.target.value)}
                required
              />
            </label>
          </div>

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">认证方式</span>
              <select
                className="ch-select"
                value={authMode}
                onChange={e => setAuthMode(e.target.value as "private_key" | "password")}
              >
                <option value="private_key">SSH 私钥</option>
                <option value="password">SSH 密码</option>
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">sudo 密码（可选）</span>
              <input
                className="ch-input"
                type="password"
                value={sudoPassword}
                onChange={e => setSudoPassword(e.target.value)}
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
                      <span>选择私钥文件</span>
                    </button>
                    {keyFileName && <span className="ch-code-tag">{keyFileName}</span>}
                  </div>
                </div>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={3}
                  value={privateKey}
                  onChange={e => {
                    setPrivateKey(e.target.value);
                    setKeyFileName("");
                  }}
                  required
                />
              </div>
              <label className="ch-field">
                <span className="ch-field-label">私钥口令（可选）</span>
                <input
                  className="ch-input"
                  type="password"
                  value={passphrase}
                  onChange={e => setPassphrase(e.target.value)}
                />
              </label>
            </div>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">SSH 密码</span>
              <input
                className="ch-input"
                type="password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                required
              />
            </label>
          )}

          <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="ch-section-head">
              <strong style={{ fontSize: 12 }}>主机指纹核验</strong>
              <ActionButton type="button" size="sm" disabled={busy || !host.trim() || !validPort} onClick={() => void handleProbe()}>
                <IconRefresh size={12} />
                <span>{probing ? "探测中…" : probe ? "重新获取指纹" : "获取主机指纹"}</span>
              </ActionButton>
            </div>
            {probe && (
              <>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span className="ch-code-tag">{probe.host_key_type}</span>
                  <IdChip value={probe.host_key_sha256} label="SHA-256" />
                </div>
                <label className="ch-check">
                  <input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
                  <span>确认主机指纹匹配，核验远端记录并重新登记执行器</span>
                </label>
              </>
            )}
          </div>

          <label className="ch-check">
            <input type="checkbox" checked={restartIfStopped} onChange={e => setRestartIfStopped(e.target.checked)} />
            <span>若操作前远端服务已停止，允许启动新版本执行器</span>
          </label>

          {error && <ErrorNotice code={error} prefix="重新登记执行器失败" />}
        </>
      )}
    </ModalShell>
  );
}
