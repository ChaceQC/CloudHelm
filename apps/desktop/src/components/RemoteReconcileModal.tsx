import { useEffect, useState } from "react";
import { codeOf } from "../api";
import { IconCheck, IconClose, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";
import type { RemoteReconcileExecutorResult, SshProbeResult, TargetListItemView } from "../types";
import type { Hub } from "../useHub";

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
  const [host, setHost] = useState("");
  const [port, setPort] = useState("22");
  const [username, setUsername] = useState("root");
  const [authMode, setAuthMode] = useState<"private_key" | "password">("private_key");
  const [privateKey, setPrivateKey] = useState("");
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

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !probing && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [probing, submitting, close]);

  const hasAuth = authMode === "private_key" ? Boolean(privateKey.trim()) : Boolean(password);

  const handleProbe = async () => {
    if (!host.trim()) return;
    setError("");
    setProbing(true);
    setProbe(null);
    setConfirmed(false);
    try {
      const res = await hub.submitSecret<SshProbeResult>(
        `/api/projects/${encodeURIComponent(projectId)}/targets/ssh-probe`,
        { host: host.trim(), port: Number(port) || 22 },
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
    if (!probe || !confirmed) return;
    setError("");
    setSubmitting(true);
    try {
      const body: Record<string, unknown> = {
        host: host.trim(),
        port: Number(port) || 22,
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
    ?? (!host.trim() || !username.trim() || !hasAuth ? "请填写 SSH 主机、用户名与认证凭据" : undefined)
    ?? (!probe ? "请先探测远端主机 SSH 指纹" : undefined)
    ?? (!confirmed ? "请勾选确认 SSH 主机指纹" : undefined);

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-reconcile-exec-title"
      onClick={e => { if (e.target === e.currentTarget && !probing && !submitting) close(); }}
    >
      <form className="ch-modal" style={{ width: "min(620px, 100%)" }} onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-reconcile-exec-title" className="ch-modal-title">重启后重新登记节点 · {target.target_id}</h2>
            <span className="ch-field-hint">
              核对当前登记信息与远端执行记录，确认旧进程已停止后启动并登记新版本执行器。
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={probing || submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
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
              <KeyValueGrid
                items={[
                  { label: "已登记安装 ID", value: <IdChip value={target.installation_id} /> },
                  { label: "当前版本 / 进行中操作", value: <span className="ch-mono">版本 {target.generation} · 进行中 {target.active_operation_count}</span> },
                ]}
              />

              <div className="ch-form-row-3">
                <label className="ch-field">
                  <span className="ch-field-label">SSH 主机</span>
                  <input className="ch-input ch-input-mono" value={host} onChange={e => { setHost(e.target.value); setProbe(null); setConfirmed(false); }} required placeholder="192.168.1.50" />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">端口</span>
                  <input className="ch-input ch-input-mono" type="number" min={1} max={65535} value={port} onChange={e => setPort(e.target.value)} required />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">用户名</span>
                  <input className="ch-input ch-input-mono" value={username} onChange={e => setUsername(e.target.value)} required />
                </label>
              </div>

              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">认证方式</span>
                  <select className="ch-select" value={authMode} onChange={e => setAuthMode(e.target.value as "private_key" | "password")}>
                    <option value="private_key">SSH 私钥</option>
                    <option value="password">SSH 密码</option>
                  </select>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">sudo 密码（可选）</span>
                  <input className="ch-input" type="password" value={sudoPassword} onChange={e => setSudoPassword(e.target.value)} />
                </label>
              </div>

              {authMode === "private_key" ? (
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">SSH 私钥 PEM</span>
                    <textarea className="ch-textarea ch-input-mono" rows={3} value={privateKey} onChange={e => setPrivateKey(e.target.value)} required />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">私钥口令（可选）</span>
                    <input className="ch-input" type="password" value={passphrase} onChange={e => setPassphrase(e.target.value)} />
                  </label>
                </div>
              ) : (
                <label className="ch-field">
                  <span className="ch-field-label">SSH 密码</span>
                  <input className="ch-input" type="password" value={password} onChange={e => setPassword(e.target.value)} required />
                </label>
              )}

              <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <div className="ch-section-head">
                  <strong style={{ fontSize: 12 }}>主机指纹核验</strong>
                  <ActionButton size="sm" disabled={probing || submitting || !host.trim()} onClick={() => void handleProbe()}>
                    <IconRefresh size={12} />
                    <span>{probing ? "探测中…" : "获取主机指纹"}</span>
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
              <ActionButton type="submit" variant="primary" disabled={probing || submitting || !!disabledReason} disabledReason={disabledReason}>
                {submitting ? "正在核对并重新登记…" : "执行重新登记"}
              </ActionButton>
            </>
          )}
        </div>
      </form>
    </div>
  );
}
