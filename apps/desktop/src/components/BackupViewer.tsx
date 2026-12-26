import { useRef, useState, type FormEvent } from "react";
import { objectPath } from "../api";
import { formatBytes, formatLocalTime } from "../lib/format";
import { explainCode } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import type {
  BackupListView,
  BackupOperationView,
  RestoreListView,
  RestoreOperationView,
} from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconChevronDown, IconDatabase, IconPlus, IconRefresh, IconTrash } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const drillKinds = ["hub", "project", "ledger"] as const;
type Kind = keyof typeof scopes;
const scopes = {
  hub: {
    name: "Hub",
    status: "recovery_required",
    result: "已隔离，等待核对",
    impact: "OCI 镜像内容需按节点另行备份；还原到新环境后，请核对服务与节点状态再启动。",
  },
  project: {
    name: "单项目",
    status: "isolated",
    result: "已还原到隔离库",
    impact: "仅还原该项目的业务库和文件，切回后将覆盖之后的新数据。",
  },
  ledger: {
    name: "执行器账本",
    status: "review_only",
    result: "已还原，仅供排查",
    impact: "旧执行器账本用于排查，请勿放回运行目录。",
  },
  oci: {
    name: "OCI 镜像归档",
    status: "isolated",
    result: "已还原到隔离目录",
    impact: "将镜像归档还原到隔离目录，部署前请核对目标节点与镜像摘要。",
  },
};

type Point = {
  kind: Kind;
  id: string;
  at: string;
  digest: string;
  backup: number;
  verified?: number;
  restored?: number;
  recoveryId?: string;
};
type Drill = {
  at: string;
  elapsed: number;
  rows: { kind: Kind; backup: number; restore: number; age: number; recovery: number; passed: boolean }[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSeconds(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isUtc(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)$/.test(value)
    && Number.isFinite(Date.parse(value));
}

function readPoint(item: unknown, elapsed?: number): Point {
  if (!isRecord(item) || "files" in item) throw new Error();
  const { kind, object_id: id, captured_at: at, manifest_sha256: digest, backup_seconds: backup } = item;
  if ((kind !== "hub" && kind !== "project" && kind !== "ledger" && kind !== "oci")
    || typeof id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$/.test(id)
    || typeof digest !== "string" || !/^[a-f0-9]{64}$/.test(digest)
    || !isUtc(at) || !isSeconds(backup)) throw new Error();

  const point = { kind, id, at, digest, backup } satisfies Point;
  if (elapsed === undefined) return point;
  if (item.status === "verified") return { ...point, verified: elapsed };
  if (item.status !== scopes[kind].status) throw new Error();
  if (kind === "hub") {
    const recoveryId = item.recovery_id;
    if (typeof recoveryId !== "string" || !/^[a-f0-9]{32}$/.test(recoveryId)) throw new Error();
    return { ...point, restored: elapsed, recoveryId };
  }
  return { ...point, restored: elapsed };
}

function readOutput(text: string): { list: Point[] } | { point: Point } | { drill: Drill } {
  const data: unknown = JSON.parse(text);
  if (!isRecord(data) || "files" in data || !isSeconds(data.elapsed_seconds)) throw new Error();
  if (Array.isArray(data.unchecked)) return { list: data.unchecked.map(item => readPoint(item)) };
  if (!("report" in data)) return { point: readPoint(data, data.elapsed_seconds) };

  const { report, finished_at: at, elapsed_seconds: elapsed } = data;
  if (!isRecord(report) || !isUtc(at)) throw new Error();
  const rows = drillKinds.map(kind => {
    const row = report[kind];
    if (!isRecord(row) || row.status !== scopes[kind].status) throw new Error();
    const { backup_seconds: backup, restore_seconds: restore, age_seconds: age,
      recovery_seconds: recovery, within_target: passed } = row;
    if (!isSeconds(backup) || !isSeconds(restore) || !isSeconds(age)
      || !isSeconds(recovery) || typeof passed !== "boolean") throw new Error();
    return { kind, backup, restore, age, recovery, passed };
  });
  return { drill: { at, elapsed, rows } };
}

function PointDetails({ point }: { point: Point }) {
  const scope = scopes[point.kind];
  return (
    <>
      <KeyValueGrid items={[
        { label: point.kind === "oci" ? "节点执行器 ID" : scope.name + " ID", value: point.id },
        { label: "恢复点时间", value: <TimeText value={point.at} /> },
        { label: "备份耗时", value: `${point.backup} 秒` },
        {
          label: "完整性核验",
          value: point.verified !== undefined ? `核验通过 · ${point.verified} 秒`
            : point.restored !== undefined ? "还原时核验通过" : "未核对",
        },
        { label: "隔离还原记录", value: point.restored !== undefined ? `${scope.result} · ${point.restored} 秒` : "未导入" },
        ...(point.recoveryId ? [{ label: "Hub 恢复编号", value: <IdChip value={point.recoveryId} /> }] : []),
        { label: "清单 SHA-256", value: <IdChip value={point.digest} /> },
      ]} />
      <Callout title="恢复影响">{scope.impact}</Callout>
    </>
  );
}

function DrillResults({ drill }: { drill: Drill }) {
  return (
    <>
      <div className="ch-field">
        <strong>最近一次隔离演练</strong>
        <span className="ch-field-hint"><TimeText value={drill.at} /> · 全程 {drill.elapsed} 秒</span>
      </div>
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead>
            <tr><th>耗时（秒）</th>{drill.rows.map(row => <th key={row.kind}>{scopes[row.kind].name}</th>)}</tr>
          </thead>
          <tbody>
            <tr><th>备份</th>{drill.rows.map(row => <td key={row.kind}>{row.backup}</td>)}</tr>
            <tr><th>还原</th>{drill.rows.map(row => <td key={row.kind}>{row.restore}</td>)}</tr>
            <tr><th>恢复点距故障</th>{drill.rows.map(row => <td key={row.kind}>{row.age}</td>)}</tr>
            <tr><th>故障到验数</th>{drill.rows.map(row => <td key={row.kind}>{row.recovery}</td>)}</tr>
            <tr><th>演练结果</th>{drill.rows.map(row => <td key={row.kind}>{row.passed ? "达标" : "未达标"}</td>)}</tr>
          </tbody>
        </table>
      </div>
      <p className="ch-field-hint">演练目标为恢复点距故障不超过 60 秒，故障到隔离验数不超过 120 秒。</p>
    </>
  );
}

function OfflineBackupViewer({ embedded = false }: { embedded?: boolean }) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [points, setPoints] = useState<Point[]>([]);
  const [selected, setSelected] = useState("");
  const [drill, setDrill] = useState<Drill>();
  const [pastedText, setPastedText] = useState("");
  const [message, setMessage] = useState("");
  const point = points.find(item => item.digest === selected);

  async function load(input: File | string) {
    try {
      if (typeof input !== "string" && input.name.toLowerCase() === "manifest.json") throw new Error();
      const output = readOutput(typeof input === "string" ? input : await input.text());
      if ("drill" in output) {
        if (drill && Date.parse(output.drill.at) < Date.parse(drill.at)) {
          setMessage("这份演练报告更早，已保留较新的结果。");
          return;
        }
        setDrill(output.drill);
        setMessage("已导入隔离演练结果。");
      } else if ("list" in output) {
        const list = Array.from(new Map(output.list.map(item => [item.digest, item])).values());
        setPoints(list);
        setSelected(list[0]?.digest ?? "");
        setMessage(`已载入 ${list.length} 个恢复点，均未核对。`);
      } else {
        const next = output.point;
        const previous = points.find(item => item.digest === next.digest);
        setPoints([{ ...previous, ...next }, ...points.filter(item => item !== previous)]);
        setSelected(next.digest);
        setMessage("已更新并选中对应恢复点。");
      }
    } catch {
      setMessage("导入失败，请提供完整的备份维护命令 JSON 输出（不要导入私有清单）。");
    }
  }

  const content = (
    <div className="ch-form-stack">
      <p className="ch-field-hint">
        导入服务端备份命令生成的 JSON 输出，用于本地查看。
      </p>
      <div className="ch-btn-group">
        <input
          type="file"
          ref={fileInput}
          hidden
          accept=".json"
          onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void load(file);
          }}
        />
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => fileInput.current?.click()}>导入 JSON 文件</button>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          onClick={() => {
            setPoints([]); setSelected(""); setDrill(undefined); setPastedText(""); setMessage("");
          }}
        >
          清空
        </button>
      </div>
      <div className="ch-form-stack" style={{ gap: 8 }}>
        <label className="ch-field">
          <span className="ch-field-label">粘贴命令输出 JSON</span>
          <textarea
            className="ch-textarea ch-input-mono"
            rows={3}
            aria-label="粘贴命令输出"
            placeholder="在此粘贴备份或演练命令生成的 JSON 输出，再点击「导入 JSON」"
            autoComplete="off"
            spellCheck={false}
            value={pastedText}
            onChange={event => setPastedText(event.currentTarget.value)}
          />
        </label>
        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            disabled={!pastedText.trim()}
            onClick={() => { void load(pastedText); }}
          >
            导入 JSON
          </button>
          {pastedText && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => setPastedText("")}
            >
              清空输入
            </button>
          )}
        </div>
      </div>
      {message && <div role="status" className="ch-field-hint">{message}</div>}
      {point && (
        <>
          <label className="ch-field">
            <span className="ch-field-label">选择恢复点</span>
            <select className="ch-select" value={selected} onChange={event => setSelected(event.target.value)}>
              {points.map(item => (
                <option key={item.digest} value={item.digest}>
                  {formatLocalTime(item.at)} · {scopes[item.kind].name} · {item.id} · {item.digest.slice(0, 8)}
                </option>
              ))}
            </select>
          </label>
          <PointDetails point={point} />
        </>
      )}
      {drill ? <DrillResults drill={drill} /> : <span className="ch-muted">尚未导入演练报告。</span>}
      <Callout tone="warn" title="离线演练结果">实际还原前请在服务端重新核对清单摘要。</Callout>
    </div>
  );

  if (embedded) return content;

  return (
    <details className="ch-disclosure">
      <summary>离线查看备份与恢复演练 JSON<IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body">{content}</div>
    </details>
  );
}

const BACKUP_STATUS_LABELS: Record<BackupOperationView["status"], string> = {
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

const RESTORE_STATUS_LABELS: Record<RestoreOperationView["status"], string> = {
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
  const basePath = objectPath(projectId, "environments", bindingId);
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;

  const dataQuery = useScopedQuery<{ backups: BackupListView; restores: RestoreOperationView[] }>({
    hub,
    enabled: Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${basePath}\0backups`,
    deps: [envRev],
    fetcher: async isCurrent => {
      const [bk, rs] = await Promise.all([
        hub.query<BackupListView>(`${basePath}/backups`, isCurrent),
        hub.query<RestoreListView>(`${basePath}/restores`, isCurrent),
      ]);
      return { backups: bk, restores: rs.items ?? [] };
    },
  });

  const backups = dataQuery.data?.backups ?? null;
  const restores = dataQuery.data?.restores ?? [];
  const loading = dataQuery.loading || dataQuery.refreshing;

  // 新建备份表单
  const [note, setNote] = useState("");
  const [includeDatabase, setIncludeDatabase] = useState(true);
  const [includeVolumes, setIncludeVolumes] = useState(true);
  const [createValidationError, setCreateValidationError] = useState("");

  // 各类确认弹窗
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

  const approveRestoreLockKey = approveRestoreTarget ? `env:${bindingId}:restore:${approveRestoreTarget.restore_id}:approve` : "";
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
      {
        note: note.trim() || null,
        include_database: includeDatabase,
        include_volumes: includeVolumes,
      },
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
      {
        backup_id: backup.backup_id,
        ...(backup.plan_digest ? { plan_digest: backup.plan_digest } : {}),
      },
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

  const topActionError = createValidationError || createAction.error || approveBackupAction.error;
  const partialOverwrites = restores.filter(rs => Boolean(rs.partial_overwrite));

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <IconDatabase size={15} />
          <strong>{envName ? `「${envName}」在线备份与还原` : "环境在线备份与还原"}</strong>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={dataQuery.reload}>
          <IconRefresh size={12} />
          <span>{dataQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>

      {dataQuery.error && (
        <ErrorNotice
          code={dataQuery.error}
          prefix="查询环境备份或还原记录失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={dataQuery.reload}>重试</button>}
        />
      )}
      {dataQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={dataQuery.refreshError}
          prefix="后台刷新环境备份与还原记录失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={dataQuery.reload}>重试</button>}
        />
      )}
      {topActionError && <ErrorNotice code={topActionError} prefix="备份或还原操作失败" />}

      {partialOverwrites.length > 0 && (
        <Callout tone="danger" title="检测到还原部分覆盖告警（操作已暂停，请勿直接重试）">
          {partialOverwrites.map(rs => (
            <div key={rs.restore_id} style={{ marginTop: 4 }}>
              <div>
                还原 <IdChip value={rs.restore_id} /> 在写入部分数据后中断，已停止继续覆盖。
              </div>
              <div style={{ fontSize: 12, marginTop: 2 }}>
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

      {canManage && (
        <section className="ch-card">
          <h4 className="ch-section-title">触发新备份</h4>
          <form className="ch-form-stack" onSubmit={createBackup}>
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
              <label className="ch-check" style={{ fontSize: 13 }}>
                <input type="checkbox" checked={includeDatabase} onChange={e => setIncludeDatabase(e.target.checked)} />
                <span>包含数据库转储</span>
              </label>
              <label className="ch-check" style={{ fontSize: 13 }}>
                <input type="checkbox" checked={includeVolumes} onChange={e => setIncludeVolumes(e.target.checked)} />
                <span>包含数据卷归档</span>
              </label>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">备份备注（可选）</span>
              <input
                className="ch-input"
                maxLength={256}
                value={note}
                onChange={e => setNote(e.target.value)}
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
          <p className="ch-muted" style={{ margin: 0 }}>当前环境还没有在线备份记录。</p>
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
                  <th style={{ textAlign: "right" }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {backups.items.map(bk => (
                  <tr key={bk.backup_id}>
                    <td>
                      <IdChip value={bk.backup_id} />
                      <div className="ch-muted" style={{ fontSize: 12 }}>
                        <TimeText value={bk.completed_at ?? bk.created_at} />
                      </div>
                    </td>
                    <td>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <StatusBadge value={bk.status} label={BACKUP_STATUS_LABELS[bk.status]} />
                        {bk.preauthorization_revision != null && (
                          <span className="ch-code-tag">预授权 r{bk.preauthorization_revision}</span>
                        )}
                      </div>
                      {bk.start_before && bk.status === "pending" && (
                        <div className="ch-muted" style={{ fontSize: 11 }}>
                          有效期至 <TimeText value={bk.start_before} mode="countdown" />
                        </div>
                      )}
                      {bk.reason_code && <div className="ch-muted" style={{ fontSize: 12 }}>{explainCode(bk.reason_code).title}</div>}
                    </td>
                    <td>
                      <div className="ch-mono">{formatBytes(bk.size_bytes)}</div>
                      {bk.sha256_digest && <IdChip value={bk.sha256_digest} />}
                      {bk.plan_digest && (
                        <div className="ch-muted" style={{ fontSize: 11 }}>
                          计划 <IdChip value={bk.plan_digest} />
                        </div>
                      )}
                    </td>
                    <td>
                      <div>{bk.release_id ? <IdChip value={bk.release_id} /> : <span className="ch-muted">—</span>}</div>
                      <div className="ch-muted" style={{ fontSize: 12 }}>
                        迁移：{bk.database_revision ?? "无数据库"}
                      </div>
                      {(bk.database_service || (bk.volumes && bk.volumes.length > 0)) && (
                        <div className="ch-muted" style={{ fontSize: 11 }}>
                          {bk.database_service ? `库服务 ${bk.database_service}` : ""}
                          {bk.database_service && bk.volumes?.length ? " · " : ""}
                          {bk.volumes?.length ? `卷 ${bk.volumes.join("、")}` : ""}
                        </div>
                      )}
                    </td>
                    <td>
                      {bk.note && <div style={{ fontSize: 12 }}>{bk.note}</div>}
                      {bk.entries.length > 0 && (
                        <div className="ch-muted" style={{ fontSize: 12 }}>
                          {bk.entries.map(e => `${e.name} (${formatBytes(e.size_bytes)})`).join("、")}
                        </div>
                      )}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                        {bk.status === "pending" && canApprove && (() => {
                          const approveKey = `env:${bindingId}:backup:${bk.backup_id}:approve`;
                          const approvingBk = approveBackupAction.isRunning(approveKey) || hub.isBusy(approveKey);
                          return (
                            <ActionButton
                              size="sm"
                              variant="primary"
                              disabled={!hub.writable || approvingBk}
                              disabledReason={hub.whyCannot("maintenance.approve", approveKey)}
                              onClick={() => void approveBackup(bk)}
                            >
                              {approvingBk ? "审批中…" : "审批备份"}
                            </ActionButton>
                          );
                        })()}
                        {bk.status === "succeeded" && bk.sha256_digest && canManage && (
                          <ActionButton
                            size="sm"
                            disabled={!hub.writable || hub.isBusy(`env:${bindingId}:backup:${bk.backup_id}:restore`)}
                            disabledReason={hub.whyCannot("maintenance.request", `env:${bindingId}:backup:${bk.backup_id}:restore`)}
                            onClick={() => {
                              restoreAction.clearError();
                              setRestoreTarget(bk);
                              setRestoreDowntimeAck(false);
                              setRestoreNote("");
                            }}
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
                            onClick={() => {
                              deleteAction.clearError();
                              setDeleteTarget(bk);
                              setDeleteReason("");
                            }}
                          >
                            <IconTrash size={12} />
                            <span>删除</span>
                          </ActionButton>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="ch-card">
        <h4 className="ch-section-title">还原操作记录（{restores.length}）</h4>
        {restores.length === 0 ? (
          <p className="ch-muted" style={{ margin: 0 }}>当前环境还没有还原记录。</p>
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
                  <th style={{ textAlign: "right" }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {restores.map(rs => (
                  <tr key={rs.restore_id}>
                    <td>
                      <IdChip value={rs.restore_id} />
                      <div className="ch-muted" style={{ fontSize: 12 }}>备份 <IdChip value={rs.backup_id} /></div>
                    </td>
                    <td>
                      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <StatusBadge value={rs.status} label={RESTORE_STATUS_LABELS[rs.status]} />
                        {rs.partial_overwrite && (
                          <StatusBadge value="failed" label="已发生部分覆盖" />
                        )}
                        {rs.reason_code && <div className="ch-muted" style={{ fontSize: 12 }}>{explainCode(rs.reason_code).title}</div>}
                      </div>
                    </td>
                    <td style={{ fontSize: 12 }}>
                      {rs.overwrite_summary && <div>{rs.overwrite_summary}</div>}
                      {rs.overwrite_database_service && (
                        <div className="ch-muted">覆盖数据库：{rs.overwrite_database_service}</div>
                      )}
                      {rs.overwrite_volumes && rs.overwrite_volumes.length > 0 && (
                        <div className="ch-muted">覆盖卷：{rs.overwrite_volumes.join("、")}</div>
                      )}
                      {rs.downtime_services && rs.downtime_services.length > 0 && (
                        <div className="ch-muted">停机服务：{rs.downtime_services.join("、")}</div>
                      )}
                      {rs.partial_overwrite && (
                        <div style={{ color: "var(--danger-fg)", marginTop: 4 }}>
                          受影响卷：{rs.touched_volumes?.length ? rs.touched_volumes.join("、") : "无"} ·
                          数据库写入：{rs.database_touched ? "是" : "否"}
                          {rs.post_database_revision ? ` · 修订 ${rs.post_database_revision}` : ""}
                        </div>
                      )}
                    </td>
                    <td>
                      <div className="ch-mono" style={{ fontSize: 12 }}>环境修订 r{rs.expected_environment_revision}</div>
                      <IdChip value={rs.expected_sha256} />
                      {rs.plan_digest && (
                        <div className="ch-muted" style={{ fontSize: 11 }}>计划 <IdChip value={rs.plan_digest} /></div>
                      )}
                    </td>
                    <td>
                      <div>{rs.target_release_id ? <IdChip value={rs.target_release_id} /> : <span className="ch-muted">—</span>}</div>
                      <div className="ch-muted" style={{ fontSize: 12 }}>
                        迁移：{rs.post_database_revision ?? rs.target_database_revision ?? "无数据库"}
                      </div>
                    </td>
                    <td>
                      <TimeText value={rs.finished_at ?? rs.created_at} />
                      {rs.approved_by && <div className="ch-muted" style={{ fontSize: 12 }}>审批人 {rs.approved_by}</div>}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      {rs.status === "pending" && canApprove && (() => {
                        const rsLockKey = `env:${bindingId}:restore:${rs.restore_id}:approve`;
                        const rsBusy = approveRestoreAction.isRunning(rsLockKey) || hub.isBusy(rsLockKey);
                        return (
                          <ActionButton
                            size="sm"
                            variant="danger"
                            disabled={!hub.writable || rsBusy}
                            disabledReason={hub.whyCannot("maintenance.approve", rsLockKey)}
                            onClick={() => {
                              approveRestoreAction.clearError();
                              setApproveRestoreTarget(rs);
                            }}
                          >
                            {rsBusy ? "审批中…" : "审批还原"}
                          </ActionButton>
                        );
                      })()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <OfflineBackupViewer />

      <ModalShell
        open={!!restoreTarget}
        size="md"
        asForm
        onSubmit={e => {
          e.preventDefault();
          void submitRestore();
        }}
        busy={restoreBusy}
        dirty={!!restoreTarget && (restoreNote.trim() !== "" || restoreDowntimeAck)}
        onClose={() => {
          if (restoreBusy) return;
          setRestoreTarget(null);
          setRestoreDowntimeAck(false);
          setRestoreNote("");
          restoreAction.clearError();
        }}
        bodyClassName="ch-form-stack"
        title={
          <>
            <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            <span>发起环境数据还原</span>
          </>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={restoreBusy} onClick={requestClose}>取消</button>
            <button
              type="submit"
              className="ch-btn ch-btn-danger"
              disabled={restoreBusy || !restoreDowntimeAck}
            >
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
              { label: "当前环境修订号", value: <span className="ch-mono">r{environmentRevision}</span> },
              { label: "关联 Release", value: restoreTarget.release_id ? <IdChip value={restoreTarget.release_id} /> : "—" },
              { label: "数据库迁移版本", value: restoreTarget.database_revision ?? "无数据库" },
            ]} />
            <label className="ch-field">
              <span className="ch-field-label">还原说明（可选）</span>
              <input className="ch-input" maxLength={256} value={restoreNote} onChange={e => setRestoreNote(e.target.value)} placeholder="说明本次还原原因" />
            </label>
            <label className="ch-check" style={{ fontSize: 13 }}>
              <input type="checkbox" checked={restoreDowntimeAck} onChange={e => setRestoreDowntimeAck(e.target.checked)} />
              <span>我已核对备份 SHA-256 与环境修订号，确认还原期间会短暂停机并覆盖现有数据。</span>
            </label>
            {restoreAction.error && <ErrorNotice code={restoreAction.error} prefix="提交还原申请失败" />}
          </>
        )}
      </ModalShell>

      <ModalShell
        open={!!approveRestoreTarget}
        size="md"
        busy={approveRestoreBusy}
        dirty={false}
        onClose={() => {
          if (approveRestoreBusy) return;
          setApproveRestoreTarget(null);
          approveRestoreAction.clearError();
        }}
        bodyClassName="ch-form-stack"
        title={
          <>
            <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            <span>确认批准执行还原？</span>
          </>
        }
        footer={requestClose => (
          <>
            <button type="button" className="ch-btn" disabled={approveRestoreBusy} onClick={requestClose}>取消</button>
            <button type="button" className="ch-btn ch-btn-danger" disabled={approveRestoreBusy} onClick={() => { void confirmApproveRestore(); }}>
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
              { label: "环境修订", value: <span className="ch-mono">r{approveRestoreTarget.expected_environment_revision}</span> },
              {
                label: "覆盖数据库服务",
                value: approveRestoreTarget.overwrite_database_service ?? "不涉及数据库",
              },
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
            {approveRestoreAction.error && <ErrorNotice code={approveRestoreAction.error} prefix="审批还原失败" />}
          </>
        )}
      </ModalShell>

      <ModalShell
        open={!!deleteTarget}
        size="sm"
        asForm
        onSubmit={e => {
          e.preventDefault();
          void confirmDeleteBackup();
        }}
        busy={deleteBusy}
        dirty={!!deleteTarget && deleteReason.trim() !== ""}
        onClose={() => {
          if (deleteBusy) return;
          setDeleteTarget(null);
          setDeleteReason("");
          deleteAction.clearError();
        }}
        bodyClassName="ch-form-stack"
        title={
          <>
            <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            <span>确认删除该备份？</span>
          </>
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
            <p style={{ margin: 0 }}>删除后将清理目标节点的备份文件，无法再使用该备份还原。</p>
            <IdChip value={deleteTarget.backup_id} label="备份编号" />
            <label className="ch-field">
              <span className="ch-field-label">删除原因（可选）</span>
              <input className="ch-input" maxLength={256} value={deleteReason} onChange={e => setDeleteReason(e.target.value)} placeholder="例如 已过期清理" />
            </label>
            {deleteAction.error && <ErrorNotice code={deleteAction.error} prefix="删除备份失败" />}
          </>
        )}
      </ModalShell>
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
  return <OfflineBackupViewer embedded={embedded} />;
}
