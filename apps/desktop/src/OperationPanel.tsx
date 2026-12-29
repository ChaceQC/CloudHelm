import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconRefresh, IconSearch } from "./components/Icons";
import { ReleaseValidationDiagnosticSection } from "./components/OperationDrawerBody";
import { KIND_LABELS, OperationSummary } from "./components/OperationSummary";
import { PlanObservation } from "./components/PlanObservation";
import { PlanStepperSection } from "./components/PlanReviewSections";
import {
  Callout, EmptyState, ErrorNotice, JsonDrawer, StatusBadge, TimeText,
} from "./components/Primitives";
import { shortenId } from "./lib/format";
import type { AppNavigation, OperationJumpTarget } from "./lib/navigation";
import { usePaginatedQuery } from "./lib/usePaginatedQuery";
import type {
  Deployment, ProjectOperationDetailView, ProjectOperationListView, ProjectOperationSummary,
} from "./types";
import type { Hub } from "./useHub";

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
  const projectId = hub.project?.project_id ?? "";
  const canQuery = hub.availableActions.includes("resource.read") && hub.availableActions.includes("operation.query");

  const [operationId, setOperationId] = useState("");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [result, setResult] = useState<ProjectOperationDetailView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const lastNonce = useRef(0);

  const listParams = useMemo(
    () => (kindFilter !== "all" ? { kind: kindFilter } : undefined),
    [kindFilter],
  );

  const listQuery = usePaginatedQuery<ProjectOperationSummary, ProjectOperationListView>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/operations` : "",
    params: listParams,
    limit: 50,
    enabled: Boolean(projectId && canQuery),
    refreshKey: hub.domainRevs.operations,
    getId: item => `${item.kind}:${item.operation_id}`,
  });

  const executeLookup = (rawId: string) => {
    const cleanOp = rawId.trim();
    if (!canQuery || !projectId || !cleanOp) return;
    setResult(null);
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

  const items = listQuery.items;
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

              <ReleaseValidationDiagnosticSection detailView={result} />

              <OperationSummary
                item={result.summary}
                openTask={nav.openTask}
                openDelivery={nav.openDelivery}
              />

              {result.summary.delivery_id && (
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => nav.openDelivery(result.summary.delivery_id!)}
                  >
                    查看所属交付
                  </button>
                </div>
              )}

              {result.summary.kind === "deployment" && Boolean(result.detail?.plan) && (
                <>
                  <PlanObservation deployment={result.detail as Deployment} nav={nav} />
                  <PlanStepperSection deployment={result.detail as Deployment} />
                  {result.summary.object_id && (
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
              onClick={listQuery.refresh}
            >
              <IconRefresh size={12} />
            </button>
          </div>
          <div className="ch-filter-chips">
            {Object.entries({ all: "全部", ...KIND_LABELS }).map(([k, label]) => (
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
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                      {item.delivery_id && (
                        <span
                          role="button"
                          tabIndex={0}
                          className="ch-code-tag"
                          title="打开交付进度"
                          onClick={e => {
                            e.stopPropagation();
                            nav.openDelivery(item.delivery_id!);
                          }}
                          onKeyDown={e => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              e.stopPropagation();
                              nav.openDelivery(item.delivery_id!);
                            }
                          }}
                        >
                          交付
                        </span>
                      )}
                      <TimeText value={item.updated_at ?? item.created_at} relativeOnly />
                    </span>
                  </div>
                </button>
              ))}
              {listQuery.nextCursor && (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  style={{ width: "100%", marginTop: 4 }}
                  disabled={listQuery.loadingMore}
                  onClick={() => { void listQuery.loadMore(); }}
                >
                  {listQuery.loadingMore ? "加载中…" : "加载更多操作"}
                </button>
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
