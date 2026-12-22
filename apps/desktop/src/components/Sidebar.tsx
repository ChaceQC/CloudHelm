import { useEffect, useState, type ComponentType } from "react";
import type { AppPage } from "../lib/navigation";
import {
  IconActivity, IconChevronDown, IconChevronRight, IconGitMerge, IconInbox, IconLink,
  IconPlay, IconRocket, IconSearch, IconSettings, IconShieldAlert, IconSidebar, IconSliders, IconTasks, IconUsers,
} from "./Icons";

interface NavItem {
  key: AppPage;
  label: string;
  hint: string;
  icon: ComponentType<{ size?: number }>;
  badge?: number;
  badgeTone?: "warn" | "danger";
  requiresConnection?: boolean;
  matchPages?: AppPage[];
}

const ADVANCED_PAGES = new Set<AppPage>([
  "settings", "models", "members", "github_actions",
  "merge_queue", "plans", "delivery", "targets",
  "operations", "events", "connection",
]);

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
  onToggleCollapse: () => void;
}) {
  const [advancedOpen, setAdvancedOpen] = useState(() => ADVANCED_PAGES.has(page));

  useEffect(() => {
    if (ADVANCED_PAGES.has(page) && page !== "connection") {
      setAdvancedOpen(true);
    }
  }, [page]);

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

  const advancedItems: NavItem[] = [
    { key: "settings", label: "项目自动化设置", hint: "配置默认预算、协作方式、自动续跑与部署环境", icon: IconSettings, requiresConnection: true },
    { key: "models", label: "模型配置", hint: "管理全局与项目级 AI 模型及 API 密钥", icon: IconSliders, requiresConnection: true },
    { key: "members", label: "成员权限", hint: "管理项目成员与角色权限", icon: IconUsers, requiresConnection: true },
    { key: "github_actions", label: "GitHub Actions", hint: "关联已有运行或触发获批工作流", icon: IconPlay, requiresConnection: true },
    {
      key: "merge_queue",
      label: "合并队列与底层对象",
      hint: "排查合并队列、Release、部署计划与远端节点底层记录",
      icon: IconGitMerge,
      requiresConnection: true,
      matchPages: ["merge_queue", "delivery", "plans", "targets"],
    },
    { key: "operations", label: "操作核对", hint: "按操作 ID 查询后台异步执行状态", icon: IconSearch, requiresConnection: true },
    { key: "events", label: "业务事件", hint: "查看项目实时同步事件流", icon: IconActivity, requiresConnection: true },
    { key: "connection", label: "连接与会话", hint: "配置 Hub 地址、导入会话凭据与查看权限", icon: IconLink, requiresConnection: false },
  ];

  const isSelected = (item: NavItem) =>
    item.matchPages ? item.matchPages.includes(page) : page === item.key;

  const initial = (userName?.trim()?.[0] ?? "未").toUpperCase();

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
          {primaryItems.map(item => {
            const Icon = item.icon;
            const disabled = !connected && item.requiresConnection;
            return (
              <button
                key={item.key}
                type="button"
                className="ch-nav-item"
                disabled={disabled}
                aria-current={isSelected(item) ? "page" : undefined}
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

        <div className="ch-nav-group ch-nav-group-bottom">
          {!collapsed ? (
            <button
              type="button"
              className="ch-nav-collapse-toggle"
              aria-expanded={advancedOpen}
              onClick={() => setAdvancedOpen(v => !v)}
            >
              <span>设置与排障</span>
              {advancedOpen ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
            </button>
          ) : (
            <div className="ch-nav-divider" aria-hidden="true" />
          )}

          {(advancedOpen || collapsed) && advancedItems.map(item => {
            const Icon = item.icon;
            const disabled = !connected && item.requiresConnection;
            return (
              <button
                key={item.key}
                type="button"
                className="ch-nav-item"
                disabled={disabled}
                aria-current={isSelected(item) ? "page" : undefined}
                title={disabled ? `${item.label}（请先连接 Hub）` : collapsed ? `${item.label}：${item.hint}` : item.hint}
                onClick={() => onSelectPage(item.key)}
              >
                <Icon size={15} />
                {!collapsed && <span className="ch-nav-item-label">{item.label}</span>}
              </button>
            );
          })}
        </div>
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
