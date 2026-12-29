import { useCallback, useEffect, useRef, useState } from "react";
import {
  codeOf,
  listenFileTransferProgress,
  pickAndUploadFiles,
  type FilePickMode,
  type FileTransferProgress,
} from "../../api";
import type { FileUploadResult, Project } from "../../types";
import type { Hub } from "../../useHub";
import { IconArchive, IconFolder, IconSettings, IconUpload } from "../Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice } from "../Primitives";
import { FileTransferBar } from "./FileTransferBar";
import {
  buildImportUploadRoute,
  explainFileOperationError,
  summarizeUploadResult,
  type UploadSummaryNotice,
} from "./fileWorkbenchHelpers";

export interface EmptyRepoUploadStageProps {
  hub: Hub;
  project: Project;
  onOpenSourceSettings: () => void;
  onRepoCreated: (sourceId?: string | null) => void;
}

export function EmptyRepoUploadStage({
  hub,
  project,
  onOpenSourceSettings,
  onRepoCreated,
}: EmptyRepoUploadStageProps) {
  const [displayName, setDisplayName] = useState("");
  const [branch, setBranch] = useState("main");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [progress, setProgress] = useState<FileTransferProgress | null>(null);
  const [notice, setNotice] = useState<UploadSummaryNotice | null>(null);
  const transferIdRef = useRef<string | null>(null);

  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;
    void listenFileTransferProgress(ev => {
      if (!active) return;
      if (transferIdRef.current && ev.transfer_id !== transferIdRef.current) return;
      setProgress(ev);
      if (ev.phase === "completed" || ev.phase === "failed") {
        transferIdRef.current = null;
      }
    }).then(stop => {
      if (!active) stop();
      else unlisten = stop;
    }).catch(() => {});
    return () => { active = false; unlisten?.(); };
  }, []);

  const handleUpload = useCallback(async (pickMode: Extract<FilePickMode, "directory" | "archive">) => {
    if (busy) return;
    const transferId = `import-upload-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    transferIdRef.current = transferId;
    setBusy(true);
    setError("");
    setNotice(null);
    try {
      const reply = await pickAndUploadFiles<FileUploadResult>({
        generation: hub.generation ?? undefined,
        route: buildImportUploadRoute(project.project_id),
        pickMode,
        extractArchive: pickMode === "archive",
        displayName: displayName.trim() || undefined,
        defaultBranch: branch.trim() || "main",
        expectedProjectRevision: project.revision,
        transferId,
      });
      if (reply.cancelled) {
        transferIdRef.current = null;
        setProgress(null);
        return;
      }
      setNotice(summarizeUploadResult(reply.body));
      onRepoCreated(reply.body?.source_id);
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      transferIdRef.current = null;
      setBusy(false);
    }
  }, [busy, hub.generation, project.project_id, project.revision, displayName, branch, onRepoCreated]);

  const canCreate = hub.can("project.manage");
  const disabledReason = hub.whyCannot("project.manage");
  const friendlyErr = error ? explainFileOperationError(error) : null;

  return (
    <div className="ch-files-page">
      <FileTransferBar
        progress={progress}
        uploadNotice={notice}
        onDismissNotice={() => setNotice(null)}
      />
      <div className="ch-single-pane">
        <EmptyState
          icon={<IconFolder size={20} />}
          title="当前项目还没有代码仓库"
          description="可以直接上传本机代码文件夹或 ZIP 压缩包创建托管仓库，也可以去设置页导入远端 Git 仓库。"
          action={
            <div className="ch-stack-sm" style={{ width: "min(480px, 100%)", textAlign: "left" }}>
              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">仓库名称（可选）</span>
                  <input
                    className="ch-input"
                    maxLength={120}
                    disabled={busy}
                    value={displayName}
                    onChange={e => setDisplayName(e.target.value)}
                    placeholder="例如 order-service"
                  />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">默认分支</span>
                  <input
                    className="ch-input ch-input-mono"
                    maxLength={120}
                    disabled={busy}
                    value={branch}
                    onChange={e => setBranch(e.target.value)}
                    placeholder="main"
                  />
                </label>
              </div>
              {error && (
                friendlyErr
                  ? <Callout tone="danger">{friendlyErr}</Callout>
                  : <ErrorNotice code={error} prefix="上传创建仓库失败" />
              )}
              <div className="ch-files-empty-actions">
                <ActionButton
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={!canCreate || busy}
                  disabledReason={disabledReason}
                  onClick={() => { void handleUpload("directory"); }}
                >
                  <IconUpload size={14} />
                  <span>{busy ? "正在上传…" : "上传本地文件夹创建仓库"}</span>
                </ActionButton>
                <ActionButton
                  type="button"
                  size="sm"
                  disabled={!canCreate || busy}
                  disabledReason={disabledReason}
                  onClick={() => { void handleUpload("archive"); }}
                >
                  <IconArchive size={14} />
                  <span>上传 ZIP 压缩包创建仓库</span>
                </ActionButton>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-ghost"
                  onClick={onOpenSourceSettings}
                >
                  <IconSettings size={14} />
                  <span>去导入 Git 仓库</span>
                </button>
              </div>
            </div>
          }
        />
      </div>
    </div>
  );
}
