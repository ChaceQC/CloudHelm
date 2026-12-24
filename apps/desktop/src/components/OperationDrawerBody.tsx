import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "../api";
import type { AppNavigation, OperationJumpTarget, OperationKind } from "../lib/navigation";
import { parseOperationSummary } from "../lib/operationSummary";
import type { Deployment, Json } from "../types";
import type { Hub } from "../useHub";
import { IconRefresh, IconSearch } from "./Icons";
import { PlanObservation } from "./PlanObservation";
import { PlanStepperSection } from "./PlanReviewSections";
import { Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const OP_KIND_LABELS: Record<OperationKind, string> = {
  build: "构建操作",
  workspace: "工作区操作",
  development: "开发环境操作",
  source: "源码导入",
  deployment: "部署操作",
};

const OP_OWNER_LABELS: Partial<Record<OperationKind, string>> = {
  build: "任务 ID",
  workspace: "工作区 ID",
  development: "开发环境 ID",
};

const needsOwner = (kind: OperationKind) => kind === "build" || kind === "workspace" || kind === "development";

export function OperationDrawerBody({
  hub,
  target,
  defaultTaskId,
  nav,
  onClose,
}: {
  hub: Hub;
  target: Omit<OperationJumpTarget, "nonce">;
  defaultTaskId: string;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const [kind, setKind] = useState<OperationKind>(target.kind);
  const [owner, setOwner] = useState(target.ownerId ?? (target.kind === "build" ? defaultTaskId : ""));
  const [operation, setOperation] = useState(target.operationId);
  const [result, setResult] = useState<{ kind: OperationKind; data: Json; operation: string; owner: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const lookup = (targetKind: OperationKind, targetOwner: string, targetOp: string) => {
    const project = hub.snapshot?.project.project_id;
    const cleanOp = targetOp.trim();
    const cleanOwner = targetOwner.trim();
    if (!project || !cleanOp) return;
    if (needsOwner(targetKind) && !cleanOwner) {
      setError(`查询${OP_KIND_LABELS[targetKind]}需要填写${OP_OWNER_LABELS[targetKind]}`);
      return;
    }
    setError("");
    setLoading(true);
    const id = encodeURIComponent(cleanOp);
    const route = targetKind === "build"
      ? `${taskPath(cleanOwner)}/builds/${id}`
      : targetKind === "workspace"
        ? `/api/workspaces/${encodeURIComponent(cleanOwner)}/operations/${id}`
        : targetKind === "development"
          ? `/api/development-environments/${encodeURIComponent(cleanOwner)}/operations/${id}`
          : objectPath(
            project,
            targetKind === "source" ? "source-imports" : cleanOp.startsWith("plan-") ? "deployment-plans" : "deployment-operations",
            cleanOp,
          );
    void hub.query<Json>(route).then(data => {
      setResult({ kind: targetKind, data, operation: cleanOp, owner: cleanOwner });
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setLoading(false));
  };

  useEffect(() => {
    const nextOwner = target.ownerId ?? (target.kind === "build" ? defaultTaskId : "");
    setKind(target.kind);
    setOwner(nextOwner);
    setOperation(target.operationId);
    setResult(null);
    setError("");
    if (target.autoQuery !== false && (!needsOwner(target.kind) || nextOwner.trim())) {
      lookup(target.kind, nextOwner, target.operationId);
    }
  }, [target.kind, target.ownerId, target.operationId, target.autoQuery, defaultTaskId]);

  const parsed = result ? parseOperationSummary(result.kind, result.data) : null;
  const state = parsed?.state ?? "";
  const isUnknown = state === "unknown" || state === "needs_reconciliation";

  return (
    <div className="ch-form-stack">
      <form
        className="ch-card-subtle ch-form-stack"
        onSubmit={e => {
          e.preventDefault();
          lookup(kind, owner, operation);
        }}
      >
        <div className="ch-preset-row">
          {(Object.entries(OP_KIND_LABELS) as [OperationKind, string][]).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`ch-preset-btn ${kind === k ? "active" : ""}`}
              onClick={() => { setKind(k); setError(""); }}
            >
              {label}
            </button>
          ))}
        </div>
        {needsOwner(kind) && (
          <label className="ch-field">
            <span className="ch-field-label">{OP_OWNER_LABELS[kind]}</span>
            <input
              className="ch-input ch-input-sm ch-input-mono"
              value={owner}
              onChange={e => setOwner(e.target.value)}
              maxLength={160}
              placeholder={`输入${OP_OWNER_LABELS[kind]}`}
            />
          </label>
        )}
        <label className="ch-field">
          <span className="ch-field-label">{kind === "deployment" ? "部署操作或计划 ID" : "操作 ID"}</span>
          <div style={{ display: "flex", gap: 6 }}>
            <input
              className="ch-input ch-input-sm ch-input-mono"
              value={operation}
              onChange={e => setOperation(e.target.value)}
              maxLength={160}
              placeholder="输入原操作 ID"
            />
            <button
              type="submit"
              className="ch-btn ch-btn-sm ch-btn-primary"
              disabled={!hub.snapshot || loading || !operation.trim() || (needsOwner(kind) && !owner.trim())}
            >
              <IconSearch size={12} />
              <span>{loading ? "查询中…" : "核对"}</span>
            </button>
          </div>
        </label>
      </form>

      {error && <ErrorNotice code={error} prefix="操作核对失败" />}

      {result && parsed && (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>{OP_KIND_LABELS[result.kind]}结果</strong>
              <StatusBadge value={state} />
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={loading}
              onClick={() => lookup(result.kind, result.owner, result.operation)}
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          </div>

          {isUnknown && (
            <Callout tone="warn" title="执行结果尚未确认">
              结果尚未返回，请稍后刷新查询，暂勿重复提交。
            </Callout>
          )}

          <KeyValueGrid
            items={[
              { label: "查询标识", value: <IdChip value={result.operation} /> },
              ...(parsed.operationId && parsed.operationId !== result.operation
                ? [{ label: "操作 ID", value: <IdChip value={parsed.operationId} /> }] : []),
              ...(parsed.taskId ? [{
                label: "关联任务",
                value: <IdChip value={parsed.taskId} onClick={() => { nav.openTask(parsed.taskId!); onClose(); }} />,
              }] : []),
              ...(parsed.planId ? [{
                label: "部署计划",
                value: <IdChip value={parsed.planId} onClick={() => { nav.openPlan(parsed.planId!); onClose(); }} />,
              }] : []),
              ...(parsed.releaseId ? [{
                label: "关联版本",
                value: <IdChip value={parsed.releaseId} onClick={() => { nav.openObject(parsed.releaseId!); onClose(); }} />,
              }] : []),
              ...(parsed.workspaceId ? [{ label: "工作区 ID", value: <IdChip value={parsed.workspaceId} /> }] : []),
              ...(parsed.environmentId ? [{ label: "开发环境 ID", value: <IdChip value={parsed.environmentId} /> }] : []),
              ...(parsed.targetId ? [{ label: "目标环境", value: <span className="ch-code-inline">{parsed.targetId}</span> }] : []),
              ...(parsed.action ? [{ label: "操作动作", value: <span className="ch-code-inline">{parsed.action}</span> }] : []),
              ...(parsed.code ? [{ label: "结果码", value: <span className="ch-code-inline">{parsed.code}</span> }] : []),
              ...(parsed.exitCode != null ? [{ label: "退出码", value: <span className="ch-mono">{parsed.exitCode}</span> }] : []),
              ...(parsed.acceptedAt ? [{ label: "受理时间", value: <TimeText value={parsed.acceptedAt} /> }] : []),
              ...(parsed.observedAt ? [{ label: "观察时间", value: <TimeText value={parsed.observedAt} /> }] : []),
              ...(parsed.closedAt ? [{ label: "结束时间", value: <TimeText value={parsed.closedAt} /> }] : []),
            ]}
          />

          {result.kind === "deployment" && (
            <>
              <PlanObservation deployment={result.data as Deployment} nav={nav} />
              <PlanStepperSection deployment={result.data as Deployment} />
            </>
          )}
          <JsonDrawer value={result.data} title="完整原始数据 JSON" defaultOpen={false} />
        </div>
      )}
    </div>
  );
}
