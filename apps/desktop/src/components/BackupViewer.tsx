import { useEffect, useRef, useState, type FormEvent } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatBytes, formatLocalTime } from "../lib/format";
import type {
  BackupListView,
  BackupOperationView,
  RestoreListView,
  RestoreOperationView,
} from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconChevronDown, IconClose, IconDatabase, IconPlus, IconRefresh, IconTrash } from "./Icons";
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
        ...(point.recoveryId ? [{ label: "Hub 恢复编号", value: point.recoveryId }] : []),
      ]} />
      <div className="ch-field-hint">清单 SHA-256 <span className="ch-mono" style={{ overflowWrap: "anywhere" }}>{point.digest}</span></div>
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
            setPoints([]); setSelected(""); setDrill(undefined); setMessage("");
          }}
        >
          清空
        </button>
      </div>
      <input
        className="ch-input"
        aria-label="粘贴命令输出"
        placeholder="或在这里粘贴一条 JSON 输出"
        autoComplete="off"
        spellCheck={false}
        value=""
        onChange={event => void load(event.currentTarget.value)}
      />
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
  running: "备份中",
  succeeded: "备份成功",
  failed: "备份失败",
  unknown: "结果待核对",
  deleted: "已删除",
};

const RESTORE_STATUS_LABELS: Record<RestoreOperationView["status"], string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  running: "还原中",
  succeeded: "还原成功",
  failed: "还原失败",
  unknown: "结果待核对",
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
  const [backups, setBackups] = useState<BackupListView | null>(null);
  const [restores, setRestores] = useState<RestoreOperationView[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);

  // 新建备份表单
  const [note, setNote] = useState("");
  const [includeDatabase, setIncludeDatabase] = useState(true);
  const [includeVolumes, setIncludeVolumes] = useState(true);
  const [creating, setCreating] = useState(false);

  // 各类确认弹窗
  const [actionError, setActionError] = useState("");
  const [busyId, setBusyId] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<BackupOperationView | null>(null);
  const [deleteReason, setDeleteReason] = useState("");
  const [restoreTarget, setRestoreTarget] = useState<BackupOperationView | null>(null);
  const [restoreEnvRev, setRestoreEnvRev] = useState(String(environmentRevision));
  const [restoreDowntimeAck, setRestoreDowntimeAck] = useState(false);
  const [restoreNote, setRestoreNote] = useState("");
  const [approveRestoreTarget, setApproveRestoreTarget] = useState<RestoreOperationView | null>(null);

  useEffect(() => {
    setRestoreEnvRev(String(environmentRevision));
  }, [environmentRevision]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError("");
    void Promise.all([
      hub.query<BackupListView>(`${basePath}/backups`, () => active),
      hub.query<RestoreListView>(`${basePath}/restores`, () => active),
    ])
      .then(([bk, rs]) => {
        if (!active) return;
        setBackups(bk);
        setRestores(rs.items ?? []);
      })
      .catch(reason => {
        if (!sessionChanged(reason) && active) setLoadError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [basePath, hub.snapshot?.captured_at, reload]);

  const canManage = backups?.can_manage ?? hub.can("project.manage");
  const canApprove = backups?.can_approve ?? hub.can("deployment.approve");

  const createBackup = async (e: FormEvent) => {
    e.preventDefault();
    if (!canManage || creating) return;
    if (!includeDatabase && !includeVolumes) {
      setActionError("请至少勾选「包含数据库」或「包含数据卷」。");
      return;
    }
    setActionError("");
    setCreating(true);
    const outcome = await hub.command(`${basePath}/backups`, {
      note: note.trim() || null,
      include_database: includeDatabase,
      include_volumes: includeVolumes,
    });
    setCreating(false);
    if (outcome.ok) {
      setNote("");
      setReload(n => n + 1);
    } else if (outcome.error) {
      setActionError(outcome.error);
    }
  };

  const approveBackup = async (backup: BackupOperationView) => {
    setActionError("");
    setBusyId(backup.backup_id);
    const outcome = await hub.command(`${basePath}/backups/${encodeURIComponent(backup.backup_id)}/approve`, {
      backup_id: backup.backup_id,
    });
    setBusyId("");
    if (outcome.ok) setReload(n => n + 1);
    else if (outcome.error) setActionError(outcome.error);
  };

  const confirmDeleteBackup = async () => {
    if (!deleteTarget) return;
    setActionError("");
    setBusyId(deleteTarget.backup_id);
    const outcome = await hub.command(`${basePath}/backups/${encodeURIComponent(deleteTarget.backup_id)}/delete`, {
      reason: deleteReason.trim() || null,
    });
    setBusyId("");
    setDeleteTarget(null);
    setDeleteReason("");
    if (outcome.ok) setReload(n => n + 1);
    else if (outcome.error) setActionError(outcome.error);
  };

  const submitRestore = async () => {
    if (!restoreTarget || !restoreTarget.sha256_digest || !restoreDowntimeAck) return;
    const rev = Number(restoreEnvRev);
    if (!Number.isInteger(rev) || rev < 0) {
      setActionError("请输入有效的目标环境修订号。");
      return;
    }
    setActionError("");
    setBusyId(restoreTarget.backup_id);
    const outcome = await hub.command(`${basePath}/backups/${encodeURIComponent(restoreTarget.backup_id)}/restore`, {
      expected_sha256: restoreTarget.sha256_digest,
      expected_environment_revision: rev,
      acknowledge_downtime: true,
      note: restoreNote.trim() || null,
    });
    setBusyId("");
    setRestoreTarget(null);
    setRestoreDowntimeAck(false);
    setRestoreNote("");
    if (outcome.ok) setReload(n => n + 1);
    else if (outcome.error) setActionError(outcome.error);
  };

  const confirmApproveRestore = async () => {
    if (!approveRestoreTarget) return;
    setActionError("");
    setBusyId(approveRestoreTarget.restore_id);
    const outcome = await hub.command(
      `${basePath}/restores/${encodeURIComponent(approveRestoreTarget.restore_id)}/approve`,
      { expected_sha256: approveRestoreTarget.expected_sha256 },
    );
    setBusyId("");
    setApproveRestoreTarget(null);
    if (outcome.ok) setReload(n => n + 1);
    else if (outcome.error) setActionError(outcome.error);
  };

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <IconDatabase size={15} />
          <strong>{envName ? `「${envName}」在线备份与还原` : "环境在线备份与还原"}</strong>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setReload(n => n + 1)}>
          <IconRefresh size={12} />
          <span>刷新</span>
        </button>
      </div>

      {loadError && <ErrorNotice code={loadError} prefix="查询环境备份或还原记录失败" />}
      {actionError && <ErrorNotice code={actionError} prefix="备份或还原操作失败" />}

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
                disabledReason={hub.whyCannot()}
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
                      <div className="ch-muted" style={{ fontSize: 11 }}>
                        <TimeText value={bk.completed_at ?? bk.created_at} />
                      </div>
                    </td>
                    <td>
                      <StatusBadge value={bk.status} label={BACKUP_STATUS_LABELS[bk.status]} />
                      {bk.reason_code && <div className="ch-muted" style={{ fontSize: 11 }}>{bk.reason_code}</div>}
                    </td>
                    <td>
                      <div className="ch-mono">{formatBytes(bk.size_bytes)}</div>
                      {bk.sha256_digest && <IdChip value={bk.sha256_digest} />}
                    </td>
                    <td>
                      <div>{bk.release_id ? <IdChip value={bk.release_id} /> : <span className="ch-muted">—</span>}</div>
                      <div className="ch-muted" style={{ fontSize: 11 }}>
                        迁移：{bk.database_revision ?? "无数据库"}
                      </div>
                    </td>
                    <td>
                      {bk.note && <div style={{ fontSize: 12 }}>{bk.note}</div>}
                      {bk.entries.length > 0 && (
                        <div className="ch-muted" style={{ fontSize: 11 }}>
                          {bk.entries.map(e => `${e.name} (${formatBytes(e.size_bytes)})`).join("、")}
                        </div>
                      )}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                        {bk.status === "pending" && canApprove && (
                          <ActionButton
                            size="sm"
                            variant="primary"
                            disabled={!hub.writable || busyId === bk.backup_id}
                            disabledReason={hub.whyCannot()}
                            onClick={() => void approveBackup(bk)}
                          >
                            {busyId === bk.backup_id ? "审批中…" : "审批备份"}
                          </ActionButton>
                        )}
                        {bk.status === "succeeded" && bk.sha256_digest && canManage && (
                          <ActionButton
                            size="sm"
                            disabled={!hub.writable || busyId === bk.backup_id}
                            disabledReason={hub.whyCannot()}
                            onClick={() => {
                              setRestoreTarget(bk);
                              setRestoreEnvRev(String(environmentRevision));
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
                            disabled={!hub.writable || busyId === bk.backup_id}
                            disabledReason={hub.whyCannot()}
                            onClick={() => {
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
                      <div className="ch-muted" style={{ fontSize: 11 }}>备份 <IdChip value={rs.backup_id} /></div>
                    </td>
                    <td>
                      <StatusBadge value={rs.status} label={RESTORE_STATUS_LABELS[rs.status]} />
                      {rs.reason_code && <div className="ch-muted" style={{ fontSize: 11 }}>{rs.reason_code}</div>}
                    </td>
                    <td>
                      <div className="ch-mono" style={{ fontSize: 11 }}>环境修订 r{rs.expected_environment_revision}</div>
                      <IdChip value={rs.expected_sha256} />
                    </td>
                    <td>
                      <div>{rs.target_release_id ? <IdChip value={rs.target_release_id} /> : <span className="ch-muted">—</span>}</div>
                      <div className="ch-muted" style={{ fontSize: 11 }}>
                        迁移：{rs.target_database_revision ?? "无数据库"}
                      </div>
                    </td>
                    <td>
                      <TimeText value={rs.finished_at ?? rs.created_at} />
                      {rs.approved_by && <div className="ch-muted" style={{ fontSize: 11 }}>审批人 {rs.approved_by}</div>}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      {rs.status === "pending" && canApprove && (
                        <ActionButton
                          size="sm"
                          variant="danger"
                          disabled={!hub.writable || busyId === rs.restore_id}
                          disabledReason={hub.whyCannot()}
                          onClick={() => setApproveRestoreTarget(rs)}
                        >
                          {busyId === rs.restore_id ? "审批中…" : "审批还原"}
                        </ActionButton>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <OfflineBackupViewer />

      {restoreTarget && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="发起环境还原"
          onClick={e => { if (e.target === e.currentTarget && !busyId) setRestoreTarget(null); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
                <span>发起环境数据还原</span>
              </h2>
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" disabled={!!busyId} aria-label="关闭" onClick={() => setRestoreTarget(null)}>
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <Callout tone="warn">
                还原会用所选备份覆盖当前环境的数据卷和数据库内容，期间服务将短暂停机，且需有审批权限的用户再次确认才会执行。
              </Callout>
              <KeyValueGrid items={[
                { label: "备份编号", value: <IdChip value={restoreTarget.backup_id} /> },
                { label: "核对 SHA-256", value: <IdChip value={restoreTarget.sha256_digest} full /> },
                { label: "关联 Release", value: restoreTarget.release_id ?? "—" },
                { label: "数据库迁移版本", value: restoreTarget.database_revision ?? "无数据库" },
              ]} />
              <label className="ch-field">
                <span className="ch-field-label">当前环境修订号核对（expected_environment_revision）</span>
                <input
                  className="ch-input ch-input-mono"
                  type="number"
                  min={0}
                  required
                  value={restoreEnvRev}
                  onChange={e => setRestoreEnvRev(e.target.value)}
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">还原说明（可选）</span>
                <input className="ch-input" maxLength={256} value={restoreNote} onChange={e => setRestoreNote(e.target.value)} placeholder="说明本次还原原因" />
              </label>
              <label className="ch-check" style={{ fontSize: 13 }}>
                <input type="checkbox" checked={restoreDowntimeAck} onChange={e => setRestoreDowntimeAck(e.target.checked)} />
                <span>我已核对备份 SHA-256 与环境修订号，确认还原期间会短暂停机并覆盖现有数据。</span>
              </label>
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={!!busyId} onClick={() => setRestoreTarget(null)}>取消</button>
              <button
                type="button"
                className="ch-btn ch-btn-danger"
                disabled={!!busyId || !restoreDowntimeAck}
                onClick={() => void submitRestore()}
              >
                {busyId ? "提交中…" : "提交还原申请"}
              </button>
            </div>
          </div>
        </div>
      )}

      {approveRestoreTarget && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="审批环境还原"
          onClick={e => { if (e.target === e.currentTarget && !busyId) setApproveRestoreTarget(null); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
                <span>确认批准执行还原？</span>
              </h2>
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" disabled={!!busyId} aria-label="关闭" onClick={() => setApproveRestoreTarget(null)}>
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <p style={{ margin: 0 }}>批准后将立即向目标节点下发还原作业，覆盖当前环境数据。</p>
              <KeyValueGrid items={[
                { label: "还原编号", value: <IdChip value={approveRestoreTarget.restore_id} /> },
                { label: "来源备份", value: <IdChip value={approveRestoreTarget.backup_id} /> },
                { label: "核对 SHA-256", value: <IdChip value={approveRestoreTarget.expected_sha256} full /> },
                { label: "环境修订", value: `r${approveRestoreTarget.expected_environment_revision}` },
              ]} />
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={!!busyId} onClick={() => setApproveRestoreTarget(null)}>取消</button>
              <button type="button" className="ch-btn ch-btn-danger" disabled={!!busyId} onClick={() => void confirmApproveRestore()}>
                {busyId ? "审批中…" : "确认批准还原"}
              </button>
            </div>
          </div>
        </div>
      )}

      {deleteTarget && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="删除备份"
          onClick={e => { if (e.target === e.currentTarget && !busyId) setDeleteTarget(null); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title">删除备份 {deleteTarget.backup_id}？</h2>
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" disabled={!!busyId} aria-label="关闭" onClick={() => setDeleteTarget(null)}>
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <p style={{ margin: 0 }}>删除后将清理目标节点的备份文件，无法再使用该备份还原。</p>
              <label className="ch-field">
                <span className="ch-field-label">删除原因（可选）</span>
                <input className="ch-input" maxLength={256} value={deleteReason} onChange={e => setDeleteReason(e.target.value)} placeholder="例如 已过期清理" />
              </label>
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={!!busyId} onClick={() => setDeleteTarget(null)}>取消</button>
              <button type="button" className="ch-btn ch-btn-danger" disabled={!!busyId} onClick={() => void confirmDeleteBackup()}>
                {busyId ? "删除中…" : "确认删除"}
              </button>
            </div>
          </div>
        </div>
      )}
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
