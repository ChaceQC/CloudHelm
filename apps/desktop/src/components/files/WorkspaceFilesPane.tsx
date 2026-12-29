import { useEffect, useMemo, useRef, useState } from "react";
import { shortenId } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  AgentSessionState,
  FileTreeEntry,
  Task,
  TaskAgentSummary,
  WorkspaceView,
} from "../../types";
import type { Hub } from "../../useHub";
import { isSessionActiveState } from "../agent-conversation";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconFolder } from "../Icons";
import { Callout, EmptyState, ErrorNotice } from "../Primitives";
import { ResizablePane } from "../ResizablePane";
import { FileActionDialogs, type FileDialogState } from "./FileActionDialogs";
import { FilePreviewAndEditor } from "./FilePreviewAndEditor";
import { FileTransferBar } from "./FileTransferBar";
import { FileTreeSidebar } from "./FileTreeSidebar";
import { WorkspaceFilesHeader } from "./WorkspaceFilesHeader";
import {
  buildWorkspaceArchiveRoute,
  buildWorkspaceFileRoute,
  buildWorkspaceQuickEditRoute,
  buildWorkspaceRawRoute,
  buildWorkspaceTreeRoute,
  buildWorkspaceUploadRoute,
  explainFileOperationError,
} from "./fileWorkbenchHelpers";
import { useFileWorkbench } from "./useFileWorkbench";
import "./files.css";

export interface WorkspaceFilesPaneProps {
  hub: Hub;
  nav: AppNavigation;
  task: Task;
  agent: TaskAgentSummary | null;
  workspaceItems: ReadonlyArray<TaskAgentSummary["work_items"][number]>;
  primarySessionState?: AgentSessionState | null;
  onOpenDiff?: (workItemId?: string) => void;
  onOpenTakeover?: (workItemId?: string) => void;
  onRefreshSummary?: () => void;
}

function hasActiveAgentRun(
  agent: TaskAgentSummary | null,
  primarySessionState?: AgentSessionState | null,
): boolean {
  if (primarySessionState && isSessionActiveState(primarySessionState)) return true;
  if (!agent) return false;
  for (const session of agent.sessions ?? []) {
    if (isSessionActiveState(session.state)) return true;
    for (const run of session.runs ?? []) {
      if (run.state === "running" || run.state === "queued") return true;
    }
  }
  return false;
}

export function WorkspaceFilesPane({
  hub,
  nav,
  task,
  agent,
  workspaceItems,
  primarySessionState,
  onOpenDiff,
  onOpenTakeover,
  onRefreshSummary,
}: WorkspaceFilesPaneProps) {
  const [selectedWorkItemId, setSelectedWorkItemId] = useState("");
  const [showChangedOnly, setShowChangedOnly] = useState(false);
  const [revisionOverride, setRevisionOverride] = useState<number | null>(null);
  const [serverAgentRunning, setServerAgentRunning] = useState(false);
  const [dialog, setDialog] = useState<FileDialogState>(null);
  const [editorDirty, setEditorDirty] = useState(false);
  const [pendingSwitchEntry, setPendingSwitchEntry] = useState<FileTreeEntry | null>(null);

  const materializedItems = useMemo(
    () => workspaceItems.filter(item => Boolean(item.workspace_id && item.materialization_operation_id)),
    [workspaceItems],
  );

  const activeItem = useMemo(() => {
    const pool = materializedItems.length > 0 ? materializedItems : workspaceItems;
    if (pool.length === 0) return null;
    return pool.find(item => item.work_item_id === selectedWorkItemId) ?? pool[0];
  }, [materializedItems, workspaceItems, selectedWorkItemId]);

  const workspaceId = activeItem?.workspace_id ?? "";
  const isMaterialized = Boolean(workspaceId && activeItem?.materialization_operation_id);
  const canRead = hub.availableActions.includes("resource.read");
  const canQueryOps = hub.availableActions.includes("operation.query");

  const workspaceQuery = useScopedQuery<WorkspaceView>({
    hub,
    route: workspaceId ? `/api/workspaces/${encodeURIComponent(workspaceId)}` : undefined,
    enabled: Boolean(isMaterialized && canRead && canQueryOps),
    resetKey: `${hub.generation ?? ""}\0ws-files-meta\0${workspaceId}`,
    deps: [hub.domainRevs.tasks, task.version],
  });

  useEffect(() => {
    setSelectedWorkItemId("");
    setShowChangedOnly(false);
    setRevisionOverride(null);
    setServerAgentRunning(false);
    setDialog(null);
  }, [task.task_id]);

  useEffect(() => {
    setRevisionOverride(null);
    setServerAgentRunning(false);
    setDialog(null);
  }, [workspaceId]);

  const prevAgentRef = useRef(agent);
  const prevSessionStateRef = useRef(primarySessionState);
  useEffect(() => {
    if (prevAgentRef.current !== agent || prevSessionStateRef.current !== primarySessionState) {
      prevAgentRef.current = agent;
      prevSessionStateRef.current = primarySessionState;
      setServerAgentRunning(false);
    }
  }, [agent, primarySessionState]);

  const queryRevision = workspaceQuery.data?.workspace.binding.workspace_revision ?? null;
  const effectiveRevision = revisionOverride !== null && (queryRevision === null || revisionOverride >= queryRevision)
    ? revisionOverride
    : queryRevision;
  const effectiveRevisionRef = useRef<number | null>(effectiveRevision);
  effectiveRevisionRef.current = effectiveRevision;

  const wb = useFileWorkbench({
    hub,
    mode: "workspace",
    scopeKey: `${task.task_id}\0${workspaceId}`,
    enabled: Boolean(isMaterialized && canRead),
    archiveBaseName: `workspace-${shortenId(workspaceId || task.task_id, 8, 4)}`,
    buildTreeRoute: path => buildWorkspaceTreeRoute(workspaceId, path),
    buildFileRoute: path => buildWorkspaceFileRoute(workspaceId, path),
    buildRawRoute: (path, download) => buildWorkspaceRawRoute(workspaceId, path, download),
    buildArchiveRoute: path => buildWorkspaceArchiveRoute(workspaceId, path),
    buildWriteRoute: () => buildWorkspaceQuickEditRoute(workspaceId),
    buildUploadRoute: () => buildWorkspaceUploadRoute(workspaceId),
    getWritePayloadExtra: () => (
      effectiveRevisionRef.current !== null
        ? { expected_workspace_revision: effectiveRevisionRef.current }
        : {}
    ),
    getUploadOptionsExtra: () => (
      effectiveRevisionRef.current !== null
        ? { expectedWorkspaceRevision: effectiveRevisionRef.current }
        : {}
    ),
    onAfterWriteSuccess: res => {
      if (typeof res?.workspace_revision === "number") setRevisionOverride(res.workspace_revision);
      setServerAgentRunning(false);
      workspaceQuery.reload();
      onRefreshSummary?.();
    },
    onAfterUploadSuccess: res => {
      if (typeof res?.workspace_revision === "number") setRevisionOverride(res.workspace_revision);
      setServerAgentRunning(false);
      workspaceQuery.reload();
      onRefreshSummary?.();
    },
    onWriteError: code => {
      if (code === "workspace_agent_running") {
        setServerAgentRunning(true);
        onRefreshSummary?.();
      }
    },
  });

  if (!isMaterialized || !activeItem) {
    return (
      <div className="ch-ws-files-pane" aria-label="任务工作区文件">
        <EmptyState
          icon={<IconFolder size={20} />}
          title="工作区尚未准备完成"
          description="工作区准备完成后可在这里浏览、预览、上传下载和编辑文件。在此之前，也可以先查看项目仓库的最新文件。"
          action={
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-primary"
              onClick={() => nav.openFiles?.({ sourceId: task.declaration.source_ref.object_id })}
            >
              <IconFolder size={14} />
              <span>查看项目仓库最新文件</span>
            </button>
          }
        />
      </div>
    );
  }

  const isTaskClosed = task.state === "completed"
    || task.state === "cancelled"
    || Boolean(task.cancellation)
    || task.ordinary_progress_closed;
  const isAgentRunning = serverAgentRunning || hasActiveAgentRun(agent, primarySessionState);
  const handoffState = activeItem.handoff_state;
  const isHandoffTransition = handoffState === "handoff_pending" || handoffState === "return_pending";
  const hasPendingOps = (workspaceQuery.data?.pending_operation_ids.length ?? 0) > 0;
  const hasWritePermission = hub.can("workspace.write");

  const canWriteWorkspace = !isTaskClosed
    && !isAgentRunning
    && !isHandoffTransition
    && !hasPendingOps
    && hasWritePermission;

  const writeDisabledReason = isTaskClosed
    ? "任务已结束，工作区文件仅供只读浏览与下载"
    : isAgentRunning
      ? "Agent 正在修改代码，暂停或等本轮结束后可直接编辑"
      : isHandoffTransition
        ? "工作区正在交接中，请稍后再试"
        : hasPendingOps
          ? "工作区有未完成的后台操作，请等待结束后再编辑"
          : !hasWritePermission
            ? (hub.whyCannot("workspace.write") ?? "当前账号缺少工作区写入权限")
            : undefined;

  const friendlyTransferErr = wb.transferError ? explainFileOperationError(wb.transferError) : null;
  const rawPreviewRoute = wb.selectedPath ? buildWorkspaceRawRoute(workspaceId, wb.selectedPath) : "";

  const handleRequestSelectFile = (entry: FileTreeEntry) => {
    if (editorDirty && entry.path !== wb.selectedPath) {
      setPendingSwitchEntry(entry);
      return;
    }
    wb.selectFile(entry);
  };

  return (
    <div className="ch-ws-files-pane" aria-label="任务工作区文件">
      <WorkspaceFilesHeader
        task={task}
        materializedItems={materializedItems}
        activeItem={activeItem}
        activeDir={wb.activeDir}
        effectiveRevision={effectiveRevision}
        isAgentRunning={isAgentRunning}
        canWrite={canWriteWorkspace}
        writeDisabledReason={writeDisabledReason}
        mutating={wb.mutating}
        transferBusy={wb.transferBusy}
        onSelectWorkItem={setSelectedWorkItemId}
        onOpenDiff={onOpenDiff}
        onOpenTakeover={onOpenTakeover}
        onNewFile={() => { wb.clearMutationError(); setDialog({ kind: "create_file", parentDir: wb.activeDir }); }}
        onNewFolder={() => { wb.clearMutationError(); setDialog({ kind: "create_folder", parentDir: wb.activeDir }); }}
        onUploadFiles={() => { void wb.triggerUpload("files", { targetDir: wb.activeDir }); }}
        onUploadDirectory={() => { void wb.triggerUpload("directory", { targetDir: wb.activeDir }); }}
        onUploadArchive={() => { wb.clearTransferError(); setDialog({ kind: "upload_archive", targetDir: wb.activeDir }); }}
        onDownloadArchive={() => wb.downloadArchive(wb.activeDir)}
      />

      <FileTransferBar
        progress={wb.transferProgress}
        uploadNotice={wb.uploadNotice}
        downloadNotice={wb.downloadNotice}
        onDismissNotice={wb.clearTransferNotice}
      />

      {wb.transferError && (
        <div style={{ padding: "8px 16px 0" }}>
          {friendlyTransferErr ? (
            <Callout
              tone="danger"
              action={<button type="button" className="ch-btn ch-btn-xs" onClick={wb.clearTransferError}>关闭</button>}
            >
              {friendlyTransferErr}
            </Callout>
          ) : (
            <ErrorNotice
              code={wb.transferError}
              prefix="工作区文件传输失败"
              action={<button type="button" className="ch-btn ch-btn-xs" onClick={wb.clearTransferError}>关闭</button>}
            />
          )}
        </div>
      )}

      <div className="ch-files-split">
        <ResizablePane
          as="aside"
          ariaLabel="工作区目录树"
          storageKey="cloudhelm-workspace-files-tree-width"
          defaultWidth={256}
          minWidth={192}
          maxWidth={380}
          side="right"
        >
          <FileTreeSidebar
            mode="workspace"
            rootEntries={wb.rootEntries}
            childrenCache={wb.childrenCache}
            expandedDirs={wb.expandedDirs}
            loadingDirs={wb.loadingDirs}
            dirErrors={wb.dirErrors}
            rootLoading={wb.rootLoading}
            rootError={wb.rootError}
            rootTruncated={wb.rootMeta.truncated}
            selectedPath={wb.selectedPath}
            activeDir={wb.activeDir}
            canWrite={canWriteWorkspace}
            writeDisabledReason={writeDisabledReason}
            showChangedOnly={showChangedOnly}
            onToggleChangedOnly={setShowChangedOnly}
            onToggleDir={wb.toggleDir}
            onSelectFile={handleRequestSelectFile}
            onSelectDir={wb.selectDir}
            onRefresh={() => { setServerAgentRunning(false); workspaceQuery.reload(); void wb.refreshTree(); }}
            onNewFile={parentDir => { wb.clearMutationError(); setDialog({ kind: "create_file", parentDir }); }}
            onNewFolder={parentDir => { wb.clearMutationError(); setDialog({ kind: "create_folder", parentDir }); }}
            onRename={entry => { wb.clearMutationError(); setDialog({ kind: "rename", entry }); }}
            onDelete={entry => { wb.clearMutationError(); setDialog({ kind: "delete", entry }); }}
            onDownload={wb.downloadEntry}
          />
        </ResizablePane>

        <FilePreviewAndEditor
          mode="workspace"
          hub={hub}
          nav={nav}
          selectedPath={wb.selectedPath}
          file={wb.fileView}
          loading={wb.fileLoading}
          error={wb.fileError}
          rawRoute={rawPreviewRoute}
          canWrite={canWriteWorkspace}
          writeDisabledReason={writeDisabledReason}
          saving={wb.mutating}
          saveError={wb.mutationError}
          onClearSaveError={wb.clearMutationError}
          onSave={contentUtf8 => wb.saveFile(contentUtf8)}
          onDownloadFile={wb.downloadFilePath}
          onReloadFile={wb.reloadFile}
          onDirtyChange={setEditorDirty}
        />
      </div>

      <FileActionDialogs
        mode="workspace"
        dialog={dialog}
        busy={wb.mutating || wb.transferBusy}
        error={dialog?.kind === "upload_archive" ? wb.transferError : wb.mutationError}
        onClose={() => { wb.clearMutationError(); wb.clearTransferError(); setDialog(null); }}
        onCreateFile={(path, initialContent) => wb.createFile(path, initialContent)}
        onCreateFolder={path => wb.createFolder(path)}
        onRename={(oldPath, newPath) => wb.renameEntry(oldPath, newPath)}
        onDelete={path => wb.deleteEntry(path)}
        onUploadArchive={(targetDir, extractArchive) =>
          wb.triggerUpload("archive", { targetDir, extractArchive })
        }
      />

      <ConfirmDialog
        open={Boolean(pendingSwitchEntry)}
        title="放弃未保存的修改？"
        confirmLabel="放弃并切换"
        danger
        description="当前文件有尚未保存的更改，切换到其他文件将丢失这些修改。"
        onCancel={() => setPendingSwitchEntry(null)}
        onConfirm={() => {
          const target = pendingSwitchEntry;
          setPendingSwitchEntry(null);
          setEditorDirty(false);
          if (target) wb.selectFile(target);
        }}
      />
    </div>
  );
}
