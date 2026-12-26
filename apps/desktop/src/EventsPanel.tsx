import { useMemo, useState } from "react";
import { IconActivity, IconSearch } from "./components/Icons";
import { ActionButton, EmptyState, IdChip, JsonDrawer, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { AGGREGATE_LABELS, canJumpEvent } from "./lib/status";
import type { Hub } from "./useHub";

export function EventsPanel({ hub, nav }: { hub: Hub; nav: AppNavigation }) {
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("all");
  const overview = hub.overview;

  const kinds = useMemo(() => {
    const set = new Set<string>();
    hub.events.forEach(e => set.add(e.aggregate_kind));
    return [...set];
  }, [hub.events]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return hub.events.filter(ev => {
      if (kindFilter !== "all" && ev.aggregate_kind !== kindFilter) return false;
      if (q && !`${ev.event_type} ${ev.aggregate_kind} ${ev.aggregate_id} ${ev.cursor}`.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [hub.events, search, kindFilter]);

  if (!overview) return null;

  const jumpEvent = (ev: Hub["events"][number]) => {
    if (ev.aggregate_kind === "task") { nav.openTask(ev.aggregate_id); return; }
    if (ev.aggregate_kind === "integration") { nav.openMergeQueue(ev.aggregate_id); return; }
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
      return;
    }
    if (ev.aggregate_kind === "maintenance") { nav.openTargets(); return; }
    if (ev.aggregate_kind === "github_actions") { nav.openActions(ev.aggregate_id); return; }
    if (ev.aggregate_kind === "incident" || ev.aggregate_kind === "incident_repair") {
      nav.openIncident(ev.aggregate_id);
    }
  };

  return (
    <div className="ch-single-pane">
      <div className="ch-events-toolbar">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>业务事件流</h1>
          <p className="ch-muted">
            按分发提交游标排序 · 当前概览游标 #{overview.cursor} · 已接收 {hub.events.length} 条增量事件
          </p>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <ActionButton onClick={() => nav.openIncident()}>前往运维与故障</ActionButton>
          <div className="ch-search-box" style={{ width: 220 }}>
            <IconSearch size={13} />
            <input
              className="ch-search-input"
              aria-label="筛选业务事件"
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder="搜索事件类型或对象 ID…"
            />
          </div>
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
                title={k}
              >
                {AGGREGATE_LABELS[k] ?? k}
              </button>
            ))}
          </div>
        </div>
      </div>

      {filtered.length === 0 ? (
        <EmptyState
          icon={<IconActivity size={20} />}
          title={hub.events.length === 0 ? "当前概览之后暂无新事件" : "没有匹配的事件"}
          description="实时 SSE 同步收到新提交的业务事件后，将自动按游标展示在此处。"
        />
      ) : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>游标</th>
                <th>事件类型</th>
                <th>所属模块</th>
                <th>关联对象</th>
                <th className="num">对象版本</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map(ev => (
                <tr key={ev.event_id} title={`协议版本：${ev.schema_version}`}>
                  <td className="ch-mono" style={{ fontWeight: 600 }}>#{ev.cursor}</td>
                  <td className="ch-mono">{ev.event_type}</td>
                  <td><span className="ch-code-tag" title={ev.aggregate_kind}>{AGGREGATE_LABELS[ev.aggregate_kind] ?? ev.aggregate_kind}</span></td>
                  <td>
                    <IdChip
                      value={ev.aggregate_id}
                      onClick={canJumpEvent(ev) ? () => jumpEvent(ev) : undefined}
                    />
                  </td>
                  <td className="num">v{ev.aggregate_version}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div style={{ display: "flex", alignItems: "center", gap: 12, fontSize: 12 }} className="ch-muted">
        <span>同步流：<IdChip value={overview.stream_id} /></span>
        <span>概览同步：<TimeText value={overview.captured_at} /></span>
      </div>

      <JsonDrawer
        value={{ stream_id: overview.stream_id, cursor: overview.cursor, permission_revision: overview.permission_revision, captured_at: overview.captured_at }}
        title="查看同步位置元数据"
      />
    </div>
  );
}
