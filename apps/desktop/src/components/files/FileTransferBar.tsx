import type { FileTransferProgress } from "../../api";
import { formatBytes } from "../../lib/format";
import { IconCheckCircle, IconClose, IconDownload, IconUpload } from "../Icons";
import {
  computeTransferPercent,
  formatTransferPhaseLabel,
  type UploadSummaryNotice,
} from "./fileWorkbenchHelpers";
import "./files.css";

export interface FileTransferBarProps {
  progress: FileTransferProgress | null;
  uploadNotice: UploadSummaryNotice | null;
  downloadNotice?: string;
  onDismissNotice?: () => void;
}

export function FileTransferBar({
  progress,
  uploadNotice,
  downloadNotice,
  onDismissNotice,
}: FileTransferBarProps) {
  const showActiveProgress = Boolean(
    progress && progress.phase !== "completed" && progress.phase !== "failed",
  );

  if (!showActiveProgress && !uploadNotice && !downloadNotice) {
    return null;
  }

  const percent = progress ? computeTransferPercent(progress) : null;
  const phaseLabel = progress ? formatTransferPhaseLabel(progress) : "";

  return (
    <div className="ch-file-transfer-stack" role="status" aria-live="polite">
      {showActiveProgress && progress && (
        <div className="ch-file-transfer-bar">
          <div className="ch-file-transfer-head">
            <span className="ch-file-transfer-title">
              {progress.direction === "upload" ? <IconUpload size={14} /> : <IconDownload size={14} />}
              <span>{phaseLabel}</span>
              {progress.files_count ? (
                <span className="ch-muted">（共 {progress.files_count} 个文件）</span>
              ) : null}
            </span>
            <span className="ch-file-transfer-stats">
              {percent !== null ? `${percent}% · ` : ""}
              {formatBytes(progress.sent_bytes)}
              {progress.total_bytes > 0 ? ` / ${formatBytes(progress.total_bytes)}` : ""}
            </span>
          </div>
          <div
            className="ch-file-transfer-track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent ?? undefined}
          >
            <div
              className={`ch-file-transfer-fill${percent === null ? " indeterminate" : ""}`}
              style={percent !== null ? { width: `${percent}%` } : undefined}
            />
          </div>
          {progress.current_file && (
            <div className="ch-file-transfer-file" title={progress.current_file}>
              当前文件：{progress.current_file}
            </div>
          )}
        </div>
      )}

      {uploadNotice && (
        <div className="ch-file-transfer-notice">
          <span className="ch-file-transfer-notice-main">
            <IconCheckCircle size={14} />
            <span>
              上传完成：已写入 {uploadNotice.uploadedCount} 个文件
              {uploadNotice.skippedCount > 0 ? `，跳过 ${uploadNotice.skippedCount} 个` : ""}
              （{formatBytes(uploadNotice.totalBytes)}）
              {uploadNotice.commit ? ` · 提交 ${uploadNotice.commit.slice(0, 8)}` : ""}
              {uploadNotice.workspaceRevision != null ? ` · 工作区版本 r${uploadNotice.workspaceRevision}` : ""}
            </span>
          </span>
          {onDismissNotice && (
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-icon"
              aria-label="关闭上传提示"
              onClick={onDismissNotice}
            >
              <IconClose size={14} />
            </button>
          )}
        </div>
      )}

      {downloadNotice && (
        <div className="ch-file-transfer-notice">
          <span className="ch-file-transfer-notice-main">
            <IconCheckCircle size={14} />
            <span>{downloadNotice}</span>
          </span>
          {onDismissNotice && (
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-icon"
              aria-label="关闭下载提示"
              onClick={onDismissNotice}
            >
              <IconClose size={14} />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
