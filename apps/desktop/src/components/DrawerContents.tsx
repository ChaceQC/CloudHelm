import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { ACTION_META, AGGREGATE_LABELS, canJumpEvent } from "../lib/status";
import { usePaginatedQuery } from "../lib/usePaginatedQuery";
import { useScopedQuery } from "../lib/useScopedQuery";
import type {
  AgentDiff, DeliveryProgress as DeliveryProgressData, EnvironmentView, Json,
  ReleaseListItem, ReleasePage, ReleaseSummaryItem,
} from "../types";
import type { Hub } from "../useHub";
import { DeliveryProgress } from "./DeliveryProgress";
import { DiffViewer } from "./DiffViewer";
import { EnvironmentProbes } from "./EnvironmentProbes";
import { IconActivity, IconCheck, IconPackage, IconRefresh, IconRocket, IconSearch } from "./Icons";
import { ConfigurationDetailView, EnvironmentDetailView, ReleaseDetailView } from "./ObjectDetailViews";
import { Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function DeliveryDrawerBody({
  hub,
  deliveryId,
  nav,
  onClose,
}: {
  hub: Hub;
  deliveryId: string;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read") && hub.availableActions.includes("operation.query");
  const route = projectId && deliveryId
    ? `/api/projects/${encodeURIComponent(projectId)}/deliveries/${encodeURIComponent(deliveryId)}`
    : undefined;

  const query = useScopedQuery<DeliveryProgressData>({
    hub,
    route,
    enabled: Boolean(route && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0delivery\0${deliveryId}`,
    deps: [
      hub.domainRevs.deliveries,
      hub.domainRevs.tasks,
      hub.domainRevs.deployments,
      hub.domainRevs.incidents,
    ],
  });

  if (!projectId) {
    return <EmptyState icon={<IconRocket size={18} />} title="尚未打开项目" />;
  }

  if (!canRead) {
    return (
      <Callout tone="warn" title="没有查看交付进度的权限">
        查看全流程交付进度需要项目读取与操作查询权限。
      </Callout>
    );
  }

  if (query.error && !query.data) {
    return (
      <ErrorNotice
        code={query.error}
        prefix="读取交付进度失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={query.reload}>重试</button>}
      />
    );
  }

  if (!query.data) {
    return <EmptyState icon={<IconRocket size={18} />} title="正在加载交付进度…" />;
  }

  return (
    <div className="ch-form-stack">
      {query.refreshError && (
        <ErrorNotice
          tone="warn"
          code={query.refreshError}
          prefix="后台刷新交付进度失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={query.reload}>重试</button>}
        />
      )}
      <DeliveryProgress
        hub={hub}
        delivery={query.data}
        nav={nav}
        mode="drawer"
        onRefresh={query.reload}
        onCloseDrawer={onClose}
      />
    </div>
  );
}

export function EventsDrawerBody({
  hub,
  nav,
  onClose,
}: {
  hub: Hub;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("all");
  const overview = hub.overview;

  const kinds = useMemo(() => [...new Set(hub.events.map(e => e.aggregate_kind))], [hub.events]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return hub.events.filter(ev => {
      if (kindFilter !== "all" && ev.aggregate_kind !== kindFilter) return false;
      return !q || `${ev.event_type} ${ev.aggregate_kind} ${ev.aggregate_id} ${ev.cursor}`.toLowerCase().includes(q);
    });
  }, [hub.events, search, kindFilter]);

  if (!overview) {
    return <EmptyState icon={<IconActivity size={18} />} title="尚未打开项目" description="选择项目后即可查看实时同步事件流。" />;
  }

  const jumpEvent = (ev: Hub["events"][number]) => {
    if (ev.aggregate_kind === "task") { nav.openTask(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "integration") { nav.openMergeQueue(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "delivery") {
      if (ev.aggregate_id.startsWith("plan-")) nav.openPlan(ev.aggregate_id);
      else if (ev.aggregate_id.startsWith("rel-") || ev.aggregate_id.startsWith("release-")) nav.openRelease(ev.aggregate_id);
      else if (ev.aggregate_id.startsWith("del-") || ev.aggregate_id.startsWith("delivery-")) nav.openDelivery(ev.aggregate_id);
      else nav.openObject(ev.aggregate_id);
      return;
    }
    if (ev.aggregate_kind === "release") { nav.openRelease(ev.aggregate_id); return; }
    if (ev.aggregate_kind === "deployment_plan") { nav.openPlan(ev.aggregate_id); return; }
    if (ev.aggregate_kind === "deployment") {
      nav.openOperation({ kind: "deployment", operationId: ev.aggregate_id, autoQuery: true });
      return;
    }
    if (ev.aggregate_kind === "delivery_config") {
      nav.openDeploy(ev.aggregate_id, "environments");
      onClose();
      return;
    }
    if (ev.aggregate_kind === "maintenance") { nav.openTargets(); onClose(); return; }
    if (ev.aggregate_kind === "github_actions") { nav.openActions(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "incident" || ev.aggregate_kind === "incident_repair") {
      nav.openIncident(ev.aggregate_id);
      onClose();
    }
  };

  return (
    <div className="ch-form-stack">
      <div className="ch-muted" style={{ fontSize: 12 }}>
        当前游标 <strong className="ch-mono">#{overview.cursor}</strong> · 已接收 {hub.events.length} 条事件 · 最近同步 <TimeText value={overview.captured_at} />
      </div>
      <div className="ch-search-box">
        <IconSearch size={13} />
        <input
          className="ch-search-input"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="搜索事件类型、模块或对象 ID…"
        />
      </div>
      {kinds.length > 0 && (
        <div className="ch-filter-chips">
          <button
            type="button"
            className={`ch-filter-chip ${kindFilter === "all" ? "active" : ""}`}
            onClick={() => setKindFilter("all")}
          >
            全部 ({hub.events.length})
          </button>
          {kinds.map(k => (
            <button
              key={k}
              type="button"
              className={`ch-filter-chip ${kindFilter === k ? "active" : ""}`}
              onClick={() => setKindFilter(k)}
            >
              {AGGREGATE_LABELS[k] ?? k}
            </button>
          ))}
        </div>
      )}

      {filtered.length === 0 ? (
        <EmptyState
          icon={<IconActivity size={18} />}
          title={hub.events.length === 0 ? "当前概览后暂无新事件" : "没有匹配的事件"}
          description="实时同步收到新提交的业务事件后，会自动显示在这里。"
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {filtered.map(ev => (
            <div className="ch-card-subtle" key={ev.event_id} style={{ gap: 6 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="ch-mono" style={{ fontSize: 12, fontWeight: 600 }}>#{ev.cursor} · {ev.event_type}</span>
                <span className="ch-code-tag">{AGGREGATE_LABELS[ev.aggregate_kind] ?? ev.aggregate_kind}</span>
              </div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <IdChip
                  value={ev.aggregate_id}
                  onClick={canJumpEvent(ev) ? () => jumpEvent(ev) : undefined}
                />
                <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>v{ev.aggregate_version}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function DiffDrawerBody({
  hub,
  initialDiff,
  taskId,
  workItemId,
  title,
  focusPath,
}: {
  hub: Hub;
  initialDiff?: AgentDiff;
  taskId?: string;
  workItemId?: string;
  title?: string;
  focusPath?: string;
}) {
  const [diff, setDiff] = useState<AgentDiff | null>(initialDiff ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (initialDiff) {
      setDiff(initialDiff);
      setError("");
      setLoading(false);
      return;
    }
    if (!taskId || !workItemId || !hub.generation) return;
    let active = true;
    setLoading(true);
    setError("");
    void hub.query<AgentDiff>(`${taskPath(taskId)}/agent-diff/${encodeURIComponent(workItemId)}`, () => active)
      .then(data => { if (active) setDiff(data); })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [initialDiff, taskId, workItemId, hub.generation, reload]);

  return (
    <div className="ch-form-stack">
      {taskId && workItemId && (
        <div className="ch-section-head">
          <span className="ch-muted" style={{ fontSize: 12 }}>相对基准提交的代码改动</span>
          <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setReload(n => n + 1)}>
            <IconRefresh size={12} />
            <span>{loading ? "读取中…" : "重新读取"}</span>
          </button>
        </div>
      )}
      {error && <ErrorNotice code={error} prefix="读取代码改动失败" />}
      {loading && !diff && <EmptyState title="正在读取代码差异…" />}
      {diff && <DiffViewer diff={diff} title={title ?? "代码差异"} focusPath={focusPath} />}
    </div>
  );
}

export function ReleasesDrawerBody({
  hub,
  nav,
  onClose,
}: {
  hub: Hub;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");
  const releasesQuery = usePaginatedQuery<ReleaseSummaryItem, ReleasePage>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/releases` : "",
    limit: 20,
    enabled: Boolean(projectId && canRead),
    refreshKey: hub.domainRevs.releases,
    getId: item => item.object_id,
    deletedIds: hub.deletedIdsOf("release"),
  });

  if (!projectId) return <EmptyState icon={<IconPackage size={18} />} title="尚未打开项目" />;

  const items = releasesQuery.items;
  const total = releasesQuery.totalCount ?? hub.counts?.releases_total ?? items.length;

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <span className="ch-muted" style={{ fontSize: 12 }}>已加载 {items.length} / 共 {total} 个已打包版本</span>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={releasesQuery.loading || releasesQuery.refreshing}
          onClick={releasesQuery.refresh}
        >
          <IconRefresh size={12} />
          <span>{releasesQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>
      {releasesQuery.error && <ErrorNotice code={releasesQuery.error} prefix="读取版本列表失败" />}
      {items.length === 0 && !releasesQuery.loading ? (
        <EmptyState icon={<IconPackage size={18} />} title="暂无已打包版本" description="任务通过验收并合入后会自动打包生成版本。" />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {items.map(rel => {
            const seqLabel = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
            const shortCommit = rel.commit_sha ? rel.commit_sha.slice(0, 8) : "";
            const taskId = rel.task_id ?? "";
            const srcRev = rel.source_revision_id ?? "";
            const sourceKind = rel.source_kind ?? (taskId ? "task_merge" : "source_revision");
            const deliveryId = rel.latest_delivery_id || rel.delivery_id || null;
            const baseTitle = rel.task_title
              || (!taskId
                ? `源码提交 ${shortCommit || (srcRev ? shortenId(srcRev, 10) : shortenId(rel.object_id, 12, 6))}`
                : shortenId(rel.object_id, 12, 6));
            const heading = `${seqLabel ? `${seqLabel} ` : ""}${baseTitle}`;
            return (
              <div className="ch-card-subtle" key={rel.object_id} style={{ gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 13, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {heading}
                    </strong>
                    <span className="ch-code-tag">
                      {sourceKind === "source_revision" ? "源码提交" : "开发任务"}
                    </span>
                    {rel.revoked_at ? (
                      <StatusBadge value="revoked" label="已撤销" />
                    ) : rel.valid === false ? (
                      <StatusBadge value="invalid" label="已失效" />
                    ) : null}
                  </div>
                  <div className="ch-btn-group">
                    {deliveryId && (
                      <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(deliveryId)}>
                        交付进度
                      </button>
                    )}
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm"
                      onClick={() => nav.openRelease(rel.object_id)}
                    >
                      查看详情
                    </button>
                  </div>
                </div>
                {rel.change_summary && (
                  <p className="ch-muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.45 }}>
                    {rel.change_summary}
                  </p>
                )}
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                  <IdChip value={rel.object_id} />
                  {shortCommit && (
                    <span className="ch-code-inline">{shortCommit}</span>
                  )}
                  {srcRev && <IdChip value={srcRev} label="源码" />}
                  {rel.created_at && <TimeText value={rel.created_at} />}
                  {taskId && (
                    <IdChip value={taskId} label="任务" onClick={() => { nav.openTask(taskId); onClose(); }} />
                  )}
                </div>
              </div>
            );
          })}
          {releasesQuery.nextCursor && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={releasesQuery.loadingMore}
              onClick={() => { void releasesQuery.loadMore(); }}
            >
              {releasesQuery.loadingMore ? "加载中…" : `加载更多版本（${items.length} / ${total}）`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export function ReleaseDrawerBody({
  hub,
  releaseId,
  nav,
}: {
  hub: Hub;
  releaseId: string;
  nav: AppNavigation;
}) {
  const projectId = hub.project?.project_id ?? "";
  const route = projectId && releaseId ? objectPath(projectId, "releases", releaseId) : undefined;
  const query = useScopedQuery<ReleaseListItem & Json>({
    hub,
    route,
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0release\0${releaseId}`,
    deps: [hub.domainRevs.releases],
  });

  const detail = query.data;
  const deliveryId = detail?.latest_delivery_id ?? detail?.delivery_id ?? detail?.value?.delivery_id ?? null;

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <IdChip value={releaseId} label="版本" />
          {detail?.sequence_number != null && <span className="ch-code-tag">#{detail.sequence_number}</span>}
          {detail?.revoked_at ? (
            <StatusBadge value="revoked" label="已撤销" />
          ) : detail?.valid === false ? (
            <StatusBadge value="invalid" label="已失效" />
          ) : detail ? (
            <StatusBadge value="valid" label="有效" />
          ) : null}
          {detail?.created_at && <TimeText value={detail.created_at} />}
        </div>
        <div className="ch-btn-group">
          {deliveryId && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(deliveryId)}>
              查看交付进度
            </button>
          )}
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={query.loading || query.refreshing}
            onClick={query.reload}
          >
            <IconRefresh size={12} />
            <span>{query.refreshing ? "刷新中…" : "刷新"}</span>
          </button>
        </div>
      </div>

      {detail?.task_title && (
        <div className="ch-card-subtle" style={{ gap: 4 }}>
          <strong style={{ fontSize: 13 }}>{detail.task_title}</strong>
          {detail.change_summary && <span className="ch-muted" style={{ fontSize: 12 }}>{detail.change_summary}</span>}
        </div>
      )}

      {query.error && !detail && <ErrorNotice code={query.error} prefix="读取版本详情失败" />}
      {query.loading && !detail && <EmptyState title="正在读取版本详情…" />}
      {detail && (
        <>
          <ReleaseDetailView detail={detail} nav={nav} />
          <JsonDrawer value={detail} title="原始数据 JSON" />
        </>
      )}
    </div>
  );
}

export function ObjectDrawerBody({
  hub,
  objectId,
  objectKind,
  nav,
}: {
  hub: Hub;
  objectId: string;
  objectKind?: "release" | "configuration" | "environment";
  nav: AppNavigation;
}) {
  const projectId = hub.project?.project_id ?? "";
  const envRef = hub.environments.find(e => e.binding_id === objectId);
  const resolvedKind = objectKind
    ?? (envRef ? "environment" : undefined)
    ?? (objectId.startsWith("rel-") || objectId.startsWith("release-")
      ? "release"
      : objectId.startsWith("cfg-") || objectId.startsWith("config-")
        ? "configuration"
        : "environment");

  const routeMap = {
    release: "releases",
    configuration: "environment-configurations",
    environment: "environments",
  } as const;
  const route = projectId && objectId ? objectPath(projectId, routeMap[resolvedKind], objectId) : undefined;
  const query = useScopedQuery<Json>({
    hub,
    route,
    enabled: Boolean(route && resolvedKind !== "release"),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0obj\0${resolvedKind}\0${objectId}`,
    deps: [hub.domainRevs.environments, hub.domainRevs.deployments],
  });

  if (resolvedKind === "release") {
    return <ReleaseDrawerBody hub={hub} releaseId={objectId} nav={nav} />;
  }

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <IdChip value={objectId} label={resolvedKind === "configuration" ? "配置修订" : "环境"} />
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={query.loading || query.refreshing}
          onClick={query.reload}
        >
          <IconRefresh size={12} />
          <span>{query.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>
      {query.error && !query.data && <ErrorNotice code={query.error} prefix="读取对象详情失败" />}
      {query.loading && !query.data && <EmptyState title="正在读取详情…" />}
      {query.data && (
        <>
          {resolvedKind === "configuration" && <ConfigurationDetailView detail={query.data} />}
          {resolvedKind === "environment" && (
            <EnvironmentDetailView detail={query.data as EnvironmentView} envRef={envRef} nav={nav}>
              {route && <EnvironmentProbes hub={hub} route={`${route}/probes`} bindingId={objectId} reload={0} />}
            </EnvironmentDetailView>
          )}
          <JsonDrawer value={query.data} title="原始数据 JSON" />
        </>
      )}
    </div>
  );
}

export function PermissionsDrawerBody({ hub }: { hub: Hub }) {
  const overview = hub.overview;
  const groups = useMemo(() => {
    const map = new Map<string, { code: string; label: string }[]>();
    for (const code of hub.availableActions) {
      const meta = ACTION_META[code] ?? { label: code, group: "其他权限" };
      const list = map.get(meta.group) ?? [];
      list.push({ code, label: meta.label });
      map.set(meta.group, list);
    }
    return [...map.entries()];
  }, [hub.availableActions]);

  if (!overview) {
    return <EmptyState title="尚未打开项目" description="选择项目后可查看当前账号的权限。" />;
  }

  return (
    <div className="ch-form-stack">
      <div className="ch-card-subtle">
        <KeyValueGrid
          items={[
            { label: "当前项目", value: <strong>{overview.project.name}</strong> },
            { label: "权限修订", value: `r${overview.permission_revision}` },
            { label: "已授动作数", value: `${hub.availableActions.length} 项` },
          ]}
        />
      </div>
      {groups.length === 0 ? (
        <Callout tone="warn" title="当前项目没有可用权限">请联系项目管理员核对当前账户的角色绑定。</Callout>
      ) : (
        groups.map(([group, perms]) => (
          <div key={group} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-muted)", display: "flex", alignItems: "center", gap: 5 }}>
              <IconCheck size={12} style={{ color: "var(--success-fg)" }} />
              <span>{group}</span>
            </span>
            <div className="ch-perm-grid">
              {perms.map(p => (
                <div className="ch-perm-item" key={p.code}>
                  <span className="ch-perm-name">{p.label}</span>
                  <span className="ch-perm-code">{p.code}</span>
                </div>
              ))}
            </div>
          </div>
        ))
      )}
    </div>
  );
}
