import type { AgentDiff } from "../types";

export type AppPage =
  | "inbox"
  | "tasks"
  | "deploy"
  | "incidents"
  | "settings";

export type TasksViewTab = "tasks" | "merge_queue";

export type DeployViewTab = "environments" | "releases" | "targets";

export type SettingsTab =
  | "general"
  | "source"
  | "members"
  | "models"
  | "connection";

export type TaskTab = "overview" | "agent" | "verification" | "human_test" | "merge_resources";

export type EnvDetailTab = "status" | "secrets" | "plans" | "logs" | "backups";

export type OperationKind = "build" | "workspace" | "development" | "source" | "deployment";

export interface OperationJumpTarget {
  kind?: OperationKind;
  ownerId?: string;
  operationId: string;
  autoQuery?: boolean;
  nonce: number;
}

export interface VerificationJumpTarget {
  taskId: string;
  reportId: string;
  nonce: number;
}

export interface MergeQueueJumpTarget {
  entryId?: string;
  taskId?: string;
  nonce: number;
}

export interface IncidentJumpTarget {
  incidentId?: string;
  nonce: number;
}

export interface DeployJumpTarget {
  bindingId?: string;
  tab?: DeployViewTab;
  nonce: number;
}

export interface TaskDiffIntent {
  taskId: string;
  nonce: number;
}

export type DrawerRequest =
  | { kind: "operation"; target?: Omit<OperationJumpTarget, "nonce"> }
  | { kind: "events" }
  | { kind: "diff"; title?: string; diff?: AgentDiff; taskId?: string; workItemId?: string; focusPath?: string }
  | { kind: "releases" }
  | { kind: "release"; releaseId: string }
  | { kind: "plan"; planId: string }
  | { kind: "object"; objectId: string; objectKind?: "release" | "configuration" | "environment" }
  | { kind: "permissions" };

export interface AppNavigation {
  goPage: (page: AppPage) => void;
  openSettings: (tab?: SettingsTab) => void;
  openTasksTab: (tab: TasksViewTab) => void;
  openTask: (taskId: string, tab?: TaskTab, options?: { openDiff?: boolean }) => void;
  openVerification: (taskId: string, reportId?: string) => void;
  openMergeQueue: (entryId?: string, taskId?: string) => void;
  openActions: (operationId?: string) => void;
  openDeploy: (bindingId?: string, tab?: DeployViewTab) => void;
  openTargets: () => void;
  openIncident: (incidentId?: string) => void;
  openPlan: (planId: string) => void;
  openRelease: (releaseId: string) => void;
  openObject: (objectId: string) => void;
  openOperation: (target?: Omit<OperationJumpTarget, "nonce">) => void;
  openDrawer: (drawer: DrawerRequest) => void;
}

export function inferOperationKind(operationId: string, fallback: OperationKind = "build"): OperationKind {
  const lower = operationId.toLowerCase();
  if (lower.startsWith("source-import") || lower.includes("source_import")) return "source";
  if (lower.startsWith("build-") || lower.includes("build_")) return "build";
  if (lower.startsWith("workspace-dev-env-") || lower.startsWith("dev-env-")
      || lower.startsWith("dev-") || lower.includes("development")) return "development";
  if (lower.startsWith("ws-") || lower.startsWith("workspace")) return "workspace";
  if (lower.startsWith("plan-") || lower.startsWith("deploy")) return "deployment";
  return fallback;
}

export function buildOperationJump(
  operationId: string,
  options?: {
    taskId?: string;
    workspaceId?: string;
    environmentId?: string;
    fallback?: OperationKind;
  },
): Omit<OperationJumpTarget, "nonce"> {
  const kind = inferOperationKind(operationId, options?.fallback ?? "build");
  if (kind === "build") {
    return { kind, ownerId: options?.taskId, operationId, autoQuery: true };
  }
  if (kind === "workspace") {
    return { kind, ownerId: options?.workspaceId, operationId, autoQuery: true };
  }
  if (kind === "development") {
    return { kind, ownerId: options?.environmentId, operationId, autoQuery: true };
  }
  return { kind, operationId, autoQuery: true };
}
