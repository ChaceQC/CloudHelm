import { shortenId } from "../../lib/format";
import type { Task, TaskAgentSummary } from "../../types";
import {
  IconAlert,
  IconArchive,
  IconCheckCircle,
  IconCode,
  IconDownload,
  IconFilePlus,
  IconFolder,
  IconFolderPlus,
  IconUpload,
} from "../Icons";
import { ActionButton } from "../Primitives";

export interface WorkspaceFilesHeaderProps {
  task: Task;
  materializedItems: ReadonlyArray<TaskAgentSummary["work_items"][number]>;
  activeItem: TaskAgentSummary["work_items"][number];
  activeDir: string;
  effectiveRevision: number | null;
  isAgentRunning: boolean;
  canWrite: boolean;
  writeDisabledReason?: string;
  mutating: boolean;
  transferBusy: boolean;
  onSelectWorkItem: (workItemId: string) => void;
  onOpenDiff?: (workItemId?: string) => void;
  onOpenTakeover?: (workItemId?: string) => void;
  onNewFile: () => void;
  onNewFolder: () => void;
  onUploadFiles: () => void;
  onUploadDirectory: () => void;
  onUploadArchive: () => void;
  onDownloadArchive: () => void;
}

export function WorkspaceFilesHeader({
  task,
  materializedItems,
  activeItem,
  activeDir,
  effectiveRevision,
  isAgentRunning,
  canWrite,
  writeDisabledReason,
  mutating,
  transferBusy,
  onSelectWorkItem,
  onOpenDiff,
  onOpenTakeover,
  onNewFile,
  onNewFolder,
  onUploadFiles,
  onUploadDirectory,
  onUploadArchive,
  onDownloadArchive,
}: WorkspaceFilesHeaderProps) {
  const handoffState = activeItem.handoff_state;

  return (
    <>
      {isAgentRunning ? (
        <div className="ch-files-status-strip running" role="status">
          <span className="ch-files-status-main">
            <IconAlert size={14} />
            <span>Agent 正在改代码，暂停或等本轮结束后可直接编辑（当前可随时预览和下载全部文件）</span>
          </span>
          <div className="ch-btn-group">
            {onOpenDiff && (
              <button type="button" className="ch-btn ch-btn-xs" onClick={() => onOpenDiff(activeItem.work_item_id)}>
                <IconCode size={14} />
                <span>查看 Diff</span>
              </button>
            )}
            {onOpenTakeover && (
              <button type="button" className="ch-btn ch-btn-xs" onClick={() => onOpenTakeover(activeItem.work_item_id)}>
                <IconFolder size={14} />
                <span>人工接管</span>
              </button>
            )}
          </div>
        </div>
      ) : canWrite ? (
        <div className="ch-files-status-strip editable" role="status">
          <span className="ch-files-status-main">
            <IconCheckCircle size={14} />
            <span>
              {handoffState === "human_owned"
                ? "工作区由你接管中，可直接编辑或上传文件"
                : "工作区当前空闲，可直接编辑或上传文件"}
            </span>
            {effectiveRevision !== null && <span className="ch-code-tag">r{effectiveRevision}</span>}
          </span>
          <div className="ch-btn-group">
            {onOpenDiff && (
              <button type="button" className="ch-btn ch-btn-xs" onClick={() => onOpenDiff(activeItem.work_item_id)}>
                <IconCode size={14} />
                <span>查看 Diff</span>
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="ch-files-status-strip readonly" role="status">
          <span className="ch-files-status-main">
            <span>{writeDisabledReason ?? "当前工作区仅供只读浏览与下载"}</span>
            {effectiveRevision !== null && <span className="ch-code-tag">r{effectiveRevision}</span>}
          </span>
          <div className="ch-btn-group">
            {onOpenDiff && (
              <button type="button" className="ch-btn ch-btn-xs" onClick={() => onOpenDiff(activeItem.work_item_id)}>
                <IconCode size={14} />
                <span>查看 Diff</span>
              </button>
            )}
          </div>
        </div>
      )}

      <div className="ch-files-toolbar">
        <div className="ch-files-toolbar-left">
          {materializedItems.length > 1 && (
            <select
              className="ch-select ch-input-mono ch-files-repo-select"
              aria-label="切换任务工作区"
              value={activeItem.work_item_id}
              onChange={e => onSelectWorkItem(e.target.value)}
            >
              {materializedItems.map(item => {
                const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                const label = work?.required ? "主工作区" : `子工作项 · ${shortenId(item.work_item_id, 6, 4)}`;
                return (
                  <option key={item.work_item_id} value={item.work_item_id}>
                    {label}
                  </option>
                );
              })}
            </select>
          )}
          <span className="ch-muted" style={{ fontSize: 12 }}>
            {activeDir ? `当前目录：${activeDir}/` : "工作区根目录"}
          </span>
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
            <span>{activeDir ? "下载当前目录 ZIP" : "下载工作区 ZIP"}</span>
          </button>
        </div>
      </div>
    </>
  );
}
