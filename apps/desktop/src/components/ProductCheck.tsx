import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { ReleaseValidationListView, ReleaseValidationRecord } from "../types";
import type { Hub } from "../useHub";
import { ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export type ReleaseDraft = {
  validation_operation_id: string;
  delivery_id?: string | null;
  validation: ReleaseValidationRecord;
};

type Check = {
  operation_id: string; task_id: string; subject_id: string; stage: string;
  state: "queued" | "running" | "failed" | "unknown" | "succeeded";
  reason_code: string | null; build_operation_id: string | null; report_id: string | null;
  passed_count: number | null; failed_count: number | null;
};

const STAGES: Record<string, string> = {
  queued: "等待 Worker 接收",
  running: "正在验证服务镜像与运行健康状态",
  finished: "验证结束",
  building: "构建最终集成版本",
  fixing: "核对制品并固定候选",
  preparing: "启动隔离验收实例",
  commands: "执行项目验收命令",
  http_checks: "执行 HTTP 接口检查",
  build: "执行构建阶段",
  migrate: "执行数据库迁移",
  e2e: "执行端到端测试",
  smoke: "执行冒烟测试",
  cleaning: "清理验收实例",
  reporting: "生成正式报告",
  checking_inputs: "核对构建和合入证据",
  reserving_resources: "预留运行资源",
  artifact_prepare: "核验并加载服务镜像",
  runtime_input_check: "核对运行配置",
  node_runtime: "在构建节点上验证镜像和服务健康状态",
  database_migrate: "执行数据库迁移和后置检查",
  service_update: "启动项目服务",
  health_verify: "持续检查服务健康状态",
  cleanup: "回收验证环境",
  recording_evidence: "登记运行证据",
};

export function useProductCheck(hub: Hub, taskId: string, subject: string, _kind: "final" = "final") {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const base = taskPath(taskId);
  const [latest, setLatest] = useState<Check | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const current = useRef(hub);
  current.current = hub;
  const run = latest?.subject_id === subject && latest.task_id === taskId ? latest : null;
  const active = run?.state === "queued" || run?.state === "running";
  const refresh = () => setRevision(v => v + 1);
  const allowed = hub.snapshot?.available_actions.includes("operation.query") && hub.connection !== "offline";
  useEffect(() => {
    setError("");
    if (!subject || !taskId || !projectId || !allowed) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const { run } = await current.current.query<{ run: Check | null }>(
          `${base}/checks/${encodeURIComponent(subject)}`, () => !disposed,
        );
        if (disposed) return;
        setLatest(run);
        if (run?.state === "queued" || run?.state === "running") timer = setTimeout(poll, 2500);
      } catch (reason) {
        if (!disposed && !sessionChanged(reason)) setError(codeOf(reason));
      }
    }
    void poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [hub.generation, taskId, projectId, base, subject, allowed, revision]);

  async function start(body: Record<string, unknown>) {
    setError("");
    const result = await hub.command(`${base}/final-verifications`, body);
    if (result.ok) {
      setLatest(result.receipt!.result as Check);
      refresh();
    } else if (result.error) setError(result.error);
  }
  return { run, active, start, refresh, error };
}

/** 独立发布验证查询与启动钩子，按 operation_id 或 build_operation_id 追踪，不要求绑定任务。 */
export function useReleaseValidation(hub: Hub, buildOperationId?: string) {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const base = projectId ? `/api/projects/${encodeURIComponent(projectId)}/release-validations` : "";
  const [trackedOpId, setTrackedOpId] = useState("");
  const [record, setRecord] = useState<ReleaseValidationRecord | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const current = useRef(hub);
  current.current = hub;

  useEffect(() => {
    setTrackedOpId("");
    setRecord(null);
    setError("");
  }, [projectId, buildOperationId]);

  const active = record?.state === "queued" || record?.state === "running";
  const refresh = () => setRevision(v => v + 1);
  const allowed = Boolean(
    hub.snapshot?.available_actions.includes("operation.query")
    && hub.connection !== "offline"
    && base,
  );

  useEffect(() => {
    setError("");
    if (!allowed || (!trackedOpId && !buildOperationId)) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        let next: ReleaseValidationRecord | null = null;
        if (trackedOpId) {
          next = await current.current.query<ReleaseValidationRecord>(
            `${base}/${encodeURIComponent(trackedOpId)}`,
            () => !disposed,
          );
        } else if (buildOperationId) {
          const list = await current.current.query<ReleaseValidationListView>(
            `${base}?build_operation_id=${encodeURIComponent(buildOperationId)}`,
            () => !disposed,
          );
          next = list.items.find(item => !item.revoked_at) ?? list.items[0] ?? null;
          if (next && !disposed) setTrackedOpId(next.operation_id);
        }
        if (disposed) return;
        setRecord(next);
        if (next && (next.state === "queued" || next.state === "running")) {
          timer = setTimeout(poll, 2500);
        }
      } catch (reason) {
        if (!disposed && !sessionChanged(reason)) setError(codeOf(reason));
      }
    }
    void poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [hub.generation, base, trackedOpId, buildOperationId, allowed, revision]);

  async function start(body: Record<string, unknown>) {
    if (!base) return;
    setError("");
    const result = await hub.command(base, body);
    if (result.ok && result.receipt?.result) {
      const next = result.receipt.result as unknown as ReleaseValidationRecord;
      if (next.operation_id) {
        setTrackedOpId(next.operation_id);
        setRecord(next);
      }
      refresh();
    } else if (result.error) {
      setError(result.error);
    }
  }

  return { record, active, start, refresh, error };
}

export function CheckProgress({ check }: { check: ReturnType<typeof useProductCheck> }) {
  const { run, error, refresh } = check;
  return <>
    {run && <div className="ch-btn-group">
      <StatusBadge value={run.state} />
      <span>{STAGES[run.stage] ?? run.stage}</span>
      <IdChip value={run.operation_id} label="验证操作" />
      {run.passed_count !== null && <span>通过 {run.passed_count} 项，失败 {run.failed_count} 项</span>}
    </div>}
    {(run?.reason_code || error) && <ErrorNotice code={error || run!.reason_code!}
      action={<button type="button" className="ch-btn ch-btn-sm" onClick={refresh}>查询原操作</button>} />}
  </>;
}

export function ReleaseValidationProgress({
  validation,
}: {
  validation: ReturnType<typeof useReleaseValidation>;
}) {
  const { record, error, refresh } = validation;
  return <>
    {record && (
      <div className="ch-btn-group">
        <StatusBadge value={record.state} />
        <span>{STAGES[record.stage] ?? record.stage}</span>
        <IdChip value={record.operation_id} label="发布验证" />
        {record.revoked_at && (
          <span className="ch-muted">
            已撤销{record.revoked_reason ? `（${record.revoked_reason}）` : ""}
          </span>
        )}
      </div>
    )}
    {(record?.reason_code || error) && (
      <ErrorNotice
        code={error || record!.reason_code!}
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={refresh}>查询原操作</button>}
      />
    )}
  </>;
}
