import type { FormEvent } from "react";
import { formatBytes } from "../../lib/format";
import { explainCode } from "../../lib/status";
import type {
  BackupListView as BackupListResponse,
  BackupOperationView,
  RestoreOperationView,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconPlus, IconTrash } from "../Icons";
import { ActionButton, IdChip, StatusBadge, TimeText } from "../Primitives";
import { BACKUP_STATUS_LABELS, RESTORE_STATUS_LABELS } from "./useBackupViewer";

export function BackupListView({
  hub,
  bindingId,
  backups,
  restores,
  canManage,
  canApprove,
  note,
  includeDatabase,
  includeVolumes,
  createLockKey,
  creating,
  isApprovingBackup,
  isApprovingRestore,
  onNoteChange,
  onIncludeDatabaseChange,
  onIncludeVolumesChange,
  onCreateBackup,
  onApproveBackup,
  onOpenRestore,
  onOpenDelete,
  onOpenApproveRestore,
}: {
  hub: Hub;
  bindingId: string;
  backups: BackupListResponse | null;
  restores: RestoreOperationView[];
  canManage: boolean;
  canApprove: boolean;
  note: string;
  includeDatabase: boolean;
  includeVolumes: boolean;
  createLockKey: string;
  creating: boolean;
  isApprovingBackup: (backupId: string) => boolean;
  isApprovingRestore: (restoreId: string) => boolean;
  onNoteChange: (v: string) => void;
  onIncludeDatabaseChange: (v: boolean) => void;
  onIncludeVolumesChange: (v: boolean) => void;
  onCreateBackup: (e: FormEvent) => void;
  onApproveBackup: (bk: BackupOperationView) => void;
  onOpenRestore: (bk: BackupOperationView) => void;
  onOpenDelete: (bk: BackupOperationView) => void;
  onOpenApproveRestore: (rs: RestoreOperationView) => void;
}) {
  return (
    <>
      {canManage && (
        <section className="ch-card">
          <h4 className="ch-section-title">触发新备份</h4>
          <form className="ch-form-stack" onSubmit={onCreateBackup}>
            <div className="ch-row ch-row-wrap ch-gap-lg">
              <label className="ch-check">
                <input type="checkbox" checked={includeDatabase} onChange={e => onIncludeDatabaseChange(e.target.checked)} />
                <span>包含数据库转储</span>
              </label>
              <label className="ch-check">
                <input type="checkbox" checked={includeVolumes} onChange={e => onIncludeVolumesChange(e.target.checked)} />
                <span>包含数据卷归档</span>
              </label>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">备份备注（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                value={note}
                onChange={e => onNoteChange(e.target.value)}
                placeholder="例如 升级 v1.2 前手动备份"
              />
            </label>
            <div className="ch-btn-group">
              <ActionButton
                type="submit"
                size="sm"
                variant="primary"
                disabled={!hub.writable || creating}
                disabledReason={hub.whyCannot("maintenance.request", createLockKey)}
              >
                <IconPlus size={12} />
                <span>{creating ? "提交中…" : "发起环境备份"}</span>
              </ActionButton>
            </div>
          </form>
        </section>
      )}

      <section className="ch-card">
        <h4 className="ch-section-title">备份记录（{backups?.items.length ?? 0}）</h4>
        {!backups ? (
          <p className="ch-muted">正在加载备份列表…</p>
        ) : backups.items.length === 0 ? (
          <p className="ch-muted">当前环境还没有在线备份记录。</p>
        ) : (
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>备份 ID / 时间</th>
                  <th>状态</th>
                  <th>大小 / 摘要</th>
                  <th>Release / 迁移版本</th>
                  <th>备注与产物</th>
                  <th className="num">操作</th>
                </tr>
              </thead>
              <tbody>
                {backups.items.map(bk => {
                  const approveKey = `env:${bindingId}:backup:${bk.backup_id}:approve`;
                  const approvingBk = isApprovingBackup(bk.backup_id);
                  return (
                    <tr key={bk.backup_id}>
                      <td>
                        <IdChip value={bk.backup_id} />
                        <div className="ch-muted"><TimeText value={bk.completed_at ?? bk.created_at} /></div>
                      </td>
                      <td>
                        <div className="ch-row ch-row-wrap">
                          <StatusBadge value={bk.status} label={BACKUP_STATUS_LABELS[bk.status]} />
                          {bk.preauthorization_revision != null && (
                            <span className="ch-code-tag">预授权 r{bk.preauthorization_revision}</span>
                          )}
                        </div>
                        {bk.start_before && bk.status === "pending" && (
                          <div className="ch-field-hint">
                            有效期至 <TimeText value={bk.start_before} mode="countdown" />
                          </div>
                        )}
                        {bk.reason_code && <div className="ch-muted">{explainCode(bk.reason_code).title}</div>}
                      </td>
                      <td>
                        <div className="ch-mono">{formatBytes(bk.size_bytes)}</div>
                        {bk.sha256_digest && <IdChip value={bk.sha256_digest} />}
                        {bk.plan_digest && (
                          <div className="ch-field-hint">计划 <IdChip value={bk.plan_digest} /></div>
                        )}
                      </td>
                      <td>
                        <div>{bk.release_id ? <IdChip value={bk.release_id} /> : <span className="ch-muted">—</span>}</div>
                        <div className="ch-muted">迁移：{bk.database_revision ?? "无数据库"}</div>
                        {(bk.database_service || (bk.volumes && bk.volumes.length > 0)) && (
                          <div className="ch-field-hint">
                            {bk.database_service ? `库服务 ${bk.database_service}` : ""}
                            {bk.database_service && bk.volumes?.length ? " · " : ""}
                            {bk.volumes?.length ? `卷 ${bk.volumes.join("、")}` : ""}
                          </div>
                        )}
                      </td>
                      <td>
                        {bk.note && <div>{bk.note}</div>}
                        {bk.entries.length > 0 && (
                          <div className="ch-muted">
                            {bk.entries.map(e => `${e.name} (${formatBytes(e.size_bytes)})`).join("、")}
                          </div>
                        )}
                      </td>
                      <td className="num">
                        <div className="ch-row-end ch-row-wrap">
                          {bk.status === "pending" && canApprove && (
                            <ActionButton
                              size="sm"
                              variant="primary"
                              disabled={!hub.writable || approvingBk}
                              disabledReason={hub.whyCannot("maintenance.approve", approveKey)}
                              onClick={() => onApproveBackup(bk)}
                            >
                              {approvingBk ? "审批中…" : "审批备份"}
                            </ActionButton>
                          )}
                          {bk.status === "succeeded" && bk.sha256_digest && canManage && (
                            <ActionButton
                              size="sm"
                              disabled={!hub.writable || hub.isBusy(`env:${bindingId}:backup:${bk.backup_id}:restore`)}
                              disabledReason={hub.whyCannot("maintenance.request", `env:${bindingId}:backup:${bk.backup_id}:restore`)}
                              onClick={() => onOpenRestore(bk)}
                            >
                              发起还原
                            </ActionButton>
                          )}
                          {bk.status !== "deleted" && bk.status !== "running" && canManage && (
                            <ActionButton
                              size="sm"
                              variant="danger"
                              disabled={!hub.writable || hub.isBusy(`env:${bindingId}:backup:${bk.backup_id}:delete`)}
                              disabledReason={hub.whyCannot("maintenance.request", `env:${bindingId}:backup:${bk.backup_id}:delete`)}
                              onClick={() => onOpenDelete(bk)}
                            >
                              <IconTrash size={12} />
                              <span>删除</span>
                            </ActionButton>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="ch-card">
        <h4 className="ch-section-title">还原操作记录（{restores.length}）</h4>
        {restores.length === 0 ? (
          <p className="ch-muted">当前环境还没有还原记录。</p>
        ) : (
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>还原 ID / 备份</th>
                  <th>状态</th>
                  <th>锁定覆盖范围与停机</th>
                  <th>核对条件</th>
                  <th>目标版本 / 迁移</th>
                  <th>时间</th>
                  <th className="num">操作</th>
                </tr>
              </thead>
              <tbody>
                {restores.map(rs => {
                  const rsLockKey = `env:${bindingId}:restore:${rs.restore_id}:approve`;
                  const rsBusy = isApprovingRestore(rs.restore_id);
                  return (
                    <tr key={rs.restore_id}>
                      <td>
                        <IdChip value={rs.restore_id} />
                        <div className="ch-muted">备份 <IdChip value={rs.backup_id} /></div>
                      </td>
                      <td>
                        <div className="ch-stack-xs">
                          <StatusBadge value={rs.status} label={RESTORE_STATUS_LABELS[rs.status]} />
                          {rs.partial_overwrite && <StatusBadge value="failed" label="已发生部分覆盖" />}
                          {rs.reason_code && <div className="ch-muted">{explainCode(rs.reason_code).title}</div>}
                        </div>
                      </td>
                      <td>
                        {rs.overwrite_summary && <div>{rs.overwrite_summary}</div>}
                        {rs.overwrite_database_service && <div className="ch-muted">覆盖数据库：{rs.overwrite_database_service}</div>}
                        {rs.overwrite_volumes && rs.overwrite_volumes.length > 0 && (
                          <div className="ch-muted">覆盖卷：{rs.overwrite_volumes.join("、")}</div>
                        )}
                        {rs.downtime_services && rs.downtime_services.length > 0 && (
                          <div className="ch-muted">停机服务：{rs.downtime_services.join("、")}</div>
                        )}
                        {rs.partial_overwrite && (
                          <div className="ch-valid-pill bad ch-mt-xs">
                            受影响卷：{rs.touched_volumes?.length ? rs.touched_volumes.join("、") : "无"} ·
                            数据库写入：{rs.database_touched ? "是" : "否"}
                            {rs.post_database_revision ? ` · 修订 ${rs.post_database_revision}` : ""}
                          </div>
                        )}
                      </td>
                      <td>
                        <div className="ch-mono">环境状态修订 r{rs.expected_environment_revision}</div>
                        <IdChip value={rs.expected_sha256} />
                        {rs.plan_digest && <div className="ch-field-hint">计划 <IdChip value={rs.plan_digest} /></div>}
                      </td>
                      <td>
                        <div>{rs.target_release_id ? <IdChip value={rs.target_release_id} /> : <span className="ch-muted">—</span>}</div>
                        <div className="ch-muted">迁移：{rs.post_database_revision ?? rs.target_database_revision ?? "无数据库"}</div>
                      </td>
                      <td>
                        <TimeText value={rs.finished_at ?? rs.created_at} />
                        {rs.approved_by && <div className="ch-muted">审批人 {rs.approved_by}</div>}
                      </td>
                      <td className="num">
                        {rs.status === "pending" && canApprove && (
                          <ActionButton
                            size="sm"
                            variant="danger"
                            disabled={!hub.writable || rsBusy}
                            disabledReason={hub.whyCannot("maintenance.approve", rsLockKey)}
                            onClick={() => onOpenApproveRestore(rs)}
                          >
                            {rsBusy ? "审批中…" : "审批还原"}
                          </ActionButton>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
