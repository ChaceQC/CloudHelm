import { useMemo, useState, type MouseEvent as ReactMouseEvent } from "react";
import type { FileTreeEntry } from "../../types";
import {
  IconChevronRight,
  IconClose,
  IconFile,
  IconFileCode,
  IconFolder,
  IconFolderOpen,
  IconImage,
  IconLock,
  IconMore,
  IconRefresh,
  IconSearch,
} from "../Icons";
import { ErrorNotice } from "../Primitives";
import { FileTreeRowMenu } from "./FileTreeRowMenu";
import type { FileWorkbenchMode } from "./fileWorkbenchHelpers";

export interface FileTreeSidebarProps {
  mode: FileWorkbenchMode;
  rootEntries: readonly FileTreeEntry[];
  childrenCache: Readonly<Record<string, readonly FileTreeEntry[]>>;
  expandedDirs: ReadonlySet<string>;
  loadingDirs: ReadonlySet<string>;
  dirErrors: Readonly<Record<string, string>>;
  rootLoading: boolean;
  rootError: string;
  rootTruncated?: boolean;
  selectedPath: string;
  activeDir: string;
  canWrite: boolean;
  writeDisabledReason?: string;
  showChangedOnly: boolean;
  onToggleChangedOnly?: (next: boolean) => void;
  onToggleDir: (dirPath: string) => void;
  onSelectFile: (entry: FileTreeEntry) => void;
  onSelectDir: (dirPath: string) => void;
  onRefresh: () => void;
  onNewFile: (parentDir: string) => void;
  onNewFolder: (parentDir: string) => void;
  onRename: (entry: FileTreeEntry) => void;
  onDelete: (entry: FileTreeEntry) => void;
  onDownload: (entry: FileTreeEntry) => void;
}

interface RowMenuState {
  entry: FileTreeEntry;
  left: number;
  top: number;
}

const IMAGE_EXT_RE = /\.(png|jpe?g|gif|webp|ico|bmp|avif|svg)$/i;
const CODE_EXT_RE = /\.(ts|tsx|js|jsx|mjs|cjs|py|rs|go|java|json|ya?ml|toml|css|scss|html|sql|sh|md|mdx)$/i;

function isChangedEntry(entry: FileTreeEntry): boolean {
  return entry.change_status === "added"
    || entry.change_status === "modified"
    || entry.change_status === "deleted";
}

function changeBadgeText(status: FileTreeEntry["change_status"]): { letter: string; title: string; tone: string } | null {
  if (status === "added") return { letter: "A", title: "新增文件", tone: "added" };
  if (status === "modified") return { letter: "M", title: "已修改", tone: "modified" };
  if (status === "deleted") return { letter: "D", title: "已删除", tone: "deleted" };
  return null;
}

function renderEntryIcon(entry: FileTreeEntry, expanded: boolean) {
  if (entry.is_sensitive) {
    return (
      <span className="ch-file-tree-icon sensitive" title="敏感文件，不可在线预览或打包下载">
        <IconLock size={14} />
      </span>
    );
  }
  if (entry.kind === "directory") {
    return (
      <span className="ch-file-tree-icon dir">
        {expanded ? <IconFolderOpen size={14} /> : <IconFolder size={14} />}
      </span>
    );
  }
  if (IMAGE_EXT_RE.test(entry.name)) {
    return <span className="ch-file-tree-icon"><IconImage size={14} /></span>;
  }
  if (CODE_EXT_RE.test(entry.name)) {
    return <span className="ch-file-tree-icon"><IconFileCode size={14} /></span>;
  }
  return <span className="ch-file-tree-icon"><IconFile size={14} /></span>;
}

export function FileTreeSidebar({
  mode,
  rootEntries,
  childrenCache,
  expandedDirs,
  loadingDirs,
  dirErrors,
  rootLoading,
  rootError,
  rootTruncated = false,
  selectedPath,
  activeDir,
  canWrite,
  writeDisabledReason,
  showChangedOnly,
  onToggleChangedOnly,
  onToggleDir,
  onSelectFile,
  onSelectDir,
  onRefresh,
  onNewFile,
  onNewFolder,
  onRename,
  onDelete,
  onDownload,
}: FileTreeSidebarProps) {
  const [filterText, setFilterText] = useState("");
  const [menu, setMenu] = useState<RowMenuState | null>(null);
  const query = filterText.trim().toLowerCase();

  const matchesFilter = useMemo(() => {
    const memoMap = new Map<string, boolean>();
    const check = (entry: FileTreeEntry): boolean => {
      const key = `${entry.path}\0${entry.kind}\0${entry.change_status ?? ""}`;
      const cached = memoMap.get(key);
      if (cached !== undefined) return cached;

      const nameMatches = !query
        || entry.name.toLowerCase().includes(query)
        || entry.path.toLowerCase().includes(query);

      let result = false;
      if (entry.kind === "directory") {
        const loadedChildren = childrenCache[entry.path];
        const anyChildMatches = loadedChildren ? loadedChildren.some(check) : false;
        if (showChangedOnly && mode === "workspace") {
          result = loadedChildren
            ? (nameMatches && isChangedEntry(entry)) || anyChildMatches
            : nameMatches;
        } else {
          result = nameMatches || anyChildMatches;
        }
      } else {
        const changedOk = !(showChangedOnly && mode === "workspace") || isChangedEntry(entry);
        result = nameMatches && changedOk;
      }

      memoMap.set(key, result);
      return result;
    };
    return check;
  }, [query, showChangedOnly, mode, childrenCache]);

  const openMenuAt = (entry: FileTreeEntry, clientX: number, clientY: number) => {
    const menuWidth = 176;
    const menuHeight = entry.kind === "directory" ? 216 : 156;
    const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    setMenu({
      entry,
      left: Math.min(Math.max(8, clientX), Math.max(8, vw - menuWidth - 8)),
      top: Math.min(Math.max(8, clientY), Math.max(8, vh - menuHeight - 8)),
    });
  };

  const handleRowContextMenu = (e: ReactMouseEvent<HTMLElement>, entry: FileTreeEntry) => {
    e.preventDefault();
    openMenuAt(entry, e.clientX, e.clientY);
  };

  const handleMoreClick = (e: ReactMouseEvent<HTMLButtonElement>, entry: FileTreeEntry) => {
    e.stopPropagation();
    if (menu?.entry.path === entry.path) {
      setMenu(null);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    openMenuAt(entry, rect.right - 168, rect.bottom + 4);
  };

  const renderNodes = (entries: readonly FileTreeEntry[], depth: number) => {
    const filtered = entries.filter(matchesFilter);
    if (filtered.length === 0) return null;

    return filtered.map(entry => {
      const isDir = entry.kind === "directory";
      const isExpanded = isDir && (expandedDirs.has(entry.path) || (Boolean(query) && Boolean(childrenCache[entry.path])));
      const isSelected = selectedPath === entry.path || (isDir && !selectedPath && activeDir === entry.path);
      const isDeleted = entry.change_status === "deleted";
      const badge = mode === "workspace" ? changeBadgeText(entry.change_status) : null;
      const isMenuOpen = menu?.entry.path === entry.path;
      const children = isDir ? childrenCache[entry.path] : undefined;
      const isLoadingDir = isDir && loadingDirs.has(entry.path);
      const dirErr = isDir ? dirErrors[entry.path] : "";

      return (
        <div key={entry.path} role="treeitem" aria-expanded={isDir ? isExpanded : undefined} aria-selected={isSelected}>
          <div
            className={`ch-file-tree-row-wrap${isSelected ? " selected" : ""}${isMenuOpen ? " menu-open" : ""}`}
            onContextMenu={e => handleRowContextMenu(e, entry)}
          >
            <button
              type="button"
              className={`ch-file-tree-row${isDeleted ? " is-deleted" : ""}${entry.is_sensitive ? " is-sensitive" : ""}`}
              style={{ paddingLeft: 8 + depth * 14 }}
              title={entry.is_sensitive ? `${entry.path}（敏感文件，受保护）` : entry.path}
              onClick={() => {
                if (isDir) {
                  onSelectDir(entry.path);
                  onToggleDir(entry.path);
                } else if (!isDeleted) {
                  onSelectFile(entry);
                }
              }}
            >
              <span
                className={`ch-file-tree-chevron${isExpanded ? " open" : ""}`}
                aria-hidden="true"
                style={{ visibility: isDir ? "visible" : "hidden" }}
              >
                <IconChevronRight size={14} />
              </span>
              {renderEntryIcon(entry, isExpanded)}
              <span className="ch-file-tree-name">{entry.name}</span>
              {badge && (
                <span className={`ch-file-change-badge ${badge.tone}`} title={badge.title}>
                  {badge.letter}
                </span>
              )}
            </button>

            <button
              type="button"
              className="ch-file-tree-more"
              aria-label={`更多操作：${entry.path}`}
              title="文件操作"
              onClick={e => handleMoreClick(e, entry)}
            >
              <IconMore size={14} />
            </button>
          </div>

          {isDir && isExpanded && (
            <div role="group">
              {isLoadingDir && !children && (
                <div className="ch-file-tree-hint" style={{ paddingLeft: 26 + depth * 14 }}>
                  正在加载目录…
                </div>
              )}
              {dirErr && (
                <div className="ch-file-tree-error" style={{ paddingLeft: 26 + depth * 14 }}>
                  加载失败：{dirErr}
                </div>
              )}
              {children && children.length === 0 && !isLoadingDir && (
                <div className="ch-file-tree-hint" style={{ paddingLeft: 26 + depth * 14 }}>
                  空目录
                </div>
              )}
              {children && renderNodes(children, depth + 1)}
            </div>
          )}
        </div>
      );
    });
  };

  const renderedTree = renderNodes(rootEntries, 0);

  return (
    <div className="ch-file-tree-pane" style={{ width: "100%" }}>
      <div className="ch-file-tree-header">
        <div className="ch-file-tree-filter-row">
          <div className="ch-file-tree-search-wrap">
            <span className="ch-file-tree-search-icon" aria-hidden="true">
              <IconSearch size={14} />
            </span>
            <input
              type="text"
              className="ch-file-tree-search"
              aria-label="筛选文件名"
              value={filterText}
              onChange={e => setFilterText(e.target.value)}
              placeholder="按文件名快速筛选…"
            />
            {filterText && (
              <button
                type="button"
                className="ch-file-tree-search-clear"
                aria-label="清除文件筛选"
                onClick={() => setFilterText("")}
              >
                <IconClose size={14} />
              </button>
            )}
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="刷新目录树"
            title="刷新目录树"
            disabled={rootLoading}
            onClick={onRefresh}
          >
            <IconRefresh size={14} />
          </button>
        </div>

        {mode === "workspace" && onToggleChangedOnly && (
          <div className="ch-file-tree-toggle-row">
            <label className="ch-check" style={{ gap: 6, fontSize: 12 }}>
              <input
                type="checkbox"
                checked={showChangedOnly}
                onChange={e => onToggleChangedOnly(e.target.checked)}
              />
              <span>仅看改动文件</span>
            </label>
          </div>
        )}
      </div>

      <div className="ch-file-tree-scroll" role="tree" aria-label="文件目录树">
        {rootError ? (
          <div style={{ padding: 8 }}>
            <ErrorNotice
              code={rootError}
              prefix="读取目录失败"
              action={<button type="button" className="ch-btn ch-btn-xs" onClick={onRefresh}>重试</button>}
            />
          </div>
        ) : rootLoading && rootEntries.length === 0 ? (
          <div className="ch-file-tree-hint">正在加载目录结构…</div>
        ) : rootEntries.length === 0 ? (
          <div className="ch-file-tree-hint">当前目录暂无文件</div>
        ) : !renderedTree || (Array.isArray(renderedTree) && renderedTree.length === 0) ? (
          <div className="ch-file-tree-hint">
            {query ? "没有匹配的已加载文件" : "当前目录没有改动文件"}
          </div>
        ) : (
          renderedTree
        )}
        {rootTruncated && (
          <div className="ch-file-tree-hint">目录项较多，已按上限截断显示。</div>
        )}
      </div>

      {menu && (
        <FileTreeRowMenu
          entry={menu.entry}
          left={menu.left}
          top={menu.top}
          canWrite={canWrite}
          writeDisabledReason={writeDisabledReason}
          onClose={() => setMenu(null)}
          onNewFile={onNewFile}
          onNewFolder={onNewFolder}
          onRename={onRename}
          onDelete={onDelete}
          onDownload={onDownload}
        />
      )}
    </div>
  );
}
