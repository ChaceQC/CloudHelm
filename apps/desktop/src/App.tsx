import { listen } from "@tauri-apps/api/event";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { version } from "../package.json";
import { CommandPalette } from "./components/CommandPalette";
import { CreateDeliveryModal, type DeliveryCreateKind } from "./components/CreateDeliveryModal";
import { CreatePlanModal } from "./components/CreatePlanModal";
import { CreateProjectModal } from "./components/CreateProjectModal";
import { DrawerHost } from "./components/DrawerHost";
import { GlobalBanners, type PreviewCloseoutFact } from "./components/GlobalBanners";
import { IconAlert, IconGitMerge, IconLink, IconTasks } from "./components/Icons";
import { TaskListPane, type TaskFilter } from "./components/ListPanes";
import { EmptyState, TimeText } from "./components/Primitives";
import { ReceiptCenter, ReceiptStatusPill, ReceiptToast } from "./components/ReceiptCenter";
import { SettingsCenter } from "./components/SettingsCenter";
import { ShellHeader } from "./components/ShellHeader";
import { Sidebar } from "./components/Sidebar";
import { ConnectionPanel } from "./ConnectionPanel";
import { CreateTaskModal } from "./CreateTaskModal";
import { InboxPanel } from "./InboxPanel";
import { HubClock } from "./lib/hubTime";
import type {
  AppNavigation, AppPage, DeployJumpTarget, DeployViewTab, DrawerRequest, IncidentJumpTarget,
  MergeQueueJumpTarget, SettingsTab, TaskDiffIntent, TaskTab, TasksViewTab, VerificationJumpTarget,
} from "./lib/navigation";
import { usePaginatedQuery } from "./lib/usePaginatedQuery";
import { UxModeProvider } from "./lib/uxMode";
import { syncWindowTheme } from "./lib/windowTheme";
import type { TaskPage, TaskSummaryItem } from "./types";
import { useHub } from "./useHub";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/components.css";
import "./styles/panels.css";
import "./styles/inbox-create.css";
import "./styles/task-agent.css";
import "./styles/merge-test.css";
import "./styles/deploy.css";
import "./styles/ops-settings.css";

const TaskPanel = lazy(() => import("./TaskPanel").then(m => ({ default: m.TaskPanel })));
const MergeQueuePanel = lazy(() => import("./MergeQueuePanel").then(m => ({ default: m.MergeQueuePanel })));
const DeployHubPanel = lazy(() => import("./DeployHubPanel").then(m => ({ default: m.DeployHubPanel })));
const ProjectIncidents = lazy(() => import("./components/ProjectIncidents").then(m => ({ default: m.ProjectIncidents })));

interface PreviewCleanup { label: string; removed: boolean }
type Theme = "light" | "dark";

function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem("cloudhelm-theme");
    if (saved === "light" || saved === "dark") return saved;
  } catch { /* ignore storage errors */ }
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

const NARROW_SIDEBAR_QUERY = "(max-width: 1120px)";

function initialCollapsed(): boolean {
  try {
    const saved = localStorage.getItem("cloudhelm-sidebar-collapsed");
    if (saved === "1") return true;
    if (saved === "0") return false;
  } catch { /* ignore storage errors */ }
  return window.matchMedia?.(NARROW_SIDEBAR_QUERY).matches ?? false;
}

const LOADING_FALLBACK = (
  <div className="ch-single-pane">
    <EmptyState title="正在加载页面…" />
  </div>
);

export default function App() {
  return (
    <UxModeProvider>
      <AppShell />
    </UxModeProvider>
  );
}

function AppShell() {
  const hub = useHub();
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(initialCollapsed);
  const [page, setPage] = useState<AppPage>("inbox");
  const [tasksTab, setTasksTab] = useState<TasksViewTab>("tasks");
  const [deployTab, setDeployTab] = useState<DeployViewTab>("environments");
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("general");
  const [activeDrawer, setActiveDrawer] = useState<DrawerRequest | null>(null);
  const [taskId, setTaskId] = useState("");
  const [taskTabIntent, setTaskTabIntent] = useState<{ tab: TaskTab; nonce: number } | null>(null);
  const [taskDiffIntent, setTaskDiffIntent] = useState<TaskDiffIntent | null>(null);
  const [verificationIntent, setVerificationIntent] = useState<VerificationJumpTarget | null>(null);
  const [mergeJump, setMergeJump] = useState<MergeQueueJumpTarget | null>(null);
  const [actionsJump, setActionsJump] = useState<{ id: string; nonce: number } | null>(null);
  const [deployJump, setDeployJump] = useState<DeployJumpTarget | null>(null);
  const [incidentJump, setIncidentJump] = useState<IncidentJumpTarget | null>(null);
  const [taskSearch, setTaskSearch] = useState("");
  const [debouncedTaskSearch, setDebouncedTaskSearch] = useState("");
  const [taskFilter, setTaskFilter] = useState<TaskFilter>("all");
  const [creating, setCreating] = useState(false);
  const [createProjectOpen, setCreateProjectOpen] = useState(false);
  const [deliveryModal, setDeliveryModal] = useState<{
    kind: DeliveryCreateKind;
    bindingId?: string;
    releaseId?: string;
    deliveryId?: string | null;
    target?: { targetId: string; installationId: string };
  } | null>(null);
  const [planModal, setPlanModal] = useState<{ bindingId?: string; releaseId?: string } | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [receiptOpen, setReceiptOpen] = useState(false);
  const [toastOpen, setToastOpen] = useState(false);
  const [previewCleanup, setPreviewCleanup] = useState(() => new Map<string, PreviewCloseoutFact>());
  const lastFeedbackSeq = useRef(0);
  const jumpNonce = useRef(0);
  const wasConnected = useRef(false);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedTaskSearch(taskSearch.trim()), 250);
    return () => clearTimeout(t);
  }, [taskSearch]);

  const openDrawer = useCallback((next: DrawerRequest | null) => {
    setActiveDrawer(next);
    if (next) setReceiptOpen(false);
  }, []);

  const handleReceiptOpenChange = useCallback((next: boolean) => {
    setReceiptOpen(next);
    if (next) setActiveDrawer(null);
  }, []);

  const overview = hub.overview;
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const inbox = hub.inbox;
  const scopeKey = overview
    ? JSON.stringify([hub.generation, overview.project.project_id, hub.scopeEpoch])
    : "";

  const taskParams = useMemo(
    () => ({
      ...(taskFilter !== "all" ? { state: taskFilter } : {}),
      ...(debouncedTaskSearch ? { search: debouncedTaskSearch.slice(0, 80) } : {}),
    }),
    [taskFilter, debouncedTaskSearch],
  );

  const tasksPage = usePaginatedQuery<TaskSummaryItem, TaskPage>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/tasks` : "",
    params: taskParams,
    limit: 20,
    enabled: Boolean(
      projectId
      && hub.availableActions.includes("resource.read")
      && ((page === "tasks" && tasksTab === "tasks") || paletteOpen),
    ),
    refreshKey: hub.domainRevs.tasks,
    getId: item => item.task_id,
    getVersion: item => item.version,
    deletedIds: hub.deletedIdsOf("task"),
  });

  const tasksTotal = overview?.counts.tasks_total ?? tasksPage.totalCount ?? tasksPage.items.length;
  const attentionTaskCount = (inbox?.task_attentions?.length ?? 0) + (inbox?.human_tests?.length ?? 0);
  const pendingPlanCount = overview?.counts.plans_pending_approval ?? 0;
  const deployBadgeCount = inbox
    ? (inbox.pending_approvals?.length ?? 0) + (inbox.config_needed?.length ?? 0)
    : (pendingPlanCount + (overview?.counts.config_todos_open ?? 0));
  const incidentCount = inbox?.incident_actions?.length ?? overview?.counts.incidents_open ?? 0;
  const inboxCount = inbox?.action_required_count
    ?? ((overview?.counts.incidents_open ?? 0) + pendingPlanCount + (overview?.counts.config_todos_open ?? 0) + (overview?.counts.human_tests_pending ?? 0));

  const deletedTasks = hub.deletedIdsOf("task");
  const effectiveTaskId = (taskId && !deletedTasks.has(taskId))
    ? taskId
    : tasksPage.items[0]?.task_id ?? "";

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    syncWindowTheme(theme);
    try { localStorage.setItem("cloudhelm-theme", theme); } catch { /* ignore */ }
  }, [theme]);

  useEffect(() => {
    const mq = window.matchMedia?.(NARROW_SIDEBAR_QUERY);
    if (!mq) return;
    const onChange = (event: MediaQueryListEvent) => {
      if (event.matches) setSidebarCollapsed(true);
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const toggleSidebarCollapsed = useCallback(() => {
    setSidebarCollapsed(prev => {
      const next = !prev;
      try { localStorage.setItem("cloudhelm-sidebar-collapsed", next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  }, []);

  useEffect(() => {
    if (!wasConnected.current && hub.identity) setPage("inbox");
    if (!hub.identity) setActiveDrawer(null);
    wasConnected.current = !!hub.identity;
  }, [hub.identity]);

  useEffect(() => {
    setTaskId(""); setCreating(false); setDeliveryModal(null); setPlanModal(null);
    setReceiptOpen(false); setToastOpen(false); setActiveDrawer(null);
    lastFeedbackSeq.current = 0;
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
    if (!hub.identity) {
      setCreating(false);
      setCreateProjectOpen(false);
      setDeliveryModal(null);
      setPlanModal(null);
    }
  }, [hub.identity]);

  useEffect(() => {
    if (hub.lastFeedback && hub.lastFeedback.seq !== lastFeedbackSeq.current) {
      lastFeedbackSeq.current = hub.lastFeedback.seq;
      setToastOpen(true);
    }
  }, [hub.lastFeedback]);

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

  const openConnection = useCallback(() => {
    setPage("settings");
    setSettingsTab("connection");
  }, []);

  const nav = useMemo<AppNavigation>(() => ({
    goPage: next => setPage(next),
    openSettings: tab => {
      setPage("settings");
      if (tab) setSettingsTab(tab);
    },
    openTasksTab: tab => {
      setPage("tasks");
      setTasksTab(tab);
    },
    openTask: (id, tab, options) => {
      setPage("tasks");
      setTasksTab("tasks");
      setTaskId(id);
      setTaskFilter("all");
      setTaskSearch("");
      const nonce = ++jumpNonce.current;
      setTaskTabIntent(tab ? { tab, nonce } : null);
      setTaskDiffIntent(options?.openDiff ? { taskId: id, nonce } : null);
    },
    openVerification: (id, reportId) => {
      const nonce = ++jumpNonce.current;
      setPage("tasks");
      setTasksTab("tasks");
      setTaskId(id);
      setTaskFilter("all");
      setTaskSearch("");
      setTaskTabIntent({ tab: "verification", nonce });
      if (reportId) setVerificationIntent({ taskId: id, reportId, nonce });
    },
    openMergeQueue: (entryId, targetTaskId) => {
      setPage("tasks");
      setTasksTab("merge_queue");
      setMergeJump({ entryId, taskId: targetTaskId, nonce: ++jumpNonce.current });
    },
    openActions: id => {
      setPage("settings");
      setSettingsTab("source");
      setActionsJump({ id: id ?? "", nonce: ++jumpNonce.current });
    },
    openDeploy: (bindingId, tab) => {
      setPage("deploy");
      const nextTab: DeployViewTab = tab ?? "environments";
      setDeployTab(nextTab);
      setDeployJump({ bindingId, tab: nextTab, nonce: ++jumpNonce.current });
    },
    openTargets: () => {
      setPage("deploy");
      setDeployTab("targets");
      setDeployJump({ tab: "targets", nonce: ++jumpNonce.current });
    },
    openIncident: id => {
      setPage("incidents");
      setIncidentJump({ incidentId: id, nonce: ++jumpNonce.current });
    },
    openPlan: id => {
      openDrawer({ kind: "plan", planId: id });
    },
    openRelease: id => {
      openDrawer({ kind: "release", releaseId: id });
    },
    openDelivery: id => {
      openDrawer({ kind: "delivery", deliveryId: id });
    },
    openObject: id => {
      const matchedEnv = hub.environments.find(e => e.binding_id === id);
      if (matchedEnv) {
        setPage("deploy");
        setDeployTab("environments");
        setDeployJump({ bindingId: id, tab: "environments", nonce: ++jumpNonce.current });
        return;
      }
      if (id.startsWith("plan-")) { openDrawer({ kind: "plan", planId: id }); return; }
      if (id.startsWith("del-") || id.startsWith("delivery-")) { openDrawer({ kind: "delivery", deliveryId: id }); return; }
      if (id.startsWith("rel-") || id.startsWith("release-")) { openDrawer({ kind: "release", releaseId: id }); return; }
      openDrawer({ kind: "object", objectId: id });
    },
    openOperation: target => {
      openDrawer({ kind: "operation", target });
    },
    openDrawer,
    openConfigureEnvironment: (bindingId, releaseId, deliveryId) => {
      setDeliveryModal({
        kind: "configuration",
        bindingId,
        releaseId,
        deliveryId: deliveryId ?? null,
      });
    },
  }), [openDrawer, hub.environments]);

  const toggleTheme = useCallback(() => setTheme(t => (t === "dark" ? "light" : "dark")), []);
  const effectivePage: AppPage = !hub.identity ? "settings" : page;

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
        onSelectPage={next => {
          if (next === "settings" && !overview) {
            setSettingsTab(prev => (prev === "models" || prev === "connection" ? prev : "connection"));
          }
          setPage(next);
        }}
        onOpenConnection={openConnection}
        onToggleCollapse={toggleSidebarCollapsed}
      />

      <div className="ch-main-column">
        <ShellHeader
          hub={hub}
          theme={theme}
          onToggleTheme={toggleTheme}
          onOpenPalette={() => setPaletteOpen(true)}
          onOpenConnection={openConnection}
          onCreateProject={() => setCreateProjectOpen(true)}
        />

        <GlobalBanners
          hub={hub}
          previewCleanup={previewCleanup}
          onDismissPreview={label => setPreviewCleanup(prev => { const next = new Map(prev); next.delete(label); return next; })}
          onOpenConnection={openConnection}
        />

        <div className="ch-body">
          <Suspense fallback={LOADING_FALLBACK}>
            {!hub.identity ? (
              <ConnectionPanel hub={hub} onConnectedOpenTasks={() => setPage("inbox")} />
            ) : effectivePage === "settings" ? (
              <SettingsCenter
                hub={hub}
                scopeKey={scopeKey}
                tab={settingsTab}
                onSelectTab={setSettingsTab}
                actionsJump={actionsJump}
                nav={nav}
                onCreateProject={() => setCreateProjectOpen(true)}
                onOpenInbox={() => setPage("inbox")}
                onOpenPermissions={() => openDrawer({ kind: "permissions" })}
              />
            ) : hub.projectAccessDenied ? (
              <EmptyState
                icon={<IconAlert size={20} />}
                title={hub.projectAccessError || "当前账号无权查看该项目"}
                description="你的 Hub 登录会话仍然有效，可以在顶部项目选择器切换到其他有权限的项目，或联系项目管理员确认权限后重试。"
                action={
                  <div className="ch-btn-group">
                    <button
                      type="button"
                      className="ch-btn ch-btn-primary"
                      onClick={() => { void hub.refresh(hub.selectedProjectId || undefined, undefined, { forceResubscribe: true }); }}
                    >
                      重新检查权限
                    </button>
                    <button type="button" className="ch-btn" onClick={() => { void hub.reloadProjects(); }}>
                      刷新项目列表
                    </button>
                  </div>
                }
              />
            ) : !overview ? (
              <EmptyState
                icon={<IconLink size={20} />}
                title="选择或新建项目即可开始"
                description="已连接 Hub。选择已有项目或新建一个项目，就能开始提需求、做开发和部署上线。"
                action={
                  <div className="ch-btn-group">
                    <button
                      type="button"
                      className="ch-btn ch-btn-primary"
                      disabled={!hub.connectedLive}
                      onClick={() => setCreateProjectOpen(true)}
                    >
                      新建项目
                    </button>
                    <button type="button" className="ch-btn" onClick={() => nav.openSettings("models")}>
                      模型配置
                    </button>
                    <button type="button" className="ch-btn" onClick={openConnection}>
                      连接与账号
                    </button>
                  </div>
                }
              />
            ) : effectivePage === "inbox" ? (
              <InboxPanel key={scopeKey} hub={hub} nav={nav} onCreateTask={() => setCreating(true)} />
            ) : effectivePage === "tasks" ? (
              <div className="ch-subpage-shell">
                <div className="ch-subpage-bar" role="tablist" aria-label="任务视图切换">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tasksTab === "tasks"}
                    className={`ch-subpage-tab ${tasksTab === "tasks" ? "active" : ""}`}
                    onClick={() => setTasksTab("tasks")}
                  >
                    <IconTasks size={13} />
                    <span>需求任务</span>
                    <span className="ch-subpage-count">{tasksTotal}</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tasksTab === "merge_queue"}
                    className={`ch-subpage-tab ${tasksTab === "merge_queue" ? "active" : ""}`}
                    onClick={() => setTasksTab("merge_queue")}
                  >
                    <IconGitMerge size={13} />
                    <span>合并队列</span>
                  </button>
                </div>

                {tasksTab === "tasks" ? (
                  <div className="ch-split">
                    <TaskListPane
                      hub={hub}
                      allCount={tasksTotal}
                      totalCount={tasksPage.totalCount}
                      tasks={tasksPage.items}
                      selectedId={effectiveTaskId}
                      search={taskSearch}
                      filter={taskFilter}
                      loading={tasksPage.loading}
                      refreshing={tasksPage.refreshing}
                      loadingMore={tasksPage.loadingMore}
                      hasMore={Boolean(tasksPage.nextCursor)}
                      error={tasksPage.error}
                      onSearch={setTaskSearch}
                      onFilter={setTaskFilter}
                      onSelect={setTaskId}
                      onCreate={() => setCreating(true)}
                      onLoadMore={() => { void tasksPage.loadMore(); }}
                      onRefresh={tasksPage.refresh}
                    />
                    <TaskPanel
                      key={JSON.stringify([scopeKey, effectiveTaskId])}
                      hub={hub}
                      taskId={effectiveTaskId || undefined}
                      tabIntent={taskTabIntent}
                      diffIntent={taskDiffIntent}
                      verificationIntent={verificationIntent}
                      nav={nav}
                      onTaskDeleted={deletedId => {
                        tasksPage.removeItem(deletedId);
                        if (taskId === deletedId) setTaskId("");
                      }}
                    />
                  </div>
                ) : (
                  <MergeQueuePanel key={scopeKey} hub={hub} jumpTarget={mergeJump} nav={nav} />
                )}
              </div>
            ) : effectivePage === "deploy" ? (
              <DeployHubPanel
                key={scopeKey}
                hub={hub}
                nav={nav}
                tab={deployTab}
                onTabChange={setDeployTab}
                jumpTarget={deployJump}
                onBindEnvironment={target => setDeliveryModal({
                  kind: "environment",
                  target: target ? { targetId: target.target_id, installationId: target.installation_id } : undefined,
                })}
                onDeployOther={(bindingId, releaseId) => setPlanModal({ bindingId, releaseId })}
                onConfigureEnvironment={(bindingId, releaseId) => setDeliveryModal({
                  kind: "configuration",
                  bindingId,
                  releaseId,
                })}
                onCreateRelease={() => setDeliveryModal({ kind: "release" })}
              />
            ) : (
              <ProjectIncidents
                key={scopeKey}
                hub={hub}
                nav={nav}
                project={overview.project}
                initialId={incidentJump?.incidentId ?? ""}
              />
            )}
          </Suspense>
        </div>

        <footer className="ch-statusbar">
          <div className="ch-statusbar-group">
            {overview ? (
              <button
                type="button"
                className="ch-statusbar-btn"
                title="点击查看实时同步事件"
                onClick={() => openDrawer({ kind: "events" })}
              >
                <span
                  className={`ch-statusbar-dot ${
                    hub.connection === "live"
                      ? "live"
                      : hub.connection === "offline" || hub.connection === "revoked" || hub.connection === "forbidden"
                        ? "danger"
                        : "warn"
                  }`}
                  aria-hidden="true"
                />
                <span>
                  {hub.connection === "live"
                    ? "实时同步"
                    : hub.connection === "syncing"
                      ? "正在同步…"
                      : hub.connection === "offline"
                        ? "离线只读"
                        : hub.connection === "forbidden"
                          ? "无权访问项目"
                          : "同步异常"}
                </span>
                <span aria-hidden="true">·</span>
                <TimeText value={overview.captured_at} relativeOnly />
              </button>
            ) : (
              <span>CloudHelm Desktop</span>
            )}
          </div>
          <div className="ch-statusbar-group">
            <ReceiptStatusPill
              receipt={hub.receipt}
              count={hub.receiptHistory.length}
              pendingCount={hub.pending.length}
              onClick={() => handleReceiptOpenChange(!receiptOpen)}
            />
            <span className="ch-mono">v{version}</span>
          </div>
        </footer>
      </div>

      {creating && (
        <CreateTaskModal
          hub={hub}
          nav={nav}
          close={() => setCreating(false)}
          onCreated={createdId => {
            tasksPage.refresh();
            nav.openTask(createdId, "overview");
          }}
        />
      )}
      {createProjectOpen && <CreateProjectModal hub={hub} close={() => setCreateProjectOpen(false)} />}
      {deliveryModal && (
        <CreateDeliveryModal
          hub={hub}
          initialKind={deliveryModal.kind}
          initialBindingId={deliveryModal.bindingId}
          initialReleaseId={deliveryModal.releaseId}
          initialDeliveryId={deliveryModal.deliveryId}
          initialTarget={deliveryModal.target}
          close={() => setDeliveryModal(null)}
        />
      )}
      {planModal && (
        <CreatePlanModal
          hub={hub}
          initialBindingId={planModal.bindingId}
          initialReleaseId={planModal.releaseId}
          onPlanned={newPlanId => { nav.openPlan(newPlanId); }}
          close={() => setPlanModal(null)}
        />
      )}
      <ReceiptToast
        key={hub.lastFeedback?.seq ?? 0}
        feedback={hub.lastFeedback}
        open={toastOpen && !receiptOpen}
        onDismiss={() => setToastOpen(false)}
        onOpenDrawer={() => handleReceiptOpenChange(true)}
        nav={nav}
      />
      <ReceiptCenter
        activeReceipt={hub.receipt}
        history={hub.receiptHistory}
        open={receiptOpen}
        onOpenChange={handleReceiptOpenChange}
        onRefreshOperations={hub.refreshReceiptOperations}
        nav={nav}
      />
      <DrawerHost
        drawer={activeDrawer}
        hub={hub}
        nav={nav}
        onClose={() => openDrawer(null)}
      />
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        tasks={tasksPage.items}
        environments={hub.environments}
        selectedTaskId={effectiveTaskId}
        hasProject={!!overview}
        canCreateTask={hub.can("task.command")}
        canCreateProject={hub.connectedLive}
        onCreateTask={() => setCreating(true)}
        onCreateProject={() => setCreateProjectOpen(true)}
        onRefresh={() => { void hub.refresh(undefined, undefined, { manual: true }); void hub.refreshStackHealth(); }}
        nav={nav}
      />
    </div>
  </HubClock>;
}
