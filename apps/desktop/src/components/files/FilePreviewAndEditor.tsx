import { useEffect, useMemo, useState } from "react";
import { formatBytes } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import type { FileContentView } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import {
  IconCheck,
  IconClose,
  IconCopy,
  IconDownload,
  IconEdit,
  IconFile,
  IconFileCode,
  IconRefresh,
  IconSearch,
} from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { ActionButton, Callout, EmptyState, ErrorNotice } from "../Primitives";
import { FileCodeViewer } from "./FileCodeViewer";
import { FileInlineEditor } from "./FileInlineEditor";
import { FileNonTextPreview } from "./FileNonTextPreview";
import {
  detectLanguageFromPath,
  MAX_INLINE_EDIT_BYTES,
  type FileWorkbenchMode,
} from "./fileWorkbenchHelpers";

export interface FilePreviewAndEditorProps {
  mode: FileWorkbenchMode;
  hub: Hub;
  nav: AppNavigation;
  selectedPath: string;
  file: FileContentView | null;
  loading: boolean;
  error: string;
  rawRoute: string;
  canWrite: boolean;
  writeDisabledReason?: string;
  saving: boolean;
  saveError: string;
  onClearSaveError: () => void;
  onSave: (contentUtf8: string, commitMessage?: string) => Promise<boolean>;
  onDownloadFile: (path: string) => void;
  onReloadFile: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

type ViewTab = "preview" | "source" | "edit";

export function FilePreviewAndEditor({
  mode,
  hub,
  nav,
  selectedPath,
  file,
  loading,
  error,
  rawRoute,
  canWrite,
  writeDisabledReason,
  saving,
  saveError,
  onClearSaveError,
  onSave,
  onDownloadFile,
  onReloadFile,
  onDirtyChange,
}: FilePreviewAndEditorProps) {
  const [viewTab, setViewTab] = useState<ViewTab>("preview");
  const [draft, setDraft] = useState("");
  const [commitMessage, setCommitMessage] = useState("");
  const [findOpen, setFindOpen] = useState(false);
  const [findQuery, setFindQuery] = useState("");
  const [copiedPath, setCopiedPath] = useState(false);
  const [discardTarget, setDiscardTarget] = useState<ViewTab | null>(null);

  const originalText = useMemo(
    () => (file?.content_utf8 ?? "").replace(/\r\n/g, "\n"),
    [file?.content_utf8],
  );
  const isEditing = viewTab === "edit";
  const dirty = isEditing && draft !== originalText;
  const encodedBytes = useMemo(
    () => (isEditing ? new TextEncoder().encode(draft).byteLength : file?.size_bytes ?? 0),
    [isEditing, draft, file?.size_bytes],
  );

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    if (!file) {
      setViewTab("preview");
      setDraft("");
      setCommitMessage("");
      setFindQuery("");
      setFindOpen(false);
      return;
    }
    setViewTab(file.preview_kind === "markdown" ? "preview" : "source");
    setDraft((file.content_utf8 ?? "").replace(/\r\n/g, "\n"));
    setCommitMessage("");
    setFindQuery("");
    onClearSaveError();
  }, [file?.path, file?.commit, file?.workspace_revision, file?.preview_kind]);

  const language = useMemo(() => detectLanguageFromPath(file?.path ?? selectedPath), [file?.path, selectedPath]);
  const needleLower = findQuery.trim().toLowerCase();

  const matchCount = useMemo(() => {
    if (!needleLower || !originalText) return 0;
    const lower = originalText.toLowerCase();
    let count = 0;
    let pos = lower.indexOf(needleLower);
    while (pos !== -1) {
      count++;
      pos = lower.indexOf(needleLower, pos + needleLower.length);
    }
    return count;
  }, [needleLower, originalText]);

  const editDisabledReason = !file
    ? "请先选择文件"
    : !canWrite
      ? (writeDisabledReason ?? "当前为只读模式，不可编辑")
      : file.truncated
        ? "文件内容已截断，请下载到本地编辑"
        : !file.is_editable
          ? "该文件不支持在线文本编辑"
          : undefined;

  const saveDisabledReason = !isEditing
    ? undefined
    : saving
      ? "正在保存…"
      : !canWrite
        ? (writeDisabledReason ?? "当前不可写入")
        : !dirty
          ? "当前没有未保存的改动"
          : encodedBytes > MAX_INLINE_EDIT_BYTES
            ? "文件大小超过 1 MiB 在线编辑上限"
            : undefined;

  const requestSwitchTab = (next: ViewTab) => {
    if (next === viewTab) return;
    if (next === "edit") {
      if (editDisabledReason) return;
      setDraft(originalText);
      onClearSaveError();
      setViewTab("edit");
      return;
    }
    if (dirty) {
      setDiscardTarget(next);
      return;
    }
    setViewTab(next);
  };

  const handleSave = async () => {
    if (saveDisabledReason || !file) return;
    const ok = await onSave(draft, mode === "repository" ? commitMessage.trim() || undefined : undefined);
    if (ok) {
      setCommitMessage("");
      setViewTab(file.preview_kind === "markdown" ? "preview" : "source");
    }
  };

  const handleCopyPath = () => {
    if (!selectedPath || !navigator.clipboard?.writeText) return;
    void navigator.clipboard.writeText(selectedPath).then(() => {
      setCopiedPath(true);
      setTimeout(() => setCopiedPath(false), 1400);
    }).catch(() => {});
  };

  if (!selectedPath) {
    return (
      <div className="ch-file-content-pane">
        <EmptyState
          icon={<IconFileCode size={20} />}
          title="选择左侧文件即可预览或编辑"
          description="支持代码语法高亮、Markdown 渲染、图片安全预览、在线编辑（≤ 1 MiB）以及原生上传和下载。"
        />
      </div>
    );
  }

  if (loading && !file) {
    return (
      <div className="ch-file-content-pane">
        <EmptyState icon={<IconFile size={20} />} title={`正在读取 ${selectedPath}…`} />
      </div>
    );
  }

  if (error && !file) {
    return (
      <div className="ch-file-content-pane">
        <div className="ch-file-notice-stage">
          <div className="ch-file-notice-card">
            <ErrorNotice
              code={error}
              prefix={`读取文件 ${selectedPath} 失败`}
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={onReloadFile}>重试</button>}
            />
          </div>
        </div>
      </div>
    );
  }

  if (!file) return null;

  const isTextLike = file.preview_kind === "text" || file.preview_kind === "markdown";
  const canDownloadCurrent = file.preview_kind !== "sensitive";
  const showCodeFindBar = findOpen && !isEditing
    && (file.preview_kind === "text" || (file.preview_kind === "markdown" && viewTab === "source"));

  return (
    <div className="ch-file-content-pane">
      <div className="ch-file-content-head">
        <div className="ch-file-content-meta">
          <span className="ch-file-breadcrumb" title={file.path}>{file.path}</span>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="复制文件路径"
            title={copiedPath ? "已复制路径" : "复制文件路径"}
            onClick={handleCopyPath}
          >
            {copiedPath ? <IconCheck size={14} /> : <IconCopy size={14} />}
          </button>
          <span className="ch-code-tag">{formatBytes(file.size_bytes)}</span>
          {file.line_count != null && <span className="ch-code-tag">{file.line_count} 行</span>}
          {file.preview_kind === "text" && <span className="ch-code-tag">{language}</span>}
          {dirty && (
            <span className="ch-status warn" role="status">
              <span className="ch-status-dot" />
              未保存
            </span>
          )}
        </div>

        <div className="ch-file-content-actions">
          {file.preview_kind === "markdown" && (
            <div className="ch-segmented" role="tablist" aria-label="Markdown 视图切换">
              <button
                type="button"
                role="tab"
                aria-selected={viewTab === "preview"}
                className={`ch-segmented-btn${viewTab === "preview" ? " active" : ""}`}
                onClick={() => requestSwitchTab("preview")}
              >
                渲染预览
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={viewTab === "source"}
                className={`ch-segmented-btn${viewTab === "source" ? " active" : ""}`}
                onClick={() => requestSwitchTab("source")}
              >
                源码
              </button>
              <ActionButton
                type="button"
                role="tab"
                aria-selected={viewTab === "edit"}
                className={`ch-segmented-btn${viewTab === "edit" ? " active" : ""}`}
                disabled={Boolean(editDisabledReason)}
                disabledReason={editDisabledReason}
                onClick={() => requestSwitchTab("edit")}
              >
                编辑
              </ActionButton>
            </div>
          )}

          {((file.preview_kind === "text" && !isEditing) || (file.preview_kind === "markdown" && viewTab === "source")) && (
            <button
              type="button"
              className={`ch-btn ch-btn-sm${findOpen ? " ch-btn-primary" : ""}`}
              onClick={() => setFindOpen(v => !v)}
            >
              <IconSearch size={14} />
              <span>查找</span>
            </button>
          )}

          {file.preview_kind === "text" && !isEditing && (
            <ActionButton
              type="button"
              size="sm"
              disabled={Boolean(editDisabledReason)}
              disabledReason={editDisabledReason}
              onClick={() => requestSwitchTab("edit")}
            >
              <IconEdit size={14} />
              <span>编辑</span>
            </ActionButton>
          )}

          {canDownloadCurrent && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDownloadFile(file.path)}>
              <IconDownload size={14} />
              <span>{file.preview_kind === "image" ? "下载图片" : "下载"}</span>
            </button>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-ghost"
            aria-label="重新加载当前文件"
            disabled={loading || dirty}
            onClick={onReloadFile}
          >
            <IconRefresh size={14} />
          </button>
        </div>
      </div>

      {showCodeFindBar && (
        <div className="ch-file-find-bar">
          <IconSearch size={14} />
          <input
            type="text"
            className="ch-input ch-file-find-input"
            aria-label="在文件内查找关键词"
            placeholder="输入关键词高亮匹配内容…"
            value={findQuery}
            onChange={e => setFindQuery(e.target.value)}
            autoFocus
          />
          {needleLower && (
            <span className="ch-muted">
              {matchCount > 0 ? `找到 ${matchCount} 处匹配` : "未找到匹配内容"}
            </span>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="关闭文件内查找"
            onClick={() => { setFindOpen(false); setFindQuery(""); }}
          >
            <IconClose size={14} />
          </button>
        </div>
      )}

      {file.truncated && isTextLike && (
        <div style={{ padding: "8px 16px 0" }}>
          <Callout
            tone="info"
            action={
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDownloadFile(file.path)}>
                下载完整文件
              </button>
            }
          >
            该文件内容较长，预览已按大小截断，建议下载到本地查看完整内容。
          </Callout>
        </div>
      )}

      {isEditing && isTextLike ? (
        <FileInlineEditor
          mode={mode}
          filePath={file.path}
          draft={draft}
          commitMessage={commitMessage}
          encodedBytes={encodedBytes}
          saving={saving}
          saveError={saveError}
          saveDisabledReason={saveDisabledReason}
          onDraftChange={setDraft}
          onCommitMessageChange={setCommitMessage}
          onClearSaveError={onClearSaveError}
          onCancel={() => requestSwitchTab(file.preview_kind === "markdown" ? "preview" : "source")}
          onSave={() => { void handleSave(); }}
        />
      ) : !isTextLike ? (
        <FileNonTextPreview
          hub={hub}
          nav={nav}
          file={file}
          rawRoute={rawRoute}
          onDownloadFile={onDownloadFile}
        />
      ) : file.preview_kind === "markdown" && viewTab === "preview" ? (
        <div className="ch-file-content-body">
          <div className="ch-file-md-wrap">
            <MarkdownView content={originalText} />
          </div>
        </div>
      ) : (
        <FileCodeViewer code={originalText} language={language} needleLower={needleLower} />
      )}

      <ConfirmDialog
        open={discardTarget !== null}
        title="放弃未保存的修改？"
        confirmLabel="放弃更改"
        danger
        description="当前文件有尚未保存的改动，切换视图将丢失这些未保存内容。"
        onCancel={() => setDiscardTarget(null)}
        onConfirm={() => {
          const next = discardTarget;
          setDiscardTarget(null);
          setDraft(originalText);
          onClearSaveError();
          if (next) setViewTab(next);
        }}
      />
    </div>
  );
}
