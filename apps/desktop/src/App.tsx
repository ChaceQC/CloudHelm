import { listen } from "@tauri-apps/api/event";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { version } from "../package.json";
import { CommandPalette } from "./components/CommandPalette";
import { CreateDeliveryModal, type DeliveryCreateKind } from "./components/CreateDeliveryModal";
import { CreatePlanModal } from "./components/CreatePlanModal";
import { CreateProjectModal } from "./components/CreateProjectModal";
import { DrawerHost } from "./components/DrawerHost";
import { GlobalBanners, type PreviewCloseoutFact } from "./components/GlobalBanners";
import { IconAlert, IconCornerDownLeft, IconGitMerge, IconLink } from "./components/Icons";
import { EmptyState, TimeText } from "./components/Primitives";
import { ReceiptCenter, ReceiptStatusPill, ReceiptToast } from "./components/ReceiptCenter";
import { SettingsCenter } from "./components/SettingsCenter";
import { ShellHeader } from "./components/ShellHeader";
import { ConversationalWorkspace, TaskThreadSidebar } from "./components/workspace";
import { ConnectionPanel } from "./ConnectionPanel";
import { CreateTaskModal } from "./CreateTaskModal";
import { InboxPanel } from "./InboxPanel";
import { isSavedSessionExpiredError } from "./lib/accountVisuals";
import { HubClock } from "./lib/hubTime";
import type {
  AppNavigation,
  AppPage,
  DeployJumpTarget,
  DeployViewTab,
  DrawerRequest,
  FilesJumpTarget,
  IncidentJumpTarget,
  MergeQueueJumpTarget,
  SettingsTab,
  TaskDiffIntent,
  TaskTab,
  TasksViewTab,
  VerificationJumpTarget,
} from "./lib/navigation";
import { isClosedTask } from "./lib/status";
import { usePaginatedQuery } from "./lib/usePaginatedQuery";
import { UxModeProvider } from "./lib/uxMode";
import {
  DARK_MEDIA_QUERY,
  readThemePreference,
  resolveTheme,
  saveThemePreference,
  syncWindowTheme,
  type ThemePreference,
} from "./lib/windowTheme";
import type { SavedAccount, TaskPage, TaskSummaryItem } from "./types";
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

const MergeQueuePanel = lazy(() => import("./MergeQueuePanel").then(m => ({ default: m.MergeQueuePanel })));
const DeployHubPanel = lazy(() => import("./DeployHubPanel").then(m => ({ default: m.DeployHubPanel })));
const ProjectIncidents = lazy(() => import("./components/ProjectIncidents").then(m => ({ default: m.ProjectIncidents })));
const ProjectFilesPage = lazy(() => import("./components/files/ProjectFilesPage").then(m => ({ default: m.ProjectFilesPage })));

interface PreviewCleanup { label: string; removed: boolean }

const SIDEBAR_COLLAPSED_KEY = "cloudhelm-sidebar-collapsed";
const INSPECTOR_COLLAPSED_KEY = "cloudhelm-inspector-collapsed";
const INSPECTOR_BREAKPOINT = 1360;
const SIDEBAR_BREAKPOINT = 1120;

function readBoolPref(key: string, fallback: boolean): boolean {
  try {
    const saved = localStorage.getItem(key);
    if (saved === "1") return true;
    if (saved === "0") return false;
  } catch { /* ignore storage errors */ }
  return fallback;
}

function saveBoolPref(key: string, value: boolean): void {
  try {
    localStorage.setItem(key, value ? "1" : "0");
  } catch { /* ignore storage errors */ }
}

function nextThemePreference(current: ThemePreference): ThemePreference {
  if (current === "system") return "light";
  if (current === "light") return "dark";
  return "system";
}

function parseTimestampMs(iso: string | null | undefined): number {
  if (!iso) return 0;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : 0;
}

function comparePinnedPriority(a: TaskSummaryItem, b: TaskSummaryItem): number {
  const pinnedDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
  if (pinnedDiff !== 0) return pinnedDiff;
  if (a.pinned && b.pinned) {
    const pinTimeDiff = parseTimestampMs(b.pinned_at) - parseTimestampMs(a.pinned_at);
    if (pinTimeDiff !== 0) return pinTimeDiff;
  }
  return 0;
}

function compareClosedTasksPinnedFirst(a: TaskSummaryItem, b: TaskSummaryItem): number {
  const pinOrder = comparePinnedPriority(a, b);
  if (pinOrder !== 0) return pinOrder;
  return parseTimestampMs(b.updated_at || b.created_at) - parseTimestampMs(a.updated_at || a.created_at);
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
  const shellRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const [themePref, setThemePref] = useState<ThemePreference>(readThemePreference);
  const [viewportWidth, setViewportWidth] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth : 1440,
  );
  const [userSidebarCollapsed, setUserSidebarCollapsed] = useState(() =>
    readBoolPref(SIDEBAR_COLLAPSED_KEY, false),
  );
  const [userInspectorCollapsed, setUserInspectorCollapsed] = useState(() =>
    readBoolPref(INSPECTOR_COLLAPSED_KEY, false),
  );
  const [overlaySidebarOpen, setOverlaySidebarOpen] = useState(false);
  const [overlayInspectorOpen, setOverlayInspectorOpen] = useState(false);

  const [page, setPage] = useState<AppPage>("tasks");
  const [tasksTab, setTasksTab] = useState<TasksViewTab>("tasks");
  const [deployTab, setDeployTab] = useState<DeployViewTab>("environments");
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("general");
  const [activeDrawer, setActiveDrawer] = useState<DrawerRequest | null>(null);

  const [taskId, setTaskId] = useState("");
  const [creatingMode, setCreatingMode] = useState(false);
  const [createFocusSignal, setCreateFocusSignal] = useState(0);
  const [rawDeclarationOpen, setRawDeclarationOpen] = useState(false);
  const [taskTabIntent, setTaskTabIntent] = useState<{ tab: TaskTab; nonce: number } | null>(null);
  const [taskDiffIntent, setTaskDiffIntent] = useState<TaskDiffIntent | null>(null);
  const [verificationIntent, setVerificationIntent] = useState<VerificationJumpTarget | null>(null);
  const [mergeJump, setMergeJump] = useState<MergeQueueJumpTarget | null>(null);
  const [actionsJump, setActionsJump] = useState<{ id: string; nonce: number } | null>(null);
  const [deployJump, setDeployJump] = useState<DeployJumpTarget | null>(null);
  const [incidentJump, setIncidentJump] = useState<IncidentJumpTarget | null>(null);
  const [filesJump, setFilesJump] = useState<FilesJumpTarget | null>(null);

  const [taskSearch, setTaskSearch] = useState("");
  const [debouncedTaskSearch, setDebouncedTaskSearch] = useState("");
  const [closedExpanded, setClosedExpanded] = useState(false);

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
  const [reloginAccount, setReloginAccount] = useState<SavedAccount | null>(null);
  const [previewCleanup, setPreviewCleanup] = useState(() => new Map<string, PreviewCloseoutFact>());
  const lastFeedbackSeq = useRef(0);
  const jumpNonce = useRef(0);
  const wasConnected = useRef(false);

  // 搜索防抖（250ms）
  useEffect(() => {
    const t = setTimeout(() => setDebouncedTaskSearch(taskSearch.trim()), 250);
    return () => clearTimeout(t);
  }, [taskSearch]);

  // 三态主题同步与系统主题实时监听
  useEffect(() => {
    saveThemePreference(themePref);
    syncWindowTheme(resolveTheme(themePref));
    if (themePref !== "system" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(DARK_MEDIA_QUERY);
    const onChange = () => syncWindowTheme(resolveTheme("system"));
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [themePref]);

  // 窗口宽度监听（ResizeObserver + window resize）落地 1360 / 1120 / 1024 断点
  useEffect(() => {
    const updateWidth = (next: number) => {
      if (Number.isFinite(next) && next > 0) setViewportWidth(Math.round(next));
    };
    const el = shellRef.current;
    let ro: ResizeObserver | null = null;
    if (el && typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(entries => {
        const width = entries[0]?.contentRect.width;
        if (width) updateWidth(width);
      });
      ro.observe(el);
    }
    const onResize = () => updateWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", onResize);
    };
  }, []);

  const isNarrowSidebar = viewportWidth < SIDEBAR_BREAKPOINT;
  const isNarrowInspector = viewportWidth < INSPECTOR_BREAKPOINT;

  // 拉宽跨越断点时关闭临时浮层，恢复用户自己的折叠偏好，绝不覆盖用户主动折叠
  useEffect(() => {
    if (!isNarrowSidebar) setOverlaySidebarOpen(false);
  }, [isNarrowSidebar]);

  useEffect(() => {
    if (!isNarrowInspector) setOverlayInspectorOpen(false);
  }, [isNarrowInspector]);

  const effectiveSidebarCollapsed = isNarrowSidebar ? !overlaySidebarOpen : userSidebarCollapsed;
  const sidebarIsOverlay = isNarrowSidebar && overlaySidebarOpen;
  const effectiveInspectorCollapsed = isNarrowInspector ? !overlayInspectorOpen : userInspectorCollapsed;
  const inspectorIsOverlay = isNarrowInspector && overlayInspectorOpen;

  const toggleSidebar = useCallback(() => {
    if (isNarrowSidebar) {
      setOverlaySidebarOpen(prev => {
        const next = !prev;
        if (next) setOverlayInspectorOpen(false);
        return next;
      });
      return;
    }
    setUserSidebarCollapsed(prev => {
      const next = !prev;
      saveBoolPref(SIDEBAR_COLLAPSED_KEY, next);
      return next;
    });
  }, [isNarrowSidebar]);

  const toggleInspector = useCallback(() => {
    if (isNarrowInspector) {
      setOverlayInspectorOpen(prev => {
        const next = !prev;
        if (next) setOverlaySidebarOpen(false);
        return next;
      });
      return;
    }
    setUserInspectorCollapsed(prev => {
      const next = !prev;
      saveBoolPref(INSPECTOR_COLLAPSED_KEY, next);
      return next;
    });
  }, [isNarrowInspector]);

  const hideInspector = useCallback(() => {
    if (isNarrowInspector) {
      setOverlayInspectorOpen(false);
      return;
    }
    setUserInspectorCollapsed(true);
  }, [isNarrowInspector]);

  const expandSidebarAndFocusSearch = useCallback(() => {
    if (isNarrowSidebar) {
      setOverlayInspectorOpen(false);
      setOverlaySidebarOpen(true);
    } else if (userSidebarCollapsed) {
      setUserSidebarCollapsed(false);
      saveBoolPref(SIDEBAR_COLLAPSED_KEY, false);
    }
    requestAnimationFrame(() => {
      searchInputRef.current?.focus();
      searchInputRef.current?.select();
    });
  }, [isNarrowSidebar, userSidebarCollapsed]);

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

  const canReadTasks = Boolean(projectId && hub.availableActions.includes("resource.read"));
  const tasksPath = projectId ? `/api/projects/${encodeURIComponent(projectId)}/tasks` : "";
  const isSearching = debouncedTaskSearch.length > 0;
  const deletedTasks = hub.deletedIdsOf("task");

  const activeParams = useMemo(() => ({ state: "active" }), []);
  const completedParams = useMemo(() => ({ state: "completed" }), []);
  const cancelledParams = useMemo(() => ({ state: "cancelled" }), []);
  const searchParams = useMemo(
    () => (debouncedTaskSearch ? { search: debouncedTaskSearch.slice(0, 80) } : {}),
    [debouncedTaskSearch],
  );

  // 进行中 / 待输入任务（state=active 返回全部非 completed/cancelled）
  const activeTasksPage = usePaginatedQuery<TaskSummaryItem, TaskPage>({
    hub,
    path: tasksPath,
    params: activeParams,
    limit: 30,
    enabled: canReadTasks && !isSearching,
    refreshKey: hub.domainRevs.tasks,
    getId: item => item.task_id,
    getVersion: item => item.version,
    deletedIds: deletedTasks,
  });

  // 已完成代码合入的任务始终拉取首屏：其中仍在准备发布或发布验证失败的保留在「进行中」，全流程 done 的归入「已收尾」
  const completedRefreshKey = hub.domainRevs.tasks + hub.domainRevs.releases + hub.domainRevs.deliveries;
  const completedTasksPage = usePaginatedQuery<TaskSummaryItem, TaskPage>({
    hub,
    path: tasksPath,
    params: completedParams,
    limit: 20,
    enabled: canReadTasks && !isSearching,
    refreshKey: completedRefreshKey,
    getId: item => item.task_id,
    getVersion: item => item.version,
    deletedIds: deletedTasks,
  });

  // 已取消任务在展开「已收尾」后按需加载
  const cancelledTasksPage = usePaginatedQuery<TaskSummaryItem, TaskPage>({
    hub,
    path: tasksPath,
    params: cancelledParams,
    limit: 20,
    enabled: canReadTasks && !isSearching && closedExpanded,
    refreshKey: hub.domainRevs.tasks,
    getId: item => item.task_id,
    getVersion: item => item.version,
    deletedIds: deletedTasks,
  });

  // 搜索有值时拉取全量匹配结果再按活跃/已收尾分组展示
  const searchTasksPage = usePaginatedQuery<TaskSummaryItem, TaskPage>({
    hub,
    path: tasksPath,
    params: searchParams,
    limit: 40,
    enabled: canReadTasks && isSearching,
    refreshKey: completedRefreshKey,
    getId: item => item.task_id,
    getVersion: item => item.version,
    deletedIds: deletedTasks,
  });

  // 已合入但发布验证仍在运行或失败待处理的任务，全流程尚未结束，留在「进行中」
  const unfinishedCompletedTasks = useMemo(
    () => completedTasksPage.items.filter(item => !isClosedTask(item)),
    [completedTasksPage.items],
  );

  const mergedClosedTasks = useMemo(() => {
    const map = new Map<string, TaskSummaryItem>();
    for (const item of completedTasksPage.items) {
      if (isClosedTask(item)) map.set(item.task_id, item);
    }
    for (const item of cancelledTasksPage.items) map.set(item.task_id, item);
    return [...map.values()].sort(compareClosedTasksPinnedFirst);
  }, [completedTasksPage.items, cancelledTasksPage.items]);

  const displayedActiveTasks = useMemo(() => {
    if (isSearching) {
      return searchTasksPage.items
        .filter(item => !isClosedTask(item))
        .sort(comparePinnedPriority);
    }
    const map = new Map<string, TaskSummaryItem>();
    for (const item of activeTasksPage.items) map.set(item.task_id, item);
    for (const item of unfinishedCompletedTasks) {
      if (!map.has(item.task_id)) map.set(item.task_id, item);
    }
    return [...map.values()].sort(compareClosedTasksPinnedFirst);
  }, [isSearching, searchTasksPage.items, activeTasksPage.items, unfinishedCompletedTasks]);

  const displayedClosedTasks = useMemo(() => {
    if (!isSearching) return mergedClosedTasks;
    return searchTasksPage.items
      .filter(item => isClosedTask(item))
      .sort(comparePinnedPriority);
  }, [isSearching, searchTasksPage.items, mergedClosedTasks]);

  const closedTotalCount = useMemo(() => {
    if (isSearching) return displayedClosedTasks.length;
    const promoted = unfinishedCompletedTasks.length;
    if (closedExpanded && completedTasksPage.totalCount !== null && cancelledTasksPage.totalCount !== null) {
      return Math.max(0, completedTasksPage.totalCount + cancelledTasksPage.totalCount - promoted);
    }
    if (overview?.counts.tasks_total != null && activeTasksPage.totalCount != null) {
      return Math.max(0, overview.counts.tasks_total - activeTasksPage.totalCount - promoted);
    }
    return mergedClosedTasks.length;
  }, [
    isSearching,
    displayedClosedTasks.length,
    unfinishedCompletedTasks.length,
    closedExpanded,
    completedTasksPage.totalCount,
    cancelledTasksPage.totalCount,
    overview?.counts.tasks_total,
    activeTasksPage.totalCount,
    mergedClosedTasks.length,
  ]);

  const allLoadedTasks = useMemo(() => {
    const map = new Map<string, TaskSummaryItem>();
    for (const item of displayedActiveTasks) map.set(item.task_id, item);
    for (const item of displayedClosedTasks) {
      if (!map.has(item.task_id)) map.set(item.task_id, item);
    }
    return [...map.values()];
  }, [displayedActiveTasks, displayedClosedTasks]);

  const pendingPlanCount = overview?.counts.plans_pending_approval ?? 0;
  const deployBadgeCount = inbox
    ? (inbox.pending_approvals?.length ?? 0) + (inbox.config_needed?.length ?? 0)
    : (pendingPlanCount + (overview?.counts.config_todos_open ?? 0));
  const incidentCount = inbox?.incident_actions?.length ?? overview?.counts.incidents_open ?? 0;
  const inboxCount = inbox?.action_required_count
    ?? ((overview?.counts.incidents_open ?? 0) + pendingPlanCount + (overview?.counts.config_todos_open ?? 0) + (overview?.counts.human_tests_pending ?? 0));

  const effectiveTaskId = creatingMode
    ? ""
    : (taskId && !deletedTasks.has(taskId))
      ? taskId
      : activeTasksPage.items[0]?.task_id ?? "";

  const selectedSummaryItem = useMemo(
    () => (effectiveTaskId ? allLoadedTasks.find(item => item.task_id === effectiveTaskId) ?? null : null),
    [effectiveTaskId, allLoadedTasks],
  );

  const refreshTaskLists = useCallback(() => {
    activeTasksPage.refresh();
    if (closedExpanded) {
      completedTasksPage.refresh();
      cancelledTasksPage.refresh();
    }
    if (isSearching) searchTasksPage.refresh();
  }, [activeTasksPage.refresh, closedExpanded, completedTasksPage.refresh, cancelledTasksPage.refresh, isSearching, searchTasksPage.refresh]);

  const loadMoreClosed = useCallback(() => {
    if (completedTasksPage.nextCursor) void completedTasksPage.loadMore();
    if (cancelledTasksPage.nextCursor) void cancelledTasksPage.loadMore();
  }, [completedTasksPage.nextCursor, completedTasksPage.loadMore, cancelledTasksPage.nextCursor, cancelledTasksPage.loadMore]);

  const enterCreateMode = useCallback(() => {
    setPage("tasks");
    setTasksTab("tasks");
    setCreatingMode(true);
    setCreateFocusSignal(n => n + 1);
  }, []);

  const selectTask = useCallback((id: string) => {
    setCreatingMode(false);
    setTaskId(id);
    setPage("tasks");
    setTasksTab("tasks");
  }, []);

  useEffect(() => {
    if (!wasConnected.current && hub.identity) setPage("tasks");
    if (!hub.identity) setActiveDrawer(null);
    wasConnected.current = Boolean(hub.identity);
  }, [hub.identity]);

  useEffect(() => {
    setTaskId("");
    setCreatingMode(false);
    setRawDeclarationOpen(false);
    setClosedExpanded(false);
    setTaskSearch("");
    setDebouncedTaskSearch("");
    setDeliveryModal(null);
    setPlanModal(null);
    setReceiptOpen(false);
    setToastOpen(false);
    setActiveDrawer(null);
    lastFeedbackSeq.current = 0;
    setActionsJump(null);
    setDeployJump(null);
    setTaskDiffIntent(null);
    setIncidentJump(null);
    setFilesJump(null);
  }, [scopeKey]);

  useEffect(() => {
    if (page !== "deploy") setDeployJump(null);
    if (page !== "files") setFilesJump(null);
    if (page !== "tasks" || taskDiffIntent?.taskId !== taskId) setTaskDiffIntent(null);
  }, [page, taskId, taskDiffIntent]);

  useEffect(() => {
    if (!hub.identity) {
      setCreatingMode(false);
      setRawDeclarationOpen(false);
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

  const effectivePage: AppPage = !hub.identity ? "settings" : page;
  const inspectorAvailable = Boolean(
    hub.identity
    && overview
    && effectivePage === "tasks"
    && tasksTab === "tasks"
    && !creatingMode
    && Boolean(effectiveTaskId),
  );

  // 全局快捷键：Ctrl+K / Ctrl+N / Ctrl+B / Ctrl+Alt+I / Ctrl+/
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      const mod = e.ctrlKey || e.metaKey;
      if (!mod) return;
      const key = e.key.toLowerCase();

      if (key === "k" && !e.altKey && !e.shiftKey) {
        e.preventDefault();
        setPaletteOpen(v => !v);
        return;
      }

      if (!hub.identity) return;

      if (key === "b" && !e.altKey && !e.shiftKey) {
        e.preventDefault();
        toggleSidebar();
        return;
      }

      if (key === "i" && e.altKey && !e.shiftKey) {
        if (inspectorAvailable) {
          e.preventDefault();
          toggleInspector();
        }
        return;
      }

      if (e.key === "/" && !e.altKey && !e.shiftKey) {
        if (overview) {
          e.preventDefault();
          expandSidebarAndFocusSearch();
        }
        return;
      }

      if (key === "n" && !e.altKey && !e.shiftKey) {
        const hasOverlay = paletteOpen
          || Boolean(activeDrawer)
          || receiptOpen
          || rawDeclarationOpen
          || createProjectOpen
          || Boolean(deliveryModal)
          || Boolean(planModal)
          || Boolean(document.querySelector('[aria-modal="true"]'));
        if (!hasOverlay && overview && hub.can("task.command")) {
          e.preventDefault();
          enterCreateMode();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    hub,
    overview,
    inspectorAvailable,
    paletteOpen,
    activeDrawer,
    receiptOpen,
    rawDeclarationOpen,
    createProjectOpen,
    deliveryModal,
    planModal,
    toggleSidebar,
    toggleInspector,
    expandSidebarAndFocusSearch,
    enterCreateMode,
  ]);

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

  const handleQuickSwitchAccount = useCallback(async (account: SavedAccount) => {
    if (!account.has_saved_session) {
      setReloginAccount(account);
      await hub.switchToLoginPicker();
      return;
    }
    const res = await hub.loginSavedAccount(account.account_id);
    if (!res.ok && res.error && isSavedSessionExpiredError(res.error)) {
      setReloginAccount(account);
    }
  }, [hub]);

  const nav = useMemo<AppNavigation>(() => ({
    goPage: next => setPage(next),
    openFiles: target => {
      setPage("files");
      setFilesJump(target ? { ...target, nonce: ++jumpNonce.current } : null);
    },
    openSettings: tab => {
      setPage("settings");
      if (tab) setSettingsTab(tab);
    },
    openTasksTab: tab => {
      setPage("tasks");
      setTasksTab(tab);
      if (tab === "tasks") setCreatingMode(false);
    },
    openTask: (id, tab, options) => {
      setPage("tasks");
      setTasksTab("tasks");
      setCreatingMode(false);
      setTaskId(id);
      const nonce = ++jumpNonce.current;
      setTaskTabIntent(tab ? { tab, nonce } : null);
      setTaskDiffIntent(options?.openDiff ? { taskId: id, nonce } : null);
    },
    openVerification: (id, reportId) => {
      const nonce = ++jumpNonce.current;
      setPage("tasks");
      setTasksTab("tasks");
      setCreatingMode(false);
      setTaskId(id);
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

  const cycleTheme = useCallback(() => {
    setThemePref(prev => nextThemePreference(prev));
  }, []);

  const handleTaskUpdated = useCallback((updated: TaskSummaryItem) => {
    if (activeTasksPage.items.some(item => item.task_id === updated.task_id)) {
      activeTasksPage.patchItem(updated);
    }
    if (completedTasksPage.items.some(item => item.task_id === updated.task_id)) {
      completedTasksPage.patchItem(updated);
    }
    if (cancelledTasksPage.items.some(item => item.task_id === updated.task_id)) {
      cancelledTasksPage.patchItem(updated);
    }
    if (searchTasksPage.items.some(item => item.task_id === updated.task_id)) {
      searchTasksPage.patchItem(updated);
    }
  }, [
    activeTasksPage.items,
    activeTasksPage.patchItem,
    completedTasksPage.items,
    completedTasksPage.patchItem,
    cancelledTasksPage.items,
    cancelledTasksPage.patchItem,
    searchTasksPage.items,
    searchTasksPage.patchItem,
  ]);

  const handleTaskDeleted = useCallback((deletedId: string) => {
    activeTasksPage.removeItem(deletedId);
    completedTasksPage.removeItem(deletedId);
    cancelledTasksPage.removeItem(deletedId);
    searchTasksPage.removeItem(deletedId);
    if (taskId === deletedId) setTaskId("");
  }, [activeTasksPage.removeItem, completedTasksPage.removeItem, cancelledTasksPage.removeItem, searchTasksPage.removeItem, taskId]);

  const isLoggedIn = Boolean(hub.identity);

  return (
    <HubClock value={hub.now}>
      <div ref={shellRef} className="ch-shell">
        {isLoggedIn && (
          <TaskThreadSidebar
            hub={hub}
            page={effectivePage}
            collapsed={effectiveSidebarCollapsed}
            isOverlay={sidebarIsOverlay}
            connected={isLoggedIn}
            hasProject={Boolean(overview)}
            creatingMode={creatingMode}
            selectedTaskId={effectiveTaskId}
            search={taskSearch}
            isSearching={isSearching}
            searchInputRef={searchInputRef}
            activeTasks={displayedActiveTasks}
            activeLoading={isSearching ? searchTasksPage.loading : activeTasksPage.loading}
            activeLoadingMore={isSearching ? searchTasksPage.loadingMore : activeTasksPage.loadingMore}
            activeHasMore={isSearching ? Boolean(searchTasksPage.nextCursor) : Boolean(activeTasksPage.nextCursor)}
            activeError={isSearching ? searchTasksPage.error : activeTasksPage.error}
            closedTasks={displayedClosedTasks}
            closedTotalCount={closedTotalCount}
            closedExpanded={closedExpanded}
            closedLoading={completedTasksPage.loading || cancelledTasksPage.loading}
            closedLoadingMore={completedTasksPage.loadingMore || cancelledTasksPage.loadingMore}
            closedHasMore={!isSearching && Boolean(completedTasksPage.nextCursor || cancelledTasksPage.nextCursor)}
            closedError={completedTasksPage.error || cancelledTasksPage.error}
            inboxCount={inboxCount}
            deployBadgeCount={deployBadgeCount}
            incidentCount={incidentCount}
            userName={hub.identity?.display_name ?? null}
            onSearchChange={setTaskSearch}
            onSelectTask={selectTask}
            onNewTask={enterCreateMode}
            onToggleClosedExpanded={() => setClosedExpanded(v => !v)}
            onLoadMoreActive={() => {
              if (isSearching) void searchTasksPage.loadMore();
              else void activeTasksPage.loadMore();
            }}
            onLoadMoreClosed={loadMoreClosed}
            onRefreshTasks={refreshTaskLists}
            onSelectPage={next => {
              if (next === "settings" && !overview) {
                setSettingsTab(prev => (prev === "models" || prev === "connection" ? prev : "connection"));
              }
              if (next === "tasks") {
                setTasksTab("tasks");
                setCreatingMode(false);
              }
              setPage(next);
            }}
            onOpenConnection={openConnection}
            onQuickSwitchAccount={handleQuickSwitchAccount}
            onExpandAndSearch={expandSidebarAndFocusSearch}
            onCloseOverlay={() => setOverlaySidebarOpen(false)}
            onTaskUpdated={handleTaskUpdated}
            onTaskDeleted={handleTaskDeleted}
          />
        )}

        <div className="ch-main-column">
          <ShellHeader
            hub={hub}
            themePreference={themePref}
            sidebarCollapsed={effectiveSidebarCollapsed}
            inspectorCollapsed={effectiveInspectorCollapsed}
            inspectorAvailable={inspectorAvailable}
            showSidebarToggle={isLoggedIn}
            onToggleSidebar={toggleSidebar}
            onToggleInspector={toggleInspector}
            onCycleTheme={cycleTheme}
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
              {!isLoggedIn ? (
                <ConnectionPanel
                  hub={hub}
                  initialReloginAccount={reloginAccount}
                  onConsumeReloginAccount={() => setReloginAccount(null)}
                  onConnectedOpenTasks={() => setPage("tasks")}
                />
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
                <InboxPanel key={scopeKey} hub={hub} nav={nav} onCreateTask={enterCreateMode} />
              ) : effectivePage === "files" ? (
                <ProjectFilesPage key={scopeKey} hub={hub} nav={nav} jumpTarget={filesJump} />
              ) : effectivePage === "tasks" ? (
                tasksTab === "merge_queue" ? (
                  <div className="ch-subpage-shell">
                    <div className="ch-mq-return-bar">
                      <div className="ch-row ch-gap-sm">
                        <button
                          type="button"
                          className="ch-btn ch-btn-sm"
                          onClick={() => setTasksTab("tasks")}
                        >
                          <IconCornerDownLeft size={14} />
                          <span>返回对话工作台</span>
                        </button>
                        <span className="ch-inline-row ch-gap-xs" style={{ fontSize: 13, fontWeight: 600 }}>
                          <IconGitMerge size={14} />
                          <span>项目合并队列</span>
                        </span>
                      </div>
                    </div>
                    <MergeQueuePanel key={scopeKey} hub={hub} jumpTarget={mergeJump} nav={nav} />
                  </div>
                ) : (
                  <ConversationalWorkspace
                    key={scopeKey}
                    hub={hub}
                    nav={nav}
                    taskId={effectiveTaskId}
                    summaryItem={selectedSummaryItem}
                    creatingMode={creatingMode}
                    createFocusSignal={createFocusSignal}
                    inspectorCollapsed={effectiveInspectorCollapsed}
                    inspectorIsOverlay={inspectorIsOverlay}
                    tabIntent={taskTabIntent}
                    diffIntent={taskDiffIntent}
                    verificationIntent={verificationIntent}
                    onTaskCreated={createdId => {
                      refreshTaskLists();
                      selectTask(createdId);
                    }}
                    onStartNewTask={enterCreateMode}
                    onOpenRawDeclaration={() => setRawDeclarationOpen(true)}
                    onCloseInspectorOverlay={() => setOverlayInspectorOpen(false)}
                    onHideInspector={hideInspector}
                    onTaskDeleted={handleTaskDeleted}
                  />
                )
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

          {isLoggedIn && (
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
          )}
        </div>

        {rawDeclarationOpen && (
          <CreateTaskModal
            hub={hub}
            nav={nav}
            close={() => setRawDeclarationOpen(false)}
            onCreated={createdId => {
              refreshTaskLists();
              selectTask(createdId);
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
          activeTaskId={effectivePage === "tasks" && tasksTab === "tasks" && !creatingMode ? effectiveTaskId : undefined}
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
          tasks={allLoadedTasks}
          environments={hub.environments}
          selectedTaskId={effectiveTaskId}
          hasProject={Boolean(overview)}
          canCreateTask={hub.can("task.command")}
          canCreateProject={hub.connectedLive}
          onCreateTask={enterCreateMode}
          onCreateProject={() => setCreateProjectOpen(true)}
          onRefresh={() => { void hub.refresh(undefined, undefined, { manual: true }); void hub.refreshStackHealth(); }}
          nav={nav}
        />
      </div>
    </HubClock>
  );
}
