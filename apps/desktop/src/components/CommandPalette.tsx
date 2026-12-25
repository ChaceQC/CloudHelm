import { useEffect, useMemo, useRef, useState } from "react";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import { DELIVERY_KIND_LABELS, type StatusDomain } from "../lib/status";
import type { DeliverySummaryItem, Task } from "../types";
import { IconSearch } from "./Icons";
import { useBackdropGuard, useOverlayLayer } from "./ModalShell";
import { StatusBadge } from "./Primitives";

interface PaletteItem {
  id: string;
  group: string;
  title: string;
  subtitle?: string;
  badge?: string;
  badgeDomain?: StatusDomain;
  run: () => void;
}

const MAX_RESULTS = 36;
const OP_PREFIX_RE = /^(?:op-|plan-|build-|workspace-|deployment-|actions-|backup-|restore-|restart-)/i;
const OP_ID_RE = /^[a-z0-9][a-z0-9_.:-]{5,}$/i;
const HAS_CJK_OR_SPACE_RE = /[\u3400-\u9fff\uf900-\ufaff\s]/;

interface PageEntry {
  id: string;
  title: string;
  subtitle: string;
  keywords: string;
  run: (nav: AppNavigation) => void;
}

const PAGE_ENTRIES: PageEntry[] = [
  { id: "inbox", title: "工作台", subtitle: "待办事项、新手引导与正在运行的任务", keywords: "inbox home 工作台 待办", run: nav => nav.goPage("inbox") },
  { id: "tasks", title: "任务 / 需求任务", subtitle: "查看需求开发、验收与人工测试", keywords: "tasks dev 任务 需求", run: nav => nav.openTasksTab("tasks") },
  { id: "tasks:merge", title: "任务 / 合并队列", subtitle: "代码审查、冲突排查与合入记录", keywords: "merge queue 合并 队列 审查", run: nav => nav.openMergeQueue() },
  { id: "deploy:env", title: "发布与环境 / 发布环境", subtitle: "查看线上版本、预检结果并批准部署", keywords: "deploy env 发布 环境", run: nav => nav.openDeploy(undefined, "environments") },
  { id: "deploy:releases", title: "发布与环境 / 版本库", subtitle: "浏览所有已打包版本（Release）", keywords: "release versions 版本库", run: nav => nav.openDeploy(undefined, "releases") },
  { id: "deploy:targets", title: "发布与环境 / 服务器节点", subtitle: "接入新节点、查看容量、隧道与维护交还", keywords: "targets ssh remote 服务器 节点", run: nav => nav.openTargets() },
  { id: "incidents", title: "故障", subtitle: "查看线上故障诊断、重启与修复任务", keywords: "incidents ops 故障 运维", run: nav => nav.goPage("incidents") },
  { id: "settings:general", title: "设置 / 基本与自动化", subtitle: "项目名称、默认预算、协作方式与默认环境", keywords: "settings automation rename 设置", run: nav => nav.openSettings("general") },
  { id: "settings:source", title: "设置 / 代码仓库与 CI", subtitle: "Git 仓库接入、部署检查与 GitHub Actions", keywords: "settings source git github actions ci 仓库", run: nav => nav.openSettings("source") },
  { id: "settings:members", title: "设置 / 成员与权限", subtitle: "查看并管理项目成员角色与权限", keywords: "settings members roles 成员 权限", run: nav => nav.openSettings("members") },
  { id: "settings:models", title: "设置 / 模型配置", subtitle: "管理 AI 模型地址、密钥与价格", keywords: "settings models ai llm 模型", run: nav => nav.openSettings("models") },
  { id: "settings:connection", title: "设置 / 连接与诊断", subtitle: "Hub 连接、服务健康、操作核对、事件与备份工具", keywords: "settings connection health backup 诊断", run: nav => nav.openSettings("connection") },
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
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const keyboardNavRef = useRef(false);

  useOverlayLayer(open, onClose);
  const backdrop = useBackdropGuard(onClose, open);

  useEffect(() => {
    if (!open) return;
    keyboardNavRef.current = false;
    setQuery("");
    setActiveIndex(0);
    setTimeout(() => inputRef.current?.focus(), 10);
  }, [open]);

  const { items, hiddenCount } = useMemo(() => {
    const trimmed = query.trim();
    const q = trimmed.toLowerCase();
    const list: PaletteItem[] = [];

    const quickActions: { id: string; title: string; subtitle: string; keywords: string; show: boolean; run: () => void }[] = [
      {
        id: "action:new-task",
        title: "新建需求任务",
        subtitle: "创建新需求并开始开发、验收与发布准备",
        keywords: "new task create 新建 需求",
        show: hasProject && canCreateTask,
        run: () => { onClose(); onCreateTask(); },
      },
      {
        id: "action:new-project",
        title: "新建项目",
        subtitle: "创建一个新的 CloudHelm 项目",
        keywords: "new project create 新建 项目",
        show: canCreateProject,
        run: () => { onClose(); onCreateProject(); },
      },
      {
        id: "action:refresh",
        title: "刷新当前项目数据",
        subtitle: "重新拉取当前项目快照与服务状态",
        keywords: "refresh reload sync 刷新",
        show: hasProject,
        run: () => { onClose(); onRefresh(); },
      },
      {
        id: "action:drawer-operations",
        title: "打开操作核对抽屉",
        subtitle: "查看最近操作或输入操作 ID 直接核对",
        keywords: "operations lookup drawer 操作 核对",
        show: hasProject,
        run: () => { onClose(); nav.openOperation(); },
      },
      {
        id: "action:drawer-events",
        title: "打开业务事件抽屉",
        subtitle: "从右侧查看实时同步事件流",
        keywords: "events drawer 业务事件",
        show: hasProject,
        run: () => { onClose(); nav.openDrawer({ kind: "events" }); },
      },
      {
        id: "action:drawer-releases",
        title: "打开已打包版本抽屉",
        subtitle: "浏览当前项目的已打包版本列表",
        keywords: "releases drawer 版本",
        show: hasProject,
        run: () => { onClose(); nav.openDrawer({ kind: "releases" }); },
      },
      {
        id: "action:drawer-permissions",
        title: "查看当前项目权限明细",
        subtitle: "查看当前账号在项目中的已授权限",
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
          group: "页面导航",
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
          badgeDomain: "task",
          run: () => { nav.openTask(task.task_id); onClose(); },
        });
      }
    }

    for (const plan of plans) {
      const envName = plan.environment_id ?? plan.target_id ?? shortenId(plan.object_id);
      const title = plan.task_title ? `${envName} · ${plan.task_title}` : `${envName} 部署计划`;
      const hay = `${title} ${plan.object_id} ${plan.environment_id ?? ""} ${plan.target_id ?? ""} ${plan.operation_id ?? ""}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `plan:${plan.object_id}`,
          group: "部署计划",
          title,
          subtitle: `${plan.target_id ? `${plan.target_id} · ` : ""}${shortenId(plan.object_id)}`,
          badge: plan.status ?? (plan.approved ? "awaiting_remote_agent" : "approval_pending"),
          badgeDomain: "deployment",
          run: () => { nav.openPlan(plan.object_id); onClose(); },
        });
      }
    }

    for (const obj of objects) {
      const kindLabel = DELIVERY_KIND_LABELS[obj.kind] ?? obj.kind;
      const readableTitle = obj.kind === "environment"
        ? `${obj.environment_id ?? shortenId(obj.object_id)}${obj.target_id ? ` · ${obj.target_id}` : ""}`
        : obj.kind === "release"
          ? (obj.task_title ? `版本 · ${obj.task_title}` : `版本 · ${shortenId(obj.object_id)}`)
          : `${kindLabel}${obj.environment_id ? ` · ${obj.environment_id}` : ""} (r${obj.revision})`;
      const subtitle = obj.kind === "environment"
        ? `发布环境 · r${obj.revision}`
        : `${kindLabel} · ${shortenId(obj.object_id)}`;
      const hay = `${kindLabel} ${readableTitle} ${obj.object_id} ${obj.environment_id ?? ""} ${obj.target_id ?? ""} ${obj.release_id ?? ""} ${obj.task_title ?? ""}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `obj:${obj.object_id}`,
          group: obj.kind === "environment" ? "发布环境" : "版本与配置",
          title: readableTitle,
          subtitle,
          run: () => { nav.openObject(obj.object_id); onClose(); },
        });
      }
    }

    const looksLikeOpId = trimmed.length > 0
      && !HAS_CJK_OR_SPACE_RE.test(trimmed)
      && (OP_ID_RE.test(trimmed) || OP_PREFIX_RE.test(trimmed));

    if (looksLikeOpId) {
      if (q.startsWith("actions-")) {
        list.push({
          id: `actions-lookup:${trimmed}`,
          group: "核对操作",
          title: `查看 GitHub Actions · ${shortenId(trimmed)}`,
          run: () => { nav.openActions(trimmed); onClose(); },
        });
      } else {
        list.push({
          id: `op-lookup:${trimmed}`,
          group: "核对操作",
          title: `按操作 ID 核对 · ${shortenId(trimmed, 18, 8)}`,
          subtitle: "在右侧抽屉自动识别类型并查询状态",
          run: () => {
            nav.openOperation(buildOperationJump(trimmed, {
              taskId: selectedTaskId || undefined,
            }));
            onClose();
          },
        });
      }
    }

    return {
      items: list.slice(0, MAX_RESULTS),
      hiddenCount: Math.max(0, list.length - MAX_RESULTS),
    };
  }, [query, tasks, plans, objects, selectedTaskId, hasProject, canCreateTask, canCreateProject, onCreateTask, onCreateProject, onRefresh, nav, onClose]);

  useEffect(() => {
    keyboardNavRef.current = false;
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    if (!open || !keyboardNavRef.current) return;
    keyboardNavRef.current = false;
    itemRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, open]);

  if (!open) return null;

  itemRefs.current.length = items.length;
  let lastGroup = "";

  return (
    <div
      className="ch-palette-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="快速跳转与操作核对"
      onMouseDown={backdrop.onMouseDown}
      onMouseUp={backdrop.onMouseUp}
    >
      <div className="ch-palette">
        <div className="ch-palette-input-wrap">
          <IconSearch size={16} />
          <input
            ref={inputRef}
            className="ch-palette-input"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="搜索页面、任务、环境、版本，或粘贴操作 ID…"
            onKeyDown={e => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "ArrowDown") {
                e.preventDefault();
                keyboardNavRef.current = true;
                setActiveIndex(i => items.length ? (i + 1) % items.length : 0);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                keyboardNavRef.current = true;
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
              没有找到匹配项；粘贴操作 ID 可直接查询执行状态。
            </p>
          )}
          {items.map((item, idx) => {
            const showGroup = item.group !== lastGroup;
            lastGroup = item.group;
            return (
              <div key={item.id}>
                {showGroup && <div className="ch-palette-group">{item.group}</div>}
                <button
                  ref={el => { itemRefs.current[idx] = el; }}
                  type="button"
                  className={`ch-palette-item ${idx === activeIndex ? "active" : ""}`}
                  onMouseEnter={() => {
                    keyboardNavRef.current = false;
                    setActiveIndex(idx);
                  }}
                  onClick={item.run}
                >
                  <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 2 }}>
                    <span style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {item.title}
                    </span>
                    {item.subtitle && (
                      <span className="ch-muted" style={{ fontSize: 12 }}>{item.subtitle}</span>
                    )}
                  </div>
                  {item.badge && <StatusBadge value={item.badge} domain={item.badgeDomain} />}
                </button>
              </div>
            );
          })}
          {hiddenCount > 0 && (
            <div className="ch-muted" style={{ padding: "8px 12px", fontSize: 12, textAlign: "center", borderTop: "1px solid var(--border-subtle)" }}>
              还有 {hiddenCount} 条未显示，请继续输入关键词缩小范围
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
