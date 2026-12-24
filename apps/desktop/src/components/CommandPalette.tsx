import { useEffect, useMemo, useRef, useState } from "react";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump, inferOperationKind } from "../lib/navigation";
import type { DeliverySummaryItem, Task } from "../types";
import { IconSearch } from "./Icons";
import { StatusBadge } from "./Primitives";

interface PaletteItem {
  id: string;
  group: string;
  title: string;
  subtitle?: string;
  badge?: string;
  run: () => void;
}

interface PageEntry {
  id: string;
  title: string;
  subtitle: string;
  keywords: string;
  run: (nav: AppNavigation) => void;
}

const PAGE_ENTRIES: PageEntry[] = [
  { id: "inbox", title: "待办总览", subtitle: "需要拍板的事项与正在自动运行的任务进度", keywords: "inbox home", run: nav => nav.goPage("inbox") },
  { id: "tasks", title: "研发任务", subtitle: "查看需求自动开发、验收、合入进度与执行明细", keywords: "tasks dev", run: nav => nav.goPage("tasks") },
  { id: "deploy", title: "发布与环境", subtitle: "按环境查看线上版本、自动预检结果与一键批准部署", keywords: "deploy release env", run: nav => nav.goPage("deploy") },
  { id: "incidents", title: "运维与故障", subtitle: "查看线上故障诊断、探测结果、服务日志和指标", keywords: "incidents ops", run: nav => nav.goPage("incidents") },
  { id: "settings:general", title: "设置中心 / 项目基本信息与自动化", subtitle: "项目重命名、默认预算、协作方式、续跑与返工上限及默认环境", keywords: "settings automation rename", run: nav => nav.openSettings("general") },
  { id: "settings:source", title: "设置中心 / 默认代码来源", subtitle: "登记或切换项目默认 Git 仓库与部署要求检查", keywords: "settings source git import", run: nav => nav.openSettings("source") },
  { id: "settings:members", title: "设置中心 / 成员与权限", subtitle: "查看并管理项目成员角色与权限", keywords: "settings members roles", run: nav => nav.openSettings("members") },
  { id: "settings:models", title: "设置中心 / 模型配置", subtitle: "管理全局与项目级 AI 模型地址、密钥、协议与价格", keywords: "settings models ai llm", run: nav => nav.openSettings("models") },
  { id: "settings:ci", title: "设置中心 / 集成与 CI", subtitle: "关联已有 GitHub Actions 运行、触发已批准的工作流并核对进度", keywords: "settings github actions ci", run: nav => nav.openSettings("github_actions") },
  { id: "settings:connection", title: "设置中心 / 连接与服务状态", subtitle: "管理 Hub 连接、服务健康状态、权限范围与离线备份", keywords: "settings connection health backup", run: nav => nav.openSettings("connection") },
  { id: "toolbox:merge", title: "排障工具箱 / 合并队列", subtitle: "排查候选代码集成、冲突与合入记录", keywords: "toolbox merge_queue", run: nav => nav.openToolbox("merge_queue") },
  { id: "toolbox:delivery", title: "排障工具箱 / 交付对象", subtitle: "查看 Release、配置修订与环境绑定对象", keywords: "toolbox delivery release config", run: nav => nav.openToolbox("delivery") },
  { id: "toolbox:plans", title: "排障工具箱 / 历史部署计划", subtitle: "查看历史部署计划与逐步骤执行记录", keywords: "toolbox plans deployment", run: nav => nav.openToolbox("plans") },
  { id: "toolbox:targets", title: "排障工具箱 / 远端节点与隧道", subtitle: "SSH 引导远端节点、重连隧道与维护交还", keywords: "toolbox targets ssh remote", run: nav => nav.openToolbox("targets") },
  { id: "toolbox:operations", title: "排障工具箱 / 操作核对", subtitle: "按原操作 ID 查询构建、工作区、开发环境或部署状态", keywords: "toolbox operations lookup", run: nav => nav.openToolbox("operations") },
  { id: "toolbox:events", title: "排障工具箱 / 业务事件", subtitle: "全屏查看当前项目实时同步事件流", keywords: "toolbox events stream", run: nav => nav.openToolbox("events") },
];

export function CommandPalette({
  open,
  onClose,
  tasks,
  plans,
  objects,
  selectedTaskId,
  hasProject,
  canCreateTask,
  canCreateProject,
  onCreateTask,
  onCreateProject,
  onRefresh,
  nav,
}: {
  open: boolean;
  onClose: () => void;
  tasks: Task[];
  plans: DeliverySummaryItem[];
  objects: DeliverySummaryItem[];
  selectedTaskId: string;
  hasProject: boolean;
  canCreateTask: boolean;
  canCreateProject: boolean;
  onCreateTask: () => void;
  onCreateProject: () => void;
  onRefresh: () => void;
  nav: AppNavigation;
}) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    setTimeout(() => inputRef.current?.focus(), 10);
  }, [open]);

  const items = useMemo<PaletteItem[]>(() => {
    const q = query.trim().toLowerCase();
    const list: PaletteItem[] = [];

    if (q.startsWith("actions-")) {
      list.push({
        id: "actions-lookup",
        group: "直达查询",
        title: `查看 GitHub Actions 操作 · ${shortenId(query.trim())}`,
        run: () => { nav.openActions(query.trim()); onClose(); },
      });
    } else if (q.length >= 6 && !"github actions".includes(q)) {
      const trimmed = query.trim();
      const guessedKind = inferOperationKind(trimmed);
      list.push({
        id: `op-lookup:${trimmed}`,
        group: "直达查询",
        title: `${q.startsWith("plan-") ? "按部署计划 ID 核对" : "在右侧抽屉核对操作"} · ${shortenId(trimmed, 18, 8)}`,
        subtitle: `推测类型：${guessedKind} · 回车从右侧抽屉打开并自动查询`,
        run: () => {
          nav.openOperation(buildOperationJump(trimmed, {
            taskId: selectedTaskId || undefined,
          }));
          onClose();
        },
      });
    }

    const quickActions: { id: string; title: string; subtitle: string; keywords: string; show: boolean; run: () => void }[] = [
      {
        id: "action:new-task",
        title: "新建任务（需求）",
        subtitle: "提交新需求并进入自动开发、验收与发布准备",
        keywords: "new task create 需求",
        show: hasProject && canCreateTask,
        run: () => { onClose(); onCreateTask(); },
      },
      {
        id: "action:new-project",
        title: "新建项目",
        subtitle: "创建新的 CloudHelm 项目并配置默认策略",
        keywords: "new project create 项目",
        show: canCreateProject,
        run: () => { onClose(); onCreateProject(); },
      },
      {
        id: "action:refresh",
        title: "刷新当前项目状态",
        subtitle: "重新拉取当前项目快照、待办与服务状态",
        keywords: "refresh reload sync 刷新",
        show: hasProject,
        run: () => { onClose(); onRefresh(); },
      },
      {
        id: "action:drawer-events",
        title: "打开业务事件抽屉",
        subtitle: "从右侧滑出查看最新同步事件，不打断当前页面",
        keywords: "events drawer 业务事件",
        show: hasProject,
        run: () => { onClose(); nav.openDrawer({ kind: "events" }); },
      },
      {
        id: "action:drawer-releases",
        title: "查看已打包版本列表 (Release)",
        subtitle: "从右侧抽屉浏览项目下的全部已打包版本",
        keywords: "releases drawer 版本",
        show: hasProject,
        run: () => { onClose(); nav.openDrawer({ kind: "releases" }); },
      },
      {
        id: "action:drawer-permissions",
        title: "查看当前项目权限明细",
        subtitle: "从右侧抽屉查看当前账号已获授的操作权限",
        keywords: "permissions drawer 权限",
        show: hasProject,
        run: () => { onClose(); nav.openDrawer({ kind: "permissions" }); },
      },
    ];

    for (const act of quickActions) {
      if (!act.show) continue;
      if (!q || `${act.title} ${act.subtitle} ${act.keywords}`.toLowerCase().includes(q)) {
        list.push({
          id: act.id,
          group: "快捷动作",
          title: act.title,
          subtitle: act.subtitle,
          run: act.run,
        });
      }
    }

    for (const p of PAGE_ENTRIES) {
      if (!q || `${p.title} ${p.subtitle} ${p.keywords}`.toLowerCase().includes(q)) {
        list.push({
          id: `page:${p.id}`,
          group: "工作台页面",
          title: p.title,
          subtitle: p.subtitle,
          run: () => { p.run(nav); onClose(); },
        });
      }
    }

    for (const task of tasks) {
      const hay = `${task.declaration.title} ${task.task_id} ${task.state}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `task:${task.task_id}`,
          group: "任务",
          title: task.declaration.title,
          subtitle: shortenId(task.task_id),
          badge: task.state,
          run: () => { nav.openTask(task.task_id); onClose(); },
        });
      }
    }

    for (const plan of plans) {
      const hay = `${plan.object_id} ${plan.target_id ?? ""} ${plan.operation_id ?? ""}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `plan:${plan.object_id}`,
          group: "部署计划",
          title: plan.target_id ?? shortenId(plan.object_id),
          subtitle: shortenId(plan.object_id),
          badge: plan.status ?? (plan.approved ? "awaiting_remote_agent" : "approval_pending"),
          run: () => { nav.openPlan(plan.object_id); onClose(); },
        });
      }
    }

    for (const obj of objects) {
      const hay = `${obj.kind} ${obj.object_id} ${obj.target_id ?? ""} ${obj.release_id ?? ""}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `obj:${obj.object_id}`,
          group: "交付对象",
          title: `${obj.kind} · ${shortenId(obj.object_id)}`,
          subtitle: obj.target_id ?? `r${obj.revision}`,
          run: () => { nav.openObject(obj.object_id); onClose(); },
        });
      }
    }

    return list.slice(0, 36);
  }, [query, tasks, plans, objects, selectedTaskId, hasProject, canCreateTask, canCreateProject, onCreateTask, onCreateProject, onRefresh, nav, onClose]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  if (!open) return null;

  let lastGroup = "";

  return (
    <div
      className="ch-palette-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="快速跳转、快捷动作与操作状态查询"
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div className="ch-palette">
        <div className="ch-palette-input-wrap">
          <IconSearch size={16} />
          <input
            ref={inputRef}
            className="ch-palette-input"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="搜索页面、快捷动作、任务、版本，或粘贴 Operation ID…"
            onKeyDown={e => {
              if (e.key === "Escape") { e.preventDefault(); onClose(); }
              else if (e.key === "ArrowDown") {
                e.preventDefault();
                setActiveIndex(i => items.length ? (i + 1) % items.length : 0);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setActiveIndex(i => items.length ? (i - 1 + items.length) % items.length : 0);
              } else if (e.key === "Enter" && items[activeIndex]) {
                e.preventDefault();
                items[activeIndex].run();
              }
            }}
          />
          <span className="ch-kbd">ESC</span>
        </div>

        <div className="ch-palette-list">
          {items.length === 0 && (
            <p className="ch-muted" style={{ padding: "18px 12px", textAlign: "center" }}>
              未找到匹配对象；粘贴长度不少于 6 的 Operation ID 可直接在右侧抽屉核对。
            </p>
          )}
          {items.map((item, idx) => {
            const showGroup = item.group !== lastGroup;
            lastGroup = item.group;
            return (
              <div key={item.id}>
                {showGroup && <div className="ch-palette-group">{item.group}</div>}
                <button
                  type="button"
                  className={`ch-palette-item ${idx === activeIndex ? "active" : ""}`}
                  onMouseEnter={() => setActiveIndex(idx)}
                  onClick={item.run}
                >
                  <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 2 }}>
                    <span style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {item.title}
                    </span>
                    {item.subtitle && (
                      <span className="ch-muted" style={{ fontSize: 11 }}>{item.subtitle}</span>
                    )}
                  </div>
                  {item.badge && <StatusBadge value={item.badge} />}
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
