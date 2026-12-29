import { useLayoutEffect, useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { formatBytes } from "../../lib/format";
import { IconSave } from "../Icons";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import { explainFileOperationError, type FileWorkbenchMode } from "./fileWorkbenchHelpers";

export interface FileInlineEditorProps {
  mode: FileWorkbenchMode;
  filePath: string;
  draft: string;
  commitMessage: string;
  encodedBytes: number;
  saving: boolean;
  saveError: string;
  saveDisabledReason?: string;
  onDraftChange: (next: string) => void;
  onCommitMessageChange: (next: string) => void;
  onClearSaveError: () => void;
  onCancel: () => void;
  onSave: () => void;
}

export function FileInlineEditor({
  mode,
  filePath,
  draft,
  commitMessage,
  encodedBytes,
  saving,
  saveError,
  saveDisabledReason,
  onDraftChange,
  onCommitMessageChange,
  onClearSaveError,
  onCancel,
  onSave,
}: FileInlineEditorProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const gutterRef = useRef<HTMLDivElement | null>(null);
  const pendingSelectionRef = useRef<{ start: number; end: number } | null>(null);

  const lineCount = draft.split("\n").length;
  const gutterWidth = Math.max(44, String(lineCount).length * 9 + 20);
  const friendlySaveError = saveError ? explainFileOperationError(saveError) : null;

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (el && gutterRef.current) gutterRef.current.scrollTop = el.scrollTop;
    const sel = pendingSelectionRef.current;
    if (!sel || !el) return;
    pendingSelectionRef.current = null;
    el.setSelectionRange(sel.start, sel.end);
  }, [draft]);

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      if (!saveDisabledReason) onSave();
      return;
    }
    if (event.key !== "Tab") return;
    event.preventDefault();
    const el = event.currentTarget;
    const start = el.selectionStart;
    const end = el.selectionEnd;

    if (!event.shiftKey) {
      const selected = draft.slice(start, end);
      if (selected.includes("\n")) {
        const lineStart = draft.lastIndexOf("\n", start - 1) + 1;
        const effectiveEnd = end > start && draft[end - 1] === "\n" ? end - 1 : end;
        const blockEnd = draft.indexOf("\n", effectiveEnd);
        const lineEnd = blockEnd === -1 ? draft.length : blockEnd;
        const lines = draft.slice(lineStart, lineEnd).split("\n");
        const indented = lines.map(l => `  ${l}`).join("\n");
        pendingSelectionRef.current = { start: start + 2, end: end + lines.length * 2 };
        onDraftChange(draft.slice(0, lineStart) + indented + draft.slice(lineEnd));
      } else {
        pendingSelectionRef.current = { start: start + 2, end: start + 2 };
        onDraftChange(`${draft.slice(0, start)}  ${draft.slice(end)}`);
      }
      return;
    }

    const lineStart = draft.lastIndexOf("\n", start - 1) + 1;
    const effectiveEnd = end > start && draft[end - 1] === "\n" ? end - 1 : end;
    const blockEnd = draft.indexOf("\n", effectiveEnd);
    const lineEnd = blockEnd === -1 ? draft.length : blockEnd;
    const lines = draft.slice(lineStart, lineEnd).split("\n");
    let totalRemoved = 0;
    let firstRemoved = 0;
    const outdented = lines.map((line, idx) => {
      const removed = line.startsWith("  ") ? 2 : (line.startsWith(" ") || line.startsWith("\t") ? 1 : 0);
      if (idx === 0) firstRemoved = removed;
      totalRemoved += removed;
      return line.slice(removed);
    }).join("\n");
    if (totalRemoved === 0) return;
    const nextStart = Math.max(lineStart, start - firstRemoved);
    pendingSelectionRef.current = { start: nextStart, end: Math.max(nextStart, end - totalRemoved) };
    onDraftChange(draft.slice(0, lineStart) + outdented + draft.slice(lineEnd));
  };

  return (
    <div className="ch-file-editor-wrap">
      <div className="ch-file-editor-bar">
        {mode === "repository" ? (
          <input
            type="text"
            className="ch-input ch-file-editor-commit"
            aria-label="提交说明（可选）"
            placeholder="提交说明（可选，留空自动生成）"
            maxLength={500}
            disabled={saving}
            value={commitMessage}
            onChange={e => onCommitMessageChange(e.target.value)}
          />
        ) : (
          <span className="ch-muted" style={{ fontSize: 12 }}>
            直接写入当前任务工作区 · Ctrl+S 快速保存
          </span>
        )}
        <div className="ch-btn-group">
          <span className="ch-muted" style={{ fontSize: 12 }}>
            UTF-8 · {formatBytes(encodedBytes)} / 1 MiB
          </span>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={saving}
            onClick={onCancel}
          >
            取消编辑
          </button>
          <ActionButton
            type="button"
            size="sm"
            variant="primary"
            disabled={Boolean(saveDisabledReason)}
            disabledReason={saveDisabledReason}
            onClick={onSave}
          >
            <IconSave size={14} />
            <span>{saving ? "保存中…" : "保存"}</span>
          </ActionButton>
        </div>
      </div>

      {saveError && (
        <div style={{ padding: "8px 16px 0" }}>
          {friendlySaveError ? (
            <Callout tone="danger" title="保存未完成">{friendlySaveError}</Callout>
          ) : (
            <ErrorNotice code={saveError} prefix="保存文件失败" />
          )}
        </div>
      )}

      <div className="ch-file-editor-surface">
        <div
          ref={gutterRef}
          aria-hidden="true"
          className="ch-file-editor-gutter"
          style={{ width: gutterWidth }}
        >
          {Array.from({ length: lineCount }, (_, idx) => (
            <div key={idx}>{idx + 1}</div>
          ))}
        </div>
        <textarea
          ref={textareaRef}
          className="ch-file-editor-textarea"
          aria-label={`编辑文件内容 ${filePath}`}
          spellCheck={false}
          wrap="off"
          disabled={saving}
          value={draft}
          onChange={e => {
            onDraftChange(e.target.value);
            if (saveError) onClearSaveError();
          }}
          onKeyDown={handleKeyDown}
          onScroll={e => {
            if (gutterRef.current) gutterRef.current.scrollTop = e.currentTarget.scrollTop;
          }}
        />
      </div>
    </div>
  );
}
