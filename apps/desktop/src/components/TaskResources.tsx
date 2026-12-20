import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { formatBytes, formatCpu } from "../lib/format";
import type { ResourceVector } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconRefresh } from "./Icons";
import { ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const allocationLabels = {
  reserved: "已预留", active: "占用中", releasing: "释放中", orphaned: "待核对", released: "已释放",
};
const receiptLabels = {
  accepted: "已接收", launching: "启动中", running: "运行中", unknown: "结果不明",
  closed_unstarted: "未启动，已关闭", stopped: "已停止",
};

interface Reservation {
  reserved_at: string;
  backend: string;
  allocation: {
    state: keyof typeof allocationLabels;
    identity: { reservation_id: string; operation_id: string; executor_instance_id: string; host_resource_pool_id: string };
    accounted_vector: ResourceVector & { heavy_slots: number; preview_slots: number };
  };
  receipt_sequence: number;
  receipt_state: keyof typeof receiptLabels | null;
  disk_reclaimed: boolean | null;
  disk_remaining_bytes: number | null;
}

function ReservationCard({ row }: { row: Reservation }) {
  const { state, identity, accounted_vector: held } = row.allocation;
  const storage = row.backend === "linux-development-storage-r1";
  const last = row.receipt_state;
  const report = last === "running" && storage ? "工作盘已分配" : last && receiptLabels[last];
  const charges = [
    held.cpu_millicores && `CPU ${formatCpu(held.cpu_millicores)}`,
    held.memory_mib && `内存 ${held.memory_mib} MiB`,
    held.disk_bytes && `磁盘 ${formatBytes(held.disk_bytes)}`,
    held.pids && `PID ${held.pids}`,
    held.heavy_slots && `重执行槽 ${held.heavy_slots}`,
    held.preview_slots && `预览槽 ${held.preview_slots}`,
  ].filter(Boolean).join(" · ");

  let advice;
  if (state === "released") {
    advice = row.disk_reclaimed ? "磁盘已回收，无需继续核对。" : "额度已释放。";
  } else if (last === "stopped") {
    advice = row.disk_remaining_bytes == null
      ? "磁盘回收量尚未确认，仍保留原磁盘额度。请在原宿主核对工作盘和缓存。"
      : `上次确认仍保留 ${formatBytes(row.disk_remaining_bytes)}。请核对保留文件和磁盘回收情况。`;
  } else if (state === "orphaned") {
    advice = "未确认执行结果，额度继续保留。请恢复原 Runner 连接，按原预留 ID 核对账本和进程，避免重复启动。";
  } else if (state === "releasing") {
    advice = "停止结果尚未确认。请按原预留 ID 核对进程组是否已全部退出。";
  } else if (state === "active" && storage) {
    advice = "共享工作盘按整盘计入额度。请核对工作盘用途，进程结束后保留的数据仍占磁盘。";
  } else {
    advice = "尚未确认释放。请按原预留 ID 查询执行器，再决定是否继续调度。";
  }

  return (
    <div className="ch-card">
      <div className="ch-btn-group">
        <StatusBadge value={state} label={allocationLabels[state]} />
        <IdChip value={identity.operation_id} label="来源操作" />
        <span className="ch-muted">预留于 <TimeText value={row.reserved_at} /></span>
      </div>
      <KeyValueGrid items={[
        { label: "执行器", value: <IdChip value={identity.executor_instance_id} /> },
        { label: "宿主资源池", value: <IdChip value={identity.host_resource_pool_id} /> },
        { label: "预留 ID", value: <IdChip value={identity.reservation_id} /> },
        { label: "Runner 上次上报", value: report ? `${report} · 序号 ${row.receipt_sequence}` : "尚未收到上报" },
      ]} />
      <div className="ch-tabular">仍占额度　{charges || "无"}</div>
      <span className="ch-muted">{advice}</span>
    </div>
  );
}

export function TaskResources({ hub, taskId }: { hub: Hub; taskId: string }) {
  const [open, setOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [rows, setRows] = useState<Reservation[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    let current = true;
    setRows(null);
    setError("");
    void hub.query<Reservation[]>(`${taskPath(taskId)}/resource-reservations`, () => current)
      .then(setRows)
      .catch(reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { current = false; };
  }, [taskId, open, refresh, hub.snapshot?.captured_at]);
  const loading = !rows && !error;
  const held = rows?.filter(row => row.allocation.state !== "released") ?? [];
  const released = rows?.filter(row => row.allocation.state === "released") ?? [];

  return (
    <details className="ch-disclosure" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Runner 资源占用<IconChevronDown size={14} /></summary>
      {open && <div className="ch-disclosure-body ch-form-stack">
        <div className="ch-section-head">
          <span className="ch-muted">这里只显示 Hub 已收到的记录，无法判断 Runner 当前是否在线。</span>
          <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setRefresh(n => n + 1)}>
            <IconRefresh size={12} />{loading ? "读取中…" : "刷新占用"}
          </button>
        </div>
        {error && <ErrorNotice code={error} prefix="读取资源占用失败" />}
        {rows?.length === 128 && <span className="ch-muted">最多显示 128 条，优先列出尚未释放的预留。</span>}
        {rows && !held.length && <span>当前任务没有尚未释放的资源预留。</span>}
        {held.map(row => <ReservationCard key={row.allocation.identity.reservation_id} row={row} />)}
        {released.length > 0 && <details className="ch-disclosure">
          <summary>已释放的预留（{released.length}）<IconChevronDown size={14} /></summary>
          <div className="ch-disclosure-body ch-form-stack">
            {released.map(row => <ReservationCard key={row.allocation.identity.reservation_id} row={row} />)}
          </div>
        </details>}
      </div>}
    </details>
  );
}
