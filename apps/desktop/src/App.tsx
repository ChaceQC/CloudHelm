import { listen } from "@tauri-apps/api/event";
import { version } from "../package.json";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CommandPalette } from "./components/CommandPalette";
import { CreateDeliveryModal, type DeliveryCreateKind } from "./components/CreateDeliveryModal";
import { CreatePlanModal } from "./components/CreatePlanModal";
import { CreateProjectModal } from "./components/CreateProjectModal";
import { GlobalBanners, type PreviewCloseoutFact } from "./components/GlobalBanners";
import { IconLink } from "./components/Icons";
import { ObjectListPane, PlanListPane, TaskListPane, type ObjectFilter, type PlanFilter, type TaskFilter } from "./components/ListPanes";
import { EmptyState, SegmentedControl, TimeText } from "./components/Primitives";
import { ReceiptCenter, ReceiptStatusPill, ReceiptToast } from "./components/ReceiptCenter";
import { ShellHeader } from "./components/ShellHeader";
import { Sidebar } from "./components/Sidebar";
import { ConnectionPanel } from "./ConnectionPanel";
import { CreateTaskModal } from "./CreateTaskModal";
import { InboxPanel } from "./InboxPanel";
import { HubClock } from "./lib/hubTime";
import type {
  AppNavigation, AppPage, DeployJumpTarget, IncidentJumpTarget, MergeQueueJumpTarget,
  OperationJumpTarget, TaskDiffIntent, TaskTab, VerificationJumpTarget,
} from "./lib/navigation";
import { DELIVERY_KIND_LABELS } from "./lib/status";
import { useHub } from "./useHub";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/components.css";
import "./styles/panels.css";

const TaskPanel = lazy(() => import("./TaskPanel").then(m => ({ default: m.TaskPanel })));
const DeployHubPanel = lazy(() => import("./DeployHubPanel").then(m => ({ default: m.DeployHubPanel })));
const ProjectIncidents = lazy(() => import("./components/ProjectIncidents").then(m => ({ default: m.ProjectIncidents })));
const ProjectSettingsPanel = lazy(() => import("./ProjectSettingsPanel").then(m => ({ default: m.ProjectSettingsPanel })));
const ModelConfigPanel = lazy(() => import("./ModelConfigPanel").then(m => ({ default: m.ModelConfigPanel })));
const ProjectMembersPanel = lazy(() => import("./ProjectMembersPanel").then(m => ({ default: m.ProjectMembersPanel })));
const GitHubActionsPanel = lazy(() => import("./GitHubActionsPanel").then(m => ({ default: m.GitHubActionsPanel })));
const MergeQueuePanel = lazy(() => import("./MergeQueuePanel").then(m => ({ default: m.MergeQueuePanel })));
const PlanPanel = lazy(() => import("./PlanPanel").then(m => ({ default: m.PlanPanel })));
const ObjectPanel = lazy(() => import("./ObjectPanel").then(m => ({ default: m.ObjectPanel })));
const RemoteTargetsPanel = lazy(() => import("./RemoteTargetsPanel").then(m => ({ default: m.RemoteTargetsPanel })));
const OperationPanel = lazy(() => import("./OperationPanel").then(m => ({ default: m.OperationPanel })));
const EventsPanel = lazy(() => import("./EventsPanel").then(m => ({ default: m.EventsPanel })));

interface PreviewCleanup { label: string; removed: boolean }
type Theme = "light" | "dark";
type UnderlyingTab = "merge_queue" | "delivery" | "plans" | "targets";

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

const LOADING_FALLBACK = (
  <div className="ch-single-pane">
    <EmptyState title="正在加载页面…" />
  </div>
);

export default function App() {
  const hub = useHub();
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(initialCollapsed);
  const [page, setPage] = useState<AppPage>("inbox");
  const [taskId, setTaskId] = useState("");
  const [taskTabIntent, setTaskTabIntent] = useState<{ tab: TaskTab; nonce: number } | null>(null);
  const [taskDiffIntent, setTaskDiffIntent] = useState<TaskDiffIntent | null>(null);
  const [verificationIntent, setVerificationIntent] = useState<VerificationJumpTarget | null>(null);
  const [mergeJump, setMergeJump] = useState<MergeQueueJumpTarget | null>(null);
  const [actionsJump, setActionsJump] = useState<{ id: string; nonce: number } | null>(null);
  const [deployJump, setDeployJump] = useState<DeployJumpTarget | null>(null);
  const [incidentJump, setIncidentJump] = useState<IncidentJumpTarget | null>(null);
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
  const inbox = hub.inbox;
  const scopeKey = snapshot
    ? JSON.stringify([hub.generation, snapshot.project.project_id, snapshot.stream_id, snapshot.project.permission_revision])
    : "";

  const tasks = hub.tasks;
  const plans = useMemo(() => snapshot?.objects.filter(item => item.kind === "plan") ?? [], [snapshot]);
  const objects = useMemo(() => snapshot?.objects.filter(item => item.kind !== "plan") ?? [], [snapshot]);
  const attentionTaskCount = useMemo(
    () => tasks.filter(t => t.stage === "needs_attention" || !!t.attention).length,
    [tasks],
  );
  const pendingPlanCount = useMemo(() => plans.filter(p => !p.approved).length, [plans]);
  const deployBadgeCount = inbox
    ? (inbox.pending_approvals?.length ?? 0) + (inbox.config_needed?.length ?? 0)
    : pendingPlanCount;
  const incidentCount = inbox?.incident_actions?.length ?? 0;
  const inboxCount = inbox?.action_required_count ?? (attentionTaskCount + pendingPlanCount);

  const filteredTasks = useMemo(() => {
    const q = taskSearch.trim().toLowerCase();
    return tasks.filter(t => {
      if (taskFilter === "active" && (!["active", "waiting_input"].includes(t.state) || t.stage === "needs_attention")) return false;
      if (taskFilter === "attention" && t.stage !== "needs_attention" && !t.attention) return false;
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
      return !q || `${o.object_id} ${o.target_id ?? ""} ${o.release_id ?? ""} ${DELIVERY_KIND_LABELS[o.kind]}`.toLowerCase().includes(q);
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
    if (!wasConnected.current && hub.identity) setPage("inbox");
    wasConnected.current = !!hub.identity;
  }, [hub.identity]);

  useEffect(() => {
    setTaskId(""); setPlanId(""); setObjectId(""); setCreating(false); setDeliveryModal(null); setPlanModal(null); setReceiptOpen(false); setToastOpen(false);
    lastReceiptKey.current = "";
    setActionsJump(null);
    setDeployJump(null);
    setTaskDiffIntent(null);
    setIncidentJump(null);
  }, [scopeKey]);

  useEffect(() => {
    if (page !== "deploy") setDeployJump(null);
    if (page !== "tasks" || taskDiffIntent?.taskId !== taskId) setTaskDiffIntent(null);
  }, [page, taskId, taskDiffIntent]);

  useEffect(() => {
    // 在新建需求中导入源码、分析或采纳后，Hub 会短暂进入 syncing 并刷新项目。
    if (hub.connection !== "live" && hub.connection !== "syncing") setCreating(false);
    if (!hub.writable) { setDeliveryModal(null); setPlanModal(null); }
  }, [hub.connection, hub.writable]);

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
    openTask: (id, tab, options) => {
      setPage("tasks"); setTaskId(id); setTaskFilter("all"); setTaskSearch("");
      const nonce = ++jumpNonce.current;
      setTaskTabIntent(tab ? { tab, nonce } : null);
      setTaskDiffIntent(options?.openDiff ? { taskId: id, nonce } : null);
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
    openDeploy: bindingId => {
      setPage("deploy");
      setDeployJump({ bindingId, nonce: ++jumpNonce.current });
    },
    openIncident: id => { setPage("incidents"); setIncidentJump({ incidentId: id, nonce: ++jumpNonce.current }); },
    openPlan: id => { setPage("plans"); setPlanId(id); setPlanFilter("all"); setPlanSearch(""); },
    openObject: id => { setPage("delivery"); setObjectId(id); setObjFilter("all"); setObjSearch(""); },
    openOperation: target => { setPage("operations"); setOpJump({ ...target, nonce: ++jumpNonce.current }); },
  }), []);

  const toggleTheme = useCallback(() => setTheme(t => (t === "dark" ? "light" : "dark")), []);
  const effectivePage: AppPage = !hub.identity ? "connection" : page;
  const isUnderlyingPage = effectivePage === "merge_queue" || effectivePage === "delivery"
    || effectivePage === "plans" || effectivePage === "targets";

  const underlyingSwitcher = isUnderlyingPage ? (
    <div className="ch-underlying-bar">
      <SegmentedControl<UnderlyingTab>
        value={effectivePage}
        onChange={next => setPage(next)}
        ariaLabel="底层对象视图切换"
        options={[
          { value: "merge_queue", label: "合并队列" },
          { value: "delivery", label: "交付对象" },
          { value: "plans", label: "历史部署计划" },
          { value: "targets", label: "远端节点" },
        ]}
      />
      <span className="ch-muted" style={{ fontSize: 12 }}>底层排障视图 · 日常发布与审批可在「待办总览」或「发布与环境」直接完成</span>
    </div>
  ) : null;

  return <HubClock value={hub.now}>
    <div className="ch-shell">
      <Sidebar
        page={effectivePage}
        collapsed={sidebarCollapsed}
        connected={!!hub.identity}
        inboxCount={inboxCount}
        attentionTaskCount={attentionTaskCount}
        deployBadgeCount={deployBadgeCount}
        incidentCount={incidentCount}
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

        {snapshot && underlyingSwitcher}

        <div className="ch-body">
          <Suspense fallback={LOADING_FALLBACK}>
            {effectivePage === "connection" ? (
              <ConnectionPanel hub={hub} onConnectedOpenTasks={() => setPage("inbox")} />
            ) : effectivePage === "models" ? (
              <ModelConfigPanel key={scopeKey || "global"} hub={hub} />
            ) : !snapshot ? (
              <EmptyState
                icon={<IconLink size={20} />}
                title="选择或新建项目即可开始"
                description="已连接 Hub。选择已有项目或新建项目后，即可在「待办总览」提交需求并自动完成开发、验收与发布准备。"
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
                      模型配置
                    </button>
                    <button type="button" className="ch-btn" onClick={() => setPage("connection")}>
                      连接与会话
                    </button>
                  </div>
                }
              />
            ) : page === "inbox" ? (
              <InboxPanel key={scopeKey} hub={hub} nav={nav} onCreateTask={() => setCreating(true)} />
            ) : page === "tasks" ? (
              <div className="ch-split">
                <TaskListPane
                  hub={hub} allCount={tasks.length} blockedCount={attentionTaskCount} tasks={filteredTasks}
                  selectedId={selectedTask?.task_id} search={taskSearch} filter={taskFilter}
                  onSearch={setTaskSearch} onFilter={setTaskFilter} onSelect={setTaskId} onCreate={() => setCreating(true)}
                />
                <TaskPanel
                  key={JSON.stringify([scopeKey, selectedTask?.task_id])}
                  hub={hub}
                  task={selectedTask}
                  tabIntent={taskTabIntent}
                  diffIntent={taskDiffIntent}
                  verificationIntent={verificationIntent}
                  nav={nav}
                />
              </div>
            ) : page === "deploy" ? (
              <DeployHubPanel
                key={scopeKey}
                hub={hub}
                nav={nav}
                jumpTarget={deployJump}
                onBindEnvironment={() => setDeliveryModal({ kind: "environment" })}
                onDeployOther={bindingId => setPlanModal({ bindingId })}
              />
            ) : page === "incidents" ? (
              <ProjectIncidents
                key={scopeKey}
                hub={hub}
                nav={nav}
                project={snapshot.project}
                initialId={incidentJump?.incidentId ?? ""}
              />
            ) : page === "settings" ? (
              <ProjectSettingsPanel key={scopeKey} hub={hub} />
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
          </Suspense>
        </div>

        <footer className="ch-statusbar">
          <div className="ch-statusbar-group">
            {snapshot ? (
              <>
                <span className="ch-mono" title="当前项目实时事件流同步游标">游标 #{snapshot.cursor}</span>
                <span className="ch-statusbar-sep" />
                <span title="当前账户在此项目的权限修订版本">权限 r{snapshot.project.permission_revision}</span>
                <span className="ch-statusbar-sep" />
                <span title="最近一次同步项目快照的时间">同步 <TimeText value={snapshot.captured_at} /></span>
              </>
            ) : (
              <span>CloudHelm Desktop</span>
            )}
          </div>
          <div className="ch-statusbar-group">
            <ReceiptStatusPill receipt={hub.receipt} count={hub.receiptHistory.length} onClick={() => setReceiptOpen(v => !v)} />
            <span className="ch-mono">CloudHelm {version}</span>
          </div>
        </footer>
      </div>

      {creating && (
        <CreateTaskModal
          hub={hub}
          close={() => setCreating(false)}
          onCreated={createdId => {
            setTaskId(createdId);
            if (page === "tasks") setTaskFilter("all");
          }}
        />
      )}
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
          onPlanned={newPlanId => {
            if (page === "plans") setPlanId(newPlanId);
          }}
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
  </HubClock>;
}
