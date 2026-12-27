import { useEffect, useState, type FormEvent } from "react";
import { formatDuration } from "../../lib/format";
import { NOTIFICATION_CHANNEL_TYPE_LABELS } from "../../lib/status";
import type {
  NotificationChannelView,
  NotificationPolicyRevision,
  NotificationSettings,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import { ActionButton, Callout, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";
import {
  DEFAULT_NOTIFICATION_SETTINGS,
  draftToSeconds,
  DURATION_SPECS,
  isoToLocalInputValue,
  RECIPIENT_PATTERN,
  resolveNotificationError,
  secondsToDraft,
  type DurationDraft,
  type DurationKey,
  type MemberOption,
} from "./notificationUtils";
import { DurationField, RecipientField } from "./PolicyFieldControls";

export function NotificationPolicyForm({
  hub,
  policy,
  channels,
  channelsConfigured,
  members,
  canManage,
  saving,
  displayRecipient,
  onSavePolicy,
}: {
  hub: Hub;
  policy: NotificationPolicyRevision | null;
  channels: NotificationChannelView[];
  channelsConfigured: boolean;
  members: MemberOption[];
  canManage: boolean;
  saving: boolean;
  displayRecipient: (userId: string) => string;
  onSavePolicy: (settings: NotificationSettings) => Promise<{ ok: boolean; error?: unknown }>;
}) {
  const settings = policy?.settings ?? null;
  const initial = settings ?? DEFAULT_NOTIFICATION_SETTINGS;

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
  const [saveError, setSaveError] = useState<unknown>(null);

  const policyRevision = policy?.revision ?? 0;
  const initialChannelIdsKey = (initial.channel_ids ?? []).join("\0");

  useEffect(() => {
    setRecipientId(initial.recipient_id);
    setBackupId(initial.backup_id);
    setDurations({
      delivery_seconds: secondsToDraft(initial.delivery_seconds),
      ack_seconds: secondsToDraft(initial.ack_seconds),
      retry_seconds: secondsToDraft(initial.retry_seconds),
      cooldown_seconds: secondsToDraft(initial.cooldown_seconds),
    });
    setSilenceUntilLocal(isoToLocalInputValue(initial.silence_until));
    setSelectedChannels(initialChannelIdsKey ? initialChannelIdsKey.split("\0") : []);
  }, [policyRevision, initialChannelIdsKey]);

  const toggleChannel = (channelId: string) => {
    setSelectedChannels(prev =>
      prev.includes(channelId) ? prev.filter(id => id !== channelId) : [...prev, channelId],
    );
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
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

    setValidationError("");
    setSaveError(null);
    const res = await onSavePolicy({
      recipient_id: primary,
      backup_id: backup,
      delivery_seconds: resolvedSeconds.delivery_seconds,
      ack_seconds: resolvedSeconds.ack_seconds,
      retry_seconds: resolvedSeconds.retry_seconds,
      cooldown_seconds: resolvedSeconds.cooldown_seconds,
      silence_until: silenceUntil,
      channel_ids: selectedChannels,
    });
    if (!res.ok && res.error) setSaveError(res.error);
  };

  const channelNamesMap = new Map(channels.map(ch => [ch.channel_id, ch.name]));
  const boundNames = (settings?.channel_ids ?? []).map(id => channelNamesMap.get(id) ?? id);
  const resolvedSaveError = saveError ? resolveNotificationError(saveError) : null;

  return (
    <section className="ch-card">
      <div className="ch-section-head">
        <h4 className="ch-section-title">故障通知策略 · {policy ? `r${policy.revision}` : "未保存策略"}</h4>
        <StatusBadge
          value={policy ? "configured" : "missing"}
          label={policy ? `策略 r${policy.revision}` : "未保存策略"}
        />
      </div>

      <p className="ch-muted">
        {channelsConfigured
          ? "新故障会按当前策略独立计算静默与冷却时间；投递结果不明的通知需回查或人工核对，不会默认标为已送达。"
          : "添加并启用告警渠道后，故障变化会按当前策略发送通知；新故障独立计算静默与冷却，结果不明的通知不会默认标为已送达。"}
      </p>

      {settings && (
        <KeyValueGrid items={[
          { label: "主接收人", value: displayRecipient(settings.recipient_id) },
          { label: "备用接收人", value: displayRecipient(settings.backup_id) },
          ...DURATION_SPECS.map(spec => ({ label: spec.label, value: formatDuration(settings[spec.key]) })),
          { label: "静默截止时间", value: <TimeText value={settings.silence_until} fallback="未设置" /> },
          { label: "绑定告警渠道", value: boundNames.length > 0 ? boundNames.join("、") : "默认全部已启用渠道" },
        ]} />
      )}

      {canManage && (
        <details className="ch-disclosure" key={policy?.revision}>
          <summary>
            <span>{policy ? "调整通知策略" : "配置通知策略"}</span>
            <IconChevronDown size={14} />
          </summary>
          <form className="ch-disclosure-body ch-form-stack" onSubmit={e => { void handleSubmit(e); }}>
            <div className="ch-kv-grid">
              <RecipientField label="主接收人" value={recipientId} members={members} onChange={setRecipientId} />
              <RecipientField label="备用接收人" value={backupId} members={members} onChange={setBackupId} />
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
              <input className="ch-input" type="datetime-local" step={1} value={silenceUntilLocal} onChange={e => setSilenceUntilLocal(e.target.value)} />
            </label>

            <div className="ch-field">
              <span className="ch-field-label">绑定告警渠道（可多选，不选则使用全部已启用渠道）</span>
              {channels.length === 0 ? (
                <span className="ch-field-hint">请先在上方添加至少一个告警渠道。</span>
              ) : (
                <div className="ch-stack-xs">
                  {channels.map(ch => (
                    <label key={ch.channel_id} className="ch-check">
                      <input type="checkbox" checked={selectedChannels.includes(ch.channel_id)} onChange={() => toggleChannel(ch.channel_id)} />
                      <span className="ch-row ch-row-wrap">
                        <strong>{ch.name}</strong>
                        <span className="ch-code-tag">{NOTIFICATION_CHANNEL_TYPE_LABELS[ch.channel_type]}</span>
                        {!ch.enabled && <span className="ch-muted">（已停用）</span>}
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>

            <p className="ch-field-hint">
              新故障会按当前策略独立计算静默与冷却时间；发送失败或无人按时确认时会升级通知备用接收人。投递结果不明的通知会保持「送达情况未知」，不会默认标为已送达。
            </p>

            {validationError && <Callout tone="danger" title="通知策略填写有误">{validationError}</Callout>}
            {resolvedSaveError && (
              <Callout tone="danger" title={`保存通知策略失败：${resolvedSaveError.title}`}>
                {resolvedSaveError.hint ?? "请核对策略参数后重试。"}
              </Callout>
            )}

            <div className="ch-btn-group">
              <ActionButton size="sm" type="submit" variant="primary" disabled={!hub.writable || saving} disabledReason={hub.whyCannot()}>
                {saving ? "保存中…" : "保存通知策略"}
              </ActionButton>
            </div>
          </form>
        </details>
      )}
    </section>
  );
}
