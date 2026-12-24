import { lazy, Suspense, type ComponentType } from "react";
import { ConnectionPanel } from "../ConnectionPanel";
import type { SettingsTab } from "../lib/navigation";
import type { Hub } from "../useHub";
import {
  IconCode, IconLink, IconPlay, IconPlus, IconSettings, IconSliders, IconUsers,
} from "./Icons";
import { EmptyState } from "./Primitives";

const ProjectSettingsPanel = lazy(() => import("../ProjectSettingsPanel").then(m => ({ default: m.ProjectSettingsPanel })));
const ProjectMembersPanel = lazy(() => import("../ProjectMembersPanel").then(m => ({ default: m.ProjectMembersPanel })));
const ModelConfigPanel = lazy(() => import("../ModelConfigPanel").then(m => ({ default: m.ModelConfigPanel })));
const GitHubActionsPanel = lazy(() => import("../GitHubActionsPanel").then(m => ({ default: m.GitHubActionsPanel })));

interface SettingsNavItem {
  key: SettingsTab;
  label: string;
  hint: string;
  icon: ComponentType<{ size?: number }>;
  requiresProject?: boolean;
}

const PROJECT_ITEMS: SettingsNavItem[] = [
  { key: "general", label: "项目基本信息与自动化", hint: "重命名项目、配置默认预算、协作方式与自动推进上限", icon: IconSettings, requiresProject: true },
  { key: "source", label: "默认代码来源", hint: "管理项目默认 Git 仓库并检查部署要求", icon: IconCode, requiresProject: true },
  { key: "members", label: "成员与权限", hint: "查看项目成员列表、授予或撤销角色权限", icon: IconUsers, requiresProject: true },
  { key: "github_actions", label: "集成与 CI", hint: "关联已有 GitHub Actions 运行或触发获批工作流", icon: IconPlay, requiresProject: true },
];

const GLOBAL_ITEMS: SettingsNavItem[] = [
  { key: "models", label: "模型配置", hint: "管理全局与项目级 AI 模型地址、密钥与价格", icon: IconSliders },
  { key: "connection", label: "连接与服务状态", hint: "查看 Hub 连接、服务健康与离线备份工具", icon: IconLink },
];

const FALLBACK = (
  <div className="ch-single-pane">
    <EmptyState title="正在加载设置页面…" />
  </div>
);

export function SettingsCenter({
  hub,
  scopeKey,
  tab,
  onSelectTab,
  actionsJump,
  onCreateProject,
  onOpenInbox,
  onOpenPermissions,
}: {
  hub: Hub;
  scopeKey: string;
  tab: SettingsTab;
  onSelectTab: (tab: SettingsTab) => void;
  actionsJump: { id: string; nonce: number } | null;
  onCreateProject: () => void;
  onOpenInbox: () => void;
  onOpenPermissions: () => void;
}) {
  const snapshot = hub.snapshot;

  const renderNavBtn = (item: SettingsNavItem) => {
    const Icon = item.icon;
    const active = tab === item.key;
    return (
      <button
        key={item.key}
        type="button"
        className={`ch-subnav-item ${active ? "active" : ""}`}
        aria-current={active ? "page" : undefined}
        title={item.hint}
        onClick={() => onSelectTab(item.key)}
      >
        <Icon size={14} />
        <span className="ch-subnav-label">{item.label}</span>
      </button>
    );
  };

  const renderContent = () => {
    if (tab === "connection") {
      return (
        <ConnectionPanel
          hub={hub}
          onConnectedOpenTasks={onOpenInbox}
          onOpenPermissions={snapshot ? onOpenPermissions : undefined}
        />
      );
    }
    if (tab === "models") {
      return <ModelConfigPanel key={scopeKey || "global"} hub={hub} />;
    }
    if (!snapshot) {
      return (
        <div className="ch-single-pane">
          <EmptyState
            icon={<IconSettings size={20} />}
            title="请先选择或新建一个项目"
            description="请先在顶部选择或新建项目，再管理项目级设置。"
            action={
              <div className="ch-btn-group">
                <button
                  type="button"
                  className="ch-btn ch-btn-primary"
                  disabled={hub.connection !== "live" || hub.busy}
                  onClick={onCreateProject}
                >
                  <IconPlus size={13} />
                  <span>新建项目</span>
                </button>
                <button type="button" className="ch-btn" onClick={() => onSelectTab("models")}>
                  前往模型配置
                </button>
              </div>
            }
          />
        </div>
      );
    }
    if (tab === "general") {
      return <ProjectSettingsPanel key={`${scopeKey}:general`} hub={hub} section="general" />;
    }
    if (tab === "source") {
      return <ProjectSettingsPanel key={`${scopeKey}:source`} hub={hub} section="source" />;
    }
    if (tab === "members") {
      return <ProjectMembersPanel key={scopeKey} hub={hub} />;
    }
    return <GitHubActionsPanel key={scopeKey} hub={hub} project={snapshot.project} jump={actionsJump} />;
  };

  return (
    <div className="ch-center-layout">
      <aside className="ch-subnav-sidebar" aria-label="设置中心导航">
        <div className="ch-subnav-head">
          <h2 className="ch-subnav-title">设置中心</h2>
          <span className="ch-muted" style={{ fontSize: 11 }}>
            {snapshot ? snapshot.project.name : "全局配置"}
          </span>
        </div>
        <div className="ch-subnav-group">
          <div className="ch-subnav-group-label">当前项目</div>
          {PROJECT_ITEMS.map(renderNavBtn)}
        </div>
        <div className="ch-subnav-group">
          <div className="ch-subnav-group-label">全局与连接</div>
          {GLOBAL_ITEMS.map(renderNavBtn)}
        </div>
      </aside>
      <div className="ch-center-content">
        <Suspense fallback={FALLBACK}>{renderContent()}</Suspense>
      </div>
    </div>
  );
}
