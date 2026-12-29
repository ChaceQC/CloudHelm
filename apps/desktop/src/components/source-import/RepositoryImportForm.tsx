import { useEffect, useRef, useState } from "react";
import {
  codeOf,
  listenFileTransferProgress,
  pickAndUploadFiles,
  type FilePickMode,
  type FileTransferProgress,
} from "../../api";
import type {
  FileUploadResult,
  GitCredentialView,
  GitPushConfigView,
  RepositoryView,
  SourcePushView,
} from "../../types";
import type { Hub } from "../../useHub";
import { FileTransferBar } from "../files/FileTransferBar";
import {
  buildImportUploadRoute,
  explainFileOperationError,
  summarizeUploadResult,
  type UploadSummaryNotice,
} from "../files/fileWorkbenchHelpers";
import { IconArchive, IconUpload } from "../Icons";
import { ActionButton, Callout, ErrorNotice, SegmentedControl, StatusBadge } from "../Primitives";
import { CredentialPicker } from "./CredentialPicker";
import { shortBranch, type SourcePanelMode } from "./useSourceImport";

export type RepositoryImportSourceKind = "git_url" | "empty_repo" | "local_upload";

export function RepositoryImportForm({
  hub,
  projectId,
  projectRevision,
  panelMode,
  activeRepo,
  pushConfig,
  pushes,
  credentials,
  sourceKind,
  repoUrl,
  gitRef,
  targetBranch,
  remoteBranch,
  forceWithLease,
  autoPushOnMerge,
  sourcePrefix,
  credentialId,
  pushNotice,
  actionError,
  importDisabledReason,
  hasRemoteConfigured,
  canImport,
  canFetch,
  canPush,
  importing,
  fetching,
  pushing,
  savingPushConfig,
  onClose,
  onSourceKindChange,
  onRepoUrlChange,
  onGitRefChange,
  onTargetBranchChange,
  onRemoteBranchChange,
  onForceWithLeaseChange,
  onAutoPushChange,
  onSourcePrefixChange,
  onCredentialChange,
  onReloadCredentials,
  onImport,
  onUploaded,
  onFetch,
  onPush,
  onSavePushConfig,
}: {
  hub: Hub;
  projectId: string;
  projectRevision?: number;
  panelMode: Exclude<SourcePanelMode, "closed">;
  activeRepo?: RepositoryView;
  pushConfig: GitPushConfigView | null;
  pushes: SourcePushView[];
  credentials: GitCredentialView[];
  sourceKind: RepositoryImportSourceKind;
  repoUrl: string;
  gitRef: string;
  targetBranch: string;
  remoteBranch: string;
  forceWithLease: boolean;
  autoPushOnMerge: boolean;
  sourcePrefix: string;
  credentialId: string;
  pushNotice: string;
  actionError: string;
  importDisabledReason?: string;
  hasRemoteConfigured: boolean;
  canImport: boolean;
  canFetch: boolean;
  canPush: boolean;
  importing: boolean;
  fetching: boolean;
  pushing: boolean;
  savingPushConfig: boolean;
  onClose: () => void;
  onSourceKindChange: (next: RepositoryImportSourceKind) => void;
  onRepoUrlChange: (v: string) => void;
  onGitRefChange: (v: string) => void;
  onTargetBranchChange: (v: string) => void;
  onRemoteBranchChange: (v: string) => void;
  onForceWithLeaseChange: (v: boolean) => void;
  onAutoPushChange: (v: boolean) => void;
  onSourcePrefixChange: (v: string) => void;
  onCredentialChange: (v: string) => void;
  onReloadCredentials: () => void;
  onImport: () => void;
  onUploaded?: (result: FileUploadResult | undefined) => void;
  onFetch: () => void;
  onPush: () => void;
  onSavePushConfig: () => void;
}) {
  const [uploadDisplayName, setUploadDisplayName] = useState("");
  const [uploadBranch, setUploadBranch] = useState("main");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [uploadProgress, setUploadProgress] = useState<FileTransferProgress | null>(null);
  const [uploadNotice, setUploadNotice] = useState<UploadSummaryNotice | null>(null);
  const transferIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (panelMode !== "import" || sourceKind !== "local_upload") return;
    let active = true;
    let unlisten: (() => void) | undefined;
    void listenFileTransferProgress(ev => {
      if (!active) return;
      if (transferIdRef.current && ev.transfer_id !== transferIdRef.current) return;
      setUploadProgress(ev);
      if (ev.phase === "completed" || ev.phase === "failed") {
        transferIdRef.current = null;
      }
    }).then(stop => {
      if (!active) stop();
      else unlisten = stop;
    }).catch(() => {});
    return () => { active = false; unlisten?.(); };
  }, [panelMode, sourceKind]);

  const handleLocalImport = async (pickMode: Extract<FilePickMode, "directory" | "archive">) => {
    if (uploading || importDisabledReason) return;
    const transferId = `import-repo-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    transferIdRef.current = transferId;
    setUploading(true);
    setUploadError("");
    setUploadNotice(null);
    try {
      const reply = await pickAndUploadFiles<FileUploadResult>({
        generation: hub.generation ?? undefined,
        route: buildImportUploadRoute(projectId),
        pickMode,
        extractArchive: pickMode === "archive",
        displayName: uploadDisplayName.trim() || undefined,
        defaultBranch: uploadBranch.trim() || "main",
        expectedProjectRevision: projectRevision ?? hub.project?.revision,
        transferId,
      });
      if (reply.cancelled) {
        transferIdRef.current = null;
        setUploadProgress(null);
        return;
      }
      setUploadNotice(summarizeUploadResult(reply.body));
      onUploaded?.(reply.body);
    } catch (reason) {
      setUploadError(codeOf(reason));
    } finally {
      transferIdRef.current = null;
      setUploading(false);
    }
  };

  if (panelMode === "import") {
    const friendlyUploadErr = uploadError ? explainFileOperationError(uploadError) : null;
    return (
      <div className="ch-card-subtle ch-stack-sm">
        <SegmentedControl
          ariaLabel="源码接入方式"
          value={sourceKind}
          onChange={next => { setUploadError(""); onSourceKindChange(next); }}
          options={[
            { value: "git_url", label: "Git 仓库导入" },
            { value: "empty_repo", label: "空白仓库初始化" },
            { value: "local_upload", label: "上传本地代码" },
          ]}
        />

        {sourceKind === "local_upload" ? (
          <>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">仓库名称（可选）</span>
                <input
                  className="ch-input"
                  maxLength={120}
                  disabled={uploading}
                  value={uploadDisplayName}
                  onChange={e => setUploadDisplayName(e.target.value)}
                  placeholder="例如 my-service"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">默认分支</span>
                <input
                  className="ch-input ch-input-mono"
                  maxLength={120}
                  disabled={uploading}
                  value={uploadBranch}
                  onChange={e => setUploadBranch(e.target.value)}
                  placeholder="main"
                />
              </label>
            </div>

            <FileTransferBar
              progress={uploadProgress}
              uploadNotice={uploadNotice}
              onDismissNotice={() => setUploadNotice(null)}
            />

            {uploadError && (
              friendlyUploadErr
                ? <Callout tone="danger">{friendlyUploadErr}</Callout>
                : <ErrorNotice code={uploadError} prefix="上传本地代码建仓失败" />
            )}

            <div className="ch-row-end ch-row-wrap">
              <button type="button" className="ch-btn ch-btn-sm" onClick={onClose} disabled={uploading}>
                收起
              </button>
              <ActionButton
                type="button"
                size="sm"
                variant="primary"
                disabled={uploading || !!importDisabledReason}
                disabledReason={importDisabledReason}
                onClick={() => { void handleLocalImport("directory"); }}
              >
                <IconUpload size={14} />
                <span>{uploading ? "正在上传…" : "选择本地文件夹并创建仓库"}</span>
              </ActionButton>
              <ActionButton
                type="button"
                size="sm"
                disabled={uploading || !!importDisabledReason}
                disabledReason={importDisabledReason}
                onClick={() => { void handleLocalImport("archive"); }}
              >
                <IconArchive size={14} />
                <span>选择 ZIP 压缩包并创建仓库</span>
              </ActionButton>
            </div>
          </>
        ) : (
          <>
            {sourceKind === "git_url" && (
              <>
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">Git 仓库地址（HTTPS / SSH）</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={repoUrl}
                      onChange={e => onRepoUrlChange(e.target.value)}
                      placeholder="https://github.com/org/repo.git 或 git@github.com:org/repo.git"
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">远端分支 / 标签</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={gitRef}
                      onChange={e => onGitRefChange(e.target.value)}
                      placeholder="main"
                    />
                  </label>
                </div>
                <CredentialPicker
                  hub={hub}
                  projectId={projectId}
                  credentials={credentials}
                  selectedId={credentialId}
                  onSelect={onCredentialChange}
                  onReload={onReloadCredentials}
                  disabledReason={importDisabledReason}
                />
              </>
            )}

            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">托管目标分支（可选）</span>
                <input
                  className="ch-input ch-input-mono"
                  value={targetBranch}
                  onChange={e => onTargetBranchChange(e.target.value)}
                  placeholder="默认 main，可填 develop 等分支名"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">子目录前缀（Monorepo 可选）</span>
                <input
                  className="ch-input ch-input-mono"
                  value={sourcePrefix}
                  onChange={e => onSourcePrefixChange(e.target.value)}
                  placeholder="留空表示仓库根目录，如 apps/web"
                />
              </label>
            </div>

            {actionError && <ErrorNotice code={actionError} prefix="提交源码操作失败" />}

            <div className="ch-row-end">
              <button type="button" className="ch-btn ch-btn-sm" onClick={onClose} disabled={importing}>
                收起
              </button>
              <ActionButton
                type="button"
                size="sm"
                variant="primary"
                disabled={importing || !!importDisabledReason || !canImport}
                disabledReason={importDisabledReason ?? (!canImport ? "请填写 Git 仓库地址" : undefined)}
                onClick={onImport}
              >
                {importing ? "正在提交…" : sourceKind === "empty_repo" ? "初始化空白仓库" : "导入该 Git 仓库"}
              </ActionButton>
            </div>
          </>
        )}
      </div>
    );
  }

  if (panelMode === "fetch") {
    return (
      <div className="ch-card-subtle ch-stack-sm">
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">拉取远端分支 / 引用</span>
            <input className="ch-input ch-input-mono" value={gitRef} onChange={e => onGitRefChange(e.target.value)} placeholder="main" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">更新目标分支（可选）</span>
            <input
              className="ch-input ch-input-mono"
              value={targetBranch}
              onChange={e => onTargetBranchChange(e.target.value)}
              placeholder={`留空沿用当前分支（${shortBranch(activeRepo?.target_branch)}）`}
            />
          </label>
        </div>

        <label className="ch-field">
          <span className="ch-field-label">
            {hasRemoteConfigured ? "远端地址（可选，留空沿用当前地址）" : "远端 Git 地址（首次从空白仓库拉取需填写）"}
          </span>
          <input
            className="ch-input ch-input-mono"
            value={repoUrl}
            onChange={e => onRepoUrlChange(e.target.value)}
            placeholder={activeRepo?.repository_url || "https://github.com/org/repo.git 或 git@github.com:org/repo.git"}
          />
        </label>

        <CredentialPicker
          hub={hub}
          projectId={projectId}
          credentials={credentials}
          selectedId={credentialId}
          onSelect={onCredentialChange}
          onReload={onReloadCredentials}
          disabledReason={importDisabledReason}
        />

        {actionError && <ErrorNotice code={actionError} prefix="提交源码操作失败" />}

        <div className="ch-row-end">
          <button type="button" className="ch-btn ch-btn-sm" onClick={onClose} disabled={fetching}>收起</button>
          <ActionButton
            type="button"
            size="sm"
            variant="primary"
            disabled={fetching || !!importDisabledReason || !canFetch}
            disabledReason={importDisabledReason ?? (!canFetch ? "请填写远端分支和仓库地址" : undefined)}
            onClick={onFetch}
          >
            {fetching ? "正在提交拉取…" : "拉取远端最新提交"}
          </ActionButton>
        </div>
      </div>
    );
  }

  return (
    <div className="ch-card-subtle ch-stack-sm">
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">本地托管分支（可选）</span>
          <input
            className="ch-input ch-input-mono"
            value={targetBranch}
            onChange={e => onTargetBranchChange(e.target.value)}
            placeholder={`留空推送当前主分支（${shortBranch(activeRepo?.target_branch)}）`}
          />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">远端目标分支</span>
          <input className="ch-input ch-input-mono" value={remoteBranch} onChange={e => onRemoteBranchChange(e.target.value)} placeholder="main" />
        </label>
      </div>

      <label className="ch-field">
        <span className="ch-field-label">{hasRemoteConfigured ? "远端地址（留空沿用当前地址）" : "远端 Git 地址（HTTPS / SSH）"}</span>
        <input
          className="ch-input ch-input-mono"
          value={repoUrl}
          onChange={e => onRepoUrlChange(e.target.value)}
          placeholder={pushConfig?.repository_url || activeRepo?.repository_url || "https://github.com/org/repo.git 或 git@github.com:org/repo.git"}
        />
      </label>

      <CredentialPicker
        hub={hub}
        projectId={projectId}
        credentials={credentials}
        selectedId={credentialId}
        onSelect={onCredentialChange}
        onReload={onReloadCredentials}
        disabledReason={importDisabledReason}
      />

      <div className="ch-stack-xs">
        <label className="ch-check">
          <input type="checkbox" checked={autoPushOnMerge} onChange={e => onAutoPushChange(e.target.checked)} />
          <span>合并到主分支后自动推送到远端（后续 Agent 完成合入自动同步）</span>
        </label>
        <label className="ch-check">
          <input type="checkbox" checked={forceWithLease} onChange={e => onForceWithLeaseChange(e.target.checked)} />
          <span>使用 <code className="ch-code-inline">--force-with-lease</code> 安全覆盖（仅远端历史分叉且确认安全时勾选）</span>
        </label>
      </div>

      {pushNotice && <Callout tone="info">{pushNotice}</Callout>}
      {actionError && <ErrorNotice code={actionError} prefix="远端推送失败" />}

      <div className="ch-row-end ch-row-wrap">
        <button type="button" className="ch-btn ch-btn-sm" onClick={onClose} disabled={pushing || savingPushConfig}>收起</button>
        <ActionButton
          type="button"
          size="sm"
          disabled={savingPushConfig || pushing || !!importDisabledReason || (autoPushOnMerge && !canPush)}
          disabledReason={importDisabledReason ?? (autoPushOnMerge && !canPush ? "请先填写远端 Git 地址" : undefined)}
          onClick={onSavePushConfig}
        >
          {savingPushConfig ? "保存中…" : "保存自动推送设置"}
        </ActionButton>
        <ActionButton
          type="button"
          size="sm"
          variant="primary"
          disabled={pushing || savingPushConfig || !!importDisabledReason || !canPush}
          disabledReason={importDisabledReason ?? (!canPush ? "请先填写远端 Git 地址" : undefined)}
          onClick={onPush}
        >
          {pushing ? "正在提交推送…" : "立即推送到远端"}
        </ActionButton>
      </div>

      {pushes.length > 0 && (
        <div className="ch-stack-xs ch-mt-xs">
          <span className="ch-field-label">最近推送记录</span>
          {pushes.slice(0, 5).map(item => (
            <div key={item.operation_id} className="ch-secret-history-row ch-stack-xs">
              <div className="ch-row ch-row-wrap ch-w-full">
                <StatusBadge
                  value={item.state === "pushed" ? "completed" : item.state === "failed" ? "failed" : "accepted"}
                  label={item.state === "pushed" ? "已推送" : item.state === "failed" ? "失败" : "推送中"}
                />
                <span className="ch-muted">{item.trigger === "auto_merge" ? "合入自动" : "手动"}</span>
                <span className="ch-code-tag">{shortBranch(item.source_branch)} → {item.remote_branch}</span>
                {item.pushed_commit && <span className="ch-code-tag">{item.pushed_commit.slice(0, 8)}</span>}
              </div>
              {item.state === "failed" && (
                <ErrorNotice code={item.code} prefix={item.detail || "推送未成功"} />
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
