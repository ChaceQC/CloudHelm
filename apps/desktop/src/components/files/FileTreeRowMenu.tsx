import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import type { FileTreeEntry } from "../../types";
import {
  IconDownload,
  IconEdit,
  IconFilePlus,
  IconFolderPlus,
  IconTrash,
} from "../Icons";

export interface FileTreeRowMenuProps {
  entry: FileTreeEntry;
  left: number;
  top: number;
  canWrite: boolean;
  writeDisabledReason?: string;
  onClose: () => void;
  onNewFile: (parentDir: string) => void;
  onNewFolder: (parentDir: string) => void;
  onRename: (entry: FileTreeEntry) => void;
  onDelete: (entry: FileTreeEntry) => void;
  onDownload: (entry: FileTreeEntry) => void;
}

export function FileTreeRowMenu({
  entry,
  left,
  top,
  canWrite,
  writeDisabledReason,
  onClose,
  onNewFile,
  onNewFolder,
  onRename,
  onDelete,
  onDownload,
}: FileTreeRowMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onPointer = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    const onScroll = () => onClose();
    window.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [onClose]);

  if (typeof document === "undefined") return null;

  const isDir = entry.kind === "directory";
  const isDeleted = entry.change_status === "deleted";
  const writeBlocked = !canWrite || entry.is_sensitive;
  const blockedTitle = entry.is_sensitive ? "敏感路径不允许在线修改" : writeDisabledReason;

  return createPortal(
    <div
      ref={menuRef}
      className="ch-ws-context-menu"
      role="menu"
      aria-label={`操作菜单：${entry.path}`}
      style={{ left, top }}
    >
      {isDir && (
        <>
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={!canWrite}
            title={!canWrite ? writeDisabledReason : undefined}
            onClick={() => { onClose(); onNewFile(entry.path); }}
          >
            <IconFilePlus size={14} />
            <span>新建文件</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={!canWrite}
            title={!canWrite ? writeDisabledReason : undefined}
            onClick={() => { onClose(); onNewFolder(entry.path); }}
          >
            <IconFolderPlus size={14} />
            <span>新建文件夹</span>
          </button>
          <div className="ch-menu-sep" />
        </>
      )}

      {isDeleted ? (
        <div className="ch-file-tree-hint">该文件已在工作区中删除</div>
      ) : (
        <>
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={writeBlocked}
            title={writeBlocked ? blockedTitle : undefined}
            onClick={() => { onClose(); onRename(entry); }}
          >
            <IconEdit size={14} />
            <span>重命名</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item danger"
            disabled={writeBlocked}
            title={writeBlocked ? blockedTitle : undefined}
            onClick={() => { onClose(); onDelete(entry); }}
          >
            <IconTrash size={14} />
            <span>删除</span>
          </button>
          <div className="ch-menu-sep" />
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={!isDir && entry.is_sensitive}
            title={!isDir && entry.is_sensitive ? "敏感文件禁止下载" : undefined}
            onClick={() => { onClose(); onDownload(entry); }}
          >
            <IconDownload size={14} />
            <span>{isDir ? "下载目录 ZIP" : "下载文件"}</span>
          </button>
        </>
      )}
    </div>,
    document.body,
  );
}
