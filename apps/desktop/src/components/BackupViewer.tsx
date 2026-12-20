import { useRef, useState } from "react";
import { formatLocalTime } from "../lib/format";
import { IconChevronDown } from "./Icons";
import { Callout, KeyValueGrid, TimeText } from "./Primitives";

const drillKinds = ["hub", "project", "ledger"] as const;
type Kind = keyof typeof scopes;
const scopes = {
  hub: {
    name: "Hub",
    status: "recovery_required",
    result: "已隔离，等待核对",
    impact: "对于 OCI 镜像，Hub 默认只备份索引，镜像内容需按节点另行备份。还原到新库和新目录后，保持 API 与 Worker 停止，核对旧进程、授权、工作流和执行器状态后再恢复服务。",
  },
  project: {
    name: "单项目",
    status: "isolated",
    result: "已还原到隔离库",
    impact: "只还原该项目的业务库和文件。切回此恢复点会丢失之后的新写入，需先验数、重配权限并取得审批。",
  },
  ledger: {
    name: "执行器账本",
    status: "review_only",
    result: "已还原，仅供盘查",
    impact: "旧账本仅供盘查，不能放回运行目录。用新身份接入，核对进程、容器、资源占用和维护锁。",
  },
  oci: {
    name: "OCI 镜像归档",
    status: "isolated",
    result: "已还原到隔离目录",
    impact: "还原只会在隔离目录中重建镜像归档。部署前还需确认目标节点，按发布记录核对镜像摘要，并完成部署审批。",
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
        { label: "完整性核验", value: point.verified !== undefined ? `核验通过 · ${point.verified} 秒`
          : point.restored !== undefined ? "还原时核验通过" : "未核对" },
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

export function BackupViewer() {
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
      setMessage("导入失败，原记录未变。请只提供一条完整的命令输出，不要导入私有清单。");
    }
  }

  return (
    <details className="ch-disclosure">
      <summary>离线查看备份与恢复演练<IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-form-stack">
        <p className="ch-field-hint">请导入 WSL 维护命令 list、verify、restore 或 p4_backup_drill 的 JSON 输出。内容仅在本页查看，不保存、不上传。请勿导入 manifest.json 或凭据。</p>
        <div className="ch-btn-group">
          <input type="file" ref={fileInput} hidden accept=".json" onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void load(file);
          }} />
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => fileInput.current?.click()}>导入 JSON 文件</button>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => {
            setPoints([]); setSelected(""); setDrill(undefined); setMessage("");
          }}>清空记录</button>
        </div>
        <input className="ch-input" aria-label="粘贴命令输出" placeholder="或在这里粘贴一条 JSON 输出" autoComplete="off" spellCheck={false}
          value="" onChange={event => void load(event.currentTarget.value)} />
        <div role="status" className="ch-field-hint">{message || "导入 list 会替换恢复点列表并清除之前的核验和还原记录。"}</div>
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
        <p className="ch-field-hint">此处只显示导入时提供的记录。请在 WSL 维护入口执行备份、核验与还原，实际还原前需重新核对可信摘要。</p>
        {drill ? <DrillResults drill={drill} /> : <span className="ch-muted">尚未导入隔离演练报告。</span>}
        <Callout tone="warn" title="生产保护状态：未保护">演练只验证临时数据，无法据此判断所选恢复点能否用于生产恢复。</Callout>
      </div>
    </details>
  );
}
