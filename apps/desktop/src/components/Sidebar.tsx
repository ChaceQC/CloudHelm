import type { ComponentType } from "react";
import type { AppPage } from "../lib/navigation";
import {
  IconActivity, IconGitMerge, IconLink, IconPackage, IconPlan, IconSearch, IconServer, IconSidebar, IconSliders, IconTasks, IconUsers,
} from "./Icons";

interface NavItem {
  key: AppPage;
  label: string;
  icon: ComponentType<{ size?: number }>;
  badge?: number;
  badgeTone?: "warn" | "danger";
}

interface NavGroup {
  title: string;
  items: NavItem[];
}

export function Sidebar({
  page,
  collapsed,
  blockedTaskCount,
  pendingPlanCount,
  userName,
  onSelectPage,
  onToggleCollapse,
}: {
  page: AppPage;
  collapsed: boolean;
  blockedTaskCount: number;
  pendingPlanCount: number;
  userName: string | null;
  onSelectPage: (page: AppPage) => void;
  onToggleCollapse: () => void;
}) {
  const groups: NavGroup[] = [
    {
      title: "研发协作",
      items: [
        {
          key: "tasks",
          label: "任务工作台",
          icon: IconTasks,
          badge: blockedTaskCount > 0 ? blockedTaskCount : undefined,
          badgeTone: "warn",
        },
        {
          key: "merge_queue",
          label: "合并队列",
          icon: IconGitMerge,
        },
        {
          key: "models",
          label: "模型配置",
          icon: IconSliders,
        },
      ],
    },
    {
      title: "发布交付",
      items: [
        {
          key: "plans",
          label: "部署批准",
          icon: IconPlan,
          badge: pendingPlanCount > 0 ? pendingPlanCount : undefined,
          badgeTone: "warn",
        },
        { key: "delivery", label: "交付对象", icon: IconPackage },
        { key: "targets", label: "远端节点", icon: IconServer },
      ],
    },
    {
      title: "诊断核对",
      items: [
        { key: "members", label: "成员权限", icon: IconUsers },
        { key: "operations", label: "原操作查询", icon: IconSearch },
        { key: "events", label: "业务事件", icon: IconActivity },
        { key: "connection", label: "连接与会话", icon: IconLink },
      ],
    },
  ];

  const initial = (userName?.trim()?.[0] ?? "未").toUpperCase();

  return (
    <aside className={`ch-sidebar ${collapsed ? "collapsed" : ""}`}>
      <div className="ch-brand">
        <span className="ch-brand-mark" aria-hidden="true">云</span>
        {!collapsed && (
          <div className="ch-brand-text">
            <span className="ch-brand-name">CloudHelm</span>
            <span className="ch-brand-sub">工程工作台</span>
          </div>
        )}
      </div>

      <nav className="ch-nav" aria-label="工作台导航">
        {groups.map(group => (
          <div className="ch-nav-group" key={group.title}>
            {!collapsed && <div className="ch-nav-group-label">{group.title}</div>}
            {group.items.map(item => {
              const Icon = item.icon;
              return (
                <button
                  key={item.key}
                  type="button"
                  className="ch-nav-item"
                  aria-current={page === item.key ? "page" : undefined}
                  title={collapsed ? item.label : undefined}
                  onClick={() => onSelectPage(item.key)}
                >
                  <Icon size={15} />
                  {!collapsed && <span className="ch-nav-item-label">{item.label}</span>}
                  {!collapsed && item.badge !== undefined && (
                    <span className={`ch-nav-badge ${item.badgeTone ?? ""}`} title={`${item.label}待处理 ${item.badge}`}>
                      {item.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        ))}
      </nav>

      <div className="ch-sidebar-footer">
        {!collapsed && (
          <button
            type="button"
            className="ch-user-pill"
            onClick={() => onSelectPage("connection")}
            title={userName ? `当前用户：${userName}` : "管理 Hub 连接"}
          >
            <span className="ch-user-avatar">{initial}</span>
            <span className="ch-user-name">{userName ?? "尚未连接"}</span>
          </button>
        )}
        <button
          type="button"
          className="ch-btn ch-btn-ghost ch-btn-icon"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "展开侧边导航" : "折叠侧边导航"}
          title={collapsed ? "展开侧边导航" : "折叠侧边导航"}
        >
          <IconSidebar size={15} />
        </button>
      </div>
    </aside>
  );
}
