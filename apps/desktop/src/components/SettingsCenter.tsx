import { lazy, Suspense, useEffect, useRef, useState, type ComponentType } from "react";
import { ConnectionPanel } from "../ConnectionPanel";
import type { AppNavigation, SettingsTab } from "../lib/navigation";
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
  { key: "general", label: "基本与自动化", hint: "项目名称、开发策略、交付目标和环境预授权", icon: IconSettings, requiresProject: true },
  { key: "source", label: "代码仓库", hint: "管理默认 Git 仓库、部署检查与 GitHub Actions", icon: IconCode, requiresProject: true },
  { key: "members", label: "成员与权限", hint: "查看项目成员、授予或撤销角色权限", icon: IconUsers, requiresProject: true },
];

const GLOBAL_ITEMS: SettingsNavItem[] = [
  { key: "models", label: "模型配置", hint: "管理全局与项目级 AI 模型和密钥", icon: IconSliders },
  { key: "connection", label: "连接与诊断", hint: "Hub 连接、服务健康、操作核对、事件与备份工具", icon: IconLink },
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
  const snapshot = hub.snapshot;
  const [actionsOpen, setActionsOpen] = useState(false);
  const actionsCardRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!actionsJump) return;
    setActionsOpen(true);
    const frame = window.requestAnimationFrame(() => {
      actionsCardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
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
            description="选择项目后才能修改项目级设置。"
            action={
              <div className="ch-btn-group">
                <button
                  type="button"
                  className="ch-btn ch-btn-primary"
                  disabled={!hub.connectedLive}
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
      return (
        <div className="ch-single-pane">
          <ProjectSettingsPanel key={`${scopeKey}:source`} hub={hub} section="source" />
          <div ref={actionsCardRef} className="ch-card" style={{ padding: 0, overflow: "hidden" }}>
            <button
              type="button"
              className="ch-disclosure-trigger"
              aria-expanded={actionsOpen}
              onClick={() => setActionsOpen(v => !v)}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                <IconPlay size={14} />
                <strong>GitHub Actions 集成与 CI</strong>
                <span className="ch-muted" style={{ fontSize: 12, fontWeight: 400 }}>
                  关联已有运行或触发获批工作流
                </span>
              </span>
              <IconChevronDown
                size={14}
                style={{ transform: actionsOpen ? "rotate(180deg)" : undefined, transition: "transform 140ms ease" }}
              />
            </button>
            {actionsOpen && (
              <div style={{ borderTop: "1px solid var(--border-subtle)" }}>
                <Suspense fallback={<EmptyState title="正在加载 GitHub Actions…" />}>
                  <GitHubActionsPanel key={scopeKey} hub={hub} project={snapshot.project} jump={actionsJump} embedded />
                </Suspense>
              </div>
            )}
          </div>
        </div>
      );
    }
    return <ProjectMembersPanel key={scopeKey} hub={hub} />;
  };

  return (
    <div className="ch-center-layout">
      <aside className="ch-subnav-sidebar" aria-label="设置导航">
        <div className="ch-subnav-head">
          <h2 className="ch-subnav-title">设置</h2>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            {snapshot ? snapshot.project.name : "全局配置"}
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
      <div className="ch-center-content">
        <Suspense fallback={FALLBACK}>{renderContent()}</Suspense>
      </div>
    </div>
  );
}
