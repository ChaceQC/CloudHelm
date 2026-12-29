import { useState } from "react";
import type { FileUploadResult, SourceRevisionView } from "../../types";
import type { Hub } from "../../useHub";
import { ErrorNotice } from "../Primitives";
import { RepositoryImportForm, type RepositoryImportSourceKind } from "./RepositoryImportForm";
import { SourceRevisionPicker } from "./SourceRevisionPicker";
import { useSourceImport } from "./useSourceImport";

export function SourceImportSelector({
  hub,
  projectId,
  projectRevision,
  sourceId,
  onChangeSourceId,
}: {
  hub: Hub;
  projectId: string;
  projectRevision: number;
  sourceId: string;
  onChangeSourceId: (value: string, selected?: SourceRevisionView) => void;
}) {
  const s = useSourceImport({ hub, projectId, projectRevision, sourceId, onChangeSourceId });
  const [localUploadSelected, setLocalUploadSelected] = useState(false);

  const effectiveSourceKind: RepositoryImportSourceKind = localUploadSelected
    ? "local_upload"
    : s.sourceKind;

  const handleSourceKindChange = (next: RepositoryImportSourceKind) => {
    if (next === "local_upload") {
      setLocalUploadSelected(true);
    } else {
      setLocalUploadSelected(false);
      s.setSourceKind(next);
    }
    s.clearActionError();
  };

  const handleLocalUploaded = (result: FileUploadResult | undefined) => {
    setLocalUploadSelected(false);
    s.setPanelMode("closed");
    if (result?.source_id) s.setSelectedRepoId(result.source_id);
    if (result?.source_revision_id) onChangeSourceId(result.source_revision_id);
    s.reloadAll();
    void hub.refresh();
  };

  return (
    <div className="ch-stack-sm">
      <SourceRevisionPicker
        hub={hub}
        projectId={projectId}
        repos={s.repos}
        activeRepo={s.activeRepo}
        activeRepoId={s.activeRepoId}
        revisions={s.revisions}
        sourceId={sourceId}
        selected={s.selected}
        manualInput={s.manualInput}
        loading={s.loading}
        panelMode={s.panelMode}
        pushConfig={s.pushConfig}
        listError={s.listError}
        listRefreshError={s.listRefreshError}
        trackedOp={s.trackedOp}
        trackedStatus={s.trackedStatus}
        importDisabledReason={s.importDisabledReason}
        onSelectRepo={s.setSelectedRepoId}
        onToggleManual={() => s.setManualInput(v => !v)}
        onReloadAll={s.reloadAll}
        onChangeSource={s.handleUserChangeSource}
        onOpenImport={s.openImportPanel}
        onOpenFetch={s.openFetchPanel}
        onOpenPush={s.openPushPanel}
        onDismissTrackedStatus={() => s.setTrackedStatus(null)}
      />

      {s.panelMode !== "closed" && (
        <RepositoryImportForm
          hub={hub}
          projectId={projectId}
          projectRevision={projectRevision}
          panelMode={s.panelMode}
          activeRepo={s.activeRepo}
          pushConfig={s.pushConfig}
          pushes={s.pushes}
          credentials={s.credentials}
          sourceKind={effectiveSourceKind}
          repoUrl={s.repoUrl}
          gitRef={s.gitRef}
          targetBranch={s.targetBranch}
          remoteBranch={s.remoteBranch}
          forceWithLease={s.forceWithLease}
          autoPushOnMerge={s.autoPushOnMerge}
          sourcePrefix={s.sourcePrefix}
          credentialId={s.credentialId}
          pushNotice={s.pushNotice}
          actionError={s.actionError}
          importDisabledReason={s.importDisabledReason}
          hasRemoteConfigured={s.hasRemoteConfigured}
          canImport={s.canImport}
          canFetch={s.canFetch}
          canPush={s.canPush}
          importing={s.importing}
          fetching={s.fetching}
          pushing={s.pushing}
          savingPushConfig={s.savingPushConfig}
          onClose={() => s.setPanelMode("closed")}
          onSourceKindChange={handleSourceKindChange}
          onRepoUrlChange={s.setRepoUrl}
          onGitRefChange={s.setGitRef}
          onTargetBranchChange={s.setTargetBranch}
          onRemoteBranchChange={s.setRemoteBranch}
          onForceWithLeaseChange={s.setForceWithLease}
          onAutoPushChange={s.setAutoPushOnMergeUser}
          onSourcePrefixChange={s.setSourcePrefix}
          onCredentialChange={s.setCredentialId}
          onReloadCredentials={s.reloadCredentials}
          onImport={() => void s.handleImport()}
          onUploaded={handleLocalUploaded}
          onFetch={() => void s.handleFetch()}
          onPush={() => void s.handlePush()}
          onSavePushConfig={() => void s.handleSavePushConfig()}
        />
      )}

      {s.panelMode === "closed" && s.actionError && (
        <ErrorNotice code={s.actionError} prefix="提交源码操作失败" />
      )}
    </div>
  );
}
