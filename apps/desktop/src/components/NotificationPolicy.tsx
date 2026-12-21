import { useState, type FormEvent } from "react";
import { formatUtcTime } from "../lib/format";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { ActionButton, ErrorNotice, KeyValueGrid, StatusBadge } from "./Primitives";

type NotificationSettings = {
  recipient_id: string;
  backup_id: string;
  delivery_seconds: number;
  ack_seconds: number;
  retry_seconds: number;
  cooldown_seconds: number;
  silence_until: string | null;
};

export interface NotificationOverview {
  policy: { revision: number; settings: NotificationSettings } | null;
  webhook_configured: boolean;
  can_manage: boolean;
}

const defaults: NotificationSettings = {
  recipient_id: "primary", backup_id: "backup", delivery_seconds: 120,
  ack_seconds: 60, retry_seconds: 60, cooldown_seconds: 300, silence_until: null,
};
const contacts = [["recipient_id", "主接收人 ID"], ["backup_id", "备用接收人 ID"]] as const;
const durations = [
  ["delivery_seconds", "发送时限", 60, 3600],
  ["ack_seconds", "确认时限", 60, 86400],
  ["retry_seconds", "重试间隔", 60, 3600],
  ["cooldown_seconds", "同类故障冷却时间", 0, 86400],
] as const;

function NotificationEditor({ hub, route, initial }: { hub: Hub; route: string; initial: NotificationSettings }) {
  const [error, setError] = useState("");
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
    };
    if (settings.recipient_id === settings.backup_id) {
      setError("主接收人和备用接收人的 ID 不能相同。");
      return;
    }
    setError("");
    const outcome = await hub.command(route, settings);
    if (!outcome.ok && outcome.error) setError(outcome.error);
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
      <div className="ch-kv-grid">
        {contacts.map(([name, label]) => (
          <label key={name} className="ch-field">
            <span className="ch-field-label">{label}</span>
            <input className="ch-input" name={name} required maxLength={64} defaultValue={initial[name]}
              pattern={"[A-Za-z0-9][A-Za-z0-9._\\-]{0,63}"} title="以字母或数字开头，可包含点、下划线和短横线" />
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
        <input className="ch-input" name="silence_until" type="datetime-local" step={1}
          defaultValue={initial.silence_until?.slice(0, 19) ?? ""} />
      </label>
      <p className="ch-field-hint">发送超时或送达后无人按时确认，系统会通知备用接收人。</p>
      {error && <ErrorNotice code={error} prefix="保存通知策略失败" />}
      <div className="ch-btn-group">
        <ActionButton size="sm" type="submit" variant="primary" disabled={!hub.writable}
          disabledReason={hub.whyCannot()}>保存通知策略</ActionButton>
      </div>
    </form>
  );
}

export function NotificationPolicy({ hub, route, data }: { hub: Hub; route: string; data: NotificationOverview }) {
  const { policy, webhook_configured, can_manage } = data;
  const settings = policy?.settings;
  return (
    <section className="ch-card">
      <div className="ch-section-head">
        <h4 className="ch-section-title">故障通知 · {policy ? `策略 r${policy.revision}` : "未保存策略"}</h4>
        <StatusBadge value={webhook_configured ? "configured" : "missing"}
          label={webhook_configured ? "Webhook 已配置" : "Webhook 未配置"} />
      </div>
      {!webhook_configured && <p className="ch-muted">运维人员配置 Webhook 后才能发送通知。</p>}
      {settings && (
        <KeyValueGrid items={[
          ...contacts.map(([name, label]) => ({ label, value: settings[name] })),
          ...durations.map(([name, label]) => ({ label, value: `${settings[name]} 秒` })),
          { label: "静默截止时间", value: settings.silence_until ? formatUtcTime(settings.silence_until) : "未设置" },
        ]} />
      )}
      {can_manage && (
        <details className="ch-disclosure" key={policy?.revision}>
          <summary>{policy ? "调整通知策略" : "配置通知策略"}<IconChevronDown size={14} /></summary>
          <NotificationEditor hub={hub} route={route} initial={settings ?? defaults} />
        </details>
      )}
    </section>
  );
}
