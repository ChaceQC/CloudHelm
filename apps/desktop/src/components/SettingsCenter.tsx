import { lazy, Suspense, useEffect, useRef, useState, type ComponentType } from "react";
import { ConnectionPanel } from "../ConnectionPanel";
import type { AppNavigation, SettingsTab } from "../lib/navigation";
import { preferredScrollBehavior } from "../lib/windowTheme";
import type { Hub } from "../useHub";
import {
  IconChevronDown, IconCode, IconLink, IconPlay, IconPlus, IconSettings, IconSliders, IconUsers,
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
  { key: "general", label: "基本与自动化", hint: "项目名称、默认策略、预算与环境预授权", icon: IconSettings, requiresProject: true },
  { key: "source", label: "代码仓库", hint: "管理默认 Git 仓库与 GitHub Actions", icon: IconCode, requiresProject: true },
  { key: "members", label: "成员与权限", hint: "查看项目成员与角色权限", icon: IconUsers, requiresProject: true },
];

const GLOBAL_ITEMS: SettingsNavItem[] = [
  { key: "models", label: "模型配置", hint: "管理项目与全局 AI 模型及密钥", icon: IconSliders },
  { key: "connection", label: "连接与诊断", hint: "Hub 连接、服务状态与诊断工具", icon: IconLink },
];

const FALLBACK = (
  <div className="ch-single-pane">
    <EmptyState title="正在加载设置…" />
  </div>
);

export function SettingsCenter({
  hub,
  scopeKey,
  tab,
  onSelectTab,
  actionsJump,
  nav,
  onCreateProject,
  onOpenInbox,
  onOpenPermissions,
}: {
  hub: Hub;
  scopeKey: string;
  tab: SettingsTab;
  onSelectTab: (tab: SettingsTab) => void;
  actionsJump: { id: string; nonce: number } | null;
  nav: AppNavigation;
  onCreateProject: () => void;
  onOpenInbox: () => void;
  onOpenPermissions: () => void;
}) {
  const overview = hub.overview;
  const [actionsOpen, setActionsOpen] = useState(false);
  const actionsCardRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!actionsJump) return;
    setActionsOpen(true);
    const frame = window.requestAnimationFrame(() => {
      actionsCardRef.current?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "start" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [actionsJump?.nonce]);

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
          nav={nav}
          onConnectedOpenTasks={onOpenInbox}
          onOpenPermissions={overview ? onOpenPermissions : undefined}
        />
      );
    }
    if (tab === "models") {
      return <ModelConfigPanel key={scopeKey || "global"} hub={hub} />;
    }
    if (!overview) {
      return (
        <div className="ch-single-pane">
          <div className="ch-settings-group-card">
            <EmptyState
              icon={<IconSettings size={20} />}
              title="请先选择或新建一个项目"
              description="选择项目后即可配置项目设置。"
              action={
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm ch-btn-primary"
                    disabled={!hub.connectedLive}
                    onClick={onCreateProject}
                  >
                    <IconPlus size={13} />
                    <span>新建项目</span>
                  </button>
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSelectTab("models")}>
                    前往模型配置
                  </button>
                </div>
              }
            />
          </div>
        </div>
      );
    }
    if (tab === "general") {
      return <ProjectSettingsPanel key={`${scopeKey}:general`} hub={hub} section="general" />;
    }
    if (tab === "source") {
      return (
        <div className="ch-single-pane">
          <ProjectSettingsPanel key={`${scopeKey}:source`} hub={hub} section="source" embedded />
          <section ref={actionsCardRef} className="ch-settings-group" aria-label="GitHub Actions">
            <h2 className="ch-settings-group-label">GitHub Actions</h2>
            <div className="ch-settings-group-card">
              <button
                type="button"
                className="ch-disclosure-trigger"
                aria-expanded={actionsOpen}
                onClick={() => setActionsOpen(v => !v)}
              >
                <span className="ch-row" style={{ gap: 8 }}>
                  <IconPlay size={14} />
                  <strong>工作流与 CI 集成</strong>
                </span>
                <IconChevronDown
                  size={14}
                  style={{ transform: actionsOpen ? "rotate(180deg)" : undefined, transition: "transform var(--transition-fast)" }}
                />
              </button>
              {actionsOpen && (
                <div style={{ borderTop: "1px solid var(--border-subtle)" }}>
                  <Suspense fallback={<EmptyState title="正在加载 GitHub Actions…" />}>
                    <GitHubActionsPanel key={scopeKey} hub={hub} project={overview.project} jump={actionsJump} embedded />
                  </Suspense>
                </div>
              )}
            </div>
          </section>
        </div>
      );
    }
    return <ProjectMembersPanel key={scopeKey} hub={hub} />;
  };

  return (
    <div className="ch-center-layout ch-settings-layout">
      <aside className="ch-subnav-sidebar" aria-label="设置导航">
        <div className="ch-subnav-head">
          <h2 className="ch-subnav-title">设置</h2>
          <span className="ch-muted ch-truncate" style={{ fontSize: 12 }}>
            {overview ? overview.project.name : "全局配置"}
          </span>
        </div>
        <div className="ch-subnav-group">
          <div className="ch-subnav-group-label">当前项目</div>
          {PROJECT_ITEMS.map(renderNavBtn)}
        </div>
        <div className="ch-subnav-group">
          <div className="ch-subnav-group-label">全局与诊断</div>
          {GLOBAL_ITEMS.map(renderNavBtn)}
        </div>
      </aside>
      <div className="ch-center-content ch-settings-content">
        <Suspense fallback={FALLBACK}>{renderContent()}</Suspense>
      </div>
    </div>
  );
}
