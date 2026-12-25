import type { ReactNode } from "react";
import { IconAlert } from "./Icons";
import { ModalShell, type ModalSize } from "./ModalShell";
import { ActionButton } from "./Primitives";

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "确认执行",
  cancelLabel = "取消",
  danger = true,
  busy = false,
  size = "sm",
  closeOnBackdrop = false,
  confirmDisabled = false,
  confirmDisabledReason,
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
  size?: ModalSize;
  closeOnBackdrop?: boolean;
  confirmDisabled?: boolean;
  confirmDisabledReason?: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <ModalShell
      open={open}
      size={size}
      busy={busy}
      closeOnBackdrop={closeOnBackdrop}
      onClose={onCancel}
      title={
        <>
          {danger && <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>}
          <span>{title}</span>
        </>
      }
      footer={
        <>
          <button type="button" className="ch-btn" onClick={onCancel} disabled={busy}>{cancelLabel}</button>
          <ActionButton
            type="button"
            variant={danger ? "danger" : "primary"}
            onClick={onConfirm}
            disabled={busy || confirmDisabled}
            disabledReason={confirmDisabled ? confirmDisabledReason : undefined}
          >
            {busy ? "提交中…" : confirmLabel}
          </ActionButton>
        </>
      }
    >
      {description}
    </ModalShell>
  );
}
