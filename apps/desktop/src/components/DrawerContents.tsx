import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import { ACTION_META } from "../lib/status";
import type { AgentDiff, ReleaseListItem, ReleaseListView } from "../types";
import type { Hub } from "../useHub";
import { DiffViewer } from "./DiffViewer";
import { IconActivity, IconCheck, IconPackage, IconRefresh, IconSearch } from "./Icons";
import { Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, TimeText } from "./Primitives";

const AGGREGATE_LABELS: Record<string, string> = {
  task: "任务",
  agent_run: "Agent 运行",
  integration: "合并队列",
  github_actions: "GitHub Actions",
  delivery: "交付对象",
  deployment: "部署执行",
  maintenance: "目标机维护",
  incident: "项目故障",
  incident_repair: "故障修复",
  incident_restart: "服务重启",
  emergency_priority: "紧急排序",
  emergency_budget: "应急预算",
  project: "项目",
  workspace: "工作区",
  human_test: "人工测试",
  preview: "预览环境",
};

export function EventsDrawerBody({
  hub,
  nav,
  onClose,
}: {
  hub: Hub;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("all");
  const snapshot = hub.snapshot;

  const kinds = useMemo(() => [...new Set(hub.events.map(e => e.aggregate_kind))], [hub.events]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return hub.events.filter(ev => {
      if (kindFilter !== "all" && ev.aggregate_kind !== kindFilter) return false;
      return !q || `${ev.event_type} ${ev.aggregate_kind} ${ev.aggregate_id} ${ev.cursor}`.toLowerCase().includes(q);
    });
  }, [hub.events, search, kindFilter]);

  if (!snapshot) {
    return <EmptyState icon={<IconActivity size={18} />} title="尚未打开项目" description="选择项目后即可查看实时同步事件流。" />;
  }

  const jumpEvent = (ev: Hub["events"][number]) => {
    if (ev.aggregate_kind === "task") { nav.openTask(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "integration") { nav.openMergeQueue(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "delivery") {
      if (ev.aggregate_id.startsWith("plan-")) nav.openPlan(ev.aggregate_id);
      else nav.openObject(ev.aggregate_id);
      onClose();
      return;
    }
    if (ev.aggregate_kind === "deployment") {
      const matched = snapshot.objects.find(o => o.kind === "plan" && o.operation_id === ev.aggregate_id);
      if (matched) { nav.openPlan(matched.object_id); onClose(); }
      return;
    }
    if (ev.aggregate_kind === "maintenance") { nav.openToolbox("targets"); onClose(); return; }
    if (ev.aggregate_kind === "github_actions") { nav.openActions(ev.aggregate_id); onClose(); return; }
    if (ev.aggregate_kind === "incident" || ev.aggregate_kind === "incident_repair") {
      nav.openIncident(ev.aggregate_id);
      onClose();
    }
  };

  return (
    <div className="ch-form-stack">
      <div className="ch-muted" style={{ fontSize: 12 }}>
        当前游标 <strong className="ch-mono">#{snapshot.cursor}</strong> · 已接收 {hub.events.length} 条增量事件 · 同步时间 <TimeText value={snapshot.captured_at} />
      </div>
      <div className="ch-search-box">
        <IconSearch size={13} />
        <input
          className="ch-search-input"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="搜索事件类型、模块或对象 ID…"
        />
      </div>
      {kinds.length > 0 && (
        <div className="ch-filter-chips">
          <button
            type="button"
            className={`ch-filter-chip ${kindFilter === "all" ? "active" : ""}`}
            onClick={() => setKindFilter("all")}
          >
            全部 ({hub.events.length})
          </button>
          {kinds.map(k => (
            <button
              key={k}
              type="button"
              className={`ch-filter-chip ${kindFilter === k ? "active" : ""}`}
              onClick={() => setKindFilter(k)}
            >
              {AGGREGATE_LABELS[k] ?? k}
            </button>
          ))}
        </div>
      )}

      {filtered.length === 0 ? (
        <EmptyState
          icon={<IconActivity size={18} />}
          title={hub.events.length === 0 ? "当前快照后暂无新事件" : "没有匹配的事件"}
          description="实时同步收到新提交的业务事件后，会自动按游标显示在这里。"
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {filtered.map(ev => (
            <div className="ch-card-subtle" key={ev.event_id} style={{ gap: 6 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="ch-mono" style={{ fontSize: 12, fontWeight: 600 }}>#{ev.cursor} · {ev.event_type}</span>
                <span className="ch-code-tag">{AGGREGATE_LABELS[ev.aggregate_kind] ?? ev.aggregate_kind}</span>
              </div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <IdChip value={ev.aggregate_id} onClick={() => jumpEvent(ev)} />
                <span className="ch-muted ch-mono" style={{ fontSize: 11 }}>v{ev.aggregate_version}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function DiffDrawerBody({
  hub,
  initialDiff,
  taskId,
  workItemId,
  title,
}: {
  hub: Hub;
  initialDiff?: AgentDiff;
  taskId?: string;
  workItemId?: string;
  title?: string;
}) {
  const [diff, setDiff] = useState<AgentDiff | null>(initialDiff ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (initialDiff) {
      setDiff(initialDiff);
      setError("");
      setLoading(false);
      return;
    }
    if (!taskId || !workItemId || !hub.generation) return;
    let active = true;
    setLoading(true);
    setError("");
    void hub.query<AgentDiff>(`${taskPath(taskId)}/agent-diff/${encodeURIComponent(workItemId)}`, () => active)
      .then(data => { if (active) setDiff(data); })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [initialDiff, taskId, workItemId, hub.generation, reload]);

  return (
    <div className="ch-form-stack">
      {taskId && workItemId && (
        <div className="ch-section-head">
          <span className="ch-muted" style={{ fontSize: 12 }}>实时读取工作区相对基准提交的代码改动</span>
          <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setReload(n => n + 1)}>
            <IconRefresh size={12} />
            <span>{loading ? "读取中…" : "重新读取"}</span>
          </button>
        </div>
      )}
      {error && <ErrorNotice code={error} prefix="读取代码改动失败" />}
      {loading && !diff && <EmptyState title="正在读取工作区代码差异…" />}
      {diff && <DiffViewer diff={diff} title={title ?? "工作区代码差异"} />}
    </div>
  );
}

export function ReleasesDrawerBody({
  hub,
  nav,
  onClose,
}: {
  hub: Hub;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const projectId = hub.snapshot?.project.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const [items, setItems] = useState<ReleaseListItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) {
      setItems([]);
      return;
    }
    let active = true;
    setLoading(true);
    setError("");
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => { if (active) { setItems(data.items); } })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [projectId, hub.generation, canRead, reload]);

  if (!projectId) return <EmptyState icon={<IconPackage size={18} />} title="尚未打开项目" />;

  const count = items.length;

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <span className="ch-muted" style={{ fontSize: 12 }}>共 {count} 个已打包版本（Release）</span>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={() => setReload(n => n + 1)}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "刷新"}</span>
        </button>
      </div>
      {error && <ErrorNotice code={error} prefix="读取版本列表失败" />}
      {count === 0 && !loading ? (
        <EmptyState icon={<IconPackage size={18} />} title="暂无已打包版本" description="任务通过正式验收并完成合入后，会自动打包生成 Release。" />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {items.map(rel => (
            <div className="ch-card-subtle" key={rel.object_id}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                <IdChip value={rel.object_id} onClick={() => { nav.openObject(rel.object_id); onClose(); }} />
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => { nav.openObject(rel.object_id); onClose(); }}
                >
                  查看详情
                </button>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                {typeof rel.value.source_commit === "string" && (
                  <span className="ch-code-inline">提交 {rel.value.source_commit.slice(0, 8)}</span>
                )}
                {typeof rel.value.task_id === "string" && (
                  <IdChip value={rel.value.task_id} label="任务" onClick={() => { nav.openTask(rel.value.task_id); onClose(); }} />
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function PermissionsDrawerBody({ hub }: { hub: Hub }) {
  const snapshot = hub.snapshot;
  const groups = useMemo(() => {
    const actions = snapshot?.available_actions ?? [];
    const map = new Map<string, { code: string; label: string }[]>();
    for (const code of actions) {
      const meta = ACTION_META[code] ?? { label: code, group: "其他权限" };
      const list = map.get(meta.group) ?? [];
      list.push({ code, label: meta.label });
      map.set(meta.group, list);
    }
    return [...map.entries()];
  }, [snapshot?.available_actions]);

  if (!snapshot) {
    return <EmptyState title="尚未打开项目" description="选择项目后可查看当前账号在该项目的已获授权限。" />;
  }

  return (
    <div className="ch-form-stack">
      <div className="ch-card-subtle">
        <KeyValueGrid
          items={[
            { label: "当前项目", value: <strong>{snapshot.project.name}</strong> },
            { label: "权限修订", value: `r${snapshot.project.permission_revision}` },
            { label: "已授动作数", value: `${snapshot.available_actions.length} 项` },
          ]}
        />
      </div>
      {groups.length === 0 ? (
        <Callout tone="warn" title="当前项目没有可用权限">请联系项目管理员核对当前账户的角色绑定。</Callout>
      ) : (
        groups.map(([group, perms]) => (
          <div key={group} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-muted)", display: "flex", alignItems: "center", gap: 5 }}>
              <IconCheck size={12} style={{ color: "var(--success-fg)" }} />
              <span>{group}</span>
            </span>
            <div className="ch-perm-grid">
              {perms.map(p => (
                <div className="ch-perm-item" key={p.code}>
                  <span className="ch-perm-name">{p.label}</span>
                  <span className="ch-perm-code">{p.code}</span>
                </div>
              ))}
            </div>
          </div>
        ))
      )}
    </div>
  );
}
