import { useEffect, useState, type FormEvent } from "react";
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_SIGNING_MODE_LABELS,
} from "../../lib/status";
import type {
  NotificationChannelType,
  NotificationChannelView,
  NotificationSigningMode,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconPlus } from "../Icons";
import { ModalShell } from "../ModalShell";
import { ActionButton, Callout } from "../Primitives";
import {
  buildChannelPayload,
  CHANNEL_TYPES,
  resolveNotificationError,
  SIGNING_MODES,
} from "./notificationUtils";

export function NotificationChannelModal({
  open,
  hub,
  editingChannel,
  onSave,
  onClose,
}: {
  open: boolean;
  hub: Hub;
  editingChannel: NotificationChannelView | null;
  onSave: (
    payload: Record<string, unknown>,
    editingChannel: NotificationChannelView | null,
  ) => Promise<{ ok: boolean; error?: unknown }>;
  onClose: () => void;
}) {
  const isEdit = Boolean(editingChannel);
  const [name, setName] = useState("");
  const [channelType, setChannelType] = useState<NotificationChannelType>("webhook");
  const [targetUrl, setTargetUrl] = useState("");
  const [allowPrivate, setAllowPrivate] = useState(false);
  const [signingMode, setSigningMode] = useState<NotificationSigningMode>("none");
  const [authHeader, setAuthHeader] = useState("");
  const [smtpHost, setSmtpHost] = useState("");
  const [smtpPort, setSmtpPort] = useState("587");
  const [smtpUsername, setSmtpUsername] = useState("");
  const [smtpFrom, setSmtpFrom] = useState("");
  const [smtpToText, setSmtpToText] = useState("");
  const [smtpUseTls, setSmtpUseTls] = useState(true);
  const [secret, setSecret] = useState("");
  const [timeoutSec, setTimeoutSec] = useState("10");
  const [maxRetries, setMaxRetries] = useState("3");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [validationError, setValidationError] = useState("");
  const [submitError, setSubmitError] = useState<unknown>(null);

  useEffect(() => {
    if (!open) return;
    setName(editingChannel?.name ?? "");
    setChannelType(editingChannel?.channel_type ?? "webhook");
    setTargetUrl(editingChannel?.target_url_display ?? "");
    setAllowPrivate(editingChannel?.allow_private_network ?? false);
    setSigningMode(editingChannel?.signing_mode ?? "none");
    setAuthHeader(editingChannel?.auth_header_name ?? "");
    setSmtpHost(editingChannel?.smtp_host ?? "");
    setSmtpPort(editingChannel?.smtp_port != null ? String(editingChannel.smtp_port) : "587");
    setSmtpUsername("");
    setSmtpFrom(editingChannel?.smtp_from ?? "");
    setSmtpToText(editingChannel?.smtp_to?.length ? editingChannel.smtp_to.join(", ") : "");
    setSmtpUseTls(editingChannel?.smtp_use_tls ?? true);
    setSecret("");
    setTimeoutSec(editingChannel ? String(editingChannel.timeout_seconds) : "10");
    setMaxRetries(editingChannel ? String(editingChannel.max_retries) : "3");
    setEnabled(editingChannel?.enabled ?? true);
    setValidationError("");
    setSubmitError(null);
  }, [open, editingChannel]);

  const isEmail = channelType === "email_smtp";
  const resolvedError = submitError ? resolveNotificationError(submitError) : null;
  const privateBlocked = Boolean(resolvedError?.isPrivateNetworkForbidden);

  const runSubmit = async (overrideAllowPrivate?: boolean) => {
    if (saving) return;
    setValidationError("");
    setSubmitError(null);
    const built = buildChannelPayload({
      name,
      channelType,
      targetUrl,
      allowPrivate: overrideAllowPrivate ?? allowPrivate,
      signingMode,
      authHeader,
      smtpHost,
      smtpPort,
      smtpUsername,
      smtpFrom,
      smtpToText,
      smtpUseTls,
      secret,
      timeoutSec,
      maxRetries,
      enabled,
    });
    if (built.error || !built.payload) {
      setValidationError(built.error ?? "请补全必填字段。");
      return;
    }
    setSaving(true);
    try {
      const outcome = await onSave(built.payload, editingChannel);
      if (outcome.ok) onClose();
      else if (outcome.error) setSubmitError(outcome.error);
    } finally {
      setSaving(false);
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void runSubmit();
  };

  const dirty = Boolean(
    name.trim() !== (editingChannel?.name ?? "")
    || targetUrl.trim() !== (editingChannel?.target_url_display ?? "")
    || smtpHost.trim() !== (editingChannel?.smtp_host ?? "")
    || secret.length > 0,
  );

  return (
    <ModalShell
      open={open}
      size="md"
      busy={saving}
      dirty={dirty}
      onClose={onClose}
      title={isEdit ? `编辑告警渠道 · ${editingChannel?.name ?? ""}` : "添加告警通知渠道"}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={saving} onClick={requestClose}>取消</button>
          <ActionButton
            size="sm"
            type="submit"
            form="notification-channel-form"
            variant="primary"
            disabled={!hub.writable || saving}
            disabledReason={hub.whyCannot()}
          >
            {!isEdit && <IconPlus size={12} />}
            <span>{saving ? "保存中…" : isEdit ? "保存修改" : "保存告警渠道"}</span>
          </ActionButton>
        </>
      )}
    >
      <form id="notification-channel-form" className="ch-form-stack" onSubmit={handleSubmit}>
        {isEdit && (
          <Callout tone="info">
            若原回调地址含 query 参数，或配置了签名密钥、鉴权令牌、SMTP 用户名或密码，保存前请核对重填。
          </Callout>
        )}

        <div className="ch-kv-grid">
          <label className="ch-field">
            <span className="ch-field-label">渠道名称</span>
            <input className="ch-input" required maxLength={80} value={name} onChange={e => setName(e.target.value)} placeholder="例如 线上告警飞书群" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">渠道类型</span>
            <select
              className="ch-select"
              value={channelType}
              onChange={e => {
                setChannelType(e.target.value as NotificationChannelType);
                setValidationError("");
                setSubmitError(null);
              }}
            >
              {CHANNEL_TYPES.map(t => <option key={t} value={t}>{NOTIFICATION_CHANNEL_TYPE_LABELS[t]}</option>)}
            </select>
          </label>
        </div>

        {isEmail ? (
          <>
            <div className="ch-kv-grid">
              <label className="ch-field">
                <span className="ch-field-label">SMTP 主机</span>
                <input className="ch-input ch-input-mono" required value={smtpHost} onChange={e => setSmtpHost(e.target.value)} placeholder="smtp.example.com" />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">SMTP 端口</span>
                <input className="ch-input" type="number" required min={1} max={65535} value={smtpPort} onChange={e => setSmtpPort(e.target.value)} />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">SMTP 用户名（可选）</span>
                <input className="ch-input ch-input-mono" value={smtpUsername} onChange={e => setSmtpUsername(e.target.value)} placeholder="alerts@example.com" />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">发件人邮箱</span>
                <input className="ch-input ch-input-mono" type="email" required value={smtpFrom} onChange={e => setSmtpFrom(e.target.value)} placeholder="noreply@example.com" />
              </label>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">收件人邮箱（多个用逗号或空格分隔）</span>
              <input className="ch-input ch-input-mono" required value={smtpToText} onChange={e => setSmtpToText(e.target.value)} placeholder="ops@example.com, lead@example.com" />
            </label>
            <label className="ch-check">
              <input type="checkbox" checked={smtpUseTls} onChange={e => setSmtpUseTls(e.target.checked)} />
              <span>启用 TLS 加密连接</span>
            </label>
          </>
        ) : (
          <>
            <label className="ch-field">
              <span className="ch-field-label">Webhook 回调地址</span>
              <input className="ch-input ch-input-mono" type="url" required maxLength={1024} value={targetUrl} onChange={e => setTargetUrl(e.target.value)} placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." />
            </label>
            <div className="ch-kv-grid">
              <label className="ch-field">
                <span className="ch-field-label">请求签名方式</span>
                <select className="ch-select" value={signingMode} onChange={e => setSigningMode(e.target.value as NotificationSigningMode)}>
                  {SIGNING_MODES.map(m => <option key={m} value={m}>{NOTIFICATION_SIGNING_MODE_LABELS[m]}</option>)}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">鉴权请求头名称（可选）</span>
                <input className="ch-input ch-input-mono" maxLength={64} value={authHeader} onChange={e => setAuthHeader(e.target.value)} placeholder="例如 Authorization 或 X-Webhook-Token" />
              </label>
            </div>
          </>
        )}

        <div className={privateBlocked ? "ch-callout warn" : "ch-stack-xs"}>
          <div className="ch-stack-xs ch-flex-1">
            <label className="ch-check">
              <input
                type="checkbox"
                checked={allowPrivate}
                onChange={e => {
                  setAllowPrivate(e.target.checked);
                  if (e.target.checked && privateBlocked) setSubmitError(null);
                }}
              />
              <span>允许访问内网/回环地址（如 127.0.0.1、10.x、192.168.x 或局域网主机名）</span>
            </label>
            <span className="ch-field-hint">
              默认拒绝发送告警到本机回环或私网地址；仅在你确认目标内网接收端可信时再开启。
            </span>
          </div>
        </div>

        <div className="ch-kv-grid">
          <label className="ch-field">
            <span className="ch-field-label">
              {isEmail ? "SMTP 密码 / 授权码（可选，不落本机磁盘）" : "签名密钥 / 鉴权令牌（可选，不落本机磁盘）"}
            </span>
            <input className="ch-input ch-input-mono" type="password" autoComplete="off" value={secret} onChange={e => setSecret(e.target.value)} placeholder="保存后由 Hub 加密保管，不会再次显示明文" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">单次超时（秒，1～30）</span>
            <input className="ch-input" type="number" required min={1} max={30} value={timeoutSec} onChange={e => setTimeoutSec(e.target.value)} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">最大重试次数（0～10）</span>
            <input className="ch-input" type="number" required min={0} max={10} value={maxRetries} onChange={e => setMaxRetries(e.target.value)} />
          </label>
        </div>

        <label className="ch-check">
          <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
          <span>{isEdit ? "启用该渠道" : "创建后立即启用该渠道"}</span>
        </label>

        {validationError && <Callout tone="danger" title="表单填写不完整">{validationError}</Callout>}

        {resolvedError && (
          <Callout
            tone="danger"
            title={`${isEdit ? "更新告警渠道失败" : "添加告警渠道失败"}：${resolvedError.title}`}
            action={privateBlocked && !allowPrivate ? (
              <ActionButton
                size="sm"
                variant="primary"
                type="button"
                disabled={saving || !hub.writable}
                onClick={() => { setAllowPrivate(true); void runSubmit(true); }}
              >
                勾选允许内网并重试
              </ActionButton>
            ) : undefined}
          >
            {resolvedError.hint ?? "请核对地址、签名配置和网络连通性后重试。"}
          </Callout>
        )}
      </form>
    </ModalShell>
  );
}
