import { useEffect, useState } from "react";
import { ROLE_LABELS } from "../lib/status";
import { IconClose, IconPlay } from "./Icons";
import { ActionButton, IdChip } from "./Primitives";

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
  onClose,
  onSubmit,
}: {
  target: AgentReplyTarget | null;
  busy: boolean;
  disabled: boolean;
  onClose: () => void;
  onSubmit: (message: string) => Promise<boolean>;
}) {
  const [message, setMessage] = useState("");

  useEffect(() => {
    setMessage("");
  }, [target?.sessionId]);

  useEffect(() => {
    if (!target) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [target, busy, onClose]);

  if (!target) return null;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = message.trim();
    if (!trimmed || busy || disabled) return;
    const ok = await onSubmit(trimmed);
    if (ok) {
      setMessage("");
      onClose();
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="补充意见并继续"
      onClick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}
    >
      <form className="ch-modal ch-modal-sm" onSubmit={e => void submit(e)}>
        <div className="ch-modal-head">
          <h2 className="ch-modal-title">补充意见并继续</h2>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="关闭"
            disabled={busy}
            onClick={onClose}
          >
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <IdChip value={target.sessionId} label="会话" />
            {target.role && <span className="ch-code-tag">{ROLE_LABELS[target.role] ?? target.role}</span>}
            {target.modelName && <span className="ch-code-inline">{target.modelName}</span>}
          </div>

          <label className="ch-field">
            <span className="ch-field-label">补充说明（最多 4096 字）</span>
            <textarea
              className="ch-textarea"
              rows={4}
              maxLength={4096}
              autoFocus
              required
              placeholder="输入修改要求、边界说明或下一步指示…"
              value={message}
              onChange={e => setMessage(e.target.value)}
            />
          </label>
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" disabled={busy} onClick={onClose}>取消</button>
          <ActionButton type="submit" variant="primary" disabled={disabled || busy || !message.trim()}>
            <IconPlay size={12} />
            <span>{busy ? "提交中…" : "发送并继续"}</span>
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
