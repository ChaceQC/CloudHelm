import { useState } from "react";
import type { RepositoryView } from "../../types";
import {
  IconArchive,
  IconDownload,
  IconFilePlus,
  IconFolder,
  IconFolderPlus,
  IconGitBranch,
  IconRefresh,
  IconUpload,
} from "../Icons";
import { ActionButton, IdChip } from "../Primitives";
import { repoDisplayName, shortBranchLabel } from "./fileWorkbenchHelpers";

export interface ProjectFilesToolbarProps {
  repos: readonly RepositoryView[];
  activeRepo: RepositoryView | null;
  activeSourceId: string;
  effectiveRef: string;
  branchOptions: readonly string[];
  resolvedCommit: string | null;
  activeDir: string;
  canWrite: boolean;
  writeDisabledReason?: string;
  mutating: boolean;
  transferBusy: boolean;
  rootLoading: boolean;
  onSelectRepo: (sourceId: string) => void;
  onSelectRef: (nextRef: string) => void;
  onNewFile: () => void;
  onNewFolder: () => void;
  onUploadFiles: () => void;
  onUploadDirectory: () => void;
  onUploadArchive: () => void;
  onDownloadArchive: () => void;
  onRefresh: () => void;
}

export function ProjectFilesToolbar({
  repos,
  activeRepo,
  activeSourceId,
  effectiveRef,
  branchOptions,
  resolvedCommit,
  activeDir,
  canWrite,
  writeDisabledReason,
  mutating,
  transferBusy,
  rootLoading,
  onSelectRepo,
  onSelectRef,
  onNewFile,
  onNewFolder,
  onUploadFiles,
  onUploadDirectory,
  onUploadArchive,
  onDownloadArchive,
  onRefresh,
}: ProjectFilesToolbarProps) {
  const [customRefMode, setCustomRefMode] = useState(false);
  const [customRefDraft, setCustomRefDraft] = useState("");

  return (
    <div className="ch-files-toolbar">
      <div className="ch-files-toolbar-left">
        {repos.length > 1 ? (
          <select
            className="ch-select ch-input-mono ch-files-repo-select"
            aria-label="切换代码仓库"
            value={activeSourceId}
            onChange={e => onSelectRepo(e.target.value)}
          >
            {repos.map(repo => (
              <option key={repo.repository_id} value={repo.repository_id}>
                {repoDisplayName(repo)}
              </option>
            ))}
          </select>
        ) : (
          <span className="ch-inline-row ch-gap-xs" style={{ fontSize: 13, fontWeight: 600 }}>
            <IconFolder size={14} />
            <span>{activeRepo ? repoDisplayName(activeRepo) : "代码仓库"}</span>
          </span>
        )}

        <span className="ch-inline-row ch-gap-xs">
          <IconGitBranch size={14} />
          {!customRefMode ? (
            <select
              className="ch-select ch-input-mono ch-files-ref-select"
              aria-label="切换分支或引用"
              value={effectiveRef}
              onChange={e => {
                const val = e.target.value;
                if (val === "__custom__") {
                  setCustomRefDraft(shortBranchLabel(effectiveRef));
                  setCustomRefMode(true);
                } else {
                  onSelectRef(val);
                }
              }}
            >
              {branchOptions.map(refOpt => (
                <option key={refOpt} value={refOpt}>
                  {shortBranchLabel(refOpt)}
                </option>
              ))}
              <option value="__custom__">输入其他分支或提交…</option>
            </select>
          ) : (
            <form
              className="ch-inline-row ch-gap-xs"
              onSubmit={e => {
                e.preventDefault();
                const next = customRefDraft.trim();
                if (next) onSelectRef(next);
                setCustomRefMode(false);
              }}
            >
              <input
                className="ch-input ch-input-mono ch-files-ref-input"
                aria-label="输入分支名或提交 SHA"
                value={customRefDraft}
                onChange={e => setCustomRefDraft(e.target.value)}
                placeholder="分支名或提交 SHA"
                autoFocus
              />
              <button type="submit" className="ch-btn ch-btn-xs ch-btn-primary">切换</button>
              <button type="button" className="ch-btn ch-btn-xs" onClick={() => setCustomRefMode(false)}>取消</button>
            </form>
          )}
        </span>

        {resolvedCommit && <IdChip value={resolvedCommit} label="提交" />}
        {activeDir && (
          <span className="ch-code-tag" title={`当前操作目录：${activeDir}`}>
            目录：{activeDir}/
          </span>
        )}
      </div>

      <div className="ch-files-toolbar-right">
        <ActionButton
          type="button"
          size="sm"
          disabled={!canWrite || mutating || transferBusy}
          disabledReason={writeDisabledReason}
          onClick={onNewFile}
        >
          <IconFilePlus size={14} />
          <span>新建文件</span>
        </ActionButton>
        <ActionButton
          type="button"
          size="sm"
          disabled={!canWrite || mutating || transferBusy}
          disabledReason={writeDisabledReason}
          onClick={onNewFolder}
        >
          <IconFolderPlus size={14} />
          <span>新建文件夹</span>
        </ActionButton>
        <ActionButton
          type="button"
          size="sm"
          disabled={!canWrite || transferBusy}
          disabledReason={writeDisabledReason}
          onClick={onUploadFiles}
        >
          <IconUpload size={14} />
          <span>上传文件</span>
        </ActionButton>
        <ActionButton
          type="button"
          size="sm"
          disabled={!canWrite || transferBusy}
          disabledReason={writeDisabledReason}
          onClick={onUploadDirectory}
        >
          <IconFolder size={14} />
          <span>上传文件夹</span>
        </ActionButton>
        <ActionButton
          type="button"
          size="sm"
          disabled={!canWrite || transferBusy}
          disabledReason={writeDisabledReason}
          onClick={onUploadArchive}
        >
          <IconArchive size={14} />
          <span>上传压缩包</span>
        </ActionButton>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={transferBusy}
          onClick={onDownloadArchive}
        >
          <IconDownload size={14} />
          <span>{activeDir ? "下载当前目录 ZIP" : "下载全仓 ZIP"}</span>
        </button>
        <button
          type="button"
          className="ch-btn ch-btn-sm ch-btn-ghost"
          aria-label="刷新仓库与目录"
          disabled={rootLoading}
          onClick={onRefresh}
        >
          <IconRefresh size={14} />
        </button>
      </div>
    </div>
  );
}
