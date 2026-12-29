import { useEffect, useMemo, useRef, useState } from "react";
import type { AppNavigation, FilesJumpTarget } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  FileTreeEntry,
  RepositoryListView,
  SourceRevisionListView,
} from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconFolder } from "../Icons";
import { Callout, EmptyState, ErrorNotice } from "../Primitives";
import { ResizablePane } from "../ResizablePane";
import { EmptyRepoUploadStage } from "./EmptyRepoUploadStage";
import { FileActionDialogs, type FileDialogState } from "./FileActionDialogs";
import { FilePreviewAndEditor } from "./FilePreviewAndEditor";
import { FileTransferBar } from "./FileTransferBar";
import { FileTreeSidebar } from "./FileTreeSidebar";
import { ProjectFilesToolbar } from "./ProjectFilesToolbar";
import {
  buildRepoArchiveRoute,
  buildRepoChangesRoute,
  buildRepoFileRoute,
  buildRepoRawRoute,
  buildRepoTreeRoute,
  buildRepoUploadRoute,
  explainFileOperationError,
  repoDisplayName,
  shortBranchLabel,
} from "./fileWorkbenchHelpers";
import { useFileWorkbench } from "./useFileWorkbench";
import "./files.css";

export interface ProjectFilesPageProps {
  hub: Hub;
  nav: AppNavigation;
  jumpTarget?: FilesJumpTarget | null;
}

const COMMIT_SHA_RE = /^[0-9a-f]{40}(?:[0-9a-f]{24})?$/i;

function isDetachedRef(ref: string): boolean {
  const trimmed = ref.trim();
  if (!trimmed) return false;
  return COMMIT_SHA_RE.test(trimmed) || trimmed.startsWith("refs/cloudhelm/revisions/");
}

export function ProjectFilesPage({ hub, nav, jumpTarget }: ProjectFilesPageProps) {
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectId ? `/api/projects/${encodeURIComponent(projectId)}/repositories` : undefined,
    enabled: Boolean(projectId && canRead),
    resetKey: `${hub.generation ?? ""}\0files-repos\0${projectId}`,
    deps: [hub.domainRevs.project, hub.domainRevs.mergeQueue],
  });
  const repos = reposQuery.data?.items ?? [];

  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [selectedRef, setSelectedRef] = useState("");
  const [commitOverride, setCommitOverride] = useState<string | null>(null);
  const [dialog, setDialog] = useState<FileDialogState>(null);
  const [editorDirty, setEditorDirty] = useState(false);
  const [pendingSwitchEntry, setPendingSwitchEntry] = useState<FileTreeEntry | null>(null);

  const handledJumpNonceRef = useRef(0);
  const pendingJumpPathRef = useRef<string | null>(null);

  const activeRepo = useMemo(() => {
    if (repos.length === 0) return null;
    return repos.find(r => r.repository_id === selectedRepoId || r.source.source_id === selectedRepoId) ?? repos[0];
  }, [repos, selectedRepoId]);

  const activeSourceId = activeRepo?.repository_id ?? "";
  const defaultBranch = activeRepo?.target_branch ?? "refs/heads/main";
  const effectiveRef = selectedRef.trim() || defaultBranch;

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectId && activeSourceId
      ? `/api/projects/${encodeURIComponent(projectId)}/source-revisions?repository_id=${encodeURIComponent(activeSourceId)}`
      : undefined,
    enabled: Boolean(projectId && activeSourceId && canRead),
    resetKey: `${hub.generation ?? ""}\0files-revs\0${projectId}\0${activeSourceId}`,
    deps: [hub.domainRevs.project, hub.domainRevs.mergeQueue],
  });

  const branchOptions = useMemo(() => {
    const list: string[] = [];
    const seen = new Set<string>();
    const add = (val?: string | null) => {
      const v = val?.trim();
      if (!v || seen.has(v)) return;
      seen.add(v);
      list.push(v);
    };
    if (activeRepo?.target_branch) add(activeRepo.target_branch);
    for (const rev of revisionsQuery.data?.items ?? []) add(rev.branch);
    if (selectedRef.trim() && !seen.has(selectedRef.trim())) add(selectedRef.trim());
    return list;
  }, [activeRepo?.target_branch, revisionsQuery.data?.items, selectedRef]);

  useEffect(() => {
    setSelectedRepoId("");
    setSelectedRef("");
    setCommitOverride(null);
    setDialog(null);
  }, [projectId]);

  useEffect(() => {
    setSelectedRef("");
    setCommitOverride(null);
  }, [activeSourceId]);

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === handledJumpNonceRef.current) return;
    handledJumpNonceRef.current = jumpTarget.nonce;
    if (jumpTarget.sourceId) setSelectedRepoId(jumpTarget.sourceId);
    if (jumpTarget.ref) setSelectedRef(jumpTarget.ref);
    if (jumpTarget.path) pendingJumpPathRef.current = jumpTarget.path;
  }, [jumpTarget]);

  const queryRefParam = selectedRef.trim() && selectedRef.trim() !== defaultBranch
    ? selectedRef.trim()
    : undefined;
  const latestCommit = commitOverride ?? activeRepo?.latest_commit ?? null;
  const currentCommitRef = useRef<string | null>(latestCommit);

  const wb = useFileWorkbench({
    hub,
    mode: "repository",
    scopeKey: `${projectId}\0${activeSourceId}\0${effectiveRef}`,
    enabled: Boolean(projectId && activeSourceId && canRead),
    archiveBaseName: activeRepo ? `${repoDisplayName(activeRepo).replace(/\//g, "-")}-${shortBranchLabel(effectiveRef)}` : "repository",
    buildTreeRoute: path => buildRepoTreeRoute(projectId, activeSourceId, { path, ref: queryRefParam }),
    buildFileRoute: path => buildRepoFileRoute(projectId, activeSourceId, { path, ref: queryRefParam }),
    buildRawRoute: (path, download) => buildRepoRawRoute(projectId, activeSourceId, { path, ref: queryRefParam, download }),
    buildArchiveRoute: path => buildRepoArchiveRoute(projectId, activeSourceId, { path, ref: queryRefParam }),
    buildWriteRoute: () => buildRepoChangesRoute(projectId, activeSourceId),
    buildUploadRoute: () => buildRepoUploadRoute(projectId, activeSourceId),
    getWritePayloadExtra: () => ({
      branch: effectiveRef,
      ...(currentCommitRef.current ? { expected_commit: currentCommitRef.current } : {}),
    }),
    getUploadOptionsExtra: () => ({
      branch: effectiveRef,
      ...(currentCommitRef.current ? { expectedCommit: currentCommitRef.current } : {}),
    }),
    onAfterWriteSuccess: res => {
      if (typeof res?.commit === "string" && res.commit) setCommitOverride(res.commit);
      reposQuery.reload();
      revisionsQuery.reload();
    },
    onAfterUploadSuccess: res => {
      if (res?.commit) setCommitOverride(res.commit);
      reposQuery.reload();
      revisionsQuery.reload();
    },
  });

  const resolvedCommit = wb.rootMeta.commit ?? latestCommit;
  currentCommitRef.current = resolvedCommit;

  useEffect(() => {
    const targetPath = pendingJumpPathRef.current;
    if (!targetPath || !activeSourceId || !canRead) return;
    pendingJumpPathRef.current = null;
    void wb.openPath(targetPath);
  }, [activeSourceId, canRead, wb.openPath]);

  if (!project) return null;

  if (reposQuery.loading && repos.length === 0) {
    return (
      <div className="ch-files-page">
        <EmptyState icon={<IconFolder size={20} />} title="正在加载项目代码仓库…" />
      </div>
    );
  }

  if (reposQuery.error && repos.length === 0) {
    return (
      <div className="ch-files-page">
        <div className="ch-single-pane">
          <ErrorNotice
            code={reposQuery.error}
            prefix="读取项目代码仓库失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={reposQuery.reload}>重试</button>}
          />
        </div>
      </div>
    );
  }

  if (repos.length === 0) {
    return (
      <EmptyRepoUploadStage
        hub={hub}
        project={project}
        onOpenSourceSettings={() => nav.openSettings("source")}
        onRepoCreated={sourceId => {
          if (sourceId) setSelectedRepoId(sourceId);
          reposQuery.reload();
          void hub.refresh();
        }}
      />
    );
  }

  const canManageOrWrite = hub.can("project.manage") || hub.can("workspace.write");
  const isDetached = isDetachedRef(effectiveRef);
  const isReadOnlyRepo = activeRepo?.source.access_mode !== "read_write";
  const canWriteRepo = Boolean(activeRepo && canManageOrWrite && !isReadOnlyRepo && !isDetached);
  const writeDisabledReason = !activeRepo
    ? "请先选择代码仓库"
    : isDetached
      ? "当前正在查看历史只读快照，请切回分支后再修改"
      : isReadOnlyRepo
        ? "当前代码仓库为只读模式"
        : !canManageOrWrite
          ? (hub.whyCannot("workspace.write") ?? "当前账号缺少代码写入权限")
          : undefined;

  const friendlyTransferErr = wb.transferError ? explainFileOperationError(wb.transferError) : null;
  const rawPreviewRoute = wb.selectedPath
    ? buildRepoRawRoute(projectId, activeSourceId, { path: wb.selectedPath, ref: queryRefParam })
    : "";

  const handleRequestSelectFile = (entry: FileTreeEntry) => {
    if (editorDirty && entry.path !== wb.selectedPath) {
      setPendingSwitchEntry(entry);
      return;
    }
    wb.selectFile(entry);
  };

  return (
    <div className="ch-files-page" aria-label="项目代码文件工作台">
      <ProjectFilesToolbar
        repos={repos}
        activeRepo={activeRepo}
        activeSourceId={activeSourceId}
        effectiveRef={effectiveRef}
        branchOptions={branchOptions}
        resolvedCommit={resolvedCommit}
        activeDir={wb.activeDir}
        canWrite={canWriteRepo}
        writeDisabledReason={writeDisabledReason}
        mutating={wb.mutating}
        transferBusy={wb.transferBusy}
        rootLoading={wb.rootLoading}
        onSelectRepo={setSelectedRepoId}
        onSelectRef={nextRef => { setSelectedRef(nextRef); setCommitOverride(null); }}
        onNewFile={() => { wb.clearMutationError(); setDialog({ kind: "create_file", parentDir: wb.activeDir }); }}
        onNewFolder={() => { wb.clearMutationError(); setDialog({ kind: "create_folder", parentDir: wb.activeDir }); }}
        onUploadFiles={() => { void wb.triggerUpload("files", { targetDir: wb.activeDir }); }}
        onUploadDirectory={() => { void wb.triggerUpload("directory", { targetDir: wb.activeDir }); }}
        onUploadArchive={() => { wb.clearTransferError(); setDialog({ kind: "upload_archive", targetDir: wb.activeDir }); }}
        onDownloadArchive={() => wb.downloadArchive(wb.activeDir)}
        onRefresh={() => { reposQuery.reload(); void wb.refreshTree(); }}
      />

      {isDetached && (
        <div className="ch-files-status-strip readonly">
          <span>当前正在查看历史只读提交快照，切回分支后可在线编辑或上传文件。</span>
          <button
            type="button"
            className="ch-btn ch-btn-xs"
            onClick={() => { setSelectedRef(defaultBranch); setCommitOverride(null); }}
          >
            回到默认分支 ({shortBranchLabel(defaultBranch)})
          </button>
        </div>
      )}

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
              prefix="文件传输失败"
              action={<button type="button" className="ch-btn ch-btn-xs" onClick={wb.clearTransferError}>关闭</button>}
            />
          )}
        </div>
      )}

      <div className="ch-files-split">
        <ResizablePane
          as="aside"
          ariaLabel="项目目录树"
          storageKey="cloudhelm-project-files-tree-width"
          defaultWidth={276}
          minWidth={200}
          maxWidth={440}
          side="right"
        >
          <FileTreeSidebar
            mode="repository"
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
            canWrite={canWriteRepo}
            writeDisabledReason={writeDisabledReason}
            showChangedOnly={false}
            onToggleDir={wb.toggleDir}
            onSelectFile={handleRequestSelectFile}
            onSelectDir={wb.selectDir}
            onRefresh={() => { void wb.refreshTree(); }}
            onNewFile={parentDir => { wb.clearMutationError(); setDialog({ kind: "create_file", parentDir }); }}
            onNewFolder={parentDir => { wb.clearMutationError(); setDialog({ kind: "create_folder", parentDir }); }}
            onRename={entry => { wb.clearMutationError(); setDialog({ kind: "rename", entry }); }}
            onDelete={entry => { wb.clearMutationError(); setDialog({ kind: "delete", entry }); }}
            onDownload={wb.downloadEntry}
          />
        </ResizablePane>

        <FilePreviewAndEditor
          mode="repository"
          hub={hub}
          nav={nav}
          selectedPath={wb.selectedPath}
          file={wb.fileView}
          loading={wb.fileLoading}
          error={wb.fileError}
          rawRoute={rawPreviewRoute}
          canWrite={canWriteRepo}
          writeDisabledReason={writeDisabledReason}
          saving={wb.mutating}
          saveError={wb.mutationError}
          onClearSaveError={wb.clearMutationError}
          onSave={wb.saveFile}
          onDownloadFile={wb.downloadFilePath}
          onReloadFile={wb.reloadFile}
          onDirtyChange={setEditorDirty}
        />
      </div>

      <FileActionDialogs
        mode="repository"
        dialog={dialog}
        busy={wb.mutating || wb.transferBusy}
        error={dialog?.kind === "upload_archive" ? wb.transferError : wb.mutationError}
        onClose={() => { wb.clearMutationError(); wb.clearTransferError(); setDialog(null); }}
        onCreateFile={wb.createFile}
        onCreateFolder={wb.createFolder}
        onRename={wb.renameEntry}
        onDelete={wb.deleteEntry}
        onUploadArchive={(targetDir, extractArchive, commitMessage) =>
          wb.triggerUpload("archive", { targetDir, extractArchive, commitMessage })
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
