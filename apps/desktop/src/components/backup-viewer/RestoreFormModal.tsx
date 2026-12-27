import type { BackupOperationView, RestoreOperationView } from "../../types";
import { IconAlert } from "../Icons";
import { ModalShell } from "../ModalShell";
import { Callout, ErrorNotice, IdChip, KeyValueGrid, TimeText } from "../Primitives";

export function RestoreFormModal({
  environmentRevision,
  restoreTarget,
  restoreNote,
  restoreDowntimeAck,
  restoreBusy,
  restoreError,
  onRestoreNoteChange,
  onRestoreDowntimeAckChange,
  onCloseRestore,
  onSubmitRestore,
  approveRestoreTarget,
  approveRestoreBusy,
  approveRestoreError,
  onCloseApproveRestore,
  onConfirmApproveRestore,
  deleteTarget,
  deleteReason,
  deleteBusy,
  deleteError,
  onDeleteReasonChange,
  onCloseDelete,
  onConfirmDelete,
}: {
  environmentRevision: number;
  restoreTarget: BackupOperationView | null;
  restoreNote: string;
  restoreDowntimeAck: boolean;
  restoreBusy: boolean;
  restoreError: string;
  onRestoreNoteChange: (v: string) => void;
  onRestoreDowntimeAckChange: (v: boolean) => void;
  onCloseRestore: () => void;
  onSubmitRestore: () => void;
  approveRestoreTarget: RestoreOperationView | null;
  approveRestoreBusy: boolean;
  approveRestoreError: string;
  onCloseApproveRestore: () => void;
  onConfirmApproveRestore: () => void;
  deleteTarget: BackupOperationView | null;
  deleteReason: string;
  deleteBusy: boolean;
  deleteError: string;
  onDeleteReasonChange: (v: string) => void;
  onCloseDelete: () => void;
  onConfirmDelete: () => void;
}) {
  return (
    <>
      <ModalShell
        open={!!restoreTarget}
        size="md"
        asForm
        onSubmit={e => { e.preventDefault(); onSubmitRestore(); }}
        busy={restoreBusy}
        dirty={!!restoreTarget && (restoreNote.trim() !== "" || restoreDowntimeAck)}
        onClose={onCloseRestore}
        bodyClassName="ch-form-stack"
        title={
          <span className="ch-inline-row">
            <span className="ch-valid-pill bad"><IconAlert size={16} /></span>
            <span>发起环境数据还原</span>
          </span>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={restoreBusy} onClick={requestClose}>取消</button>
            <button type="submit" className="ch-btn ch-btn-danger" disabled={restoreBusy || !restoreDowntimeAck}>
              {restoreBusy ? "提交中…" : "提交还原申请"}
            </button>
          </>
        )}
      >
        {restoreTarget && (
          <>
            <Callout tone="warn">
              还原会用所选备份覆盖当前环境的数据卷和数据库内容，期间服务将短暂停机，且需有审批权限的用户再次确认才会执行。
            </Callout>
            <KeyValueGrid items={[
              { label: "备份编号", value: <IdChip value={restoreTarget.backup_id} /> },
              { label: "核对 SHA-256", value: <IdChip value={restoreTarget.sha256_digest} /> },
              { label: "当前环境状态修订", value: <span className="ch-mono">r{environmentRevision}</span> },
              { label: "关联 Release", value: restoreTarget.release_id ? <IdChip value={restoreTarget.release_id} /> : "—" },
              { label: "数据库迁移版本", value: restoreTarget.database_revision ?? "无数据库" },
            ]} />
            <label className="ch-field">
              <span className="ch-field-label">还原说明（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                value={restoreNote}
                onChange={e => onRestoreNoteChange(e.target.value)}
                placeholder="说明本次还原原因"
              />
            </label>
            <label className="ch-check">
              <input
                type="checkbox"
                checked={restoreDowntimeAck}
                onChange={e => onRestoreDowntimeAckChange(e.target.checked)}
              />
              <span>我已核对备份 SHA-256 与环境状态修订，确认还原期间会短暂停机并覆盖现有数据。</span>
            </label>
            {restoreError && <ErrorNotice code={restoreError} prefix="提交还原申请失败" />}
          </>
        )}
      </ModalShell>

      <ModalShell
        open={!!approveRestoreTarget}
        size="md"
        busy={approveRestoreBusy}
        dirty={false}
        onClose={onCloseApproveRestore}
        bodyClassName="ch-form-stack"
        title={
          <span className="ch-inline-row">
            <span className="ch-valid-pill bad"><IconAlert size={16} /></span>
            <span>确认批准执行还原？</span>
          </span>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={approveRestoreBusy} onClick={requestClose}>取消</button>
            <button type="button" className="ch-btn ch-btn-danger" disabled={approveRestoreBusy} onClick={onConfirmApproveRestore}>
              {approveRestoreBusy ? "审批中…" : "确认批准还原"}
            </button>
          </>
        )}
      >
        {approveRestoreTarget && (
          <>
            <Callout tone="danger" title="恢复覆盖业务数据，始终需单独人工批准">
              {approveRestoreTarget.overwrite_summary
                || "批准后将立即按下方锁定的计划摘要向目标节点下发还原作业，覆盖当前环境数据并短暂停机受影响服务。"}
            </Callout>
            <KeyValueGrid items={[
              { label: "还原编号", value: <IdChip value={approveRestoreTarget.restore_id} /> },
              { label: "来源备份", value: <IdChip value={approveRestoreTarget.backup_id} /> },
              { label: "核对 SHA-256", value: <IdChip value={approveRestoreTarget.expected_sha256} /> },
              ...(approveRestoreTarget.plan_digest ? [{ label: "锁定计划摘要", value: <IdChip value={approveRestoreTarget.plan_digest} /> }] : []),
              { label: "环境状态修订", value: <span className="ch-mono">r{approveRestoreTarget.expected_environment_revision}</span> },
              { label: "覆盖数据库服务", value: approveRestoreTarget.overwrite_database_service ?? "不涉及数据库" },
              {
                label: "覆盖数据卷",
                value: approveRestoreTarget.overwrite_volumes?.length
                  ? approveRestoreTarget.overwrite_volumes.join("、")
                  : "不涉及数据卷",
              },
              {
                label: "停机服务",
                value: approveRestoreTarget.downtime_services?.length
                  ? approveRestoreTarget.downtime_services.join("、")
                  : "—",
              },
              ...(approveRestoreTarget.start_before ? [{
                label: "计划有效期至",
                value: <TimeText value={approveRestoreTarget.start_before} mode="countdown" />,
              }] : []),
            ]} />
            {approveRestoreError && <ErrorNotice code={approveRestoreError} prefix="审批还原失败" />}
          </>
        )}
      </ModalShell>

      <ModalShell
        open={!!deleteTarget}
        size="sm"
        asForm
        onSubmit={e => { e.preventDefault(); onConfirmDelete(); }}
        busy={deleteBusy}
        dirty={!!deleteTarget && deleteReason.trim() !== ""}
        onClose={onCloseDelete}
        bodyClassName="ch-form-stack"
        title={
          <span className="ch-inline-row">
            <span className="ch-valid-pill bad"><IconAlert size={16} /></span>
            <span>确认删除该备份？</span>
          </span>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={deleteBusy} onClick={requestClose}>取消</button>
            <button type="submit" className="ch-btn ch-btn-danger" disabled={deleteBusy}>
              {deleteBusy ? "删除中…" : "确认删除"}
            </button>
          </>
        )}
      >
        {deleteTarget && (
          <>
            <p className="ch-md-p">删除后将清理目标节点的备份文件，无法再使用该备份还原。</p>
            <IdChip value={deleteTarget.backup_id} label="备份编号" />
            <label className="ch-field">
              <span className="ch-field-label">删除原因（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                value={deleteReason}
                onChange={e => onDeleteReasonChange(e.target.value)}
                placeholder="例如 已过期清理"
              />
            </label>
            {deleteError && <ErrorNotice code={deleteError} prefix="删除备份失败" />}
          </>
        )}
      </ModalShell>
    </>
  );
}
