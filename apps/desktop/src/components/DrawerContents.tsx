import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { ACTION_META, AGGREGATE_LABELS, canJumpEvent } from "../lib/status";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { AgentDiff, EnvironmentView, Json, ReleaseListItem, ReleaseListView } from "../types";
import type { Hub } from "../useHub";
import { DiffViewer } from "./DiffViewer";
import { EnvironmentProbes } from "./EnvironmentProbes";
import { IconActivity, IconCheck, IconPackage, IconRefresh, IconSearch } from "./Icons";
import { ConfigurationDetailView, EnvironmentDetailView, ReleaseDetailView } from "./ObjectDetailViews";
import { Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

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
  const snapshot = hub.snapshot;

  const kinds = useMemo(() => [...new Set(hub.events.map(e => e.aggregate_kind))], [hub.events]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return hub.events.filter(ev => {
      if (kindFilter !== "all" && ev.aggregate_kind !== kindFilter) return false;
      return !q || `${ev.event_type} ${ev.aggregate_kind} ${ev.aggregate_id} ${ev.cursor}`.toLowerCase().includes(q);
    });
  }, [hub.events, search, kindFilter]);

  if (!snapshot) {
    return <EmptyState icon={<IconActivity size={18} />} title="尚未打开项目" description="选择项目后即可查看实时同步事件流。" />;
  }

  const jumpEvent = (ev: Hub["events"][number]) => {
    if (ev.aggregate_kind === "task") { nav.openTask(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "integration") { nav.openMergeQueue(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "delivery") {
      if (ev.aggregate_id.startsWith("plan-")) nav.openPlan(ev.aggregate_id);
      else nav.openObject(ev.aggregate_id);
      return;
    }
    if (ev.aggregate_kind === "deployment") {
      const matched = snapshot.objects.find(o => o.kind === "plan" && o.operation_id === ev.aggregate_id);
      if (matched) nav.openPlan(matched.object_id);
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
        当前游标 <strong className="ch-mono">#{snapshot.cursor}</strong> · 已接收 {hub.events.length} 条事件 · 最近同步 <TimeText value={snapshot.captured_at} />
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
          title={hub.events.length === 0 ? "当前快照后暂无新事件" : "没有匹配的事件"}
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
                  onClick={canJumpEvent(ev, snapshot.objects) ? () => jumpEvent(ev) : undefined}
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
  const projectId = hub.snapshot?.project.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const [items, setItems] = useState<ReleaseListItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) {
      setItems([]);
      return;
    }
    let active = true;
    setLoading(true);
    setError("");
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => { if (active) setItems(data.items); })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [projectId, hub.generation, canRead, reload]);

  if (!projectId) return <EmptyState icon={<IconPackage size={18} />} title="尚未打开项目" />;

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <span className="ch-muted" style={{ fontSize: 12 }}>共 {items.length} 个已打包版本</span>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setReload(n => n + 1)}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "刷新"}</span>
        </button>
      </div>
      {error && <ErrorNotice code={error} prefix="读取版本列表失败" />}
      {items.length === 0 && !loading ? (
        <EmptyState icon={<IconPackage size={18} />} title="暂无已打包版本" description="任务通过验收并合入后会自动打包生成版本。" />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {items.map(rel => {
            const seqLabel = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
            const shortCommit = typeof rel.value.source_commit === "string" ? rel.value.source_commit.slice(0, 8) : "";
            const taskId = typeof rel.value.task_id === "string" ? rel.value.task_id : "";
            const srcRev = rel.source_revision_id ?? (typeof rel.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
            const sourceKind = rel.source_kind ?? rel.value.source_kind ?? (taskId ? "task_merge" : "source_revision");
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
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => nav.openRelease(rel.object_id)}
                  >
                    查看详情
                  </button>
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
  const projectId = hub.snapshot?.project.project_id ?? "";
  const route = projectId && releaseId ? objectPath(projectId, "releases", releaseId) : undefined;
  const query = useScopedQuery<ReleaseListItem & Json>({
    hub,
    route,
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0release\0${releaseId}`,
    deps: [hub.domainRevs.delivery],
  });

  const detail = query.data;

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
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
  const projectId = hub.snapshot?.project.project_id ?? "";
  const summaryObj = hub.snapshot?.objects.find(o => o.object_id === objectId);
  const resolvedKind = objectKind
    ?? (summaryObj?.kind === "plan" ? undefined : summaryObj?.kind)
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
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0obj\0${resolvedKind}\0${objectId}`,
    deps: [hub.domainRevs.delivery],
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
          {resolvedKind === "environment" && summaryObj && (
            <EnvironmentDetailView detail={query.data as EnvironmentView} object={summaryObj} nav={nav}>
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
  const snapshot = hub.snapshot;
  const groups = useMemo(() => {
    const actions = snapshot?.available_actions ?? [];
    const map = new Map<string, { code: string; label: string }[]>();
    for (const code of actions) {
      const meta = ACTION_META[code] ?? { label: code, group: "其他权限" };
      const list = map.get(meta.group) ?? [];
      list.push({ code, label: meta.label });
      map.set(meta.group, list);
    }
    return [...map.entries()];
  }, [snapshot?.available_actions]);

  if (!snapshot) {
    return <EmptyState title="尚未打开项目" description="选择项目后可查看当前账号的权限。" />;
  }

  return (
    <div className="ch-form-stack">
      <div className="ch-card-subtle">
        <KeyValueGrid
          items={[
            { label: "当前项目", value: <strong>{snapshot.project.name}</strong> },
            { label: "权限修订", value: `r${snapshot.project.permission_revision}` },
            { label: "已授动作数", value: `${snapshot.available_actions.length} 项` },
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
