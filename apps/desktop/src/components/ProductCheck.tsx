import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { EngineeringRef, EnvironmentConfigFileRef } from "../types";
import type { Hub } from "../useHub";
import { ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export type ReleaseDraft = {
  build_operation_id: string;
  variant_digest: string;
  verification_refs: EngineeringRef[];
  verification_configuration: {
    config_revision_id: string;
    parameters: Record<string, string>;
    secret_refs: Record<string, string>;
    config_files?: Record<string, EnvironmentConfigFileRef>;
  };
};

type Check = {
  operation_id: string; task_id: string; subject_id: string; stage: string;
  state: "queued" | "running" | "failed" | "unknown" | "succeeded";
  reason_code: string | null; build_operation_id: string | null; report_id: string | null;
  passed_count: number | null; failed_count: number | null; release_request: ReleaseDraft | null;
};

const STAGES: Record<string, string> = {
  queued: "等待 Worker 接收",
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

export function useProductCheck(hub: Hub, taskId: string, subject: string, kind: "final" | "release") {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const base = kind === "release" ? `/api/projects/${encodeURIComponent(projectId)}` : taskPath(taskId);
  const queryPath = kind === "release" ? "release-validations" : "checks";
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
          `${base}/${queryPath}/${encodeURIComponent(subject)}`, () => !disposed,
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
  }, [hub.generation, taskId, projectId, base, queryPath, subject, allowed, revision]);

  async function start(body: Record<string, unknown>) {
    setError("");
    const result = await hub.command(`${base}/${kind === "release" ? "release-validations" : "final-verifications"}`, body);
    if (result.ok) {
      setLatest(result.receipt!.result as Check);
      refresh();
    } else if (result.error) setError(result.error);
  }
  return { run, active, start, refresh, error };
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
