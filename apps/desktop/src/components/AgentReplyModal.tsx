import { useEffect, useState, type FormEvent } from "react";
import { ROLE_LABELS } from "../lib/status";
import { IconPlay } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, IdChip } from "./Primitives";

const MAX_REPLY_LENGTH = 4096;

export interface AgentReplyTarget {
  sessionId: string;
  workItemId: string;
  version: number;
  role?: string;
  modelName?: string;
}

export function AgentReplyModal({
  target,
  busy,
  disabled,
  disabledReason,
  onClose,
  onSubmit,
}: {
  target: AgentReplyTarget | null;
  busy: boolean;
  disabled: boolean;
  disabledReason?: string;
  onClose: () => void;
  onSubmit: (message: string) => Promise<boolean>;
}) {
  const [message, setMessage] = useState("");

  useEffect(() => {
    setMessage("");
  }, [target?.sessionId]);

  if (!target) return null;

  const trimmed = message.trim();
  const isTooLong = message.length > MAX_REPLY_LENGTH;
  const submitDisabledReason = busy
    ? "正在提交，请稍候"
    : disabled
      ? (disabledReason ?? "当前状态不可推进，暂时无法发送")
      : !trimmed
        ? "请输入补充意见"
        : isTooLong
          ? `内容已超出 ${MAX_REPLY_LENGTH} 字上限，请精简后再发送`
          : undefined;
  const canSubmit = !submitDisabledReason;

  const triggerSubmit = async () => {
    if (!canSubmit) return;
    const ok = await onSubmit(trimmed);
    if (ok) {
      setMessage("");
      onClose();
    }
  };

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    void triggerSubmit();
  };

  return (
    <ModalShell
      title="补充意见并继续"
      size="md"
      asForm
      onSubmit={handleSubmit}
      dirty={trimmed.length > 0}
      busy={busy}
      onClose={onClose}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={busy} onClick={requestClose}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!canSubmit}
            disabledReason={submitDisabledReason}
          >
            <IconPlay size={12} />
            <span>{busy ? "提交中…" : "发送并继续"}</span>
          </ActionButton>
        </>
      )}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <IdChip value={target.sessionId} label="会话" />
        {target.role && <span className="ch-code-tag">{ROLE_LABELS[target.role] ?? target.role}</span>}
        {target.modelName && <span className="ch-code-inline">{target.modelName}</span>}
      </div>

      <label className="ch-field">
        <span className="ch-field-label">补充说明</span>
        <textarea
          className="ch-textarea"
          rows={7}
          autoFocus
          required
          placeholder="输入修改要求、边界说明或下一步指示…"
          value={message}
          onChange={e => setMessage(e.target.value)}
          onKeyDown={e => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void triggerSubmit();
            }
          }}
        />
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <span className="ch-field-hint">按 Ctrl+Enter 或 Cmd+Enter 快捷发送</span>
          <span
            className="ch-field-hint ch-mono"
            style={isTooLong ? { color: "var(--danger-fg)", fontWeight: 600 } : undefined}
          >
            {message.length} / {MAX_REPLY_LENGTH}
          </span>
        </div>
      </label>
    </ModalShell>
  );
}
