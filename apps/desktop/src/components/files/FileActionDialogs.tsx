import { useEffect, useState, type FormEvent } from "react";
import type { FileTreeEntry } from "../../types";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconArchive, IconEdit, IconFilePlus, IconFolderPlus } from "../Icons";
import { ModalShell } from "../ModalShell";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import {
  cleanRelativePath,
  explainFileOperationError,
  joinRelativePath,
  type FileWorkbenchMode,
} from "./fileWorkbenchHelpers";

export type FileDialogState =
  | { kind: "create_file"; parentDir: string }
  | { kind: "create_folder"; parentDir: string }
  | { kind: "rename"; entry: FileTreeEntry }
  | { kind: "delete"; entry: FileTreeEntry }
  | { kind: "upload_archive"; targetDir: string }
  | null;

export interface FileActionDialogsProps {
  mode: FileWorkbenchMode;
  dialog: FileDialogState;
  busy: boolean;
  error: string;
  onClose: () => void;
  onCreateFile: (path: string, initialContent: string, commitMessage?: string) => Promise<boolean>;
  onCreateFolder: (path: string, commitMessage?: string) => Promise<boolean>;
  onRename: (oldPath: string, newPath: string, commitMessage?: string) => Promise<boolean>;
  onDelete: (path: string, commitMessage?: string) => Promise<boolean>;
  onUploadArchive: (targetDir: string, extractArchive: boolean, commitMessage?: string) => Promise<boolean>;
}

export function FileActionDialogs({
  mode,
  dialog,
  busy,
  error,
  onClose,
  onCreateFile,
  onCreateFolder,
  onRename,
  onDelete,
  onUploadArchive,
}: FileActionDialogsProps) {
  const [nameInput, setNameInput] = useState("");
  const [contentInput, setContentInput] = useState("");
  const [commitMessage, setCommitMessage] = useState("");
  const [extractArchive, setExtractArchive] = useState(true);
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    setLocalError("");
    setCommitMessage("");
    setContentInput("");
    setExtractArchive(true);
    if (!dialog) {
      setNameInput("");
      return;
    }
    if (dialog.kind === "rename") {
      setNameInput(dialog.entry.path);
    } else if (dialog.kind === "create_file" || dialog.kind === "create_folder") {
      setNameInput("");
    }
  }, [dialog]);

  if (!dialog) return null;

  const friendlyServerError = error ? explainFileOperationError(error) : null;
  const renderError = () => {
    if (localError) return <Callout tone="danger">{localError}</Callout>;
    if (!error) return null;
    if (friendlyServerError) return <Callout tone="danger">{friendlyServerError}</Callout>;
    return <ErrorNotice code={error} prefix="操作失败" />;
  };

  if (dialog.kind === "delete") {
    const isDir = dialog.entry.kind === "directory";
    return (
      <ConfirmDialog
        open
        title={isDir ? "确认删除此文件夹？" : "确认删除此文件？"}
        confirmLabel="确认删除"
        danger
        busy={busy}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted" style={{ margin: 0 }}>
              即将删除 <span className="ch-code-inline">{dialog.entry.path}</span>
              {isDir ? " 及其下全部文件" : ""}。
              {mode === "repository" ? "删除操作会生成一条新的提交记录。" : "删除后无法撤销，请确认后再继续。"}
            </p>
            {mode === "repository" && (
              <label className="ch-field">
                <span className="ch-field-label">提交说明（可选）</span>
                <input
                  className="ch-input"
                  maxLength={500}
                  disabled={busy}
                  value={commitMessage}
                  onChange={e => setCommitMessage(e.target.value)}
                  placeholder={`Delete ${dialog.entry.path}`}
                />
              </label>
            )}
            {renderError()}
          </div>
        }
        onCancel={onClose}
        onConfirm={() => {
          void onDelete(
            dialog.entry.path,
            mode === "repository" ? commitMessage.trim() || undefined : undefined,
          ).then(ok => { if (ok) onClose(); });
        }}
      />
    );
  }

  if (dialog.kind === "upload_archive") {
    const handleSubmit = (e: FormEvent) => {
      e.preventDefault();
      void onUploadArchive(
        dialog.targetDir,
        extractArchive,
        mode === "repository" ? commitMessage.trim() || undefined : undefined,
      ).then(ok => { if (ok) onClose(); });
    };
    return (
      <ModalShell
        open
        asForm
        size="sm"
        busy={busy}
        onClose={onClose}
        onSubmit={handleSubmit}
        title={<><IconArchive size={16} /><span>上传压缩包</span></>}
        footer={
          <>
            <button type="button" className="ch-btn" disabled={busy} onClick={onClose}>取消</button>
            <ActionButton type="submit" variant="primary" disabled={busy}>
              {busy ? "正在上传…" : "选择压缩包并上传"}
            </ActionButton>
          </>
        }
      >
        <div className="ch-form-stack">
          <div className="ch-muted" style={{ fontSize: 13 }}>
            目标目录：<span className="ch-code-inline">{dialog.targetDir || "/（根目录）"}</span>
          </div>
          <label className="ch-check">
            <input
              type="checkbox"
              checked={extractArchive}
              disabled={busy}
              onChange={e => setExtractArchive(e.target.checked)}
            />
            <span>直接解压到当前目录（取消勾选则保留为原压缩包文件）</span>
          </label>
          {mode === "repository" && (
            <label className="ch-field">
              <span className="ch-field-label">提交说明（可选）</span>
              <input
                className="ch-input"
                maxLength={500}
                disabled={busy}
                value={commitMessage}
                onChange={e => setCommitMessage(e.target.value)}
                placeholder="留空由服务端自动生成提交说明"
              />
            </label>
          )}
          {renderError()}
        </div>
      </ModalShell>
    );
  }

  const isCreateFile = dialog.kind === "create_file";
  const isCreateFolder = dialog.kind === "create_folder";
  const isRename = dialog.kind === "rename";

  const handleFormSubmit = (e: FormEvent) => {
    e.preventDefault();
    const cleaned = cleanRelativePath(nameInput);
    if (!cleaned) {
      setLocalError(isCreateFolder ? "请输入文件夹名称或路径" : "请输入有效的文件路径");
      return;
    }
    if (cleaned.split("/").some(seg => seg === "." || seg === "..")) {
      setLocalError("路径中不能包含 . 或 ..");
      return;
    }
    setLocalError("");
    const msg = mode === "repository" ? commitMessage.trim() || undefined : undefined;

    if (isCreateFile) {
      const targetPath = joinRelativePath(dialog.parentDir, cleaned);
      void onCreateFile(targetPath, contentInput, msg).then(ok => { if (ok) onClose(); });
    } else if (isCreateFolder) {
      const targetPath = joinRelativePath(dialog.parentDir, cleaned);
      void onCreateFolder(targetPath, msg).then(ok => { if (ok) onClose(); });
    } else if (isRename) {
      if (cleaned === dialog.entry.path) {
        setLocalError("新路径与原路径相同");
        return;
      }
      void onRename(dialog.entry.path, cleaned, msg).then(ok => { if (ok) onClose(); });
    }
  };

  return (
    <ModalShell
      open
      asForm
      size="sm"
      busy={busy}
      onClose={onClose}
      onSubmit={handleFormSubmit}
      title={
        isCreateFile ? (
          <><IconFilePlus size={16} /><span>新建文件</span></>
        ) : isCreateFolder ? (
          <><IconFolderPlus size={16} /><span>新建文件夹</span></>
        ) : (
          <><IconEdit size={16} /><span>重命名 / 移动</span></>
        )
      }
      footer={
        <>
          <button type="button" className="ch-btn" disabled={busy} onClick={onClose}>取消</button>
          <ActionButton type="submit" variant="primary" disabled={busy}>
            {busy ? "提交中…" : isRename ? "确认重命名" : "确认创建"}
          </ActionButton>
        </>
      }
    >
      <div className="ch-form-stack">
        {(isCreateFile || isCreateFolder) && dialog.parentDir && (
          <div className="ch-muted" style={{ fontSize: 12 }}>
            所在目录：<span className="ch-code-inline">{dialog.parentDir}/</span>
          </div>
        )}
        {isRename && (
          <div className="ch-muted" style={{ fontSize: 12 }}>
            当前路径：<span className="ch-code-inline">{dialog.entry.path}</span>
          </div>
        )}

        <label className="ch-field">
          <span className="ch-field-label">
            {isCreateFile ? "文件名或相对路径" : isCreateFolder ? "文件夹名称或相对路径" : "新路径"}
          </span>
          <input
            className="ch-input ch-input-mono"
            required
            disabled={busy}
            value={nameInput}
            onChange={e => { setNameInput(e.target.value); setLocalError(""); }}
            placeholder={
              isCreateFile
                ? "例如 src/utils.ts 或 README.md"
                : isCreateFolder
                  ? "例如 docs/guide"
                  : "输入新的完整相对路径"
            }
          />
        </label>

        {isCreateFile && (
          <label className="ch-field">
            <span className="ch-field-label">初始内容（可选）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={5}
              disabled={busy}
              value={contentInput}
              onChange={e => setContentInput(e.target.value)}
              placeholder="留空将创建空白文件"
            />
          </label>
        )}

        {mode === "repository" && (
          <label className="ch-field">
            <span className="ch-field-label">提交说明（可选）</span>
            <input
              className="ch-input"
              maxLength={500}
              disabled={busy}
              value={commitMessage}
              onChange={e => setCommitMessage(e.target.value)}
              placeholder="留空由服务端自动生成提交说明"
            />
          </label>
        )}

        {renderError()}
      </div>
    </ModalShell>
  );
}
