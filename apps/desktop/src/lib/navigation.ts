import type { AgentDiff } from "../types";

export type AppPage =
  | "inbox"
  | "tasks"
  | "deploy"
  | "incidents"
  | "settings"
  | "toolbox";

export type SettingsTab =
  | "general"
  | "source"
  | "members"
  | "models"
  | "github_actions"
  | "connection";

export type ToolboxTab =
  | "merge_queue"
  | "delivery"
  | "plans"
  | "targets"
  | "operations"
  | "events";

export type TaskTab = "overview" | "agent" | "verification" | "human_test" | "merge_resources";

export type EnvDetailTab = "status" | "secrets" | "plans" | "logs" | "probes" | "backups";

export type OperationKind = "build" | "workspace" | "development" | "source" | "deployment";

export interface OperationJumpTarget {
  kind: OperationKind;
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
  nonce: number;
}

export interface TaskDiffIntent {
  taskId: string;
  nonce: number;
}

export type DrawerRequest =
  | { kind: "operation"; target: Omit<OperationJumpTarget, "nonce"> }
  | { kind: "events" }
  | { kind: "diff"; title?: string; diff?: AgentDiff; taskId?: string; workItemId?: string }
  | { kind: "releases" }
  | { kind: "permissions" };

export interface AppNavigation {
  goPage: (page: AppPage) => void;
  openSettings: (tab?: SettingsTab) => void;
  openToolbox: (tab?: ToolboxTab) => void;
  openTask: (taskId: string, tab?: TaskTab, options?: { openDiff?: boolean }) => void;
  openVerification: (taskId: string, reportId?: string) => void;
  openMergeQueue: (entryId?: string, taskId?: string) => void;
  openActions: (operationId: string) => void;
  openDeploy: (bindingId?: string) => void;
  openIncident: (incidentId?: string) => void;
  openPlan: (planId: string) => void;
  openObject: (objectId: string) => void;
  openOperation: (target: Omit<OperationJumpTarget, "nonce">, options?: { fullPage?: boolean }) => void;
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
    return { kind, ownerId: options?.taskId, operationId, autoQuery: !!options?.taskId };
  }
  if (kind === "workspace") {
    return { kind, ownerId: options?.workspaceId, operationId, autoQuery: !!options?.workspaceId };
  }
  if (kind === "development") {
    return { kind, ownerId: options?.environmentId, operationId, autoQuery: !!options?.environmentId };
  }
  return { kind, operationId, autoQuery: true };
}
