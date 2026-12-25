import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconRefresh, IconSearch } from "./components/Icons";
import { PlanObservation } from "./components/PlanObservation";
import { PlanStepperSection } from "./components/PlanReviewSections";
import {
  Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText,
} from "./components/Primitives";
import { shortenId } from "./lib/format";
import type { AppNavigation, OperationJumpTarget } from "./lib/navigation";
import { useScopedQuery } from "./lib/useScopedQuery";
import type {
  Deployment, ProjectOperationDetailView, ProjectOperationKind, ProjectOperationListView,
} from "./types";
import type { Hub } from "./useHub";

const KIND_LABELS: Record<ProjectOperationKind, string> = {
  build: "构建",
  workspace: "工作区",
  development: "开发环境",
  source: "源码导入",
  deployment: "部署",
  source_push: "代码推送",
  github_actions: "GitHub Actions",
  restart: "服务重启",
  backup: "数据备份",
  restore: "数据还原",
};

export function OperationPanel({
  hub,
  jumpTarget,
  nav,
}: {
  hub: Hub;
  taskId?: string;
  jumpTarget?: OperationJumpTarget | null;
  nav: AppNavigation;
}) {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const canQuery = Boolean(hub.snapshot?.available_actions.includes("operation.query"));

  const [operationId, setOperationId] = useState("");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [result, setResult] = useState<ProjectOperationDetailView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const lastNonce = useRef(0);

  const listRoute = projectId && canQuery
    ? `/api/projects/${encodeURIComponent(projectId)}/operations?limit=50${kindFilter !== "all" ? `&kind=${encodeURIComponent(kindFilter)}` : ""}`
    : undefined;

  const listQuery = useScopedQuery<ProjectOperationListView>({
    hub,
    route: listRoute,
    enabled: Boolean(listRoute),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0ops-panel\0${kindFilter}`,
    deps: [hub.domainRevs.delivery, hub.domainRevs.tasks, hub.domainRevs.incidents],
  });

  const executeLookup = (rawId: string) => {
    const cleanOp = rawId.trim();
    if (!projectId || !cleanOp) return;
    setError("");
    setLoading(true);
    void hub.query<ProjectOperationDetailView>(
      `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(cleanOp)}`,
    )
      .then(data => setResult(data))
      .catch(reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    setOperationId(jumpTarget.operationId);
    setError("");
    setResult(null);
    if (jumpTarget.autoQuery !== false && jumpTarget.operationId.trim()) {
      executeLookup(jumpTarget.operationId);
    }
  }, [jumpTarget?.nonce]);

  const items = listQuery.data?.items ?? [];
  const state = result?.summary.state ?? "";
  const isUnknown = state === "unknown" || state === "needs_reconciliation";

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>操作状态核对</h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            输入任意操作 ID 直接查询，或从右侧选择当前项目最近操作。
          </p>
        </div>
      </div>

      <div className="ch-op-grid">
        <div style={{ display: "flex", flexDirection: "column", gap: 14, minWidth: 0 }}>
          <form
            className="ch-card"
            onSubmit={e => {
              e.preventDefault();
              executeLookup(operationId);
            }}
          >
            <label className="ch-field">
              <span className="ch-field-label">操作 ID</span>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  className="ch-input ch-input-mono"
                  value={operationId}
                  onChange={e => setOperationId(e.target.value)}
                  required
                  maxLength={160}
                  placeholder="粘贴构建、部署、工作区、备份或重启操作 ID…"
                />
                <button
                  type="submit"
                  className="ch-btn ch-btn-primary"
                  disabled={!canQuery || loading || !operationId.trim()}
                >
                  <IconSearch size={13} />
                  <span>{loading ? "查询中…" : "核对"}</span>
                </button>
              </div>
            </label>
          </form>

          {error && <ErrorNotice code={error} prefix="查询失败" />}

          {result && (
            <div className="ch-card">
              <div className="ch-section-head">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <h2 className="ch-section-title">
                    {KIND_LABELS[result.summary.kind] ?? result.summary.kind}
                    {result.summary.owner_name ? ` · ${result.summary.owner_name}` : ""}
                  </h2>
                  <StatusBadge value={state} domain="operation" />
                </div>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={loading}
                  onClick={() => executeLookup(result.summary.operation_id)}
                >
                  <IconRefresh size={12} />
                  <span>重新核对</span>
                </button>
              </div>

              {isUnknown && (
                <Callout tone="warn" title="结果尚未确认">
                  执行器还未回报最终状态，请稍后重新核对，暂勿重复提交。
                </Callout>
              )}

              {result.summary.summary && (
                <p className="ch-muted" style={{ margin: 0 }}>{result.summary.summary}</p>
              )}

              <KeyValueGrid
                items={[
                  { label: "操作 ID", value: <IdChip value={result.summary.operation_id} /> },
                  ...(result.summary.object_id ? [{
                    label: "关联对象",
                    value: result.summary.object_name
                      ? <span>{result.summary.object_name} <IdChip value={result.summary.object_id} /></span>
                      : <IdChip value={result.summary.object_id} />,
                  }] : []),
                  ...(result.summary.task_id ? [{
                    label: "关联任务",
                    value: <IdChip value={result.summary.task_id} onClick={() => nav.openTask(result.summary.task_id!)} />,
                  }] : []),
                  ...(result.summary.action ? [{ label: "动作", value: <span className="ch-code-inline">{result.summary.action}</span> }] : []),
                  ...(result.summary.code ? [{ label: "结果码", value: <span className="ch-code-inline">{result.summary.code}</span> }] : []),
                  { label: "创建时间", value: <TimeText value={result.summary.created_at} /> },
                  ...(result.summary.updated_at ? [{ label: "更新时间", value: <TimeText value={result.summary.updated_at} /> }] : []),
                ]}
              />

              {result.summary.kind === "deployment" && Boolean(result.detail?.plan) && (
                <>
                  <PlanObservation deployment={result.detail as Deployment} nav={nav} />
                  <PlanStepperSection deployment={result.detail as Deployment} />
                  {result.summary.object_id?.startsWith("plan-") && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(result.summary.object_id!)}>
                      打开部署计划抽屉
                    </button>
                  )}
                </>
              )}
              <JsonDrawer value={result.detail} title="原始数据 JSON" defaultOpen={false} />
            </div>
          )}
        </div>

        <aside className="ch-card-subtle ch-form-stack">
          <div className="ch-section-head">
            <h2 className="ch-section-title" style={{ fontSize: 13 }}>最近操作 ({items.length})</h2>
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-sm"
              disabled={listQuery.loading || listQuery.refreshing}
              onClick={listQuery.reload}
            >
              <IconRefresh size={12} />
            </button>
          </div>
          <div className="ch-filter-chips">
            {([
              ["all", "全部"],
              ["build", "构建"],
              ["deployment", "部署"],
              ["workspace", "工作区"],
              ["source", "源码"],
              ["backup", "备份"],
              ["restart", "重启"],
            ] as const).map(([k, label]) => (
              <button
                key={k}
                type="button"
                className={`ch-filter-chip ${kindFilter === k ? "active" : ""}`}
                onClick={() => setKindFilter(k)}
              >
                {label}
              </button>
            ))}
          </div>
          {listQuery.error && <ErrorNotice code={listQuery.error} prefix="读取失败" />}
          {items.length === 0 && !listQuery.loading ? (
            <EmptyState title="暂无操作记录" />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {items.map(item => (
                <button
                  key={`${item.kind}:${item.operation_id}`}
                  type="button"
                  className="ch-history-item"
                  style={result?.summary.operation_id === item.operation_id ? { borderColor: "var(--accent)", background: "var(--accent-soft)" } : undefined}
                  onClick={() => {
                    setOperationId(item.operation_id);
                    executeLookup(item.operation_id);
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {KIND_LABELS[item.kind] ?? item.kind}
                      {item.owner_name ? ` · ${item.owner_name}` : ""}
                    </span>
                    <StatusBadge value={item.state} domain="operation" />
                  </div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span className="ch-mono" style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {shortenId(item.operation_id, 14, 6)}
                    </span>
                    <TimeText value={item.updated_at ?? item.created_at} relativeOnly />
                  </div>
                </button>
              ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
