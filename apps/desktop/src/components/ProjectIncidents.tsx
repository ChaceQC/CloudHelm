import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { formatLocalTime } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { INCIDENT_SOURCE_LABELS } from "../lib/status";
import { usePaginatedQuery } from "../lib/usePaginatedQuery";
import "../styles/ops-settings.css";
import type { IncidentPage, IncidentView, Project } from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconRefresh, IconSearch, IconShieldAlert } from "./Icons";
import { buildIncidentCorrelationMap } from "./incident-detail/relatedIncidents";
import { IncidentDetailPane, type IncidentListData } from "./IncidentDetailPane";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge } from "./Primitives";
import { ResizablePane } from "./ResizablePane";

type IncidentStatusFilter = "all" | "open" | "investigating" | "observing" | "resolved" | "closed";

interface RelatedGroupFilter {
  envName: string;
  ids: Set<string>;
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
  const [bindingFilter, setBindingFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState<RelatedGroupFilter | null>(null);
  const [expandedClusters, setExpandedClusters] = useState<Record<string, boolean>>({});
  const rowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const route = `/api/projects/${encodeURIComponent(project.project_id)}/incidents`;
  const params = useMemo(
    () => ({
      ...(statusFilter !== "all" ? { state: statusFilter } : {}),
      ...(bindingFilter ? { binding_id: bindingFilter } : {}),
    }),
    [statusFilter, bindingFilter],
  );

  const incidentsQuery = usePaginatedQuery<IncidentView, IncidentPage>({
    hub,
    path: route,
    params,
    limit: 20,
    enabled: Boolean(project.project_id),
    refreshKey: hub.domainRevs.incidents + reload,
    getId: item => item.incident_id,
    getVersion: item => item.revision ?? 0,
    deletedIds: hub.deletedIdsOf("incident"),
  });

  const items = incidentsQuery.items;
  const totalCount = incidentsQuery.totalCount ?? items.length;
  const pageMeta = incidentsQuery.lastPage;
  const hasLoaded = pageMeta !== null;

  useEffect(() => {
    if (initialId) select(initialId);
  }, [initialId]);

  useEffect(() => {
    if (!id && items.length > 0) {
      const current = items.find(item => item.status !== "closed") ?? items[0];
      select(current.incident_id);
    }
  }, [items, id]);

  const correlationMap = useMemo(() => buildIncidentCorrelationMap(items), [items]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter(item => {
      if (groupFilter && !groupFilter.ids.has(item.incident_id)) return false;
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
  }, [items, search, groupFilter]);

  const listData: IncidentListData | null = useMemo(() => {
    if (!pageMeta) return null;
    return {
      items,
      can_manage: pageMeta.can_manage,
      can_respond: pageMeta.can_respond,
      can_request: pageMeta.can_request,
      can_approve: pageMeta.can_approve,
      channels_configured: pageMeta.channels_configured,
    };
  }, [pageMeta, items]);

  const channelsConfigured = pageMeta ? Boolean(pageMeta.channels_configured) : true;
  const selectedIncident = items.find(item => item.incident_id === id);
  const channelJumpBindingId =
    selectedIncident?.binding_id
    ?? items[0]?.binding_id
    ?? hub.environments[0]?.binding_id;

  const filterChips: ReadonlyArray<{ key: IncidentStatusFilter; label: string }> = [
    { key: "all", label: "全部" },
    { key: "open", label: "未关闭" },
    { key: "investigating", label: "排查中" },
    { key: "observing", label: "观察中" },
    { key: "resolved", label: "已恢复" },
    { key: "closed", label: "已关闭" },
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

  const handleManualRefresh = () => {
    incidentsQuery.refresh();
    setReload(n => n + 1);
  };

  const toggleClusterExpand = (incidentId: string) => {
    setExpandedClusters(prev => ({ ...prev, [incidentId]: !prev[incidentId] }));
  };

  return (
    <div className="ch-split">
      <ResizablePane
        as="section"
        className="ch-list-pane"
        ariaLabel="线上故障列表"
        storageKey="cloudhelm-width-incident-list"
        defaultWidth={326}
        minWidth={248}
        maxWidth={480}
      >
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <div className="ch-row">
              <h1 className="ch-list-title">运维与故障</h1>
              {hasLoaded && <span className="ch-list-count">{items.length}/{totalCount}</span>}
            </div>
            <div className="ch-btn-group">
              {onBack && <ActionButton size="sm" onClick={onBack}>返回</ActionButton>}
              <ActionButton
                size="sm"
                disabled={incidentsQuery.loading || incidentsQuery.refreshing}
                onClick={handleManualRefresh}
              >
                <IconRefresh size={12} />
                <span>{incidentsQuery.refreshing ? "刷新中…" : "刷新"}</span>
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
                placeholder="筛选当前列表影响、环境或服务…"
                aria-label="筛选故障"
              />
            </div>

            {hub.environments.length > 0 && (
              <select
                className="ch-select ch-select-sm"
                aria-label="按环境筛选故障"
                value={bindingFilter}
                onChange={e => {
                  setBindingFilter(e.target.value);
                  setGroupFilter(null);
                }}
              >
                <option value="">全部环境</option>
                {hub.environments.map(env => (
                  <option key={env.binding_id} value={env.binding_id}>
                    {env.environment_id}{env.target_id ? ` · ${env.target_id}` : ""}
                  </option>
                ))}
              </select>
            )}

            <div className="ch-incident-filter-chips" role="group" aria-label="按状态筛选故障">
              {filterChips.map(chip => (
                <button
                  key={chip.key}
                  type="button"
                  className={`ch-incident-filter-chip ${statusFilter === chip.key ? "active" : ""}`}
                  aria-pressed={statusFilter === chip.key}
                  onClick={() => {
                    setStatusFilter(chip.key);
                    setGroupFilter(null);
                  }}
                >
                  <span>{chip.label}</span>
                </button>
              ))}
            </div>

            {groupFilter && (
              <div className="ch-channel-banner">
                <span>仅看「{groupFilter.envName}」同窗关联故障（{groupFilter.ids.size} 条）</span>
                <button type="button" className="ch-btn ch-btn-xs" onClick={() => setGroupFilter(null)}>
                  显示全部
                </button>
              </div>
            )}

            {hasLoaded && !channelsConfigured && (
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
          {incidentsQuery.error && hasLoaded && (
            <div className="ch-stack-xs">
              <ErrorNotice
                tone="warn"
                code={incidentsQuery.error}
                prefix="刷新故障列表失败"
                action={<button type="button" className="ch-btn ch-btn-sm" onClick={incidentsQuery.refresh}>重试</button>}
              />
            </div>
          )}

          {filteredItems.map((item, idx) => {
            const corr = correlationMap.get(item.incident_id);
            const hasPeers = Boolean(corr && corr.relatedPeers.length > 0);
            const linkedContainer = corr?.linkedContainerIncident ?? null;
            const linkedProbes = corr?.linkedProbeIncidents ?? [];
            const clusterExpanded = Boolean(expandedClusters[item.incident_id]);

            return (
              <div key={item.incident_id} className="ch-stack-xs">
                <button
                  ref={el => {
                    if (el) rowRefs.current.set(item.incident_id, el);
                    else rowRefs.current.delete(item.incident_id);
                  }}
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
                    <span className="ch-row-title ch-flex-1">{item.impact}</span>
                    <StatusBadge value={item.status} domain="incident" />
                  </div>
                  <div className="ch-row-meta">
                    <span className="ch-row-sub">{item.environment_id}</span>
                    <span title={item.owner_id ?? undefined}>处理人：{ownerLabel(item)}</span>
                  </div>
                  {(item.previous_id || item.acknowledged_at || linkedContainer || linkedProbes.length > 0 || (item.affected_services && item.affected_services.length > 0)) && (
                    <div className="ch-row-meta ch-row-wrap">
                      {linkedContainer && (
                        <span className="ch-sev-badge warning">关联容器异常</span>
                      )}
                      {linkedProbes.length > 0 && (
                        <span className="ch-code-tag">同窗触发 {linkedProbes.length} 条探针告警</span>
                      )}
                      {!linkedContainer && linkedProbes.length === 0 && hasPeers && (
                        <span className="ch-code-tag">同环境并发 {corr!.relatedPeers.length} 条</span>
                      )}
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

                {hasPeers && corr && (
                  <div className="ch-card-subtle ch-stack-xs">
                    <div className="ch-row-between ch-row-wrap">
                      <span className="ch-field-hint">
                        {linkedContainer
                          ? "5 分钟内同环境出现容器停机，建议优先排查主故障"
                          : linkedProbes.length > 0
                            ? `5 分钟内并发产生 ${linkedProbes.length} 条探针异常`
                            : `5 分钟内同环境另有 ${corr.relatedPeers.length} 条相关故障`}
                      </span>
                      <div className="ch-btn-group">
                        {linkedContainer && (
                          <button
                            type="button"
                            className="ch-btn ch-btn-xs"
                            onClick={() => select(linkedContainer.incident_id)}
                          >
                            跳往容器主故障
                          </button>
                        )}
                        <button
                          type="button"
                          className="ch-btn ch-btn-xs"
                          onClick={() => toggleClusterExpand(item.incident_id)}
                        >
                          {clusterExpanded ? "收起关联" : `展开关联 (${corr.relatedPeers.length})`}
                        </button>
                        <button
                          type="button"
                          className="ch-btn ch-btn-xs"
                          onClick={() => setGroupFilter({ envName: item.environment_id, ids: new Set(corr.clusterIds) })}
                        >
                          仅看同组
                        </button>
                      </div>
                    </div>
                    {clusterExpanded && (
                      <div className="ch-stack-xs">
                        {corr.relatedPeers.map(peer => (
                          <button
                            key={peer.incident_id}
                            type="button"
                            className="ch-btn ch-btn-xs ch-row-between ch-w-full"
                            onClick={() => select(peer.incident_id)}
                          >
                            <span className="ch-truncate">
                              [{INCIDENT_SOURCE_LABELS[peer.source] ?? peer.source}] {peer.impact}
                            </span>
                            <StatusBadge value={peer.status} domain="incident" />
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}

          {incidentsQuery.nextCursor && (
            <div className="ch-mt-sm">
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-w-full"
                disabled={incidentsQuery.loadingMore}
                onClick={() => { void incidentsQuery.loadMore(); }}
              >
                {incidentsQuery.loadingMore ? "加载中…" : `加载更多故障（已显示 ${items.length} / ${totalCount}）`}
              </button>
            </div>
          )}

          {hasLoaded && items.length > 0 && filteredItems.length === 0 && (
            <EmptyState
              title="没有符合条件的故障记录"
              description="尝试清空关键词或切换筛选查看全部记录。"
              action={(
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => {
                    setSearch("");
                    setStatusFilter("all");
                    setBindingFilter("");
                    setGroupFilter(null);
                  }}
                >
                  清除筛选
                </button>
              )}
            />
          )}

          {hasLoaded && items.length === 0 && (
            <EmptyState
              icon={<IconCheckCircle size={20} />}
              title={statusFilter === "all" && !bindingFilter ? "线上运行正常，暂无故障" : "当前筛选条件下暂无故障"}
              description={
                statusFilter === "all" && !bindingFilter
                  ? "探针或容器监测发现服务异常或版本漂移时会自动汇总到这里。"
                  : "可以切换状态或环境筛选查看更多记录。"
              }
            />
          )}
        </div>
      </ResizablePane>

      {incidentsQuery.error && !hasLoaded ? (
        <div className="ch-single-pane">
          <ErrorNotice
            code={incidentsQuery.error}
            prefix="读取故障列表失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={incidentsQuery.refresh}>重试</button>}
          />
        </div>
      ) : !listData || (!id && items.length > 0) ? (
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
          list={listData}
          onSelect={select}
          onRefresh={handleManualRefresh}
          route={`${route}/${encodeURIComponent(id)}`}
          reload={reload}
        />
      )}
    </div>
  );
}
