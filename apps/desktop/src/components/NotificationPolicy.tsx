import { useEffect, useState, type FormEvent } from "react";
import { codeOf, sessionChanged } from "../api";
import { formatUtcTime } from "../lib/format";
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_SIGNING_MODE_LABELS,
} from "../lib/status";
import type {
  NotificationChannelListView,
  NotificationChannelType,
  NotificationChannelView,
  NotificationOverviewView,
  NotificationSettings,
  NotificationSigningMode,
  NotificationTestResult,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconBell, IconChevronDown, IconPlus, IconTrash } from "./Icons";
import { ActionButton, Callout, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export type NotificationOverview = NotificationOverviewView;

const CHANNEL_TYPES: readonly NotificationChannelType[] = [
  "webhook", "slack", "feishu", "dingtalk", "wecom", "email_smtp",
];
const SIGNING_MODES: readonly NotificationSigningMode[] = [
  "none", "hmac_sha256", "feishu_v2", "dingtalk_v2",
];

const defaults: NotificationSettings = {
  recipient_id: "primary",
  backup_id: "backup",
  delivery_seconds: 120,
  ack_seconds: 60,
  retry_seconds: 60,
  cooldown_seconds: 300,
  silence_until: null,
  channel_ids: [],
};

const contacts = [["recipient_id", "主接收人 ID"], ["backup_id", "备用接收人 ID"]] as const;
const durations = [
  ["delivery_seconds", "发送时限", 60, 3600],
  ["ack_seconds", "确认时限", 60, 86400],
  ["retry_seconds", "重试间隔", 60, 3600],
  ["cooldown_seconds", "同类故障冷却时间", 0, 86400],
] as const;

function ChannelCreateForm({
  hub,
  channelsRoute,
  onCreated,
}: {
  hub: Hub;
  channelsRoute: string;
  onCreated: () => void;
}) {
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
  const [error, setError] = useState("");

  const isEmail = channelType === "email_smtp";

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setError("");
    const payload: Record<string, unknown> = {
      name: name.trim(),
      channel_type: channelType,
      timeout_seconds: Number(timeoutSec),
      max_retries: Number(maxRetries),
      enabled,
    };

    if (isEmail) {
      const recipients = smtpToText.split(/[,\s，;；]+/).map(s => s.trim()).filter(Boolean);
      if (!smtpHost.trim() || !smtpFrom.trim() || recipients.length === 0) {
        setError("请填写 SMTP 主机、发件人邮箱和至少一个收件人邮箱。");
        return;
      }
      payload.smtp_host = smtpHost.trim();
      payload.smtp_port = Number(smtpPort);
      payload.smtp_username = smtpUsername.trim() || null;
      payload.smtp_from = smtpFrom.trim();
      payload.smtp_to = recipients;
      payload.smtp_use_tls = smtpUseTls;
    } else {
      if (!targetUrl.trim()) {
        setError("请填写回调地址（http:// 或 https://）。");
        return;
      }
      if ((signingMode !== "none" || authHeader.trim()) && !secret) {
        setError("配置签名或鉴权请求头时必须填写渠道密钥。");
        return;
      }
      payload.target_url = targetUrl.trim();
      payload.allow_private_network = allowPrivate;
      payload.signing_mode = signingMode;
      payload.auth_header_name = authHeader.trim() || null;
    }

    if (secret) {
      payload.secret = secret;
    }

    setSaving(true);
    try {
      // 通过 submitSecret 走加密密文通道，确保渠道密钥不写入本地命令日志。
      await hub.submitSecret<NotificationChannelView>(channelsRoute, payload);
      setName("");
      setTargetUrl("");
      setAuthHeader("");
      setSmtpHost("");
      setSmtpUsername("");
      setSmtpFrom("");
      setSmtpToText("");
      setSecret("");
      onCreated();
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="ch-form-stack" onSubmit={submit}>
      <div className="ch-kv-grid">
        <label className="ch-field">
          <span className="ch-field-label">渠道名称</span>
          <input
            className="ch-input"
            required
            maxLength={80}
            value={name}
            onChange={e => setName(e.target.value)}
            placeholder="例如 线上告警飞书群"
          />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">渠道类型</span>
          <select
            className="ch-select"
            value={channelType}
            onChange={e => {
              setChannelType(e.target.value as NotificationChannelType);
              setError("");
            }}
          >
            {CHANNEL_TYPES.map(t => (
              <option key={t} value={t}>{NOTIFICATION_CHANNEL_TYPE_LABELS[t]}</option>
            ))}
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
          <label className="ch-check" style={{ fontSize: 13 }}>
            <input type="checkbox" checked={smtpUseTls} onChange={e => setSmtpUseTls(e.target.checked)} />
            <span>启用 TLS 加密连接</span>
          </label>
        </>
      ) : (
        <>
          <label className="ch-field">
            <span className="ch-field-label">Webhook 回调地址</span>
            <input
              className="ch-input ch-input-mono"
              type="url"
              required
              maxLength={1024}
              value={targetUrl}
              onChange={e => setTargetUrl(e.target.value)}
              placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
            />
          </label>
          <div className="ch-kv-grid">
            <label className="ch-field">
              <span className="ch-field-label">请求签名方式</span>
              <select className="ch-select" value={signingMode} onChange={e => setSigningMode(e.target.value as NotificationSigningMode)}>
                {SIGNING_MODES.map(m => (
                  <option key={m} value={m}>{NOTIFICATION_SIGNING_MODE_LABELS[m]}</option>
                ))}
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">鉴权请求头名称（可选）</span>
              <input
                className="ch-input ch-input-mono"
                maxLength={64}
                value={authHeader}
                onChange={e => setAuthHeader(e.target.value)}
                placeholder="例如 Authorization 或 X-Webhook-Token"
              />
            </label>
          </div>
          <label className="ch-check" style={{ fontSize: 13 }}>
            <input type="checkbox" checked={allowPrivate} onChange={e => setAllowPrivate(e.target.checked)} />
            <span>允许向内网地址发送通知</span>
          </label>
        </>
      )}

      <div className="ch-kv-grid">
        <label className="ch-field">
          <span className="ch-field-label">
            {isEmail ? "SMTP 密码 / 授权码（可选，不落本机磁盘）" : "签名密钥 / 鉴权令牌（可选，不落本机磁盘）"}
          </span>
          <input
            className="ch-input ch-input-mono"
            type="password"
            autoComplete="off"
            value={secret}
            onChange={e => setSecret(e.target.value)}
            placeholder="保存后由 Hub 加密保管，不会再次显示明文"
          />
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

      <label className="ch-check" style={{ fontSize: 13 }}>
        <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
        <span>创建后立即启用该渠道</span>
      </label>

      {error && <ErrorNotice code={error} prefix="添加告警渠道失败" />}

      <div className="ch-btn-group">
        <ActionButton size="sm" type="submit" variant="primary" disabled={!hub.writable || saving} disabledReason={hub.whyCannot()}>
          <IconPlus size={12} />
          <span>{saving ? "保存中…" : "保存告警渠道"}</span>
        </ActionButton>
      </div>
    </form>
  );
}

function NotificationEditor({
  hub,
  route,
  initial,
  channels,
  onSaved,
}: {
  hub: Hub;
  route: string;
  initial: NotificationSettings;
  channels: NotificationChannelView[];
  onSaved: () => void;
}) {
  const [selectedChannels, setSelectedChannels] = useState<string[]>(() => initial.channel_ids ?? []);
  const [error, setError] = useState("");

  const toggleChannel = (channelId: string) => {
    setSelectedChannels(prev =>
      prev.includes(channelId) ? prev.filter(id => id !== channelId) : [...prev, channelId],
    );
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const until = form.get("silence_until");
    const settings: NotificationSettings = {
      recipient_id: String(form.get("recipient_id")),
      backup_id: String(form.get("backup_id")),
      delivery_seconds: Number(form.get("delivery_seconds")),
      ack_seconds: Number(form.get("ack_seconds")),
      retry_seconds: Number(form.get("retry_seconds")),
      cooldown_seconds: Number(form.get("cooldown_seconds")),
      silence_until: until ? new Date(`${until}Z`).toISOString() : null,
      channel_ids: selectedChannels,
    };
    if (settings.recipient_id === settings.backup_id) {
      setError("主接收人和备用接收人的 ID 不能相同。");
      return;
    }
    setError("");
    const outcome = await hub.command(route, settings as unknown as Record<string, unknown>);
    if (outcome.ok) onSaved();
    else if (outcome.error) setError(outcome.error);
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
      <div className="ch-kv-grid">
        {contacts.map(([name, label]) => (
          <label key={name} className="ch-field">
            <span className="ch-field-label">{label}</span>
            <input
              className="ch-input"
              name={name}
              required
              maxLength={64}
              defaultValue={initial[name]}
              pattern={"[A-Za-z0-9][A-Za-z0-9._\\-]{0,63}"}
              title="以字母或数字开头，可包含点、下划线和短横线"
            />
          </label>
        ))}
        {durations.map(([name, label, min, max]) => (
          <label key={name} className="ch-field">
            <span className="ch-field-label">{label}（秒）</span>
            <input className="ch-input" name={name} type="number" required min={min} max={max} defaultValue={initial[name]} />
          </label>
        ))}
      </div>

      <label className="ch-field">
        <span className="ch-field-label">静默截止时间（UTC，留空取消静默）</span>
        <input
          className="ch-input"
          name="silence_until"
          type="datetime-local"
          step={1}
          defaultValue={initial.silence_until?.slice(0, 19) ?? ""}
        />
      </label>

      <div className="ch-field">
        <span className="ch-field-label">绑定告警渠道（可多选，不选则使用全部已启用渠道）</span>
        {channels.length === 0 ? (
          <span className="ch-muted" style={{ fontSize: 12 }}>请先在上方添加至少一个告警渠道。</span>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {channels.map(ch => (
              <label key={ch.channel_id} className="ch-check" style={{ fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={selectedChannels.includes(ch.channel_id)}
                  onChange={() => toggleChannel(ch.channel_id)}
                />
                <span>
                  <strong>{ch.name}</strong>
                  <span className="ch-code-tag" style={{ marginLeft: 6 }}>
                    {NOTIFICATION_CHANNEL_TYPE_LABELS[ch.channel_type]}
                  </span>
                  {!ch.enabled && <span className="ch-muted" style={{ marginLeft: 6 }}>（已停用）</span>}
                </span>
              </label>
            ))}
          </div>
        )}
      </div>

      <p className="ch-field-hint">发送超时或送达后无人按时确认，系统会通知备用接收人。</p>
      {error && <ErrorNotice code={error} prefix="保存通知策略失败" />}
      <div className="ch-btn-group">
        <ActionButton size="sm" type="submit" variant="primary" disabled={!hub.writable} disabledReason={hub.whyCannot()}>
          保存通知策略
        </ActionButton>
      </div>
    </form>
  );
}

export function NotificationPolicy({
  hub,
  route,
  data,
  onChanged,
}: {
  hub: Hub;
  route: string;
  data: NotificationOverviewView;
  onChanged?: () => void;
}) {
  const { policy, can_manage } = data;
  const settings = policy?.settings;
  const channelsRoute = route.replace(/\/notification-policy$/, "/notification-channels");

  const [channels, setChannels] = useState<NotificationChannelView[]>(() => data.channels ?? []);
  const [channelsError, setChannelsError] = useState("");
  const [reloadChannels, setReloadChannels] = useState(0);
  const [addOpen, setAddOpen] = useState(false);
  const [testingId, setTestingId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, NotificationTestResult>>({});
  const [deletingChannel, setDeletingChannel] = useState<NotificationChannelView | null>(null);
  const [deletingBusy, setDeletingBusy] = useState(false);
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    if (data.channels) setChannels(data.channels);
  }, [data.channels]);

  useEffect(() => {
    let active = true;
    setChannelsError("");
    void hub.query<NotificationChannelListView>(channelsRoute, () => active)
      .then(res => { if (active) setChannels(res.items ?? []); })
      .catch(reason => {
        if (!sessionChanged(reason) && active) setChannelsError(codeOf(reason));
      });
    return () => { active = false; };
  }, [channelsRoute, hub.snapshot?.captured_at, reloadChannels]);

  const channelsConfigured = channels.some(ch => ch.enabled)
    || Boolean(data.channels_configured ?? data.webhook_configured);

  const sendTest = async (ch: NotificationChannelView) => {
    setActionError("");
    setTestingId(ch.channel_id);
    try {
      const result = await hub.postRead<NotificationTestResult>(
        `${channelsRoute}/${encodeURIComponent(ch.channel_id)}/test`,
        {},
      );
      setTestResults(prev => ({ ...prev, [ch.channel_id]: result }));
    } catch (reason) {
      if (!sessionChanged(reason)) setActionError(codeOf(reason));
    } finally {
      setTestingId("");
    }
  };

  const confirmDeleteChannel = async () => {
    if (!deletingChannel) return;
    setActionError("");
    setDeletingBusy(true);
    const outcome = await hub.command(
      `${channelsRoute}/${encodeURIComponent(deletingChannel.channel_id)}/delete`,
      {},
    );
    setDeletingBusy(false);
    setDeletingChannel(null);
    if (outcome.ok) {
      setReloadChannels(n => n + 1);
      onChanged?.();
    } else if (outcome.error) {
      setActionError(outcome.error);
    }
  };

  const channelNamesMap = new Map(channels.map(ch => [ch.channel_id, ch.name]));
  const boundNames = (settings?.channel_ids ?? []).map(id => channelNamesMap.get(id) ?? id);

  return (
    <div className="ch-form-stack">
      <section className="ch-card">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconBell size={15} />
            <h4 className="ch-section-title">告警通知渠道（{channels.length}）</h4>
            <StatusBadge
              value={channelsConfigured ? "configured" : "missing"}
              label={channelsConfigured ? "已配置可用渠道" : "未配置渠道"}
            />
          </div>
          {can_manage && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!hub.writable}
              disabledReason={hub.whyCannot()}
              onClick={() => setAddOpen(v => !v)}
            >
              <IconPlus size={12} />
              <span>{addOpen ? "收起表单" : "添加告警渠道"}</span>
            </ActionButton>
          )}
        </div>

        {channelsError && <ErrorNotice code={channelsError} prefix="查询告警渠道失败" />}
        {actionError && <ErrorNotice code={actionError} prefix="渠道操作失败" />}

        {addOpen && can_manage && (
          <div className="ch-card-subtle">
            <ChannelCreateForm
              hub={hub}
              channelsRoute={channelsRoute}
              onCreated={() => {
                setAddOpen(false);
                setReloadChannels(n => n + 1);
                onChanged?.();
              }}
            />
          </div>
        )}

        {channels.length === 0 ? (
          <p className="ch-muted" style={{ margin: 0 }}>
            尚未配置告警渠道。支持 Webhook、Slack、飞书、钉钉、企业微信和 SMTP 邮件，配置后即可自动推送故障通知。
          </p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {channels.map(ch => {
              const test = testResults[ch.channel_id];
              return (
                <div
                  key={ch.channel_id}
                  style={{
                    padding: "10px 12px",
                    borderRadius: 8,
                    border: "1px solid var(--border-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 8,
                  }}
                >
                  <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <strong>{ch.name}</strong>
                      <span className="ch-code-tag">{NOTIFICATION_CHANNEL_TYPE_LABELS[ch.channel_type]}</span>
                      <StatusBadge value={ch.enabled ? "passed" : "disabled"} label={ch.enabled ? "已启用" : "已停用"} />
                      {ch.has_secret && <span className="ch-code-tag">已加密保存密钥</span>}
                      {ch.allow_private_network && <span className="ch-code-tag">允许内网</span>}
                    </div>
                    {can_manage && (
                      <div className="ch-btn-group">
                        <ActionButton
                          size="sm"
                          disabled={testingId === ch.channel_id || !hub.generation}
                          onClick={() => void sendTest(ch)}
                        >
                          {testingId === ch.channel_id ? "测试发送中…" : "发送测试通知"}
                        </ActionButton>
                        <ActionButton
                          size="sm"
                          variant="danger"
                          disabled={!hub.writable || deletingBusy}
                          disabledReason={hub.whyCannot()}
                          onClick={() => setDeletingChannel(ch)}
                        >
                          <IconTrash size={12} />
                          <span>删除</span>
                        </ActionButton>
                      </div>
                    )}
                  </div>

                  <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 12, flexWrap: "wrap" }}>
                    {ch.channel_type === "email_smtp" ? (
                      <>
                        <span className="ch-mono">{ch.smtp_host}:{ch.smtp_port}{ch.smtp_use_tls ? " (TLS)" : ""}</span>
                        <span>发件人 {ch.smtp_from}</span>
                        <span>收件人 {ch.smtp_to.join("、")}</span>
                      </>
                    ) : (
                      <>
                        <span className="ch-mono">{ch.target_url_display ?? "—"}</span>
                        {ch.signing_mode !== "none" && (
                          <span>签名 {NOTIFICATION_SIGNING_MODE_LABELS[ch.signing_mode]}</span>
                        )}
                        {ch.auth_header_name && <span>鉴权头 {ch.auth_header_name}</span>}
                      </>
                    )}
                    <span>超时 {ch.timeout_seconds} 秒 · 重试 {ch.max_retries} 次</span>
                  </div>

                  {test && (
                    <Callout
                      tone={test.delivered ? "success" : "danger"}
                      title={test.delivered ? "测试通知已送达" : "测试通知发送失败"}
                    >
                      {test.status_code != null && <span>HTTP {test.status_code} · </span>}
                      <span>{test.detail}</span>
                      <span> · <TimeText value={test.tested_at} /></span>
                    </Callout>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className="ch-card">
        <div className="ch-section-head">
          <h4 className="ch-section-title">故障通知策略 · {policy ? `r${policy.revision}` : "未保存策略"}</h4>
          <StatusBadge
            value={policy ? "configured" : "missing"}
            label={policy ? `策略 r${policy.revision}` : "未保存策略"}
          />
        </div>
        {!channelsConfigured && (
          <p className="ch-muted">添加并启用告警渠道后，故障状态变化会自动发送外部通知。</p>
        )}
        {settings && (
          <KeyValueGrid items={[
            ...contacts.map(([name, label]) => ({ label, value: settings[name] })),
            ...durations.map(([name, label]) => ({ label, value: `${settings[name]} 秒` })),
            { label: "静默截止时间", value: settings.silence_until ? formatUtcTime(settings.silence_until) : "未设置" },
            { label: "绑定告警渠道", value: boundNames.length > 0 ? boundNames.join("、") : "默认全部已启用渠道" },
          ]} />
        )}
        {can_manage && (
          <details className="ch-disclosure" key={policy?.revision}>
            <summary>{policy ? "调整通知策略" : "配置通知策略"}<IconChevronDown size={14} /></summary>
            <NotificationEditor
              hub={hub}
              route={route}
              initial={settings ?? defaults}
              channels={channels}
              onSaved={() => onChanged?.()}
            />
          </details>
        )}
      </section>

      <ConfirmDialog
        open={!!deletingChannel}
        title={`删除告警渠道「${deletingChannel?.name ?? ""}」？`}
        confirmLabel="确认删除"
        busy={deletingBusy}
        description={<p style={{ margin: 0 }}>删除后该渠道将停止发送告警，且关联的加密密钥会被一并移除。</p>}
        onCancel={() => { if (!deletingBusy) setDeletingChannel(null); }}
        onConfirm={() => { void confirmDeleteChannel(); }}
      />
    </div>
  );
}
