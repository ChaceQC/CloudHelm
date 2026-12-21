import { useMemo, useState } from "react";
import { IconActivity, IconSearch } from "./components/Icons";
import { ProjectIncidents } from "./components/ProjectIncidents";
import { ActionButton, EmptyState, IdChip, JsonDrawer, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import type { Hub } from "./useHub";

const AGGREGATE_KIND_LABELS: Record<string, string> = {
  task: "任务",
  agent_run: "Agent 运行",
  integration: "合并队列",
  github_actions: "GitHub Actions",
  delivery: "交付对象",
  deployment: "部署执行",
  maintenance: "目标机维护",
  incident: "项目故障",
  incident_repair: "故障修复",
  incident_restart: "后端重启",
  emergency_priority: "紧急排序",
  emergency_budget: "应急预算",
  project: "项目",
  workspace: "工作区",
  human_test: "人工测试",
};

export function EventsPanel({ hub, nav }: { hub: Hub; nav: AppNavigation }) {
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("all");
  const [incidentId, setIncidentId] = useState<string | null>(null);
  const snapshot = hub.snapshot;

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

  if (!snapshot) return null;
  if (incidentId !== null) {
    return <ProjectIncidents hub={hub} nav={nav} project={snapshot.project} initialId={incidentId}
      onBack={() => setIncidentId(null)} />;
  }

  return (
    <div className="ch-single-pane">
      <div className="ch-events-toolbar">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>业务事件流</h1>
          <p className="ch-muted">
            按分发提交游标排序 · 当前快照游标 #{snapshot.cursor} · 已接收 {hub.events.length} 条增量事件
          </p>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <ActionButton variant="primary" onClick={() => setIncidentId("")}>项目故障</ActionButton>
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
                {AGGREGATE_KIND_LABELS[k] ?? k}
              </button>
            ))}
          </div>
        </div>
      </div>

      {filtered.length === 0 ? (
        <EmptyState
          icon={<IconActivity size={20} />}
          title={hub.events.length === 0 ? "当前快照之后暂无新事件" : "没有匹配的事件"}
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
                  <td><span className="ch-code-tag" title={ev.aggregate_kind}>{AGGREGATE_KIND_LABELS[ev.aggregate_kind] ?? ev.aggregate_kind}</span></td>
                  <td>
                    <IdChip
                      value={ev.aggregate_id}
                      onClick={
                        ev.aggregate_kind === "task"
                          ? () => nav.openTask(ev.aggregate_id)
                          : ev.aggregate_kind === "integration"
                            ? () => nav.openMergeQueue(ev.aggregate_id)
                            : ev.aggregate_kind === "delivery"
                              ? () => (ev.aggregate_id.startsWith("plan-") ? nav.openPlan(ev.aggregate_id) : nav.openObject(ev.aggregate_id))
                              : ev.aggregate_kind === "deployment"
                                ? (() => {
                                  const matchedPlan = snapshot.objects.find(o => o.kind === "plan" && o.operation_id === ev.aggregate_id);
                                  return matchedPlan ? () => nav.openPlan(matchedPlan.object_id) : undefined;
                                })()
                                : ev.aggregate_kind === "maintenance" ? () => nav.goPage("targets")
                                : ev.aggregate_kind === "github_actions" ? () => nav.openActions(ev.aggregate_id)
                                : ev.aggregate_kind === "incident" || ev.aggregate_kind === "incident_repair"
                                  ? () => setIncidentId(ev.aggregate_id) : undefined
                      }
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
        <span>同步流：<IdChip value={snapshot.stream_id} /></span>
        <span>快照捕获：<TimeText value={snapshot.captured_at} /></span>
      </div>

      <JsonDrawer
        value={{ stream_id: snapshot.stream_id, captured_at: snapshot.captured_at, tombstones: snapshot.tombstones }}
        title="查看同步位置与删除记录元数据"
      />
    </div>
  );
}
