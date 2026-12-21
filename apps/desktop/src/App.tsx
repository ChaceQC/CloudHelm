import { listen } from "@tauri-apps/api/event";
import { version } from "../package.json";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CommandPalette } from "./components/CommandPalette";
import { CreateDeliveryModal, type DeliveryCreateKind } from "./components/CreateDeliveryModal";
import { CreatePlanModal } from "./components/CreatePlanModal";
import { CreateProjectModal } from "./components/CreateProjectModal";
import { GlobalBanners, type PreviewCloseoutFact } from "./components/GlobalBanners";
import { IconLink } from "./components/Icons";
import { ObjectListPane, PlanListPane, TaskListPane, type ObjectFilter, type PlanFilter, type TaskFilter } from "./components/ListPanes";
import { EmptyState, TimeText } from "./components/Primitives";
import { ReceiptCenter, ReceiptStatusPill, ReceiptToast } from "./components/ReceiptCenter";
import { ShellHeader } from "./components/ShellHeader";
import { Sidebar } from "./components/Sidebar";
import { ConnectionPanel } from "./ConnectionPanel";
import { CreateTaskModal } from "./CreateTaskModal";
import { EventsPanel } from "./EventsPanel";
import { GitHubActionsPanel } from "./GitHubActionsPanel";
import type { AppNavigation, AppPage, MergeQueueJumpTarget, OperationJumpTarget, TaskTab, VerificationJumpTarget } from "./lib/navigation";
import { MergeQueuePanel } from "./MergeQueuePanel";
import { ModelConfigPanel } from "./ModelConfigPanel";
import { ObjectPanel, kindNames } from "./ObjectPanel";
import { OperationPanel } from "./OperationPanel";
import { PlanPanel } from "./PlanPanel";
import { ProjectMembersPanel } from "./ProjectMembersPanel";
import { RemoteTargetsPanel } from "./RemoteTargetsPanel";
import { TaskPanel } from "./TaskPanel";
import { useHub } from "./useHub";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/components.css";
import "./styles/panels.css";

interface PreviewCleanup { label: string; removed: boolean }
type Theme = "light" | "dark";

function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem("cloudhelm-theme");
    if (saved === "light" || saved === "dark") return saved;
  } catch { /* ignore storage errors */ }
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function initialCollapsed(): boolean {
  try { return localStorage.getItem("cloudhelm-sidebar-collapsed") === "1"; }
  catch { return false; }
}

export default function App() {
  const hub = useHub();
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(initialCollapsed);
  const [page, setPage] = useState<AppPage>("tasks");
  const [taskId, setTaskId] = useState("");
  const [taskTabIntent, setTaskTabIntent] = useState<{ tab: TaskTab; nonce: number } | null>(null);
  const [verificationIntent, setVerificationIntent] = useState<VerificationJumpTarget | null>(null);
  const [mergeJump, setMergeJump] = useState<MergeQueueJumpTarget | null>(null);
  const [actionsJump, setActionsJump] = useState<{ id: string; nonce: number } | null>(null);
  const [planId, setPlanId] = useState("");
  const [objectId, setObjectId] = useState("");
  const [opJump, setOpJump] = useState<OperationJumpTarget | null>(null);
  const [taskSearch, setTaskSearch] = useState("");
  const [taskFilter, setTaskFilter] = useState<TaskFilter>("all");
  const [planSearch, setPlanSearch] = useState("");
  const [planFilter, setPlanFilter] = useState<PlanFilter>("all");
  const [objSearch, setObjSearch] = useState("");
  const [objFilter, setObjFilter] = useState<ObjectFilter>("all");
  const [creating, setCreating] = useState(false);
  const [createProjectOpen, setCreateProjectOpen] = useState(false);
  const [deliveryModal, setDeliveryModal] = useState<{
    kind: DeliveryCreateKind;
    bindingId?: string;
    target?: { targetId: string; installationId: string };
  } | null>(null);
  const [planModal, setPlanModal] = useState<{ bindingId?: string } | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [receiptOpen, setReceiptOpen] = useState(false);
  const [toastOpen, setToastOpen] = useState(false);
  const [previewCleanup, setPreviewCleanup] = useState(() => new Map<string, PreviewCloseoutFact>());
  const lastReceiptKey = useRef("");
  const jumpNonce = useRef(0);
  const wasConnected = useRef(false);

  const snapshot = hub.snapshot;
  const scopeKey = snapshot
    ? JSON.stringify([hub.generation, snapshot.project.project_id, snapshot.stream_id, snapshot.project.permission_revision])
    : "";

  const tasks = hub.tasks;
  const plans = useMemo(() => snapshot?.objects.filter(item => item.kind === "plan") ?? [], [snapshot]);
  const objects = useMemo(() => snapshot?.objects.filter(item => item.kind !== "plan") ?? [], [snapshot]);
  const blockedTaskCount = useMemo(() => tasks.filter(t => t.blockers.length > 0).length, [tasks]);
  const pendingPlanCount = useMemo(() => plans.filter(p => !p.approved).length, [plans]);

  const filteredTasks = useMemo(() => {
    const q = taskSearch.trim().toLowerCase();
    return tasks.filter(t => {
      if (taskFilter === "active" && !["active", "paused", "waiting_input"].includes(t.state)) return false;
      if (taskFilter === "blocked" && t.blockers.length === 0) return false;
      if (taskFilter === "draft" && t.state !== "draft") return false;
      if (taskFilter === "done" && !["completed", "cancelled", "failed"].includes(t.state)) return false;
      return !q || `${t.task_id} ${t.declaration.title}`.toLowerCase().includes(q);
    });
  }, [tasks, taskSearch, taskFilter]);

  const filteredPlans = useMemo(() => {
    const q = planSearch.trim().toLowerCase();
    return plans.filter(p => {
      if (planFilter === "pending" && p.approved) return false;
      if (planFilter === "approved" && !p.approved) return false;
      return !q || `${p.object_id} ${p.target_id ?? ""} ${p.operation_id ?? ""}`.toLowerCase().includes(q);
    });
  }, [plans, planSearch, planFilter]);

  const filteredObjects = useMemo(() => {
    const q = objSearch.trim().toLowerCase();
    return objects.filter(o => {
      if (objFilter !== "all" && o.kind !== objFilter) return false;
      return !q || `${o.object_id} ${o.target_id ?? ""} ${o.release_id ?? ""} ${kindNames[o.kind]}`.toLowerCase().includes(q);
    });
  }, [objects, objSearch, objFilter]);

  const selectedTask = tasks.find(t => t.task_id === taskId) ?? filteredTasks[0] ?? tasks[0];
  const selectedPlanId = planId || filteredPlans[0]?.object_id || plans[0]?.object_id || "";
  const selectedObject = objectId ? objects.find(o => o.object_id === objectId) : filteredObjects[0] ?? objects[0];

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("cloudhelm-theme", theme); } catch { /* ignore */ }
  }, [theme]);

  useEffect(() => {
    try { localStorage.setItem("cloudhelm-sidebar-collapsed", sidebarCollapsed ? "1" : "0"); } catch { /* ignore */ }
  }, [sidebarCollapsed]);

  useEffect(() => {
    if (!wasConnected.current && hub.identity) setPage("tasks");
    wasConnected.current = !!hub.identity;
  }, [hub.identity]);

  useEffect(() => {
    setTaskId(""); setPlanId(""); setObjectId(""); setCreating(false); setDeliveryModal(null); setPlanModal(null); setReceiptOpen(false); setToastOpen(false);
    lastReceiptKey.current = "";
    setActionsJump(null);
  }, [scopeKey]);

  useEffect(() => {
    if (!hub.writable) { setCreating(false); setDeliveryModal(null); setPlanModal(null); }
  }, [hub.writable]);

  useEffect(() => {
    if (hub.receipt && hub.receipt.idempotency_key !== lastReceiptKey.current) {
      lastReceiptKey.current = hub.receipt.idempotency_key;
      setToastOpen(true);
    }
  }, [hub.receipt]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen(v => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const closed = listen<{ label: string }>("preview-closed", ({ payload: { label } }) => {
      setPreviewCleanup(prev => new Map(prev).set(label, { ...prev.get(label), closed: true }));
    }, { target: "main" }).catch(() => undefined);
    const cleanup = listen<PreviewCleanup>("preview-cleanup", ({ payload: { label, removed } }) => {
      setPreviewCleanup(prev => new Map(prev).set(label, { ...prev.get(label), removed }));
    }, { target: "main" }).catch(() => undefined);
    return () => { void closed.then(stop => stop?.()); void cleanup.then(stop => stop?.()); };
  }, []);

  const nav = useMemo<AppNavigation>(() => ({
    goPage: next => setPage(next),
    openTask: (id, tab) => {
      setPage("tasks"); setTaskId(id); setTaskFilter("all"); setTaskSearch("");
      if (tab) setTaskTabIntent({ tab, nonce: ++jumpNonce.current });
    },
    openVerification: (id, reportId) => {
      const nonce = ++jumpNonce.current;
      setPage("tasks"); setTaskId(id); setTaskFilter("all"); setTaskSearch("");
      setTaskTabIntent({ tab: "verification", nonce });
      if (reportId) setVerificationIntent({ taskId: id, reportId, nonce });
    },
    openMergeQueue: (entryId, targetTaskId) => {
      setPage("merge_queue");
      setMergeJump({ entryId, taskId: targetTaskId, nonce: ++jumpNonce.current });
    },
    openActions: id => { setPage("github_actions"); setActionsJump({ id, nonce: ++jumpNonce.current }); },
    openPlan: id => { setPage("plans"); setPlanId(id); setPlanFilter("all"); setPlanSearch(""); },
    openObject: id => { setPage("delivery"); setObjectId(id); setObjFilter("all"); setObjSearch(""); },
    openOperation: target => { setPage("operations"); setOpJump({ ...target, nonce: ++jumpNonce.current }); },
  }), []);

  const toggleTheme = useCallback(() => setTheme(t => (t === "dark" ? "light" : "dark")), []);
  const effectivePage: AppPage = !hub.identity ? "connection" : page;

  return (
    <div className="ch-shell">
      <Sidebar
        page={effectivePage}
        collapsed={sidebarCollapsed}
        connected={!!hub.identity}
        blockedTaskCount={blockedTaskCount}
        pendingPlanCount={pendingPlanCount}
        userName={hub.identity?.display_name ?? null}
        onSelectPage={setPage}
        onToggleCollapse={() => setSidebarCollapsed(v => !v)}
      />

      <div className="ch-main-column">
        <ShellHeader
          hub={hub}
          theme={theme}
          onToggleTheme={toggleTheme}
          onOpenPalette={() => setPaletteOpen(true)}
          onOpenConnection={() => setPage("connection")}
          onCreateProject={() => setCreateProjectOpen(true)}
        />

        <GlobalBanners
          hub={hub}
          previewCleanup={previewCleanup}
          onDismissPreview={label => setPreviewCleanup(prev => { const next = new Map(prev); next.delete(label); return next; })}
          onOpenConnection={setPage}
        />

        <div className="ch-body">
          {effectivePage === "connection" ? (
            <ConnectionPanel hub={hub} onConnectedOpenTasks={() => setPage("tasks")} />
          ) : effectivePage === "models" ? (
            <ModelConfigPanel key={scopeKey || "global"} hub={hub} />
          ) : !snapshot ? (
            <EmptyState
              icon={<IconLink size={20} />}
              title="选择或新建项目即可开始"
              description="已连接 Hub。接下来：1) 在左上角选择已有项目或点击下方新建项目；2) 在「模型配置」确认可用模型；3) 进入「任务工作台」提交并推进任务。"
              action={
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className="ch-btn ch-btn-primary"
                    disabled={hub.connection !== "live" || hub.busy}
                    onClick={() => setCreateProjectOpen(true)}
                  >
                    新建项目
                  </button>
                  <button type="button" className="ch-btn" onClick={() => setPage("models")}>
                    查看模型配置
                  </button>
                  <button type="button" className="ch-btn" onClick={() => setPage("connection")}>
                    连接与会话
                  </button>
                </div>
              }
            />
          ) : page === "tasks" ? (
            <div className="ch-split">
              <TaskListPane
                hub={hub} allCount={tasks.length} blockedCount={blockedTaskCount} tasks={filteredTasks}
                selectedId={selectedTask?.task_id} search={taskSearch} filter={taskFilter}
                onSearch={setTaskSearch} onFilter={setTaskFilter} onSelect={setTaskId} onCreate={() => setCreating(true)}
              />
              <TaskPanel
                key={JSON.stringify([scopeKey, selectedTask?.task_id])}
                hub={hub}
                task={selectedTask}
                tabIntent={taskTabIntent}
                verificationIntent={verificationIntent}
                nav={nav}
              />
            </div>
          ) : page === "merge_queue" ? (
            <MergeQueuePanel key={scopeKey} hub={hub} jumpTarget={mergeJump} nav={nav} />
          ) : page === "github_actions" ? (
            <GitHubActionsPanel key={scopeKey} hub={hub} project={snapshot.project} jump={actionsJump} />
          ) : page === "plans" ? (
            <div className="ch-split">
              <PlanListPane
                hub={hub} allCount={plans.length} pendingCount={pendingPlanCount} plans={filteredPlans}
                selectedId={selectedPlanId} search={planSearch} filter={planFilter}
                onSearch={setPlanSearch} onFilter={setPlanFilter} onSelect={setPlanId}
                onCreate={() => setPlanModal({})}
              />
              <PlanPanel key={`${scopeKey}/${selectedPlanId}`} hub={hub} planId={selectedPlanId} nav={nav} />
            </div>
          ) : page === "delivery" ? (
            <div className="ch-split">
              <ObjectListPane
                hub={hub} allCount={objects.length} objects={filteredObjects}
                selectedId={selectedObject?.object_id} search={objSearch} filter={objFilter}
                onSearch={setObjSearch} onFilter={setObjFilter} onSelect={setObjectId}
                onCreate={() => setDeliveryModal({ kind: objFilter === "environment" ? "environment" : objFilter === "configuration" ? "configuration" : "release" })}
              />
              <ObjectPanel
                key={JSON.stringify([scopeKey, selectedObject?.object_id])}
                hub={hub}
                object={selectedObject}
                nav={nav}
                onCreateConfigForEnv={bindingId => setDeliveryModal({ kind: "configuration", bindingId })}
                onCreatePlanForEnv={bindingId => setPlanModal({ bindingId })}
              />
            </div>
          ) : page === "targets" ? (
            <RemoteTargetsPanel
              key={scopeKey}
              hub={hub}
              nav={nav}
              onCreateEnvForTarget={target => {
                setPage("delivery");
                setDeliveryModal({
                  kind: "environment",
                  target: { targetId: target.target_id, installationId: target.installation_id },
                });
              }}
            />
          ) : page === "members" ? (
            <ProjectMembersPanel key={scopeKey} hub={hub} />
          ) : page === "operations" ? (
            <OperationPanel key={scopeKey} hub={hub} taskId={selectedTask?.task_id ?? ""} jumpTarget={opJump} nav={nav} />
          ) : (
            <EventsPanel key={scopeKey} hub={hub} nav={nav} />
          )}
        </div>

        <footer className="ch-statusbar">
          <div className="ch-statusbar-group">
            {snapshot ? (
              <>
                <span className="ch-mono" title="当前项目实时事件流同步游标">游标 #{snapshot.cursor}</span>
                <span className="ch-statusbar-sep" />
                <span title="当前账户在此项目的权限修订版本">权限 r{snapshot.project.permission_revision}</span>
                <span className="ch-statusbar-sep" />
                <span title="最近一次同步项目快照的时间">快照 <TimeText value={snapshot.captured_at} /></span>
              </>
            ) : (
              <span>Windows Desktop</span>
            )}
          </div>
          <div className="ch-statusbar-group">
            <ReceiptStatusPill receipt={hub.receipt} count={hub.receiptHistory.length} onClick={() => setReceiptOpen(v => !v)} />
            <span className="ch-mono">CloudHelm {version}</span>
          </div>
        </footer>
      </div>

      {creating && <CreateTaskModal hub={hub} close={() => setCreating(false)} />}
      {createProjectOpen && <CreateProjectModal hub={hub} close={() => setCreateProjectOpen(false)} />}
      {deliveryModal && (
        <CreateDeliveryModal
          hub={hub}
          objects={objects}
          initialKind={deliveryModal.kind}
          initialBindingId={deliveryModal.bindingId}
          initialTarget={deliveryModal.target}
          close={() => setDeliveryModal(null)}
        />
      )}
      {planModal && (
        <CreatePlanModal
          hub={hub}
          objects={objects}
          initialBindingId={planModal.bindingId}
          close={() => setPlanModal(null)}
        />
      )}
      <ReceiptToast
        receipt={hub.receipt}
        route={hub.receiptHistory[0]?.route}
        open={toastOpen && !receiptOpen}
        onDismiss={() => setToastOpen(false)}
        onOpenDrawer={() => setReceiptOpen(true)}
        nav={nav}
      />
      <ReceiptCenter activeReceipt={hub.receipt} history={hub.receiptHistory} open={receiptOpen} onOpenChange={setReceiptOpen} nav={nav} />
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} tasks={tasks} plans={plans} objects={objects} selectedTaskId={selectedTask?.task_id ?? ""} nav={nav} />
    </div>
  );
}
