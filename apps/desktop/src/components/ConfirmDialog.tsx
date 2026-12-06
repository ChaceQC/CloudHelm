import { useEffect } from "react";
import type { ReactNode } from "react";
import { IconAlert, IconClose } from "./Icons";

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "确认执行",
  cancelLabel = "取消",
  danger = true,
  busy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, busy, onCancel]);

  if (!open) return null;

  return (
    <div className="ch-backdrop" role="dialog" aria-modal="true" aria-labelledby="ch-confirm-title"
      onClick={e => { if (e.target === e.currentTarget && !busy) onCancel(); }}>
      <div className="ch-modal ch-modal-sm">
        <div className="ch-modal-head">
          <h2 id="ch-confirm-title" className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {danger && <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>}
            {title}
          </h2>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={onCancel} disabled={busy} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>
        <div className="ch-modal-body">{description}</div>
        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={onCancel} disabled={busy}>{cancelLabel}</button>
          <button
            type="button"
            className={`ch-btn ${danger ? "ch-btn-danger" : "ch-btn-primary"}`}
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? "提交中…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
