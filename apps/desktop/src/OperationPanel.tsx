import { useEffect, useRef, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "./api";
import { IconRefresh, IconSearch } from "./components/Icons";
import { Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { shortenId } from "./lib/format";
import type { AppNavigation, OperationJumpTarget, OperationKind } from "./lib/navigation";
import type { Json } from "./types";
import type { Hub } from "./useHub";

const KIND_LABELS: Record<OperationKind, string> = {
  build: "构建操作",
  workspace: "工作区操作",
  development: "开发环境操作",
  source: "源码导入",
  deployment: "部署（按计划 ID）",
};

const OWNER_LABELS: Partial<Record<OperationKind, string>> = {
  build: "Task ID",
  workspace: "Workspace ID",
  development: "开发环境 ID",
};

interface QueryHistoryItem {
  id: string;
  kind: OperationKind;
  owner: string;
  operation: string;
  state: string;
  queriedAt: string;
}

export interface ParsedOperationSummary {
  state: string;
  operationId?: string;
  taskId?: string;
  workspaceId?: string;
  environmentId?: string;
  planId?: string;
  buildRunId?: string;
  sourceId?: string;
  baseCommit?: string;
  targetId?: string;
  releaseId?: string;
  action?: string;
  code?: string;
  closure?: string;
  exitCode?: number | null;
  contentVerified?: boolean;
  applicable?: boolean;
  envState?: string;
  environmentRevision?: number;
  acceptedAt?: string;
  observedAt?: string;
  closedAt?: string;
  approvedAt?: string;
}

const asJson = (value: unknown): Json | undefined =>
  value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : undefined;
const asStr = (value: unknown): string | undefined =>
  typeof value === "string" && value.length > 0 ? value : undefined;

export function parseOperationSummary(kind: OperationKind, data: Json): ParsedOperationSummary {
  if (kind === "development") {
    const res = asJson(data.result);
    const obs = asJson(data.observation);
    return {
      state: asStr(data.operation_state) ?? "unknown",
      operationId: asStr(res?.operation_id),
      taskId: asStr(res?.task_id),
      workspaceId: asStr(res?.workspace_id),
      environmentId: asStr(res?.environment_id) ?? asStr(obs?.environment_id),
      action: asStr(res?.action),
      code: asStr(obs?.failure_code) ?? asStr(res?.code),
      envState: asStr(obs?.state),
      acceptedAt: asStr(data.accepted_at),
      closedAt: asStr(data.closed_at),
    };
  }
  if (kind === "build") {
    const rec = asJson(data.record);
    const execObs = asJson(asJson(data.execution)?.observation);
    const content = asJson(data.content);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(rec?.operation_id),
      taskId: asStr(rec?.task_id),
      buildRunId: asStr(rec?.build_run_id),
      contentVerified: typeof data.content_verified === "boolean" ? data.content_verified : undefined,
      closure: asStr(execObs?.closure),
      exitCode: typeof execObs?.exit_code === "number" ? execObs.exit_code : null,
      acceptedAt: asStr(rec?.accepted_at),
      observedAt: asStr(execObs?.observed_at) ?? asStr(content?.observed_at),
    };
  }
  if (kind === "workspace") {
    const res = asJson(data.result);
    const reg = asJson(data.registration);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(res?.operation_id),
      taskId: asStr(res?.task_id),
      workspaceId: asStr(res?.workspace_id),
      action: asStr(res?.kind) ?? asStr(res?.action),
      code: asStr(res?.code),
      applicable: typeof reg?.applicable === "boolean" ? reg.applicable : undefined,
      acceptedAt: asStr(data.accepted_at),
    };
  }
  if (kind === "source") {
    const src = asJson(data.source);
    const reg = asJson(data.registration);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(data.operation_id),
      code: asStr(data.code),
      sourceId: asStr(src?.source_id),
      baseCommit: asStr(src?.base_commit),
      acceptedAt: asStr(data.accepted_at),
      observedAt: asStr(reg?.observed_at),
    };
  }
  const planObj = asJson(data.plan);
  const planVal = asJson(planObj?.value);
  const binding = asJson(planVal?.binding);
  const approval = asJson(data.approval);
  return {
    state: asStr(data.status) ?? "unknown",
    planId: asStr(planObj?.object_id),
    operationId: asStr(data.operation_id),
    targetId: asStr(binding?.target_id),
    releaseId: asStr(planVal?.release_id),
    environmentRevision: typeof data.environment_revision === "number" ? data.environment_revision : undefined,
    approvedAt: asStr(approval?.approved_at),
  };
}

export function OperationPanel({
  hub,
  taskId,
  jumpTarget,
  nav,
}: {
  hub: Hub;
  taskId: string;
  jumpTarget: OperationJumpTarget | null;
  nav: AppNavigation;
}) {
  const [kind, setKind] = useState<OperationKind>("build");
  const [owner, setOwner] = useState(taskId);
  const [operation, setOperation] = useState("");
  const [result, setResult] = useState<{ kind: OperationKind; data: Json; mappedFrom?: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<QueryHistoryItem[]>([]);
  const lastNonce = useRef(0);

  const needsOwner = (k: OperationKind) => k === "build" || k === "workspace" || k === "development";

  const executeLookup = (targetKind: OperationKind, targetOwner: string, targetOp: string) => {
    const project = hub.snapshot?.project.project_id;
    let cleanOp = targetOp.trim();
    const cleanOwner = targetOwner.trim();
    if (!project || !cleanOp) return;
    if (needsOwner(targetKind) && !cleanOwner) {
      setError(`查询${KIND_LABELS[targetKind]}需要填写 ${OWNER_LABELS[targetKind]}`);
      return;
    }

    let mappedFrom: string | undefined;
    if (targetKind === "deployment" && !cleanOp.startsWith("plan-")) {
      const matched = hub.snapshot?.objects.find(o => o.kind === "plan" && o.operation_id === cleanOp);
      if (matched) {
        mappedFrom = cleanOp;
        cleanOp = matched.object_id;
        setOperation(cleanOp);
      } else if (cleanOp.startsWith("deployment-")) {
        setResult(null);
        setError("部署查询路由须提供 Plan ID；当前项目快照中未匹配到该部署 Operation ID 对应的固定计划。");
        return;
      }
    }

    setError("");
    setResult(null);
    setLoading(true);
    const id = encodeURIComponent(cleanOp);
    const route = targetKind === "build"
      ? `${taskPath(cleanOwner)}/builds/${id}`
      : targetKind === "workspace"
        ? `/api/workspaces/${encodeURIComponent(cleanOwner)}/operations/${id}`
        : targetKind === "development"
          ? `/api/development-environments/${encodeURIComponent(cleanOwner)}/operations/${id}`
          : objectPath(project, targetKind === "source" ? "source-imports" : "deployment-plans", cleanOp);

    void hub.query<Json>(route).then(data => {
      const parsed = parseOperationSummary(targetKind, data);
      setResult({ kind: targetKind, data, mappedFrom });
      const entryKey = `${targetKind}:${cleanOwner}:${cleanOp}`;
      setHistory(prev => [
        { id: entryKey, kind: targetKind, owner: cleanOwner, operation: cleanOp, state: parsed.state, queriedAt: new Date().toISOString() },
        ...prev.filter(item => item.id !== entryKey),
      ].slice(0, 15));
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => {
      setLoading(false);
    });
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    const nextKind = jumpTarget.kind;
    const nextOwner = jumpTarget.ownerId ?? (nextKind === "build" ? taskId : "");
    const nextOp = jumpTarget.operationId;
    setKind(nextKind);
    setOwner(nextOwner);
    setOperation(nextOp);
    setError("");
    setResult(null);
    if (jumpTarget.autoQuery && (!needsOwner(nextKind) || nextOwner.trim())) {
      executeLookup(nextKind, nextOwner, nextOp);
    }
  }, [jumpTarget?.nonce]);

  const parsedResult = result ? parseOperationSummary(result.kind, result.data) : null;
  const resultState = parsedResult?.state ?? "";
  const isUnknown = resultState === "unknown" || resultState === "needs_reconciliation";

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>原操作查询与状态核对</h1>
          <p className="ch-muted">
            按原业务身份查询真实执行与物理状态；`unknown` / `needs_reconciliation` 保持待核对，不转为失败或自动重放。
          </p>
        </div>
      </div>

      <div className="ch-op-grid">
        <div style={{ display: "flex", flexDirection: "column", gap: 14, minWidth: 0 }}>
          <form
            className="ch-card"
            onSubmit={e => {
              e.preventDefault();
              executeLookup(kind, owner, operation);
            }}
          >
            <div className="ch-preset-row" role="group" aria-label="选择操作类型">
              {(Object.entries(KIND_LABELS) as [OperationKind, string][]).map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  className={`ch-preset-btn ${kind === k ? "active" : ""}`}
                  onClick={() => { setKind(k); setResult(null); setError(""); }}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className={needsOwner(kind) ? "ch-form-row" : ""}>
              {needsOwner(kind) && (
                <label className="ch-field">
                  <span className="ch-field-label">{OWNER_LABELS[kind]}</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={owner}
                    onChange={e => setOwner(e.target.value)}
                    required
                    maxLength={160}
                    placeholder={`输入 ${OWNER_LABELS[kind]}`}
                  />
                </label>
              )}
              <label className="ch-field">
                <span className="ch-field-label">{kind === "deployment" ? "Plan ID" : "原 Operation ID"}</span>
                <input
                  className="ch-input ch-input-mono"
                  value={operation}
                  onChange={e => setOperation(e.target.value)}
                  required
                  maxLength={160}
                  placeholder={kind === "deployment" ? "输入固定部署计划 ID" : "输入原 Operation ID"}
                />
              </label>
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="submit"
                className="ch-btn ch-btn-primary"
                disabled={!hub.snapshot || loading || !operation.trim() || (needsOwner(kind) && !owner.trim())}
              >
                <IconSearch size={13} />
                <span>{loading ? "正在查询…" : "查询原操作"}</span>
              </button>
            </div>
          </form>

          {error && <ErrorNotice code={error} prefix="原操作查询失败" />}

          {result && parsedResult && (
            <div className="ch-card">
              <div className="ch-section-head">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <h2 className="ch-section-title">{KIND_LABELS[result.kind]}结果</h2>
                  <StatusBadge value={resultState} />
                </div>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={loading}
                  onClick={() => executeLookup(kind, owner, operation)}
                >
                  <IconRefresh size={12} />
                  <span>重新核对</span>
                </button>
              </div>

              {result.mappedFrom && (
                <Callout tone="info">
                  已按当前项目快照将部署 Operation ID <span className="ch-code-inline">{result.mappedFrom}</span> 映射到对应固定计划 ID 查询。
                </Callout>
              )}

              {isUnknown && (
                <Callout tone="warn" title="当前结果为 unknown / 待核对">
                  物理执行或通道回执尚未收束，请保留原身份继续核对，切勿盲目更换 ID 重试或释放未确认停止的冲突资源。
                </Callout>
              )}

              <KeyValueGrid
                items={[
                  { label: "查询标识", value: <IdChip value={operation} /> },
                  ...(parsedResult.operationId ? [{ label: "Operation ID", value: <IdChip value={parsedResult.operationId} /> }] : []),
                  ...(parsedResult.planId ? [{
                    label: "固定部署计划",
                    value: <IdChip value={parsedResult.planId} onClick={() => nav.openPlan(parsedResult.planId!)} />,
                  }] : []),
                  ...(parsedResult.taskId ? [{
                    label: "关联 Task",
                    value: <IdChip value={parsedResult.taskId} onClick={() => nav.openTask(parsedResult.taskId!)} />,
                  }] : []),
                  ...(parsedResult.workspaceId ? [{ label: "Workspace ID", value: <IdChip value={parsedResult.workspaceId} /> }] : []),
                  ...(parsedResult.environmentId ? [{ label: "开发环境 ID", value: <IdChip value={parsedResult.environmentId} /> }] : []),
                  ...(parsedResult.buildRunId ? [{ label: "Build Run", value: <IdChip value={parsedResult.buildRunId} /> }] : []),
                  ...(parsedResult.sourceId ? [{ label: "源码 ID", value: <IdChip value={parsedResult.sourceId} /> }] : []),
                  ...(parsedResult.baseCommit ? [{ label: "基准提交", value: <IdChip value={parsedResult.baseCommit} /> }] : []),
                  ...(parsedResult.targetId ? [{ label: "目标环境", value: <span className="ch-code-inline">{parsedResult.targetId}</span> }] : []),
                  ...(parsedResult.releaseId ? [{
                    label: "关联 Release",
                    value: <IdChip value={parsedResult.releaseId} onClick={() => nav.openObject(parsedResult.releaseId!)} />,
                  }] : []),
                  ...(parsedResult.action ? [{ label: "操作动作", value: <span className="ch-code-inline">{parsedResult.action}</span> }] : []),
                  ...(parsedResult.envState ? [{ label: "观察环境态", value: <StatusBadge value={parsedResult.envState} /> }] : []),
                  ...(parsedResult.environmentRevision != null ? [{ label: "环境修订", value: `r${parsedResult.environmentRevision}` }] : []),
                  ...(parsedResult.closure ? [{ label: "执行收束", value: <StatusBadge value={parsedResult.closure} /> }] : []),
                  ...(parsedResult.exitCode != null ? [{ label: "退出码", value: <span className="ch-mono">{parsedResult.exitCode}</span> }] : []),
                  ...(parsedResult.contentVerified != null ? [{ label: "制品内容校验", value: parsedResult.contentVerified ? "已验证" : "未验证" }] : []),
                  ...(parsedResult.applicable != null ? [{ label: "回执适用性", value: parsedResult.applicable ? "适用当前输入" : "不适用（归档）" }] : []),
                  ...(parsedResult.code ? [{ label: "结果/原因码", value: <span className="ch-code-inline">{parsedResult.code}</span> }] : []),
                  ...(parsedResult.acceptedAt ? [{ label: "受理时间", value: <TimeText value={parsedResult.acceptedAt} /> }] : []),
                  ...(parsedResult.observedAt ? [{ label: "观察时间", value: <TimeText value={parsedResult.observedAt} /> }] : []),
                  ...(parsedResult.closedAt ? [{ label: "关闭时间", value: <TimeText value={parsedResult.closedAt} /> }] : []),
                  ...(parsedResult.approvedAt ? [{ label: "批准时间", value: <TimeText value={parsedResult.approvedAt} /> }] : []),
                ]}
              />

              <JsonDrawer value={result.data} title="原身份完整业务与物理事实 JSON" defaultOpen />
            </div>
          )}
        </div>

        {/* In-session Query History */}
        <aside className="ch-card-subtle">
          <div className="ch-section-head">
            <h2 className="ch-section-title" style={{ fontSize: 13 }}>本会话查询记录 ({history.length})</h2>
            {history.length > 0 && (
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-sm" onClick={() => setHistory([])}>清空</button>
            )}
          </div>
          {history.length === 0 ? (
            <EmptyState title="暂无查询历史" description="从任意页面点击 Operation ID 跳转或手动查询后，将在此保留本会话记录方便快速复核。" />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {history.map(item => (
                <button
                  key={item.id}
                  type="button"
                  className="ch-history-item"
                  onClick={() => {
                    setKind(item.kind);
                    setOwner(item.owner);
                    setOperation(item.operation);
                    executeLookup(item.kind, item.owner, item.operation);
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 500 }}>{KIND_LABELS[item.kind]}</span>
                    <StatusBadge value={item.state} />
                  </div>
                  <span className="ch-mono" style={{ fontSize: 11, color: "var(--text-secondary)" }}>
                    {shortenId(item.operation, 14, 6)}
                  </span>
                  <span className="ch-muted" style={{ fontSize: 11 }}><TimeText value={item.queriedAt} /></span>
                </button>
              ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
