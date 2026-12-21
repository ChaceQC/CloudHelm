import type { ComponentType } from "react";
import type { AppPage } from "../lib/navigation";
import {
  IconActivity, IconGitMerge, IconLink, IconPackage, IconPlan, IconPlay, IconSearch, IconServer, IconSidebar, IconSliders, IconTasks, IconUsers,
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

interface NavGroup {
  title: string;
  items: NavItem[];
}

export function Sidebar({
  page,
  collapsed,
  connected,
  blockedTaskCount,
  pendingPlanCount,
  userName,
  onSelectPage,
  onToggleCollapse,
}: {
  page: AppPage;
  collapsed: boolean;
  connected: boolean;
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
          hint: "创建、启动、推进与完成研发任务",
          icon: IconTasks,
          badge: blockedTaskCount > 0 ? blockedTaskCount : undefined,
          badgeTone: "warn",
          requiresConnection: true,
        },
        {
          key: "merge_queue",
          label: "合并队列",
          hint: "查看候选代码入队、审查与合并状态",
          icon: IconGitMerge,
          requiresConnection: true,
        },
        {
          key: "github_actions",
          label: "GitHub Actions",
          hint: "关联已有运行、触发已批准的工作流并核对进度",
          icon: IconPlay,
          requiresConnection: true,
        },
        {
          key: "models",
          label: "模型配置",
          hint: "管理全局与项目级 AI 模型及凭据",
          icon: IconSliders,
          requiresConnection: true,
        },
      ],
    },
    {
      title: "发布交付",
      items: [
        { key: "targets", label: "远端节点", hint: "第 1 步：引导并管理远端部署主机与心跳状态", icon: IconServer, requiresConnection: true },
        { key: "delivery", label: "交付对象", hint: "第 2 步：准备 Release、配置修订与部署环境", icon: IconPackage, requiresConnection: true },
        {
          key: "plans",
          label: "部署批准",
          hint: "第 3 步：审批部署计划并跟踪远端执行步骤",
          icon: IconPlan,
          badge: pendingPlanCount > 0 ? pendingPlanCount : undefined,
          badgeTone: "warn",
          requiresConnection: true,
        },
      ],
    },
    {
      title: "诊断核对",
      items: [
        { key: "members", label: "成员权限", hint: "管理项目成员与角色授权范围", icon: IconUsers, requiresConnection: true },
        { key: "operations", label: "操作状态查询", hint: "按操作 ID 核对服务端异步执行结果", icon: IconSearch, requiresConnection: true },
        { key: "events", label: "业务事件", hint: "查看项目实时同步流与历史业务事件", icon: IconActivity, requiresConnection: true },
        { key: "connection", label: "连接与会话", hint: "配置 Hub 地址、导入会话凭据与查看权限", icon: IconLink, requiresConnection: false },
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
