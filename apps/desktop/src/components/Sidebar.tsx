import type { ComponentType } from "react";
import type { AppPage } from "../lib/navigation";
import {
  IconInbox, IconRocket, IconSettings, IconShieldAlert, IconSidebar, IconTasks, IconWrench,
} from "./Icons";

interface NavItem {
  key: AppPage;
  label: string;
  hint: string;
  icon: ComponentType<{ size?: number }>;
  badge?: number;
  badgeTone?: "warn" | "danger";
  requiresConnection?: boolean;
}

export function Sidebar({
  page,
  collapsed,
  connected,
  inboxCount,
  attentionTaskCount,
  deployBadgeCount,
  incidentCount,
  userName,
  onSelectPage,
  onOpenConnection,
  onToggleCollapse,
}: {
  page: AppPage;
  collapsed: boolean;
  connected: boolean;
  inboxCount: number;
  attentionTaskCount: number;
  deployBadgeCount: number;
  incidentCount: number;
  userName: string | null;
  onSelectPage: (page: AppPage) => void;
  onOpenConnection: () => void;
  onToggleCollapse: () => void;
}) {
  const primaryItems: NavItem[] = [
    {
      key: "inbox",
      label: "待办总览",
      hint: "查看所有需要拍板的事项与后台自动流水线",
      icon: IconInbox,
      badge: inboxCount > 0 ? inboxCount : undefined,
      badgeTone: incidentCount > 0 ? "danger" : "warn",
      requiresConnection: true,
    },
    {
      key: "tasks",
      label: "研发任务",
      hint: "查看需求自动开发、验收与合入进展",
      icon: IconTasks,
      badge: attentionTaskCount > 0 ? attentionTaskCount : undefined,
      badgeTone: "warn",
      requiresConnection: true,
    },
    {
      key: "deploy",
      label: "发布与环境",
      hint: "按环境查看线上版本、预检结果并批准部署",
      icon: IconRocket,
      badge: deployBadgeCount > 0 ? deployBadgeCount : undefined,
      badgeTone: "warn",
      requiresConnection: true,
    },
    {
      key: "incidents",
      label: "运维与故障",
      hint: "查看线上故障诊断、自动调查结论并快速处置",
      icon: IconShieldAlert,
      badge: incidentCount > 0 ? incidentCount : undefined,
      badgeTone: "danger",
      requiresConnection: true,
    },
  ];

  const centerItems: NavItem[] = [
    {
      key: "settings",
      label: "设置中心",
      hint: "项目设置、默认源码、成员权限、模型配置、集成 CI 与连接状态",
      icon: IconSettings,
      requiresConnection: false,
    },
    {
      key: "toolbox",
      label: "排障工具箱",
      hint: "合并队列、交付对象、历史部署计划、远端节点、操作核对与业务事件",
      icon: IconWrench,
      requiresConnection: true,
    },
  ];

  const initial = (userName?.trim()?.[0] ?? "未").toUpperCase();

  const renderItem = (item: NavItem) => {
    const Icon = item.icon;
    const disabled = !connected && item.requiresConnection;
    return (
      <button
        key={item.key}
        type="button"
        className="ch-nav-item"
        disabled={disabled}
        aria-current={page === item.key ? "page" : undefined}
        title={disabled ? `${item.label}（请先连接 Hub）` : collapsed ? `${item.label}：${item.hint}` : item.hint}
        onClick={() => onSelectPage(item.key)}
      >
        <Icon size={15} />
        {!collapsed && <span className="ch-nav-item-label">{item.label}</span>}
        {!collapsed && connected && item.badge !== undefined && (
          <span className={`ch-nav-badge ${item.badgeTone ?? ""}`} title={`${item.label}待处理 ${item.badge}`}>
            {item.badge}
          </span>
        )}
      </button>
    );
  };

  return (
    <aside className={`ch-sidebar ${collapsed ? "collapsed" : ""}`}>
      <div className="ch-brand">
        <span className="ch-brand-mark" aria-hidden="true">云</span>
        {!collapsed && (
          <div className="ch-brand-text">
            <span className="ch-brand-name">CloudHelm</span>
            <span className="ch-brand-sub">自动交付工作台</span>
          </div>
        )}
      </div>

      <nav className="ch-nav" aria-label="工作台导航">
        <div className="ch-nav-group">
          {!collapsed && <div className="ch-nav-group-label">日常工作</div>}
          {primaryItems.map(renderItem)}
        </div>

        <div className="ch-nav-group ch-nav-group-bottom">
          {!collapsed ? (
            <div className="ch-nav-group-label">管理与排障</div>
          ) : (
            <div className="ch-nav-divider" aria-hidden="true" />
          )}
          {centerItems.map(renderItem)}
        </div>
      </nav>

      <div className="ch-sidebar-footer">
        {!collapsed && (
          <button
            type="button"
            className="ch-user-pill"
            onClick={onOpenConnection}
            title={userName ? `当前用户：${userName}（管理连接与服务状态）` : "管理 Hub 连接"}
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
