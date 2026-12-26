import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { formatLocalTime } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/ops-settings.css";
import type { IncidentView, Project } from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconRefresh, IconSearch, IconShieldAlert } from "./Icons";
import { IncidentDetailPane, type IncidentListData } from "./IncidentDetailPane";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge } from "./Primitives";
import { ResizablePane } from "./ResizablePane";

type IncidentStatusFilter = "all" | "active" | "observing" | "closed";

function matchesStatusFilter(item: IncidentView, filter: IncidentStatusFilter): boolean {
  if (filter === "all") return true;
  if (filter === "active") return item.status === "investigating";
  if (filter === "observing") return item.status === "observing" || item.status === "resolved";
  return item.status === "closed";
}

function ownerLabel(item: IncidentView): string {
  return item.owner_display_name ?? item.owner_id ?? "未认领";
}

export function ProjectIncidents({ hub, nav, project, initialId, onBack }: {
  hub: Hub; nav: AppNavigation; project: Project; initialId: string; onBack?: () => void;
}) {
  const [id, select] = useState(initialId);
  const [reload, setReload] = useState(0);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<IncidentStatusFilter>("all");
  const rowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const route = `/api/projects/${encodeURIComponent(project.project_id)}/incidents`;
  const {
    data,
    error,
    refreshError,
    loading,
    refreshing,
    reload: reloadList,
  } = useScopedQuery<IncidentListData>({
    hub,
    route,
    deps: [hub.domainRevs.incidents, reload],
  });

  useEffect(() => {
    if (initialId) select(initialId);
  }, [initialId]);

  useEffect(() => {
    if (!id && data?.items.length) {
      const current = data.items.find(item => item.status !== "closed") ?? data.items[0];
      select(current.incident_id);
    }
  }, [data, id]);

  useEffect(() => {
    if (hub.connection !== "live") return;
    const timer = setInterval(() => setReload(n => n + 1), 25_000);
    return () => clearInterval(timer);
  }, [hub.connection]);

  const items = data?.items ?? [];

  const counts = useMemo(() => {
    let active = 0;
    let observing = 0;
    let closed = 0;
    for (const item of items) {
      if (item.status === "investigating") active += 1;
      else if (item.status === "observing" || item.status === "resolved") observing += 1;
      else if (item.status === "closed") closed += 1;
    }
    return { all: items.length, active, observing, closed };
  }, [items]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter(item => {
      if (!matchesStatusFilter(item, statusFilter)) return false;
      if (!q) return true;
      const haystack = [
        item.impact,
        item.environment_id,
        item.incident_id,
        item.owner_display_name ?? "",
        item.owner_id ?? "",
        item.source,
        ...(item.affected_services ?? []),
      ].join(" ").toLowerCase();
      return haystack.includes(q);
    });
  }, [items, search, statusFilter]);

  const channelsConfigured = data ? Boolean(data.channels_configured ?? data.webhook_configured) : true;
  const selectedIncident = items.find(item => item.incident_id === id);
  const channelJumpBindingId =
    selectedIncident?.binding_id
    ?? items[0]?.binding_id
    ?? hub.snapshot?.objects.find(o => o.kind === "environment")?.object_id;

  const filterChips: ReadonlyArray<{ key: IncidentStatusFilter; label: string; count: number }> = [
    { key: "all", label: "全部", count: counts.all },
    { key: "active", label: "活跃", count: counts.active },
    { key: "observing", label: "观察中", count: counts.observing },
    { key: "closed", label: "已关闭", count: counts.closed },
  ];

  const focusAndSelect = (index: number) => {
    const target = filteredItems[index];
    if (!target) return;
    select(target.incident_id);
    const btn = rowRefs.current.get(target.incident_id);
    btn?.focus({ preventScroll: true });
    btn?.scrollIntoView({ block: "nearest" });
  };

  const handleSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.key !== "ArrowDown" || filteredItems.length === 0) return;
    e.preventDefault();
    const currentIdx = search.trim() ? -1 : filteredItems.findIndex(item => item.incident_id === id);
    focusAndSelect(currentIdx >= 0 ? currentIdx : 0);
  };

  const handleRowKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    if (filteredItems.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      focusAndSelect(Math.min(filteredItems.length - 1, index + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      focusAndSelect(Math.max(0, index - 1));
    } else if (e.key === "Home") {
      e.preventDefault();
      focusAndSelect(0);
    } else if (e.key === "End") {
      e.preventDefault();
      focusAndSelect(filteredItems.length - 1);
    }
  };

  return (
    <div className="ch-split">
      <ResizablePane
        as="section"
        className="ch-list-pane"
        ariaLabel="线上故障列表"
        storageKey="cloudhelm-width-incident-list"
        defaultWidth={316}
        minWidth={240}
        maxWidth={480}
      >
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <h1 className="ch-list-title">运维与故障</h1>
            <div className="ch-btn-group">
              {onBack && <ActionButton size="sm" onClick={onBack}>返回</ActionButton>}
              <ActionButton
                size="sm"
                disabled={loading || refreshing}
                onClick={() => setReload(n => n + 1)}
              >
                <IconRefresh size={12} />
                <span>{refreshing ? "刷新中…" : "刷新"}</span>
              </ActionButton>
            </div>
          </div>

          <div className="ch-list-controls">
            <div className="ch-search-box">
              <IconSearch size={13} />
              <input
                className="ch-search-input"
                value={search}
                onChange={e => setSearch(e.target.value)}
                onKeyDown={handleSearchKeyDown}
                placeholder="搜索故障影响、环境、服务或处理人…"
                aria-label="搜索故障"
              />
            </div>

            <div className="ch-incident-filter-chips" role="group" aria-label="按状态筛选故障">
              {filterChips.map(chip => (
                <button
                  key={chip.key}
                  type="button"
                  className={`ch-incident-filter-chip ${statusFilter === chip.key ? "active" : ""}`}
                  aria-pressed={statusFilter === chip.key}
                  onClick={() => setStatusFilter(chip.key)}
                >
                  <span>{chip.label}</span>
                  <span className="ch-incident-filter-chip-count">{chip.count}</span>
                </button>
              ))}
            </div>

            {data && !channelsConfigured && (
              <div className="ch-channel-banner">
                <span>未配置通知渠道，故障仅在桌面端展示</span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => nav.openDeploy(channelJumpBindingId, "environments")}
                >
                  去配置渠道
                </button>
              </div>
            )}
          </div>
        </div>

        <div className="ch-list-scroll">
          {refreshError && (
            <div style={{ padding: "8px 10px 4px" }}>
              <ErrorNotice
                tone="warn"
                code={refreshError}
                prefix="刷新故障列表失败"
                action={(
                  <button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>
                    重试
                  </button>
                )}
              />
            </div>
          )}
          {filteredItems.map((item, idx) => (
            <button
              ref={el => {
                if (el) rowRefs.current.set(item.incident_id, el);
                else rowRefs.current.delete(item.incident_id);
              }}
              key={item.incident_id}
              type="button"
              onClick={() => select(item.incident_id)}
              onKeyDown={e => handleRowKeyDown(e, idx)}
              className={`ch-list-row ch-incident-row sev-${item.severity} ${item.status === "closed" ? "is-closed" : ""} ${id === item.incident_id ? "selected" : ""}`}
              aria-pressed={id === item.incident_id}
            >
              <div className="ch-row-top">
                <span className={`ch-sev-badge ${item.severity}`}>
                  {item.severity === "critical" ? "严重" : "告警"}
                </span>
                <span className="ch-row-title" style={{ flex: 1 }}>{item.impact}</span>
                <StatusBadge value={item.status} domain="incident" />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">{item.environment_id}</span>
                <span title={item.owner_id ?? undefined}>处理人：{ownerLabel(item)}</span>
              </div>
              {(item.previous_id || item.acknowledged_at || (item.affected_services && item.affected_services.length > 0)) && (
                <div className="ch-row-meta" style={{ flexWrap: "wrap", gap: 4 }}>
                  {item.previous_id && (
                    <span className="ch-code-tag" title={`复发自 ${item.previous_id}`}>复发</span>
                  )}
                  {item.acknowledged_at && (
                    <span
                      className="ch-code-tag"
                      title={`由 ${item.acknowledged_by_display_name ?? item.acknowledged_by ?? "成员"} 于 ${formatLocalTime(item.acknowledged_at)} 确认已收到告警`}
                    >
                      已确认告警
                    </span>
                  )}
                  {item.affected_services && item.affected_services.length > 0 && (
                    <span className="ch-mono">{item.affected_services.slice(0, 2).join("、")}</span>
                  )}
                </div>
              )}
              <div className="ch-row-meta">
                <span title={`首次异常：${formatLocalTime(item.first_failed_at)}`}>
                  首次 {formatLocalTime(item.first_failed_at)}
                </span>
                {item.last_observed_at && (
                  <span title={`最后观测：${formatLocalTime(item.last_observed_at)}`}>
                    最近观测 {formatLocalTime(item.last_observed_at)}
                  </span>
                )}
              </div>
            </button>
          ))}
          {data && items.length > 0 && filteredItems.length === 0 && (
            <EmptyState
              title="没有符合条件的故障记录"
              description="尝试清空关键词或切换状态筛选查看全部记录。"
              action={(
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => { setSearch(""); setStatusFilter("all"); }}
                >
                  清除筛选
                </button>
              )}
            />
          )}
          {data && items.length === 0 && (
            <EmptyState
              icon={<IconCheckCircle size={20} />}
              title="线上运行正常，暂无故障"
              description="探针或容器监测发现服务异常或版本漂移时会自动汇总到这里。"
            />
          )}
        </div>
      </ResizablePane>

      {error && !data ? (
        <div className="ch-single-pane">
          <ErrorNotice
            code={error}
            prefix="读取故障列表失败"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>
                重试
              </button>
            )}
          />
        </div>
      ) : !data || (!id && items.length > 0) ? (
        <div className="ch-single-pane"><EmptyState title="正在读取故障记录…" /></div>
      ) : !id ? (
        <div className="ch-single-pane">
          <EmptyState
            icon={<IconShieldAlert size={22} />}
            title="当前项目暂无线上故障"
            description="系统持续检查已绑定环境的容器与探针状态，出现异常时会自动诊断并通知。"
          />
        </div>
      ) : (
        <IncidentDetailPane
          key={id}
          hub={hub}
          nav={nav}
          list={data}
          onSelect={select}
          onRefresh={() => setReload(n => n + 1)}
          route={`${route}/${encodeURIComponent(id)}`}
          reload={reload}
        />
      )}
    </div>
  );
}
