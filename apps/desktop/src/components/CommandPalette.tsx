import { useEffect, useMemo, useRef, useState } from "react";
import type { AppNavigation, AppPage } from "../lib/navigation";
import { buildOperationJump, inferOperationKind } from "../lib/navigation";
import type { DeliveryObject, Task } from "../types";
import { shortenId } from "../lib/format";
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

const PAGE_ENTRIES: { page: AppPage; title: string; subtitle: string }[] = [
  { page: "inbox", title: "待办总览", subtitle: "需要拍板的事项与正在自动运行的任务进度" },
  { page: "tasks", title: "研发任务", subtitle: "查看需求自动开发、验收、合入进度与执行明细" },
  { page: "deploy", title: "发布与环境", subtitle: "按环境查看线上版本、自动预检结果与一键批准部署" },
  { page: "incidents", title: "运维与故障", subtitle: "查看线上故障诊断、探测结果、服务日志和指标" },
  { page: "settings", title: "项目自动化设置", subtitle: "设置默认预算、协作方式、续跑与返工上限及默认环境" },
  { page: "models", title: "模型配置", subtitle: "管理全局与项目级 AI 模型地址、密钥、协议与价格" },
  { page: "members", title: "成员权限", subtitle: "查看并管理项目成员角色与权限" },
  { page: "github_actions", title: "GitHub Actions", subtitle: "关联已有运行、触发已批准的工作流并核对进度" },
  { page: "merge_queue", title: "合并队列", subtitle: "排查候选代码集成、冲突与合入记录" },
  { page: "plans", title: "部署计划（底层）", subtitle: "查看历史部署计划与逐步骤执行记录" },
  { page: "delivery", title: "交付对象（底层）", subtitle: "查看 Release、配置修订与环境绑定对象" },
  { page: "targets", title: "远端节点（底层）", subtitle: "SSH 引导远端节点、重连隧道与维护交还" },
  { page: "operations", title: "操作核对", subtitle: "按原操作 ID 查询构建、工作区、开发环境或部署状态" },
  { page: "events", title: "业务事件", subtitle: "查看项目实时同步事件流" },
  { page: "connection", title: "连接与会话", subtitle: "管理 Hub 连接、凭据与已获授权限" },
];

export function CommandPalette({
  open,
  onClose,
  tasks,
  plans,
  objects,
  selectedTaskId,
  nav,
}: {
  open: boolean;
  onClose: () => void;
  tasks: Task[];
  plans: DeliveryObject[];
  objects: DeliveryObject[];
  selectedTaskId: string;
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
        id: "actions-lookup", group: "直达查询", title: `查看 GitHub Actions 操作 · ${shortenId(query.trim())}`,
        run: () => { nav.openActions(query.trim()); onClose(); },
      });
    } else if (q.length >= 6 && !"github actions".includes(q)) {
      const trimmed = query.trim();
      const guessedKind = inferOperationKind(trimmed);
      list.push({
        id: `op-lookup:${trimmed}`,
        group: "直达查询",
        title: `${q.startsWith("plan-") ? "按部署计划 ID 查询" : "按原操作 ID 查询"} · ${shortenId(trimmed, 18, 8)}`,
        subtitle: `推测类型：${guessedKind} · 回车跳转并自动填充`,
        run: () => {
          nav.openOperation(buildOperationJump(trimmed, {
            taskId: selectedTaskId || undefined,
          }));
          onClose();
        },
      });
    }

    for (const p of PAGE_ENTRIES) {
      if (!q || p.title.toLowerCase().includes(q) || p.subtitle.toLowerCase().includes(q) || p.page.includes(q)) {
        list.push({
          id: `page:${p.page}`,
          group: "工作台页面",
          title: p.title,
          subtitle: p.subtitle,
          run: () => { nav.goPage(p.page); onClose(); },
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

    return list.slice(0, 32);
  }, [query, tasks, plans, objects, selectedTaskId, nav, onClose]);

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
      aria-label="快速跳转与操作状态查询"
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
            placeholder="搜索页面、任务、部署计划、交付对象，或粘贴 Operation ID…"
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
              未找到匹配对象；粘贴长度不少于 6 的 Operation ID 可直接发起核对查询。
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
