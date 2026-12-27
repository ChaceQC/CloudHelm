import type { ComponentType } from "react";
import type { AppPage } from "../lib/navigation";
import { useUxMode } from "../lib/uxMode";
import {
  IconInbox, IconRocket, IconSettings, IconShieldAlert, IconSidebar, IconTasks,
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
  const { isExpert } = useUxMode();

  const primaryItems: NavItem[] = [
    {
      key: "inbox",
      label: "工作台",
      hint: isExpert ? "交付进度总览、待办队列与同步诊断" : "交付主干进度、项目引导与待处理事项",
      icon: IconInbox,
      badge: inboxCount > 0 ? inboxCount : undefined,
      badgeTone: incidentCount > 0 ? "danger" : "warn",
      requiresConnection: true,
    },
    {
      key: "tasks",
      label: "任务",
      hint: "研发需求、Agent 开发、验收与合并队列",
      icon: IconTasks,
      badge: attentionTaskCount > 0 ? attentionTaskCount : undefined,
      badgeTone: "warn",
      requiresConnection: true,
    },
    {
      key: "deploy",
      label: "发布与环境",
      hint: "发布环境、版本库与服务器节点",
      icon: IconRocket,
      badge: deployBadgeCount > 0 ? deployBadgeCount : undefined,
      badgeTone: "warn",
      requiresConnection: true,
    },
    {
      key: "incidents",
      label: "故障",
      hint: "线上异常诊断、重启与自动修复",
      icon: IconShieldAlert,
      badge: incidentCount > 0 ? incidentCount : undefined,
      badgeTone: "danger",
      requiresConnection: true,
    },
  ];

  const settingsItem: NavItem = {
    key: "settings",
    label: "设置",
    hint: isExpert ? "项目设置、源码、成员、模型与底层连接诊断" : "项目设置、代码仓库、成员、模型与账号",
    icon: IconSettings,
    requiresConnection: false,
  };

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
            <span className="ch-brand-sub">{isExpert ? "专家运维" : "研发与交付"}</span>
          </div>
        )}
      </div>

      <nav className="ch-nav" aria-label="主导航">
        <div className="ch-nav-group">
          {primaryItems.map(renderItem)}
        </div>

        <div className="ch-nav-group ch-nav-group-bottom">
          {renderItem(settingsItem)}
        </div>
      </nav>

      <div className="ch-sidebar-footer">
        {!collapsed && (
          <button
            type="button"
            className="ch-user-pill"
            onClick={onOpenConnection}
            title={userName ? `当前账号：${userName}（连接与账号）` : "连接 Hub"}
          >
            <span className="ch-user-avatar">{initial}</span>
            <span className="ch-user-name">{userName ?? "未连接"}</span>
          </button>
        )}
        <button
          type="button"
          className="ch-btn ch-btn-ghost ch-btn-icon"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "展开侧边栏" : "折叠侧边栏"}
          title={collapsed ? "展开侧边栏" : "折叠侧边栏"}
        >
          <IconSidebar size={15} />
        </button>
      </div>
    </aside>
  );
}
