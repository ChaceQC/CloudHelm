import type { Hub } from "../../useHub";
import { IconDatabase, IconRefresh } from "../Icons";
import { Callout, ErrorNotice, IdChip } from "../Primitives";
import { BackupListView } from "./BackupListView";
import { OfflineBackupSection } from "./OfflineBackupSection";
import { RestoreFormModal } from "./RestoreFormModal";
import { useBackupViewer } from "./useBackupViewer";

function OnlineEnvironmentBackups({
  hub,
  projectId,
  bindingId,
  envName,
  environmentRevision = 0,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  envName?: string;
  environmentRevision?: number;
}) {
  const vm = useBackupViewer({ hub, projectId, bindingId, environmentRevision });

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <div className="ch-row">
          <IconDatabase size={15} />
          <strong>{envName ? `「${envName}」在线备份与还原` : "环境在线备份与还原"}</strong>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={vm.loading} onClick={vm.dataQuery.reload}>
          <IconRefresh size={12} />
          <span>{vm.dataQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>

      {vm.dataQuery.error && (
        <ErrorNotice
          code={vm.dataQuery.error}
          prefix="查询环境备份或还原记录失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={vm.dataQuery.reload}>重试</button>}
        />
      )}
      {vm.dataQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={vm.dataQuery.refreshError}
          prefix="后台刷新环境备份与还原记录失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={vm.dataQuery.reload}>重试</button>}
        />
      )}
      {vm.topActionError && <ErrorNotice code={vm.topActionError} prefix="备份或还原操作失败" />}

      {vm.partialOverwrites.length > 0 && (
        <Callout tone="danger" title="检测到还原部分覆盖告警（操作已暂停，请勿直接重试）">
          {vm.partialOverwrites.map(rs => (
            <div key={rs.restore_id} className="ch-stack-xs ch-mt-xs">
              <div>还原 <IdChip value={rs.restore_id} /> 在写入部分数据后中断，已停止继续覆盖。</div>
              <div className="ch-field-hint">
                已受影响数据卷：{rs.touched_volumes?.length ? rs.touched_volumes.join("、") : "无"}
                {" · "}数据库是否已写入：{rs.database_touched ? "是（已写入）" : "否"}
                {rs.post_database_revision ? ` · 还原后数据库修订：${rs.post_database_revision}` : ""}
              </div>
            </div>
          ))}
        </Callout>
      )}

      <Callout tone="info" title="维护审批规则">
        备份可按环境预授权自动执行；<strong>恢复覆盖业务数据，始终需有「审批环境维护」权限的用户单独人工批准</strong>。
      </Callout>

      <BackupListView
        hub={hub}
        bindingId={bindingId}
        backups={vm.backups}
        restores={vm.restores}
        canManage={vm.canManage}
        canApprove={vm.canApprove}
        note={vm.note}
        includeDatabase={vm.includeDatabase}
        includeVolumes={vm.includeVolumes}
        createLockKey={vm.createLockKey}
        creating={vm.creating}
        isApprovingBackup={vm.isApprovingBackup}
        isApprovingRestore={vm.isApprovingRestore}
        onNoteChange={vm.setNote}
        onIncludeDatabaseChange={vm.setIncludeDatabase}
        onIncludeVolumesChange={vm.setIncludeVolumes}
        onCreateBackup={e => void vm.createBackup(e)}
        onApproveBackup={bk => void vm.approveBackup(bk)}
        onOpenRestore={bk => {
          vm.clearRestoreError();
          vm.setRestoreTarget(bk);
          vm.setRestoreDowntimeAck(false);
          vm.setRestoreNote("");
        }}
        onOpenDelete={bk => {
          vm.clearDeleteError();
          vm.setDeleteTarget(bk);
          vm.setDeleteReason("");
        }}
        onOpenApproveRestore={rs => {
          vm.clearApproveRestoreError();
          vm.setApproveRestoreTarget(rs);
        }}
      />

      <OfflineBackupSection />

      <RestoreFormModal
        environmentRevision={environmentRevision}
        restoreTarget={vm.restoreTarget}
        restoreNote={vm.restoreNote}
        restoreDowntimeAck={vm.restoreDowntimeAck}
        restoreBusy={vm.restoreBusy}
        restoreError={vm.restoreError}
        onRestoreNoteChange={vm.setRestoreNote}
        onRestoreDowntimeAckChange={vm.setRestoreDowntimeAck}
        onCloseRestore={() => {
          if (vm.restoreBusy) return;
          vm.setRestoreTarget(null);
          vm.setRestoreDowntimeAck(false);
          vm.setRestoreNote("");
          vm.clearRestoreError();
        }}
        onSubmitRestore={() => void vm.submitRestore()}
        approveRestoreTarget={vm.approveRestoreTarget}
        approveRestoreBusy={vm.approveRestoreBusy}
        approveRestoreError={vm.approveRestoreError}
        onCloseApproveRestore={() => {
          if (vm.approveRestoreBusy) return;
          vm.setApproveRestoreTarget(null);
          vm.clearApproveRestoreError();
        }}
        onConfirmApproveRestore={() => void vm.confirmApproveRestore()}
        deleteTarget={vm.deleteTarget}
        deleteReason={vm.deleteReason}
        deleteBusy={vm.deleteBusy}
        deleteError={vm.deleteError}
        onDeleteReasonChange={vm.setDeleteReason}
        onCloseDelete={() => {
          if (vm.deleteBusy) return;
          vm.setDeleteTarget(null);
          vm.setDeleteReason("");
          vm.clearDeleteError();
        }}
        onConfirmDelete={() => void vm.confirmDeleteBackup()}
      />
    </div>
  );
}

export function BackupViewer({
  embedded = false,
  hub,
  projectId,
  bindingId,
  envName,
  environmentRevision,
}: {
  embedded?: boolean;
  hub?: Hub;
  projectId?: string;
  bindingId?: string;
  envName?: string;
  environmentRevision?: number;
}) {
  if (hub && projectId && bindingId) {
    return (
      <OnlineEnvironmentBackups
        hub={hub}
        projectId={projectId}
        bindingId={bindingId}
        envName={envName}
        environmentRevision={environmentRevision}
      />
    );
  }
  return <OfflineBackupSection embedded={embedded} />;
}
