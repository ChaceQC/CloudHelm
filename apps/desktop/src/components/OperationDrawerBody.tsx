import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation, OperationJumpTarget, OperationKind } from "../lib/navigation";
import { parseOperationSummary } from "../lib/operationSummary";
import { useScopedQuery } from "../lib/useScopedQuery";
import type {
  Deployment, Json, ProjectOperationDetailView, ProjectOperationKind, ProjectOperationListView,
} from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconRefresh, IconSearch } from "./Icons";
import { PlanObservation } from "./PlanObservation";
import { PlanStepperSection } from "./PlanReviewSections";
import {
  Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText,
} from "./Primitives";

const PROJECT_OP_KIND_LABELS: Record<ProjectOperationKind, string> = {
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

const LEGACY_KIND_LABELS: Record<OperationKind, string> = {
  build: "构建",
  workspace: "工作区",
  development: "开发环境",
  source: "源码导入",
  deployment: "部署",
};

const LEGACY_OWNER_LABELS: Partial<Record<OperationKind, string>> = {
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
  target?: Omit<OperationJumpTarget, "nonce">;
  defaultTaskId: string;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const canQuery = Boolean(hub.snapshot?.available_actions.includes("operation.query"));

  const [operationId, setOperationId] = useState(target?.operationId ?? "");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [directResult, setDirectResult] = useState<ProjectOperationDetailView | null>(null);
  const [legacyResult, setLegacyResult] = useState<{ kind: OperationKind; data: Json; operation: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  // 高级按类型与归属查询兜底
  const [legacyKind, setLegacyKind] = useState<OperationKind>(target?.kind ?? "build");
  const [legacyOwner, setLegacyOwner] = useState(target?.ownerId ?? (target?.kind === "build" ? defaultTaskId : ""));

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

  const lookupById = (rawId: string, fallbackKind?: OperationKind, fallbackOwner?: string) => {
    const cleanOp = rawId.trim();
    if (!projectId || !cleanOp) return;
    setError("");
    setLoading(true);
    const directRoute = `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(cleanOp)}`;
    void hub.query<ProjectOperationDetailView>(directRoute)
      .then(data => {
        setDirectResult(data);
        setLegacyResult(null);
      })
      .catch(async reason => {
        if (sessionChanged(reason)) return;
        // 如果单 ID 直查失败且调用方提供了明确归属 ID，则自动回退到原域接口
        const ownerVal = (fallbackOwner ?? "").trim();
        if (fallbackKind && (!needsOwner(fallbackKind) || ownerVal)) {
          try {
            const id = encodeURIComponent(cleanOp);
            const route = fallbackKind === "build"
              ? `${taskPath(ownerVal)}/builds/${id}`
              : fallbackKind === "workspace"
                ? `/api/workspaces/${encodeURIComponent(ownerVal)}/operations/${id}`
                : fallbackKind === "development"
                  ? `/api/development-environments/${encodeURIComponent(ownerVal)}/operations/${id}`
                  : objectPath(
                    projectId,
                    fallbackKind === "source" ? "source-imports" : cleanOp.startsWith("plan-") ? "deployment-plans" : "deployment-operations",
                    cleanOp,
                  );
            const data = await hub.query<Json>(route);
            setLegacyResult({ kind: fallbackKind, data, operation: cleanOp });
            setDirectResult(null);
            return;
          } catch (fallbackReason) {
            if (!sessionChanged(fallbackReason)) setError(codeOf(fallbackReason));
            return;
          }
        }
        setError(codeOf(reason));
      })
      .finally(() => setLoading(false));
  };

  const lookupLegacy = () => {
    const cleanOp = operationId.trim();
    const cleanOwner = legacyOwner.trim();
    if (!projectId || !cleanOp) return;
    if (needsOwner(legacyKind) && !cleanOwner) {
      setError(`按旧路径查询${LEGACY_KIND_LABELS[legacyKind]}需要填写${LEGACY_OWNER_LABELS[legacyKind]}`);
      return;
    }
    setError("");
    setLoading(true);
    const id = encodeURIComponent(cleanOp);
    const route = legacyKind === "build"
      ? `${taskPath(cleanOwner)}/builds/${id}`
      : legacyKind === "workspace"
        ? `/api/workspaces/${encodeURIComponent(cleanOwner)}/operations/${id}`
        : legacyKind === "development"
          ? `/api/development-environments/${encodeURIComponent(cleanOwner)}/operations/${id}`
          : objectPath(
            projectId,
            legacyKind === "source" ? "source-imports" : cleanOp.startsWith("plan-") ? "deployment-plans" : "deployment-operations",
            cleanOp,
          );
    void hub.query<Json>(route)
      .then(data => {
        setLegacyResult({ kind: legacyKind, data, operation: cleanOp });
        setDirectResult(null);
      })
      .catch(reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (!target?.operationId) return;
    const nextOwner = target.ownerId ?? (target.kind === "build" ? defaultTaskId : "");
    setOperationId(target.operationId);
    if (target.kind) setLegacyKind(target.kind);
    setLegacyOwner(nextOwner);
    setDirectResult(null);
    setLegacyResult(null);
    setError("");
    if (target.autoQuery !== false) {
      lookupById(target.operationId, target.kind, nextOwner);
    }
  }, [target?.operationId, target?.kind, target?.ownerId, target?.autoQuery, defaultTaskId, projectId]);

  if (!projectId) {
    return <EmptyState title="请先选择项目" description="打开项目后即可按操作 ID 查询或浏览最近操作。" />;
  }

  const parsedLegacy = legacyResult ? parseOperationSummary(legacyResult.kind, legacyResult.data) : null;
  const activeState = directResult?.summary.state ?? parsedLegacy?.state ?? "";
  const isUnknown = activeState === "unknown" || activeState === "needs_reconciliation";
  const recentItems = listQuery.data?.items ?? [];

  const jumpFromSummary = (summary: ProjectOperationDetailView["summary"]) => {
    if (summary.task_id) { nav.openTask(summary.task_id); onClose(); return; }
    if (summary.kind === "deployment" && summary.object_id?.startsWith("plan-")) {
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
              placeholder="粘贴任意操作 ID 或计划 ID，自动识别类型…"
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

        <details className="ch-disclosure">
          <summary>
            <span>按类型与归属 ID 查询（高级）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack">
            <div className="ch-preset-row">
              {(Object.entries(LEGACY_KIND_LABELS) as [OperationKind, string][]).map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  className={`ch-preset-btn ${legacyKind === k ? "active" : ""}`}
                  onClick={() => setLegacyKind(k)}
                >
                  {label}
                </button>
              ))}
            </div>
            {needsOwner(legacyKind) && (
              <label className="ch-field">
                <span className="ch-field-label">{LEGACY_OWNER_LABELS[legacyKind]}</span>
                <input
                  className="ch-input ch-input-sm ch-input-mono"
                  value={legacyOwner}
                  onChange={e => setLegacyOwner(e.target.value)}
                  maxLength={160}
                  placeholder={`输入${LEGACY_OWNER_LABELS[legacyKind]}`}
                />
              </label>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={loading || !operationId.trim() || (needsOwner(legacyKind) && !legacyOwner.trim())}
                onClick={lookupLegacy}
              >
                按指定类型核对
              </button>
            </div>
          </div>
        </details>
      </form>

      {error && <ErrorNotice code={error} prefix="查询失败" />}

      {directResult && (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>
                {PROJECT_OP_KIND_LABELS[directResult.summary.kind] ?? directResult.summary.kind}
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

          {directResult.summary.summary && (
            <p className="ch-muted" style={{ margin: 0, fontSize: 12 }}>{directResult.summary.summary}</p>
          )}

          <KeyValueGrid
            items={[
              { label: "操作 ID", value: <IdChip value={directResult.summary.operation_id} /> },
              ...(directResult.summary.object_id ? [{
                label: "关联对象",
                value: directResult.summary.object_name
                  ? <span>{directResult.summary.object_name} <IdChip value={directResult.summary.object_id} /></span>
                  : <IdChip value={directResult.summary.object_id} />,
              }] : []),
              ...(directResult.summary.task_id ? [{
                label: "关联任务",
                value: <IdChip value={directResult.summary.task_id} onClick={() => { nav.openTask(directResult.summary.task_id!); onClose(); }} />,
              }] : []),
              ...(directResult.summary.action ? [{ label: "动作", value: <span className="ch-code-inline">{directResult.summary.action}</span> }] : []),
              ...(directResult.summary.code ? [{ label: "结果码", value: <span className="ch-code-inline">{directResult.summary.code}</span> }] : []),
              { label: "创建时间", value: <TimeText value={directResult.summary.created_at} /> },
              ...(directResult.summary.updated_at ? [{ label: "更新时间", value: <TimeText value={directResult.summary.updated_at} /> }] : []),
            ]}
          />

          {(directResult.summary.task_id
            || directResult.summary.owner_kind === "incident"
            || directResult.summary.owner_kind === "environment"
            || (directResult.summary.kind === "deployment" && directResult.summary.object_id?.startsWith("plan-"))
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

      {legacyResult && parsedLegacy && (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>{LEGACY_KIND_LABELS[legacyResult.kind]}结果</strong>
              <StatusBadge value={parsedLegacy.state} domain="operation" />
            </div>
            <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={lookupLegacy}>
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          </div>
          {isUnknown && (
            <Callout tone="warn" title="结果尚未确认">
              请稍后刷新查看，暂勿重复提交。
            </Callout>
          )}
          <KeyValueGrid
            items={[
              { label: "查询标识", value: <IdChip value={legacyResult.operation} /> },
              ...(parsedLegacy.taskId ? [{
                label: "关联任务",
                value: <IdChip value={parsedLegacy.taskId} onClick={() => { nav.openTask(parsedLegacy.taskId!); onClose(); }} />,
              }] : []),
              ...(parsedLegacy.planId ? [{
                label: "部署计划",
                value: <IdChip value={parsedLegacy.planId} onClick={() => nav.openPlan(parsedLegacy.planId!)} />,
              }] : []),
              ...(parsedLegacy.releaseId ? [{
                label: "关联版本",
                value: <IdChip value={parsedLegacy.releaseId} onClick={() => nav.openRelease(parsedLegacy.releaseId!)} />,
              }] : []),
              ...(parsedLegacy.code ? [{ label: "结果码", value: <span className="ch-code-inline">{parsedLegacy.code}</span> }] : []),
              ...(parsedLegacy.acceptedAt ? [{ label: "受理时间", value: <TimeText value={parsedLegacy.acceptedAt} /> }] : []),
              ...(parsedLegacy.observedAt ? [{ label: "观察时间", value: <TimeText value={parsedLegacy.observedAt} /> }] : []),
            ]}
          />
          {legacyResult.kind === "deployment" && (
            <>
              <PlanObservation deployment={legacyResult.data as Deployment} nav={nav} />
              <PlanStepperSection deployment={legacyResult.data as Deployment} />
            </>
          )}
          <JsonDrawer value={legacyResult.data} title="原始详情 JSON" defaultOpen={false} />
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
                      {PROJECT_OP_KIND_LABELS[item.kind] ?? item.kind}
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
