import { useEffect, useRef, useState } from "react";
import type { Hub } from "../useHub";
import { shortenId } from "../lib/format";
import {
  IconCheck, IconChevronDown, IconFolder, IconMoon, IconPlus, IconRefresh, IconSearch, IconSun,
} from "./Icons";
import { StatusBadge } from "./Primitives";

export function ShellHeader({
  hub,
  theme,
  onToggleTheme,
  onOpenPalette,
  onOpenConnection,
  onCreateProject,
}: {
  hub: Hub;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  onOpenPalette: () => void;
  onOpenConnection: () => void;
  onCreateProject: () => void;
}) {
  const [pickerOpen, setPickerOpen] = useState(false);
  const [projectInput, setProjectInput] = useState("");
  const pickerRef = useRef<HTMLDivElement>(null);
  const snapshot = hub.snapshot;

  useEffect(() => {
    if (!pickerOpen) return;
    const onPointer = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPickerOpen(false);
    };
    document.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [pickerOpen]);

  const currentProjectId = snapshot?.project.project_id ?? "";
  const currentProjectName = snapshot?.project.name ?? (hub.identity ? "选择项目" : "未连接项目");
  const allProjects = snapshot && !hub.projects.some(p => p.project_id === snapshot.project.project_id)
    ? [snapshot.project, ...hub.projects]
    : hub.projects;

  return (
    <header className="ch-topbar">
      <div className="ch-topbar-left">
        <div className="ch-project-picker" ref={pickerRef}>
          <button
            type="button"
            className={`ch-project-trigger ${hub.identity && !snapshot ? "needs-selection" : ""}`}
            disabled={!hub.identity}
            aria-expanded={pickerOpen}
            aria-label="切换或按 ID 打开项目"
            title={!hub.identity ? "请先连接 Hub" : snapshot ? `当前项目：${snapshot.project.name}（点击切换或新建项目）` : "点击选择一个已有项目或新建项目"}
            onClick={() => setPickerOpen(v => !v)}
          >
            <IconFolder size={14} />
            <span className="ch-project-trigger-name">{currentProjectName}</span>
            <IconChevronDown size={13} />
          </button>

          {pickerOpen && hub.identity && (
            <div className="ch-project-popover" role="dialog" aria-label="项目切换">
              <div className="ch-project-list">
                {allProjects.length === 0 ? (
                  <p className="ch-muted" style={{ padding: "6px 8px" }}>当前账户暂无首批列表项目，可在下方按 ID 打开。</p>
                ) : (
                  allProjects.map(project => (
                    <button
                      key={project.project_id}
                      type="button"
                      className={`ch-project-option ${project.project_id === currentProjectId ? "active" : ""}`}
                      onClick={() => {
                        hub.selectProject(project.project_id);
                        setPickerOpen(false);
                      }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {project.name}
                      </span>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
                        <span className="ch-mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {shortenId(project.project_id, 8, 4)}
                        </span>
                        {project.project_id === currentProjectId && <IconCheck size={13} />}
                      </span>
                    </button>
                  ))
                )}
                {hub.projectsNextCursor && (
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    style={{ width: "100%", marginTop: 4 }}
                    disabled={hub.loadingMoreProjects}
                    onClick={() => { void hub.loadMoreProjects(); }}
                  >
                    {hub.loadingMoreProjects ? "正在加载更多项目…" : "加载更多项目"}
                  </button>
                )}
              </div>

              <form
                className="ch-project-open-form"
                onSubmit={e => {
                  e.preventDefault();
                  const trimmed = projectInput.trim();
                  if (!trimmed) return;
                  hub.selectProject(trimmed);
                  setProjectInput("");
                  setPickerOpen(false);
                }}
              >
                <span className="ch-field-hint">按项目 ID 打开（首批列表之外）</span>
                <div className="ch-project-open-row">
                  <input
                    className="ch-input ch-input-sm ch-input-mono"
                    aria-label="按项目 ID 打开"
                    value={projectInput}
                    maxLength={160}
                    onChange={e => setProjectInput(e.target.value)}
                    placeholder="输入项目 ID…"
                  />
                  <button type="submit" className="ch-btn ch-btn-sm ch-btn-primary" disabled={!projectInput.trim()}>
                    打开
                  </button>
                </div>
              </form>
              <div style={{ padding: "8px 8px 4px", borderTop: "1px solid var(--border-subtle)" }}>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm ch-btn-primary"
                  style={{ width: "100%" }}
                  disabled={hub.connection !== "live" || hub.busy}
                  onClick={() => {
                    setPickerOpen(false);
                    onCreateProject();
                  }}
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
          title="快速跳转对象或查询操作状态 (Ctrl+K)"
        >
          <IconSearch size={13} />
          <span>快速跳转 / 查操作状态…</span>
          <span className="ch-kbd">Ctrl K</span>
        </button>
      </div>

      <div className="ch-topbar-right">
        {(() => {
          const health = hub.stackHealth;
          let badgeValue: string = hub.connection;
          let badgeLabel: string | undefined;
          let pillTitle = "查看连接、会话与服务状态";

          if (hub.connection === "live") {
            if (health) {
              const online = health.remote_channel.online_target_count;
              const total = health.remote_channel.target_count;
              pillTitle = `在线 · 服务状态：${health.status} · Worker ${health.worker.online ? "在线" : "离线"} · 远端节点 ${online}/${total}`;
              if (!health.worker.online) {
                badgeValue = "degraded";
                badgeLabel = "Worker 离线";
              } else if (health.status !== "healthy") {
                badgeValue = "degraded";
                badgeLabel = `服务降级 · 远端 ${online}/${total}`;
              } else {
                badgeValue = "live";
                badgeLabel = `在线 · 远端 ${online}/${total}`;
              }
            } else {
              badgeLabel = "在线";
            }
          }

          return (
            <button
              type="button"
              className="ch-conn-pill"
              onClick={onOpenConnection}
              title={pillTitle}
            >
              <StatusBadge value={badgeValue} label={badgeLabel} />
            </button>
          );
        })()}

        <button
          type="button"
          className="ch-btn ch-btn-ghost ch-btn-icon"
          onClick={onToggleTheme}
          aria-label="切换深浅色主题"
          title={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
        >
          {theme === "dark" ? <IconSun size={15} /> : <IconMoon size={15} />}
        </button>

        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={!snapshot || hub.connection === "syncing"}
          title={!snapshot ? "请先连接并打开项目" : "重新获取当前项目快照"}
          onClick={() => { void hub.refresh(); }}
        >
          <IconRefresh size={13} />
          <span>刷新</span>
        </button>
      </div>
    </header>
  );
}
