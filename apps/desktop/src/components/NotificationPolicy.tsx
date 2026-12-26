import { useEffect, useMemo, useState, type FormEvent } from "react";
import { codeOf, sessionChanged } from "../api";
import { formatDuration } from "../lib/format";
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_SIGNING_MODE_LABELS,
} from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/deploy.css";
import type {
  NotificationChannelListView,
  NotificationChannelType,
  NotificationChannelView,
  NotificationOverviewView,
  NotificationSettings,
  NotificationSigningMode,
  NotificationTestResult,
  RoleBindingPage,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconBell, IconChevronDown, IconPlus, IconTrash } from "./Icons";
import { ActionButton, Callout, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export type NotificationOverview = NotificationOverviewView;

type DurationKey = "delivery_seconds" | "ack_seconds" | "retry_seconds" | "cooldown_seconds";
type DurationUnit = "s" | "m" | "h";

interface DurationDraft {
  amount: string;
  unit: DurationUnit;
}

interface MemberOption {
  userId: string;
  displayName: string;
}

const UNIT_FACTORS: Record<DurationUnit, number> = {
  s: 1,
  m: 60,
  h: 3600,
};

const UNIT_LABELS: Record<DurationUnit, string> = {
  s: "秒",
  m: "分钟",
  h: "小时",
};

function extractBindingId(route: string): string {
  const match = /\/environments\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

function extractProjectId(route: string): string {
  const match = /\/projects\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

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

const DURATION_SPECS: readonly { key: DurationKey; label: string; min: number; max: number }[] = [
  { key: "delivery_seconds", label: "发送时限", min: 60, max: 3600 },
  { key: "ack_seconds", label: "确认时限", min: 60, max: 86400 },
  { key: "retry_seconds", label: "重试间隔", min: 60, max: 3600 },
  { key: "cooldown_seconds", label: "同类故障冷却时间", min: 0, max: 86400 },
];

const RECIPIENT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

function pickUnitForSeconds(seconds: number): DurationUnit {
  if (seconds > 0 && seconds % 3600 === 0) return "h";
  if (seconds > 0 && seconds % 60 === 0) return "m";
  return "s";
}

function formatNumberClean(value: number): string {
  if (!Number.isFinite(value)) return "";
  const rounded = Math.round(value * 100) / 100;
  return String(rounded);
}

function secondsToDraft(seconds: number): DurationDraft {
  const unit = pickUnitForSeconds(seconds);
  return {
    unit,
    amount: formatNumberClean(seconds / UNIT_FACTORS[unit]),
  };
}

function draftToSeconds(draft: DurationDraft): number | null {
  const trimmed = draft.amount.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed < 0) return null;
  return parsed * UNIT_FACTORS[draft.unit];
}

function formatMemberLabel(member: MemberOption): string {
  return member.displayName && member.displayName !== member.userId
    ? `${member.displayName} (${member.userId})`
    : member.userId;
}

function isoToLocalInputValue(iso: string | null | undefined): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function RecipientField({
  label,
  value,
  members,
  onChange,
}: {
  label: string;
  value: string;
  members: MemberOption[];
  onChange: (next: string) => void;
}) {
  const [manual, setManual] = useState(false);
  const hasMembers = members.length > 0;
  const knownIds = useMemo(() => new Set(members.map(m => m.userId)), [members]);
  const useSelect = hasMembers && !manual;

  return (
    <div className="ch-field">
      <span className="ch-field-label">{label}</span>
      <div className="ch-member-row">
        {useSelect ? (
          <select
            className="ch-select"
            value={value}
            onChange={e => onChange(e.target.value)}
            required
          >
            {value && !knownIds.has(value) && (
              <option value={value}>当前值：{value}（自定义）</option>
            )}
            {members.map(member => (
              <option key={member.userId} value={member.userId}>
                {formatMemberLabel(member)}
              </option>
            ))}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            required
            maxLength={64}
            value={value}
            onChange={e => onChange(e.target.value)}
            placeholder="输入接收人 ID，例如 alice"
            pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,63}"
            title="以字母或数字开头，可包含点、下划线和短横线"
          />
        )}
        {hasMembers && (
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => setManual(v => !v)}
          >
            {useSelect ? "手动输入" : "选成员"}
          </button>
        )}
      </div>
    </div>
  );
}

function DurationField({
  label,
  draft,
  min,
  max,
  onChange,
}: {
  label: string;
  draft: DurationDraft;
  min: number;
  max: number;
  onChange: (next: DurationDraft) => void;
}) {
  const rawSeconds = draftToSeconds(draft);
  const roundedSeconds = rawSeconds == null ? null : Math.round(rawSeconds);

  const handleUnitChange = (nextUnit: DurationUnit) => {
    if (nextUnit === draft.unit) return;
    if (rawSeconds == null) {
      onChange({ amount: draft.amount, unit: nextUnit });
      return;
    }
    onChange({
      amount: formatNumberClean(rawSeconds / UNIT_FACTORS[nextUnit]),
      unit: nextUnit,
    });
  };

  return (
    <div className="ch-field">
      <span className="ch-field-label">{label}</span>
      <div className="ch-duration-row">
        <input
          className="ch-input"
          type="number"
          step={draft.unit === "s" ? 1 : "any"}
          min={0}
          required
          value={draft.amount}
          onChange={e => onChange({ ...draft, amount: e.target.value })}
        />
        <select
          className="ch-select"
          aria-label={`${label}单位`}
          value={draft.unit}
          onChange={e => handleUnitChange(e.target.value as DurationUnit)}
        >
          {(["s", "m", "h"] as const).map(u => (
            <option key={u} value={u}>{UNIT_LABELS[u]}</option>
          ))}
        </select>
      </div>
      <span className="ch-field-hint">
        {roundedSeconds != null ? `= ${roundedSeconds} 秒 · ` : ""}
        范围 {formatDuration(min)}～{formatDuration(max)}
      </span>
    </div>
  );
}

function ChannelForm({
  hub,
  bindingId,
  channelsRoute,
  policyRoute,
  policySettings,
  editingChannel,
  onSaved,
  onPartialChange,
  onCancel,
}: {
  hub: Hub;
  bindingId: string;
  channelsRoute: string;
  policyRoute: string;
  policySettings?: NotificationSettings | null;
  editingChannel?: NotificationChannelView | null;
  onSaved: () => void;
  onPartialChange?: () => void;
  onCancel?: () => void;
}) {
  const isEdit = !!editingChannel;
  const [name, setName] = useState(() => editingChannel?.name ?? "");
  const [channelType, setChannelType] = useState<NotificationChannelType>(() => editingChannel?.channel_type ?? "webhook");
  const [targetUrl, setTargetUrl] = useState(() => editingChannel?.target_url_display ?? "");
  const [allowPrivate, setAllowPrivate] = useState(() => editingChannel?.allow_private_network ?? false);
  const [signingMode, setSigningMode] = useState<NotificationSigningMode>(() => editingChannel?.signing_mode ?? "none");
  const [authHeader, setAuthHeader] = useState(() => editingChannel?.auth_header_name ?? "");
  const [smtpHost, setSmtpHost] = useState(() => editingChannel?.smtp_host ?? "");
  const [smtpPort, setSmtpPort] = useState(() => editingChannel?.smtp_port != null ? String(editingChannel.smtp_port) : "587");
  const [smtpUsername, setSmtpUsername] = useState("");
  const [smtpFrom, setSmtpFrom] = useState(() => editingChannel?.smtp_from ?? "");
  const [smtpToText, setSmtpToText] = useState(() => editingChannel?.smtp_to?.length ? editingChannel.smtp_to.join(", ") : "");
  const [smtpUseTls, setSmtpUseTls] = useState(() => editingChannel?.smtp_use_tls ?? true);
  const [secret, setSecret] = useState("");
  const [timeoutSec, setTimeoutSec] = useState(() => editingChannel ? String(editingChannel.timeout_seconds) : "10");
  const [maxRetries, setMaxRetries] = useState(() => editingChannel ? String(editingChannel.max_retries) : "3");
  const [enabled, setEnabled] = useState(() => editingChannel?.enabled ?? true);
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
      const created = await hub.submitSecret<NotificationChannelView>(channelsRoute, payload);

      if (isEdit && editingChannel) {
        const oldId = editingChannel.channel_id;
        if (policySettings?.channel_ids.includes(oldId)) {
          const nextChannelIds = [...new Set(
            policySettings.channel_ids.map(id => (id === oldId ? created.channel_id : id)),
          )];
          const policyOutcome = await hub.command(
            policyRoute,
            {
              ...policySettings,
              channel_ids: nextChannelIds,
            } as unknown as Record<string, unknown>,
            "POST",
            { lockKey: `env:${bindingId || "unknown"}:notification-policy`, suppressErrorToast: true },
          );
          if (!policyOutcome.ok) {
            onPartialChange?.();
            setError(policyOutcome.error ?? "更新通知策略绑定失败，旧渠道已保留。");
            return;
          }
        }

        const deleteOutcome = await hub.command(
          `${channelsRoute}/${encodeURIComponent(oldId)}/delete`,
          {},
          "POST",
          { lockKey: `env:${bindingId || "unknown"}:notification-channel:${oldId}:delete`, suppressErrorToast: true },
        );
        if (!deleteOutcome.ok) {
          onPartialChange?.();
          setError(deleteOutcome.error ?? "新渠道已保存，但删除旧渠道失败，请手动删除旧渠道。");
          return;
        }
      } else {
        setName("");
        setTargetUrl("");
        setAuthHeader("");
        setSmtpHost("");
        setSmtpUsername("");
        setSmtpFrom("");
        setSmtpToText("");
        setSecret("");
      }

      onSaved();
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="ch-form-stack" onSubmit={submit}>
      {isEdit && (
        <Callout tone="info">
          若原回调地址含 query 参数，或配置了签名密钥、鉴权令牌、SMTP 用户名/密码，保存前请核对重填。
        </Callout>
      )}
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
        <span>{isEdit ? "启用该渠道" : "创建后立即启用该渠道"}</span>
      </label>

      {error && <ErrorNotice code={error} prefix={isEdit ? "更新告警渠道失败" : "添加告警渠道失败"} />}

      <div className="ch-btn-group">
        <ActionButton size="sm" type="submit" variant="primary" disabled={!hub.writable || saving} disabledReason={hub.whyCannot()}>
          {!isEdit && <IconPlus size={12} />}
          <span>{saving ? "保存中…" : isEdit ? "保存修改" : "保存告警渠道"}</span>
        </ActionButton>
        {onCancel && (
          <ActionButton size="sm" type="button" disabled={saving} onClick={onCancel}>
            取消
          </ActionButton>
        )}
      </div>
    </form>
  );
}

function NotificationEditor({
  hub,
  bindingId,
  route,
  initial,
  channels,
  members,
  onSaved,
}: {
  hub: Hub;
  bindingId: string;
  route: string;
  initial: NotificationSettings;
  channels: NotificationChannelView[];
  members: MemberOption[];
  onSaved: () => void;
}) {
  const [recipientId, setRecipientId] = useState(initial.recipient_id);
  const [backupId, setBackupId] = useState(initial.backup_id);
  const [durations, setDurations] = useState<Record<DurationKey, DurationDraft>>(() => ({
    delivery_seconds: secondsToDraft(initial.delivery_seconds),
    ack_seconds: secondsToDraft(initial.ack_seconds),
    retry_seconds: secondsToDraft(initial.retry_seconds),
    cooldown_seconds: secondsToDraft(initial.cooldown_seconds),
  }));
  const [silenceUntilLocal, setSilenceUntilLocal] = useState(() => isoToLocalInputValue(initial.silence_until));
  const [selectedChannels, setSelectedChannels] = useState<string[]>(() => initial.channel_ids ?? []);
  const [validationError, setValidationError] = useState("");
  const saveAction = useCommandAction(hub);
  const policyLockKey = `env:${bindingId || "unknown"}:notification-policy`;
  const saving = saveAction.isRunning(policyLockKey) || hub.isBusy(policyLockKey);
  const initialChannelIdsKey = (initial.channel_ids ?? []).join("\0");

  useEffect(() => {
    setSelectedChannels(initialChannelIdsKey ? initialChannelIdsKey.split("\0") : []);
  }, [initialChannelIdsKey]);

  const toggleChannel = (channelId: string) => {
    setSelectedChannels(prev =>
      prev.includes(channelId) ? prev.filter(id => id !== channelId) : [...prev, channelId],
    );
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;

    const primary = recipientId.trim();
    const backup = backupId.trim();
    if (!RECIPIENT_PATTERN.test(primary)) {
      setValidationError("主接收人 ID 格式不合法（需以字母或数字开头，仅允许点、下划线和短横线）。");
      return;
    }
    if (!RECIPIENT_PATTERN.test(backup)) {
      setValidationError("备用接收人 ID 格式不合法（需以字母或数字开头，仅允许点、下划线和短横线）。");
      return;
    }
    if (primary === backup) {
      setValidationError("主接收人和备用接收人不能相同。");
      return;
    }

    const resolvedSeconds = {} as Record<DurationKey, number>;
    for (const spec of DURATION_SPECS) {
      const raw = draftToSeconds(durations[spec.key]);
      if (raw == null) {
        setValidationError(`请填写有效的${spec.label}。`);
        return;
      }
      const rounded = Math.round(raw);
      if (Math.abs(raw - rounded) > 1e-6) {
        setValidationError(`${spec.label}换算为秒后必须是整数，请调整数值或切换为“秒”。`);
        return;
      }
      if (rounded < spec.min || rounded > spec.max) {
        setValidationError(
          `${spec.label}必须在 ${formatDuration(spec.min)} 至 ${formatDuration(spec.max)}（${spec.min}～${spec.max} 秒）之间。`,
        );
        return;
      }
      resolvedSeconds[spec.key] = rounded;
    }

    const untilRaw = silenceUntilLocal.trim();
    let silenceUntil: string | null = null;
    if (untilRaw) {
      const parsed = new Date(untilRaw);
      if (!Number.isFinite(parsed.getTime())) {
        setValidationError("静默截止时间格式无效，请重新选择。");
        return;
      }
      silenceUntil = parsed.toISOString();
    }

    const settings: NotificationSettings = {
      recipient_id: primary,
      backup_id: backup,
      delivery_seconds: resolvedSeconds.delivery_seconds,
      ack_seconds: resolvedSeconds.ack_seconds,
      retry_seconds: resolvedSeconds.retry_seconds,
      cooldown_seconds: resolvedSeconds.cooldown_seconds,
      silence_until: silenceUntil,
      channel_ids: selectedChannels,
    };

    setValidationError("");
    const outcome = await saveAction.run(
      route,
      settings as unknown as Record<string, unknown>,
      "POST",
      { lockKey: policyLockKey, actionKey: policyLockKey },
    );
    if (outcome.ok) onSaved();
  };

  const displayError = validationError || saveAction.error;

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
      <div className="ch-kv-grid">
        <RecipientField
          label="主接收人"
          value={recipientId}
          members={members}
          onChange={setRecipientId}
        />
        <RecipientField
          label="备用接收人"
          value={backupId}
          members={members}
          onChange={setBackupId}
        />
        {DURATION_SPECS.map(spec => (
          <DurationField
            key={spec.key}
            label={spec.label}
            draft={durations[spec.key]}
            min={spec.min}
            max={spec.max}
            onChange={next => setDurations(prev => ({ ...prev, [spec.key]: next }))}
          />
        ))}
      </div>

      <label className="ch-field">
        <span className="ch-field-label">静默截止时间（留空取消静默）</span>
        <input
          className="ch-input"
          type="datetime-local"
          step={1}
          value={silenceUntilLocal}
          onChange={e => setSilenceUntilLocal(e.target.value)}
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

      <p className="ch-field-hint">
        新故障会按当前策略独立计算静默与冷却时间；发送失败或无人按时确认时会升级通知备用接收人。投递结果不明的通知会保持「送达情况未知」，不会默认标为已送达。
      </p>
      {displayError && <ErrorNotice code={displayError} prefix="保存通知策略失败" />}
      <div className="ch-btn-group">
        <ActionButton
          size="sm"
          type="submit"
          variant="primary"
          disabled={!hub.writable || saving}
          disabledReason={hub.whyCannot(undefined, policyLockKey)}
        >
          {saving ? "保存中…" : "保存通知策略"}
        </ActionButton>
      </div>
    </form>
  );
}

export function NotificationPolicy({
  hub,
  route,
  bindingId,
  data,
  onChanged,
}: {
  hub: Hub;
  route: string;
  bindingId?: string;
  data: NotificationOverviewView;
  onChanged?: () => void;
}) {
  const { policy, can_manage } = data;
  const settings = policy?.settings;
  const channelsRoute = route.replace(/\/notification-policy$/, "/notification-channels");
  const effectiveBindingId = bindingId || extractBindingId(route);
  const projectId = hub.project?.project_id || extractProjectId(route);
  const envRev = effectiveBindingId
    ? ((hub.domainRevs.environmentById[effectiveBindingId] ?? 0) + hub.domainRevs.environments)
    : hub.domainRevs.environments;

  const channelsQuery = useScopedQuery<NotificationChannelListView>({
    hub,
    route: channelsRoute,
    enabled: Boolean(channelsRoute),
    resetKey: `${hub.generation ?? ""}\0${channelsRoute}`,
    deps: [envRev, hub.domainRevs.incidents],
  });
  const channels = channelsQuery.data?.items ?? data.channels ?? [];

  // 查询项目成员供主/备接收人下拉选单使用（无权限或失败时静默降级）
  const membersQuery = useScopedQuery<RoleBindingPage>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0role-bindings`,
    deps: [hub.domainRevs.project],
    fetcher: async isCurrent => {
      try {
        return await hub.query<RoleBindingPage>(
          `/api/projects/${encodeURIComponent(projectId)}/role-bindings?limit=100`,
          isCurrent,
        );
      } catch {
        return { items: [], next_cursor: null };
      }
    },
  });

  const members = useMemo<MemberOption[]>(() => {
    const map = new Map<string, MemberOption>();
    if (hub.identity?.user_id) {
      map.set(hub.identity.user_id, {
        userId: hub.identity.user_id,
        displayName: hub.identity.display_name || hub.identity.user_id,
      });
    }
    const ownerId = hub.project?.owner_user_id;
    if (ownerId && !map.has(ownerId)) {
      map.set(ownerId, { userId: ownerId, displayName: ownerId });
    }
    for (const item of membersQuery.data?.items ?? []) {
      if (item.revoked || !item.user_id) continue;
      const existing = map.get(item.user_id);
      const displayName = item.display_name?.trim() || existing?.displayName || item.user_id;
      map.set(item.user_id, { userId: item.user_id, displayName });
    }
    return Array.from(map.values()).sort((a, b) => a.displayName.localeCompare(b.displayName));
  }, [hub.identity?.user_id, hub.identity?.display_name, hub.project?.owner_user_id, membersQuery.data?.items]);

  const memberById = useMemo(
    () => new Map(members.map(m => [m.userId, m])),
    [members],
  );

  const [addOpen, setAddOpen] = useState(false);
  const [editingChannel, setEditingChannel] = useState<NotificationChannelView | null>(null);
  const [testingId, setTestingId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, NotificationTestResult>>({});
  const [deletingChannel, setDeletingChannel] = useState<NotificationChannelView | null>(null);
  const [testError, setTestError] = useState("");
  const deleteAction = useCommandAction(hub);

  const deleteLockKey = deletingChannel
    ? `env:${effectiveBindingId || "unknown"}:notification-channel:${deletingChannel.channel_id}:delete`
    : "";
  const deletingBusy = Boolean(deleteLockKey) && (deleteAction.isRunning(deleteLockKey) || hub.isBusy(deleteLockKey));

  const channelsConfigured = channels.some(ch => ch.enabled)
    || Boolean(data.channels_configured ?? data.webhook_configured);

  const sendTest = async (ch: NotificationChannelView) => {
    setTestError("");
    setTestingId(ch.channel_id);
    try {
      const result = await hub.postRead<NotificationTestResult>(
        `${channelsRoute}/${encodeURIComponent(ch.channel_id)}/test`,
        {},
      );
      setTestResults(prev => ({ ...prev, [ch.channel_id]: result }));
    } catch (reason) {
      if (!sessionChanged(reason)) setTestError(codeOf(reason));
    } finally {
      setTestingId("");
    }
  };

  const confirmDeleteChannel = async () => {
    if (!deletingChannel || deletingBusy) return;
    const outcome = await deleteAction.run(
      `${channelsRoute}/${encodeURIComponent(deletingChannel.channel_id)}/delete`,
      {},
      "POST",
      { lockKey: deleteLockKey, actionKey: deleteLockKey },
    );
    if (outcome.ok) {
      setDeletingChannel(null);
      channelsQuery.reload();
      onChanged?.();
    }
  };

  const channelNamesMap = new Map(channels.map(ch => [ch.channel_id, ch.name]));
  const boundNames = (settings?.channel_ids ?? []).map(id => channelNamesMap.get(id) ?? id);
  const displayRecipient = (userId: string) => {
    const found = memberById.get(userId);
    return found ? formatMemberLabel(found) : userId;
  };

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
              onClick={() => {
                setEditingChannel(null);
                setAddOpen(v => !v);
              }}
            >
              <IconPlus size={12} />
              <span>{addOpen ? "收起表单" : "添加告警渠道"}</span>
            </ActionButton>
          )}
        </div>

        {channelsQuery.error && (
          <ErrorNotice
            code={channelsQuery.error}
            prefix="查询告警渠道失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={channelsQuery.reload}>重试</button>}
          />
        )}
        {channelsQuery.refreshError && (
          <ErrorNotice
            tone="warn"
            code={channelsQuery.refreshError}
            prefix="后台刷新告警渠道失败（仍显示上次结果）"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={channelsQuery.reload}>重试</button>}
          />
        )}
        {testError && <ErrorNotice code={testError} prefix="渠道测试失败" />}

        {addOpen && can_manage && (
          <div className="ch-card-subtle">
            <ChannelForm
              key="create"
              hub={hub}
              bindingId={effectiveBindingId}
              channelsRoute={channelsRoute}
              policyRoute={route}
              policySettings={settings}
              onSaved={() => {
                setAddOpen(false);
                channelsQuery.reload();
                onChanged?.();
              }}
              onCancel={() => setAddOpen(false)}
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
                          disabled={!hub.writable || deletingBusy}
                          disabledReason={hub.whyCannot()}
                          onClick={() => {
                            setAddOpen(false);
                            setEditingChannel(prev => (prev?.channel_id === ch.channel_id ? null : ch));
                          }}
                        >
                          {editingChannel?.channel_id === ch.channel_id ? "收起编辑" : "编辑"}
                        </ActionButton>
                        <ActionButton
                          size="sm"
                          variant="danger"
                          disabled={!hub.writable || deletingBusy}
                          disabledReason={hub.whyCannot()}
                          onClick={() => {
                            deleteAction.clearError();
                            setDeletingChannel(ch);
                          }}
                        >
                          <IconTrash size={12} />
                          <span>删除</span>
                        </ActionButton>
                      </div>
                    )}
                  </div>

                  {editingChannel?.channel_id === ch.channel_id && can_manage && (
                    <div className="ch-card-subtle">
                      <ChannelForm
                        key={ch.channel_id}
                        hub={hub}
                        bindingId={effectiveBindingId}
                        channelsRoute={channelsRoute}
                        policyRoute={route}
                        policySettings={settings}
                        editingChannel={ch}
                        onPartialChange={() => {
                          channelsQuery.reload();
                          onChanged?.();
                        }}
                        onSaved={() => {
                          setEditingChannel(null);
                          channelsQuery.reload();
                          onChanged?.();
                        }}
                        onCancel={() => setEditingChannel(null)}
                      />
                    </div>
                  )}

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
                    <span>超时 {formatDuration(ch.timeout_seconds)} · 重试 {ch.max_retries} 次</span>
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
        <p className="ch-muted" style={{ margin: 0 }}>
          {channelsConfigured
            ? "新故障会按当前策略独立计算静默与冷却时间；投递结果不明的通知需回查或人工核对，不会默认标为已送达。"
            : "添加并启用告警渠道后，故障变化会按当前策略发送通知；新故障独立计算静默与冷却，结果不明的通知不会默认标为已送达。"}
        </p>
        {settings && (
          <KeyValueGrid items={[
            { label: "主接收人", value: displayRecipient(settings.recipient_id) },
            { label: "备用接收人", value: displayRecipient(settings.backup_id) },
            ...DURATION_SPECS.map(spec => ({
              label: spec.label,
              value: formatDuration(settings[spec.key]),
            })),
            { label: "静默截止时间", value: <TimeText value={settings.silence_until} fallback="未设置" /> },
            { label: "绑定告警渠道", value: boundNames.length > 0 ? boundNames.join("、") : "默认全部已启用渠道" },
          ]} />
        )}
        {can_manage && (
          <details className="ch-disclosure" key={policy?.revision}>
            <summary>{policy ? "调整通知策略" : "配置通知策略"}<IconChevronDown size={14} /></summary>
            <NotificationEditor
              hub={hub}
              bindingId={effectiveBindingId}
              route={route}
              initial={settings ?? defaults}
              channels={channels}
              members={members}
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
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>删除后该渠道将停止发送告警，且关联的加密密钥会被一并移除。</p>
            {deleteAction.error && <ErrorNotice code={deleteAction.error} prefix="删除告警渠道失败" />}
          </div>
        }
        onCancel={() => {
          if (!deletingBusy) {
            setDeletingChannel(null);
            deleteAction.clearError();
          }
        }}
        onConfirm={() => { void confirmDeleteChannel(); }}
      />
    </div>
  );
}
