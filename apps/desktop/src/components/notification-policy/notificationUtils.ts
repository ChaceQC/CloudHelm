import { explainError } from "../../lib/status";
import type {
  NotificationChannelType,
  NotificationSettings,
  NotificationSigningMode,
} from "../../types";

export type DurationKey = "delivery_seconds" | "ack_seconds" | "retry_seconds" | "cooldown_seconds";
export type DurationUnit = "s" | "m" | "h";

export interface DurationDraft {
  amount: string;
  unit: DurationUnit;
}

export interface MemberOption {
  userId: string;
  displayName: string;
}

export interface ResolvedChannelError {
  code: string;
  title: string;
  hint?: string;
  isPrivateNetworkForbidden: boolean;
}

export const UNIT_FACTORS: Record<DurationUnit, number> = { s: 1, m: 60, h: 3600 };
export const UNIT_LABELS: Record<DurationUnit, string> = { s: "秒", m: "分钟", h: "小时" };

export const CHANNEL_TYPES: readonly NotificationChannelType[] = [
  "webhook", "slack", "feishu", "dingtalk", "wecom", "email_smtp",
];

export const SIGNING_MODES: readonly NotificationSigningMode[] = [
  "none", "hmac_sha256", "feishu_v2", "dingtalk_v2",
];

export const DEFAULT_NOTIFICATION_SETTINGS: NotificationSettings = {
  recipient_id: "primary",
  backup_id: "backup",
  delivery_seconds: 120,
  ack_seconds: 60,
  retry_seconds: 60,
  cooldown_seconds: 300,
  silence_until: null,
  channel_ids: [],
};

export const DURATION_SPECS: readonly { key: DurationKey; label: string; min: number; max: number }[] = [
  { key: "delivery_seconds", label: "发送时限", min: 60, max: 3600 },
  { key: "ack_seconds", label: "确认时限", min: 60, max: 86400 },
  { key: "retry_seconds", label: "重试间隔", min: 60, max: 3600 },
  { key: "cooldown_seconds", label: "同类故障冷却时间", min: 0, max: 86400 },
];

export const RECIPIENT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export function extractBindingId(route: string): string {
  const match = /\/environments\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

export function extractProjectId(route: string): string {
  const match = /\/projects\/([^/]+)/.exec(route);
  return match ? decodeURIComponent(match[1]) : "";
}

export function formatMemberLabel(member: MemberOption): string {
  return member.displayName && member.displayName !== member.userId
    ? `${member.displayName} (${member.userId})`
    : member.userId;
}

export function pickUnitForSeconds(seconds: number): DurationUnit {
  if (seconds > 0 && seconds % 3600 === 0) return "h";
  if (seconds > 0 && seconds % 60 === 0) return "m";
  return "s";
}

export function formatNumberClean(value: number): string {
  if (!Number.isFinite(value)) return "";
  return String(Math.round(value * 100) / 100);
}

export function secondsToDraft(seconds: number): DurationDraft {
  const unit = pickUnitForSeconds(seconds);
  return { unit, amount: formatNumberClean(seconds / UNIT_FACTORS[unit]) };
}

export function draftToSeconds(draft: DurationDraft): number | null {
  const trimmed = draft.amount.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed < 0) return null;
  return parsed * UNIT_FACTORS[draft.unit];
}

export function isoToLocalInputValue(iso: string | null | undefined): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/**
 * 统一解析通知渠道与策略错误，保留后端返回的中文标题与排障建议；
 * 若命中内网地址拦截（url_private_network_forbidden），附加标记供表单高亮开关。
 */
export function resolveNotificationError(error: unknown): ResolvedChannelError {
  const notice = explainError(error);
  const isPrivateNetworkForbidden =
    notice.code === "url_private_network_forbidden"
    || (typeof error === "string" && error.includes("url_private_network_forbidden"));

  if (isPrivateNetworkForbidden) {
    const title = notice.title === "操作未能完成"
      ? "目标地址属于本机或内网地址，当前不允许访问"
      : notice.title;
    const hint = notice.hint
      ?? "若确认该内网或本机回环地址可信，请勾选「允许访问内网/回环地址」后重新保存或测试。";
    return { code: "url_private_network_forbidden", title, hint, isPrivateNetworkForbidden: true };
  }

  return {
    code: notice.code,
    title: notice.title,
    ...(notice.hint ? { hint: notice.hint } : {}),
    isPrivateNetworkForbidden: false,
  };
}

export interface ChannelDraftPayloadInput {
  name: string;
  channelType: NotificationChannelType;
  targetUrl: string;
  allowPrivate: boolean;
  signingMode: NotificationSigningMode;
  authHeader: string;
  smtpHost: string;
  smtpPort: string;
  smtpUsername: string;
  smtpFrom: string;
  smtpToText: string;
  smtpUseTls: boolean;
  secret: string;
  timeoutSec: string;
  maxRetries: string;
  enabled: boolean;
}

export function buildChannelPayload(
  input: ChannelDraftPayloadInput,
): { payload?: Record<string, unknown>; error?: string } {
  if (!input.name.trim()) return { error: "请填写渠道名称。" };

  const payload: Record<string, unknown> = {
    name: input.name.trim(),
    channel_type: input.channelType,
    allow_private_network: input.allowPrivate,
    timeout_seconds: Number(input.timeoutSec),
    max_retries: Number(input.maxRetries),
    enabled: input.enabled,
  };

  if (input.channelType === "email_smtp") {
    const recipients = input.smtpToText.split(/[,\s，;；]+/).map(s => s.trim()).filter(Boolean);
    if (!input.smtpHost.trim() || !input.smtpFrom.trim() || recipients.length === 0) {
      return { error: "请填写 SMTP 主机、发件人邮箱和至少一个收件人邮箱。" };
    }
    payload.smtp_host = input.smtpHost.trim();
    payload.smtp_port = Number(input.smtpPort);
    payload.smtp_username = input.smtpUsername.trim() || null;
    payload.smtp_from = input.smtpFrom.trim();
    payload.smtp_to = recipients;
    payload.smtp_use_tls = input.smtpUseTls;
  } else {
    if (!input.targetUrl.trim()) {
      return { error: "请填写回调地址（http:// 或 https://）。" };
    }
    if ((input.signingMode !== "none" || input.authHeader.trim()) && !input.secret) {
      return { error: "配置签名或鉴权请求头时必须填写渠道密钥。" };
    }
    payload.target_url = input.targetUrl.trim();
    payload.signing_mode = input.signingMode;
    payload.auth_header_name = input.authHeader.trim() || null;
  }

  if (input.secret) payload.secret = input.secret;
  return { payload };
}
