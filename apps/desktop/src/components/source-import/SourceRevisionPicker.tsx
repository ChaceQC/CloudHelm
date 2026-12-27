import { shortenId } from "../../lib/format";
import type {
  GitPushConfigView,
  RepositoryView,
  SourceImportView,
  SourceRevisionView,
} from "../../types";
import type { Hub } from "../../useHub";
import { DeploymentRequirementsPanel } from "../DeploymentRequirementsPanel";
import { IconPlus, IconRefresh } from "../Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge } from "../Primitives";
import { originLabel, repoName, shortBranch, type SourcePanelMode } from "./useSourceImport";

export function SourceRevisionPicker({
  hub,
  projectId,
  repos,
  activeRepo,
  activeRepoId,
  revisions,
  sourceId,
  selected,
  manualInput,
  loading,
  panelMode,
  pushConfig,
  listError,
  listRefreshError,
  trackedOp,
  trackedStatus,
  importDisabledReason,
  onSelectRepo,
  onToggleManual,
  onReloadAll,
  onChangeSource,
  onOpenImport,
  onOpenFetch,
  onOpenPush,
  onDismissTrackedStatus,
}: {
  hub: Hub;
  projectId: string;
  repos?: RepositoryView[];
  activeRepo?: RepositoryView;
  activeRepoId: string;
  revisions: SourceRevisionView[];
  sourceId: string;
  selected?: SourceRevisionView;
  manualInput: boolean;
  loading: boolean;
  panelMode: SourcePanelMode;
  pushConfig: GitPushConfigView | null;
  listError: string;
  listRefreshError: string;
  trackedOp: { repositoryId: string; operationId: string } | null;
  trackedStatus: SourceImportView | null;
  importDisabledReason?: string;
  onSelectRepo: (id: string) => void;
  onToggleManual: () => void;
  onReloadAll: () => void;
  onChangeSource: (id: string) => void;
  onOpenImport: () => void;
  onOpenFetch: () => void;
  onOpenPush: () => void;
  onDismissTrackedStatus: () => void;
}) {
  return (
    <>
      {repos && repos.length > 1 && (
        <label className="ch-field">
          <span className="ch-field-label">代码仓库</span>
          <select
            className="ch-select ch-input-mono"
            value={activeRepoId}
            onChange={e => onSelectRepo(e.target.value)}
          >
            {repos.map(repo => (
              <option key={repo.repository_id} value={repo.repository_id}>
                {repoName(repo)} · {shortBranch(repo.target_branch)}
                {repo.subdirectory ? ` · ${repo.subdirectory}` : ""}
              </option>
            ))}
          </select>
        </label>
      )}

      <div className="ch-field">
        <div className="ch-field-label">
          <span>已登记源码版本</span>
          <div className="ch-btn-group">
            <button type="button" className="ch-preset-btn" onClick={onToggleManual}>
              {manualInput ? "切回下拉选择" : "手动输入 ID"}
            </button>
            <button type="button" className="ch-preset-btn" disabled={loading} onClick={onReloadAll}>
              <IconRefresh size={11} />
              <span>{loading ? "刷新中…" : "刷新"}</span>
            </button>
            {activeRepo ? (
              <>
                <button
                  type="button"
                  className={`ch-preset-btn ${panelMode === "fetch" ? "active" : ""}`}
                  onClick={onOpenFetch}
                >
                  <IconRefresh size={11} />
                  <span>{panelMode === "fetch" ? "收起拉取" : "拉取更新"}</span>
                </button>
                <button
                  type="button"
                  className={`ch-preset-btn ${panelMode === "push" ? "active" : ""}`}
                  onClick={onOpenPush}
                >
                  <span>
                    {panelMode === "push"
                      ? "收起推送"
                      : pushConfig?.auto_push_on_merge
                        ? "推送到远端 · 自动"
                        : "推送到远端"}
                  </span>
                </button>
              </>
            ) : (
              <button
                type="button"
                className="ch-preset-btn active"
                onClick={onOpenImport}
              >
                <IconPlus size={11} />
                <span>{panelMode === "import" ? "收起接入" : "接入代码仓库"}</span>
              </button>
            )}
          </div>
        </div>

        {!manualInput && revisions.length > 0 ? (
          <select
            className="ch-select ch-input-mono"
            value={sourceId}
            onChange={e => onChangeSource(e.target.value)}
            required
          >
            <option value="">请选择已登记的源码版本…</option>
            {revisions.map(item => {
              const branch = shortBranch(item.branch);
              const prefix = item.subdirectory ? ` · ${item.subdirectory}` : "";
              const subj = item.commit_summary?.subject ? ` · ${item.commit_summary.subject.slice(0, 36)}` : "";
              return (
                <option key={item.source_revision_id} value={item.source_revision_id}>
                  {originLabel(item.origin_kind)} · {branch}{prefix} · {item.commit_sha.slice(0, 8)}{subj}
                </option>
              );
            })}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            value={sourceId}
            onChange={e => onChangeSource(e.target.value)}
            required
            maxLength={160}
            placeholder={!activeRepo ? "当前尚无已登记仓库，请点击右上方「接入代码仓库」" : "例如 srev-..."}
          />
        )}
      </div>

      {listError && <ErrorNotice code={listError} prefix="查询代码仓库或源码版本失败" />}
      {listRefreshError && (
        <ErrorNotice
          tone="warn"
          code={listRefreshError}
          prefix="后台刷新源码版本失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={onReloadAll}>重试</button>}
        />
      )}

      {repos && !listError && repos.length === 0 && !trackedOp && panelMode === "closed" && (
        <Callout
          tone="warn"
          title="当前项目还没有代码仓库"
          action={
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={!!importDisabledReason}
              disabledReason={importDisabledReason}
              onClick={onOpenImport}
            >
              接入代码仓库
            </ActionButton>
          }
        >
          可导入现有 Git 仓库（HTTPS 或 SSH），或直接初始化空白仓库开始开发。
        </Callout>
      )}

      {manualInput && sourceId && !selected && (
        <span className="ch-field-hint">未找到匹配的已登记源码版本，请核对版本编号或刷新列表。</span>
      )}

      <DeploymentRequirementsPanel
        key={JSON.stringify([hub.generation, projectId, activeRepoId])}
        hub={hub}
        projectId={projectId}
        sourceRevisionId={sourceId.trim()}
        revision={selected}
        revisions={revisions}
      />

      {trackedOp && (
        <Callout tone="info" title="源码导入或拉取正在后台执行（自动轮询中）">
          <div className="ch-row ch-row-wrap ch-mt-xs">
            <StatusBadge value="accepted" label="后台执行中" />
            <span className="ch-code-tag">{shortenId(trackedOp.operationId, 14, 6)}</span>
          </div>
        </Callout>
      )}

      {trackedStatus?.state === "failed" && (
        <ErrorNotice
          tone="warn"
          code={trackedStatus.code}
          prefix={`最近源码操作 ${shortenId(trackedStatus.operation_id, 14, 6)} 未成功`}
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={onDismissTrackedStatus}>关闭</button>}
        />
      )}
    </>
  );
}
