import { useEffect, useRef } from "react";
import type { AgentSessionInputView } from "../../types";
import { IconCheck, IconEdit, IconTrash, IconZap } from "../Icons";

export interface ComposerQueueStripProps {
  pendingInputs: readonly AgentSessionInputView[];
  maxContentChars: number;
  editingInputId: string | null;
  editingText: string;
  busyInputId: string | null;
  disabled: boolean;
  onChangeEditingText: (value: string) => void;
  onStartEdit: (item: AgentSessionInputView) => void;
  onCancelEdit: () => void;
  onSaveEdit: (item: AgentSessionInputView) => void;
  onPromoteToSteer: (item: AgentSessionInputView) => void;
  onCancelPending: (item: AgentSessionInputView) => void;
}

export function ComposerQueueStrip({
  pendingInputs,
  maxContentChars,
  editingInputId,
  editingText,
  busyInputId,
  disabled,
  onChangeEditingText,
  onStartEdit,
  onCancelEdit,
  onSaveEdit,
  onPromoteToSteer,
  onCancelPending,
}: ComposerQueueStripProps) {
  const editInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (editingInputId) editInputRef.current?.focus();
  }, [editingInputId]);

  if (pendingInputs.length === 0) return null;

  return (
    <section className="ch-queue-strip" aria-label="待发送消息队列">
      <div className="ch-queue-head">
        <span>待发消息（{pendingInputs.length}）</span>
        <span className="ch-muted" style={{ fontSize: "var(--text-2xs, 11px)" }}>空框按 ↑ 可编辑最新一条</span>
      </div>
      {pendingInputs.map(item => {
        const isEditing = editingInputId === item.input_id;
        const isRowBusy = busyInputId === item.input_id;
        const badgeLabel = item.mode === "steer"
          ? (item.interrupt_streaming ? "引导·打断" : "引导")
          : "排队";
        const badgeTone = item.mode === "steer"
          ? (item.interrupt_streaming ? "warn" : "info")
          : "";

        return (
          <div key={item.input_id} className="ch-queue-row">
            <span className={`ch-msg-badge ${badgeTone}`.trim()}>{badgeLabel}</span>
            {isEditing ? (
              <div className="ch-queue-edit-row">
                <input
                  ref={editInputRef}
                  className="ch-input ch-input-sm"
                  value={editingText}
                  maxLength={maxContentChars}
                  disabled={isRowBusy}
                  onChange={e => onChangeEditingText(e.target.value)}
                  onKeyDown={e => {
                    if (e.nativeEvent.isComposing) return;
                    if (e.key === "Enter") {
                      e.preventDefault();
                      onSaveEdit(item);
                    } else if (e.key === "Escape") {
                      onCancelEdit();
                    }
                  }}
                />
                <button
                  type="button"
                  className="ch-btn ch-btn-xs ch-btn-primary"
                  disabled={isRowBusy || !editingText.trim()}
                  onClick={() => onSaveEdit(item)}
                >
                  <IconCheck size={14} />
                  <span>保存</span>
                </button>
                <button
                  type="button"
                  className="ch-btn ch-btn-xs ch-btn-ghost"
                  disabled={isRowBusy}
                  onClick={onCancelEdit}
                >
                  取消
                </button>
              </div>
            ) : (
              <>
                <span className="ch-queue-row-text" title={item.content}>{item.content}</span>
                {item.model_override?.model_name && (
                  <span className="ch-code-tag">{item.model_override.model_name}</span>
                )}
                <div className="ch-queue-actions">
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs ch-btn-ghost"
                    disabled={isRowBusy || disabled}
                    aria-label="编辑该条消息"
                    title="编辑该条消息"
                    onClick={() => onStartEdit(item)}
                  >
                    <IconEdit size={14} />
                  </button>
                  {item.mode === "queue" && (
                    <button
                      type="button"
                      className="ch-btn ch-btn-xs"
                      disabled={isRowBusy || disabled}
                      title="转为运行中引导"
                      onClick={() => onPromoteToSteer(item)}
                    >
                      <IconZap size={14} />
                      <span>转引导</span>
                    </button>
                  )}
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs ch-btn-ghost"
                    disabled={isRowBusy || disabled}
                    aria-label="撤回该条消息"
                    title="撤回"
                    onClick={() => onCancelPending(item)}
                  >
                    <IconTrash size={14} />
                  </button>
                </div>
              </>
            )}
          </div>
        );
      })}
    </section>
  );
}
