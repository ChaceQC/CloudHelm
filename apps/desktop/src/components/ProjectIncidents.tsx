import { useEffect, useState } from "react";
import { formatLocalTime, shortenId } from "../lib/format";
import { incidentStates as states, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { Project } from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconRefresh, IconShieldAlert } from "./Icons";
import { IncidentDetailPane, type IncidentListData } from "./IncidentDetailPane";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge } from "./Primitives";

export function ProjectIncidents({ hub, nav, project, initialId, onBack }: {
  hub: Hub; nav: AppNavigation; project: Project; initialId: string; onBack?: () => void;
}) {
  const [id, select] = useState(initialId);
  const [reload, setReload] = useState(0);
  const route = `/api/projects/${encodeURIComponent(project.project_id)}/incidents`;
  const { data, error } = useIncidentQuery<IncidentListData>(hub, route, reload);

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

  const channelsConfigured = data ? Boolean(data.channels_configured ?? data.webhook_configured) : true;

  return (
    <div className="ch-split">
      <section className="ch-list-pane" aria-label="线上故障列表">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <h1 className="ch-list-title">运维与故障</h1>
            <div className="ch-btn-group">
              {onBack && <ActionButton size="sm" onClick={onBack}>返回</ActionButton>}
              <ActionButton size="sm" onClick={() => setReload(n => n + 1)}>
                <IconRefresh size={12} />
                <span>刷新</span>
              </ActionButton>
            </div>
          </div>
          {data && !channelsConfigured && (
            <span className="ch-muted" style={{ fontSize: 11 }}>未配置告警通知渠道，故障仅在桌面端展示</span>
          )}
        </div>

        <div className="ch-list-scroll">
          {data?.items.map(item => (
            <button
              key={item.incident_id}
              type="button"
              onClick={() => select(item.incident_id)}
              className={`ch-list-row ${id === item.incident_id ? "selected" : ""}`}
              aria-pressed={id === item.incident_id}
            >
              <div className="ch-row-top">
                <span className="ch-row-title">{item.impact}</span>
                <StatusBadge value={item.status} label={states[item.status]} />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">{item.environment_id}</span>
                <span>{item.severity === "critical" ? "严重" : "告警"}</span>
              </div>
              <div className="ch-row-meta">
                <span>{formatLocalTime(item.first_failed_at)}</span>
                <span>{item.owner_id ? shortenId(item.owner_id, 6, 4) : item.status === "closed" ? "已关闭" : "待处理"}</span>
              </div>
            </button>
          ))}
          {data && data.items.length === 0 && (
            <EmptyState
              icon={<IconCheckCircle size={20} />}
              title="线上运行正常，暂无故障"
              description="探针或容器监测发现服务异常或版本漂移时会自动汇总到这里。"
            />
          )}
        </div>
      </section>

      {error ? (
        <div className="ch-single-pane"><ErrorNotice code={error} prefix="读取故障列表失败" /></div>
      ) : !data || (!id && data.items.length > 0) ? (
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
