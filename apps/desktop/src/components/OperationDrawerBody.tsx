import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation, OperationJumpTarget } from "../lib/navigation";
import { KIND_LABELS, OperationSummary } from "./OperationSummary";
import { useScopedQuery } from "../lib/useScopedQuery";
import type {
  Deployment, ProjectOperationDetailView, ProjectOperationListView,
} from "../types";
import type { Hub } from "../useHub";
import { IconRefresh, IconSearch } from "./Icons";
import { PlanObservation } from "./PlanObservation";
import { PlanStepperSection } from "./PlanReviewSections";
import {
  Callout, EmptyState, ErrorNotice, JsonDrawer, StatusBadge, TimeText,
} from "./Primitives";

export function OperationDrawerBody({
  hub,
  target,
  nav,
  onClose,
}: {
  hub: Hub;
  target?: Omit<OperationJumpTarget, "nonce">;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const canQuery = hub.can("resource.read") && hub.can("operation.query");

  const [operationId, setOperationId] = useState(target?.operationId ?? "");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [directResult, setDirectResult] = useState<ProjectOperationDetailView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const listRoute = projectId && canQuery
    ? `/api/projects/${encodeURIComponent(projectId)}/operations?limit=25${kindFilter !== "all" ? `&kind=${encodeURIComponent(kindFilter)}` : ""}`
    : undefined;

  const listQuery = useScopedQuery<ProjectOperationListView>({
    hub,
    route: listRoute,
    enabled: Boolean(listRoute),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0ops-drawer\0${kindFilter}`,
    deps: [hub.domainRevs.delivery, hub.domainRevs.tasks, hub.domainRevs.incidents],
  });

  const lookupById = (rawId: string) => {
    const cleanOp = rawId.trim();
    if (!canQuery || !projectId || !cleanOp) return;
    setError("");
    setDirectResult(null);
    setLoading(true);
    void hub.query<ProjectOperationDetailView>(
      `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(cleanOp)}`,
    )
      .then(setDirectResult)
      .catch(reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    setDirectResult(null);
    setError("");
    if (!target?.operationId) return;
    setOperationId(target.operationId);
    if (target.autoQuery !== false) lookupById(target.operationId);
  }, [target?.operationId, target?.autoQuery, projectId, canQuery]);

  if (!projectId) {
    return <EmptyState title="请先选择项目" description="打开项目后即可按操作 ID 查询或浏览最近操作。" />;
  }

  const activeState = directResult?.summary.state ?? "";
  const isUnknown = activeState === "unknown" || activeState === "needs_reconciliation";
  const recentItems = listQuery.data?.items ?? [];

  const jumpFromSummary = (summary: ProjectOperationDetailView["summary"]) => {
    if (summary.owner_kind === "task") { nav.openTask(summary.owner_id); onClose(); return; }
    if (summary.kind === "deployment" && summary.object_id) {
      nav.openPlan(summary.object_id);
      return;
    }
    if (summary.owner_kind === "incident") { nav.openIncident(summary.owner_id); onClose(); return; }
    if (summary.owner_kind === "environment") { nav.openDeploy(summary.owner_id); onClose(); return; }
    if (summary.kind === "github_actions") { nav.openActions(summary.operation_id); onClose(); }
  };

  return (
    <div className="ch-form-stack">
      <form
        className="ch-card-subtle ch-form-stack"
        onSubmit={e => {
          e.preventDefault();
          lookupById(operationId);
        }}
      >
        <label className="ch-field">
          <span className="ch-field-label">按操作 ID 查询</span>
          <div style={{ display: "flex", gap: 6 }}>
            <input
              className="ch-input ch-input-sm ch-input-mono"
              value={operationId}
              onChange={e => setOperationId(e.target.value)}
              maxLength={160}
              placeholder="粘贴当前项目的操作 ID 或部署计划 ID…"
            />
            <button
              type="submit"
              className="ch-btn ch-btn-sm ch-btn-primary"
              disabled={!canQuery || loading || !operationId.trim()}
            >
              <IconSearch size={12} />
              <span>{loading ? "查询中…" : "查询"}</span>
            </button>
          </div>
        </label>
      </form>

      {error && <ErrorNotice code={error} prefix="查询失败" />}

      {directResult && (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>
                {KIND_LABELS[directResult.summary.kind] ?? directResult.summary.kind}
                {directResult.summary.owner_name ? ` · ${directResult.summary.owner_name}` : ""}
              </strong>
              <StatusBadge value={directResult.summary.state} domain="operation" />
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={loading}
              onClick={() => lookupById(directResult.summary.operation_id)}
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          </div>

          {isUnknown && (
            <Callout tone="warn" title="结果尚未确认">
              执行器还没有返回最终状态，请稍后刷新查看，暂勿重复提交。
            </Callout>
          )}

          <OperationSummary item={directResult.summary} openTask={id => { nav.openTask(id); onClose(); }} />

          {(directResult.summary.owner_kind === "task"
            || directResult.summary.owner_kind === "incident"
            || directResult.summary.owner_kind === "environment"
            || directResult.summary.kind === "github_actions") && (
            <div className="ch-btn-group">
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => jumpFromSummary(directResult.summary)}
              >
                打开关联对象
              </button>
            </div>
          )}

          {directResult.summary.kind === "deployment" && Boolean(directResult.detail?.plan) && (
            <>
              <PlanObservation deployment={directResult.detail as Deployment} nav={nav} />
              <PlanStepperSection deployment={directResult.detail as Deployment} />
            </>
          )}
          <JsonDrawer value={directResult.detail} title="原始详情 JSON" defaultOpen={false} />
        </div>
      )}

      {/* 最近操作列表 */}
      <section className="ch-section">
        <div className="ch-section-head">
          <strong style={{ fontSize: 13 }}>最近操作 ({recentItems.length})</strong>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={listQuery.loading || listQuery.refreshing}
            onClick={listQuery.reload}
          >
            <IconRefresh size={12} />
            <span>{listQuery.refreshing ? "刷新中…" : "刷新列表"}</span>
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

        {listQuery.error && <ErrorNotice code={listQuery.error} prefix="读取操作列表失败" />}

        {recentItems.length === 0 && !listQuery.loading ? (
          <EmptyState title="暂无操作记录" description="当前筛选条件下没有最近操作。" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {recentItems.map(item => {
              const selected = directResult?.summary.operation_id === item.operation_id;
              return (
                <button
                  key={`${item.kind}:${item.operation_id}`}
                  type="button"
                  className="ch-history-item"
                  style={selected ? { borderColor: "var(--accent)", background: "var(--accent-soft)" } : undefined}
                  onClick={() => {
                    setOperationId(item.operation_id);
                    lookupById(item.operation_id);
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {KIND_LABELS[item.kind] ?? item.kind}
                      {item.owner_name ? ` · ${item.owner_name}` : item.object_name ? ` · ${item.object_name}` : ""}
                    </span>
                    <StatusBadge value={item.state} domain="operation" />
                  </div>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span className="ch-mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {shortenId(item.operation_id, 14, 6)}
                    </span>
                    <TimeText value={item.updated_at ?? item.created_at} relativeOnly />
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
