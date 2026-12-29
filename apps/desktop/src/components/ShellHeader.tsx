import { useEffect, useMemo, useRef, useState } from "react";
import { shortenId } from "../lib/format";
import { useUxMode } from "../lib/uxMode";
import type { ThemePreference } from "../lib/windowTheme";
import type { Hub } from "../useHub";
import {
  IconCheck, IconChevronDown, IconFolder, IconInspector, IconMonitor, IconMoon,
  IconPlus, IconRefresh, IconSearch, IconSidebar, IconSun,
} from "./Icons";

const THEME_META: Record<ThemePreference, { label: string; nextHint: string }> = {
  system: { label: "跟随系统", nextHint: "当前主题：跟随系统（点击切换为浅色）" },
  light: { label: "浅色", nextHint: "当前主题：浅色（点击切换为深色）" },
  dark: { label: "深色", nextHint: "当前主题：深色（点击切换为跟随系统）" },
};

export function ShellHeader({
  hub,
  themePreference,
  sidebarCollapsed = false,
  inspectorCollapsed = true,
  inspectorAvailable = false,
  showSidebarToggle = true,
  onToggleSidebar,
  onToggleInspector,
  onCycleTheme,
  onOpenPalette,
  onOpenConnection,
  onCreateProject,
}: {
  hub: Hub;
  themePreference: ThemePreference;
  sidebarCollapsed?: boolean;
  inspectorCollapsed?: boolean;
  inspectorAvailable?: boolean;
  showSidebarToggle?: boolean;
  onToggleSidebar?: () => void;
  onToggleInspector?: () => void;
  onCycleTheme: () => void;
  onOpenPalette: () => void;
  onOpenConnection: () => void;
  onCreateProject: () => void;
}) {
  const { isExpert, setMode } = useUxMode();
  const [pickerOpen, setPickerOpen] = useState(false);
  const [projectQuery, setProjectQuery] = useState("");
  const pickerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const overview = hub.overview;

  useEffect(() => {
    if (!pickerOpen) {
      setProjectQuery("");
      return;
    }
    const timer = setTimeout(() => searchInputRef.current?.focus(), 10);
    const onPointer = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) setPickerOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setPickerOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey, true);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [pickerOpen]);

  const currentProjectId = overview?.project.project_id ?? hub.selectedProjectId ?? "";
  const currentProjectName = overview?.project.name
    ?? hub.projects.find(p => p.project_id === hub.selectedProjectId)?.name
    ?? (hub.identity ? "选择项目" : "未连接项目");
  const allProjects = useMemo(
    () => (overview && !hub.projects.some(p => p.project_id === overview.project.project_id)
      ? [overview.project, ...hub.projects]
      : hub.projects),
    [overview, hub.projects],
  );

  const trimmedQuery = projectQuery.trim();
  const filteredProjects = useMemo(() => {
    const q = trimmedQuery.toLowerCase();
    if (!q) return allProjects;
    return allProjects.filter(
      p => p.name.toLowerCase().includes(q) || p.project_id.toLowerCase().includes(q),
    );
  }, [allProjects, trimmedQuery]);

  const exactIdMatch = useMemo(
    () => trimmedQuery !== "" && allProjects.some(p => p.project_id === trimmedQuery),
    [allProjects, trimmedQuery],
  );

  const openByQuery = () => {
    if (!trimmedQuery) return;
    if (filteredProjects.length === 1) {
      hub.selectProject(filteredProjects[0].project_id);
      setPickerOpen(false);
      return;
    }
    hub.selectProject(trimmedQuery);
    setPickerOpen(false);
  };

  const health = hub.stackHealth;
  let connTone: "live" | "warn" | "danger" = "live";
  let connLabel = "在线";
  let pillTitle = "查看连接与账号状态";

  if (hub.connection === "disconnected") {
    connTone = "warn";
    connLabel = "未连接";
  } else if (hub.connection === "connecting" || hub.connection === "syncing") {
    connTone = "warn";
    connLabel = hub.connection === "connecting" ? "连接中…" : "同步中…";
  } else if (hub.connection === "offline") {
    connTone = "danger";
    connLabel = "离线只读";
  } else if (hub.connection === "forbidden") {
    connTone = "danger";
    connLabel = "无权访问项目";
  } else if (hub.connection === "revoked" || hub.connection === "incompatible") {
    connTone = "danger";
    connLabel = hub.connection === "revoked" ? "会话失效" : "版本不兼容";
  } else if (health) {
    const online = health.remote_channel.online_target_count;
    const total = health.remote_channel.target_count;
    pillTitle = `在线 · Worker ${health.worker.online ? "在线" : "离线"} · 远端节点 ${online}/${total}`;
    if (!health.worker.online) {
      connTone = "warn";
      connLabel = "Worker 离线";
    } else if (health.status !== "healthy") {
      connTone = "warn";
      connLabel = `服务降级 · 节点 ${online}/${total}`;
    } else {
      connTone = "live";
      connLabel = total > 0 ? `在线 · 节点 ${online}/${total}` : "在线";
    }
  }

  return (
    <header className="ch-topbar">
      <div className="ch-topbar-left">
        {showSidebarToggle && onToggleSidebar && (
          <button
            type="button"
            className={`ch-btn ch-btn-ghost ch-btn-icon${!sidebarCollapsed ? " active" : ""}`}
            aria-label={sidebarCollapsed ? "展开左侧任务栏" : "折叠左侧任务栏"}
            aria-pressed={!sidebarCollapsed}
            title={sidebarCollapsed ? "展开左侧任务栏 (Ctrl+B)" : "折叠左侧任务栏 (Ctrl+B)"}
            onClick={onToggleSidebar}
          >
            <IconSidebar size={16} />
          </button>
        )}

        <div className="ch-project-picker" ref={pickerRef}>
          <button
            ref={triggerRef}
            type="button"
            className={`ch-project-trigger ${hub.identity && !overview ? "needs-selection" : ""}`}
            disabled={!hub.identity}
            aria-expanded={pickerOpen}
            aria-label="切换或搜索项目"
            title={!hub.identity ? "请先连接 Hub" : overview ? `当前项目：${overview.project.name}` : "选择或新建项目"}
            onClick={() => setPickerOpen(v => !v)}
          >
            <IconFolder size={14} />
            <span className="ch-project-trigger-name">{currentProjectName}</span>
            <IconChevronDown size={13} />
          </button>

          {pickerOpen && hub.identity && (
            <div className="ch-project-popover" role="dialog" aria-label="选择项目">
              <form onSubmit={e => { e.preventDefault(); openByQuery(); }}>
                <div className="ch-search-box">
                  <IconSearch size={13} />
                  <input
                    ref={searchInputRef}
                    className="ch-search-input"
                    aria-label="搜索项目名称或粘贴项目 ID"
                    value={projectQuery}
                    maxLength={160}
                    onChange={e => setProjectQuery(e.target.value)}
                    placeholder={isExpert ? "搜项目名，或贴项目 ID 回车打开…" : "搜索项目名称…"}
                  />
                </div>
              </form>

              <div className="ch-project-list">
                {filteredProjects.length === 0 ? (
                  <div style={{ padding: "8px 6px" }}>
                    <span className="ch-muted" style={{ fontSize: 12 }}>
                      {trimmedQuery ? "列表中没有匹配项目。" : "当前账户下还没有项目。"}
                    </span>
                  </div>
                ) : (
                  filteredProjects.map(project => (
                    <button
                      key={project.project_id}
                      type="button"
                      className={`ch-project-option ${project.project_id === currentProjectId ? "active" : ""}`}
                      onClick={() => { hub.selectProject(project.project_id); setPickerOpen(false); }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {project.name}
                      </span>
                      <span className="ch-row" style={{ gap: 4, flexShrink: 0 }}>
                        {isExpert && (
                          <span className="ch-mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                            {shortenId(project.project_id, 8, 4)}
                          </span>
                        )}
                        {project.project_id === currentProjectId && <IconCheck size={13} />}
                      </span>
                    </button>
                  ))
                )}

                {trimmedQuery && !exactIdMatch && (
                  <button
                    type="button"
                    className="ch-project-option"
                    style={{ borderTop: "1px solid var(--border-subtle)", marginTop: 4, paddingTop: 7 }}
                    onClick={() => { hub.selectProject(trimmedQuery); setPickerOpen(false); }}
                  >
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      按 ID 打开：<strong className="ch-mono">{trimmedQuery}</strong>
                    </span>
                    <span className="ch-kbd">Enter</span>
                  </button>
                )}

                {hub.projectsNextCursor && (
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    style={{ width: "100%", marginTop: 4 }}
                    disabled={hub.loadingMoreProjects}
                    onClick={() => { void hub.loadMoreProjects(); }}
                  >
                    {hub.loadingMoreProjects ? "加载中…" : "加载更多项目"}
                  </button>
                )}
              </div>

              <div style={{ paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-primary"
                  style={{ width: "100%" }}
                  disabled={!hub.connectedLive}
                  onClick={() => { setPickerOpen(false); onCreateProject(); }}
                >
                  <IconPlus size={12} />
                  <span>新建项目</span>
                </button>
              </div>
            </div>
          )}
        </div>

        <button
          type="button"
          className="ch-quick-trigger"
          onClick={onOpenPalette}
          title="快速跳转或查询操作 (Ctrl+K)"
        >
          <IconSearch size={13} />
          <span className="ch-quick-trigger-label">
            {isExpert ? "搜索页面、任务、版本或操作 ID…" : "快速搜索任务、环境或页面…"}
          </span>
          <span className="ch-kbd">Ctrl K</span>
        </button>
      </div>

      <div className="ch-topbar-right">
        <div
          className="ch-mode-switch"
          role="group"
          aria-label="界面视图模式"
          title="日常视图聚焦需求与交付主干，专家运维展开全量底层运维与证据"
        >
          <button
            type="button"
            className={`ch-mode-switch-btn ${!isExpert ? "active" : ""}`}
            aria-pressed={!isExpert}
            title="日常视图：聚焦需求与交付主干，自动收起底层编号与运维证据"
            onClick={() => setMode("standard")}
          >
            日常视图
          </button>
          <button
            type="button"
            className={`ch-mode-switch-btn ${isExpert ? "active" : ""}`}
            aria-pressed={isExpert}
            title="专家运维：展开对象 ID、底层操作记录、技术修订号与全量运维证据"
            onClick={() => setMode("expert")}
          >
            专家运维
          </button>
        </div>

        <button
          type="button"
          className={`ch-conn-pill ch-conn-pill-${connTone}`}
          onClick={onOpenConnection}
          title={pillTitle}
        >
          <span className={`ch-statusbar-dot ${connTone}`} aria-hidden="true" />
          <span>{connLabel}</span>
        </button>

        <button
          type="button"
          className="ch-btn ch-btn-ghost ch-btn-icon"
          onClick={onCycleTheme}
          aria-label={THEME_META[themePreference].nextHint}
          title={THEME_META[themePreference].nextHint}
        >
          {themePreference === "system" ? (
            <IconMonitor size={16} />
          ) : themePreference === "light" ? (
            <IconSun size={16} />
          ) : (
            <IconMoon size={16} />
          )}
        </button>

        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={(!overview && !hub.selectedProjectId) || hub.connection === "syncing"}
          title={!overview && !hub.selectedProjectId ? "请先选择项目" : "刷新当前项目数据"}
          onClick={() => { void hub.refresh(undefined, undefined, { manual: true }); }}
        >
          <IconRefresh size={14} />
          <span>刷新</span>
        </button>

        {inspectorAvailable && onToggleInspector && (
          <button
            type="button"
            className={`ch-btn ch-btn-ghost ch-btn-icon${!inspectorCollapsed ? " active" : ""}`}
            aria-label={inspectorCollapsed ? "展开任务检查器" : "折叠任务检查器"}
            aria-pressed={!inspectorCollapsed}
            title={inspectorCollapsed ? "展开任务检查器 (Ctrl+Alt+I)" : "折叠任务检查器 (Ctrl+Alt+I)"}
            onClick={onToggleInspector}
          >
            <IconInspector size={16} />
          </button>
        )}
      </div>
    </header>
  );
}
