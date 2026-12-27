import { useState, type FormEvent } from "react";
import { objectPath } from "../../api";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  BackupListView as BackupListResponse,
  BackupOperationView,
  RestoreListView,
  RestoreOperationView,
} from "../../types";
import type { Hub } from "../../useHub";

export const BACKUP_STATUS_LABELS: Record<BackupOperationView["status"], string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  issued: "已发执行许可，等待节点执行",
  running: "备份中",
  succeeded: "备份成功",
  failed: "备份失败",
  unknown: "结果待核对",
  not_started: "未开始",
  expired: "已过期",
  invalidated: "计划已失效",
  deleted: "已删除",
};

export const RESTORE_STATUS_LABELS: Record<RestoreOperationView["status"], string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  issued: "已发执行许可，等待节点执行",
  running: "还原中",
  succeeded: "还原成功",
  failed: "还原失败",
  unknown: "结果待核对",
  not_started: "未开始",
  expired: "已过期",
  invalidated: "计划已失效",
};

export function useBackupViewer({
  hub,
  projectId,
  bindingId,
  environmentRevision = 0,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  environmentRevision?: number;
}) {
  const basePath = objectPath(projectId, "environments", bindingId);
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;

  const dataQuery = useScopedQuery<{ backups: BackupListResponse; restores: RestoreOperationView[] }>({
    hub,
    enabled: Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${basePath}\0backups`,
    deps: [envRev],
    fetcher: async isCurrent => {
      const [bk, rs] = await Promise.all([
        hub.query<BackupListResponse>(`${basePath}/backups`, isCurrent),
        hub.query<RestoreListView>(`${basePath}/restores`, isCurrent),
      ]);
      return { backups: bk, restores: rs.items ?? [] };
    },
  });

  const backups = dataQuery.data?.backups ?? null;
  const restores = dataQuery.data?.restores ?? [];

  const [note, setNote] = useState("");
  const [includeDatabase, setIncludeDatabase] = useState(true);
  const [includeVolumes, setIncludeVolumes] = useState(true);
  const [createValidationError, setCreateValidationError] = useState("");

  const [deleteTarget, setDeleteTarget] = useState<BackupOperationView | null>(null);
  const [deleteReason, setDeleteReason] = useState("");
  const [restoreTarget, setRestoreTarget] = useState<BackupOperationView | null>(null);
  const [restoreDowntimeAck, setRestoreDowntimeAck] = useState(false);
  const [restoreNote, setRestoreNote] = useState("");
  const [approveRestoreTarget, setApproveRestoreTarget] = useState<RestoreOperationView | null>(null);

  const createAction = useCommandAction(hub);
  const approveBackupAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);
  const restoreAction = useCommandAction(hub);
  const approveRestoreAction = useCommandAction(hub);

  const canManage = backups?.can_manage ?? hub.can("maintenance.request");
  const canApprove = backups?.can_approve ?? hub.can("maintenance.approve");

  const createLockKey = `env:${bindingId}:backup:create`;
  const creating = createAction.isRunning(createLockKey) || hub.isBusy(createLockKey);

  const deleteLockKey = deleteTarget ? `env:${bindingId}:backup:${deleteTarget.backup_id}:delete` : "";
  const deleteBusy = Boolean(deleteLockKey) && (deleteAction.isRunning(deleteLockKey) || hub.isBusy(deleteLockKey));

  const restoreLockKey = restoreTarget ? `env:${bindingId}:backup:${restoreTarget.backup_id}:restore` : "";
  const restoreBusy = Boolean(restoreLockKey) && (restoreAction.isRunning(restoreLockKey) || hub.isBusy(restoreLockKey));

  const approveRestoreLockKey = approveRestoreTarget
    ? `env:${bindingId}:restore:${approveRestoreTarget.restore_id}:approve`
    : "";
  const approveRestoreBusy = Boolean(approveRestoreLockKey)
    && (approveRestoreAction.isRunning(approveRestoreLockKey) || hub.isBusy(approveRestoreLockKey));

  const createBackup = async (e: FormEvent) => {
    e.preventDefault();
    if (!canManage || creating) return;
    if (!includeDatabase && !includeVolumes) {
      setCreateValidationError("请至少勾选「包含数据库」或「包含数据卷」。");
      return;
    }
    setCreateValidationError("");
    const outcome = await createAction.run(
      `${basePath}/backups`,
      { note: note.trim() || null, include_database: includeDatabase, include_volumes: includeVolumes },
      "POST",
      { lockKey: createLockKey, actionKey: createLockKey },
    );
    if (outcome.ok) {
      setNote("");
      dataQuery.reload();
    }
  };

  const approveBackup = async (backup: BackupOperationView) => {
    const lockKey = `env:${bindingId}:backup:${backup.backup_id}:approve`;
    if (approveBackupAction.isRunning(lockKey) || hub.isBusy(lockKey)) return;
    const outcome = await approveBackupAction.run(
      `${basePath}/backups/${encodeURIComponent(backup.backup_id)}/approve`,
      { backup_id: backup.backup_id, ...(backup.plan_digest ? { plan_digest: backup.plan_digest } : {}) },
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok) dataQuery.reload();
  };

  const confirmDeleteBackup = async () => {
    if (!deleteTarget || deleteBusy) return;
    const outcome = await deleteAction.run(
      `${basePath}/backups/${encodeURIComponent(deleteTarget.backup_id)}/delete`,
      { reason: deleteReason.trim() || null },
      "POST",
      { lockKey: deleteLockKey, actionKey: deleteLockKey },
    );
    if (outcome.ok) {
      setDeleteTarget(null);
      setDeleteReason("");
      dataQuery.reload();
    }
  };

  const submitRestore = async () => {
    if (!restoreTarget || !restoreTarget.sha256_digest || !restoreDowntimeAck || restoreBusy) return;
    const outcome = await restoreAction.run(
      `${basePath}/backups/${encodeURIComponent(restoreTarget.backup_id)}/restore`,
      {
        expected_sha256: restoreTarget.sha256_digest,
        expected_environment_revision: environmentRevision,
        acknowledge_downtime: true,
        note: restoreNote.trim() || null,
      },
      "POST",
      { lockKey: restoreLockKey, actionKey: restoreLockKey },
    );
    if (outcome.ok) {
      setRestoreTarget(null);
      setRestoreDowntimeAck(false);
      setRestoreNote("");
      dataQuery.reload();
    }
  };

  const confirmApproveRestore = async () => {
    if (!approveRestoreTarget || approveRestoreBusy) return;
    const outcome = await approveRestoreAction.run(
      `${basePath}/restores/${encodeURIComponent(approveRestoreTarget.restore_id)}/approve`,
      {
        expected_sha256: approveRestoreTarget.expected_sha256,
        ...(approveRestoreTarget.plan_digest ? { plan_digest: approveRestoreTarget.plan_digest } : {}),
      },
      "POST",
      { lockKey: approveRestoreLockKey, actionKey: approveRestoreLockKey },
    );
    if (outcome.ok) {
      setApproveRestoreTarget(null);
      dataQuery.reload();
    }
  };

  return {
    dataQuery, loading: dataQuery.loading || dataQuery.refreshing,
    backups, restores, canManage, canApprove,
    note, setNote, includeDatabase, setIncludeDatabase, includeVolumes, setIncludeVolumes,
    createLockKey, creating,
    deleteTarget, setDeleteTarget, deleteReason, setDeleteReason, deleteBusy, deleteError: deleteAction.error,
    clearDeleteError: deleteAction.clearError,
    restoreTarget, setRestoreTarget, restoreDowntimeAck, setRestoreDowntimeAck, restoreNote, setRestoreNote,
    restoreBusy, restoreError: restoreAction.error, clearRestoreError: restoreAction.clearError,
    approveRestoreTarget, setApproveRestoreTarget, approveRestoreBusy,
    approveRestoreError: approveRestoreAction.error, clearApproveRestoreError: approveRestoreAction.clearError,
    isApprovingBackup: (backupId: string) => {
      const key = `env:${bindingId}:backup:${backupId}:approve`;
      return approveBackupAction.isRunning(key) || hub.isBusy(key);
    },
    isApprovingRestore: (restoreId: string) => {
      const key = `env:${bindingId}:restore:${restoreId}:approve`;
      return approveRestoreAction.isRunning(key) || hub.isBusy(key);
    },
    topActionError: createValidationError || createAction.error || approveBackupAction.error,
    partialOverwrites: restores.filter(rs => Boolean(rs.partial_overwrite)),
    createBackup, approveBackup, confirmDeleteBackup, submitRestore, confirmApproveRestore,
  };
}
