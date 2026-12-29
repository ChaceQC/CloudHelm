import type { AgentDiff } from "../types";

export type AppPage =
  | "inbox"
  | "tasks"
  | "files"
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

export type OperationKind = "build" | "workspace" | "development" | "source" | "deployment" | "release_check";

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
  | { kind: "delivery"; deliveryId: string }
  | { kind: "object"; objectId: string; objectKind?: "release" | "configuration" | "environment" }
  | { kind: "permissions" };

export interface FilesJumpTarget {
  sourceId?: string;
  path?: string;
  ref?: string;
  nonce: number;
}

export interface AppNavigation {
  goPage: (page: AppPage) => void;
  openFiles?: (target?: Omit<FilesJumpTarget, "nonce">) => void;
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
  openDelivery: (deliveryId: string) => void;
  openObject: (objectId: string) => void;
  openOperation: (target?: Omit<OperationJumpTarget, "nonce">) => void;
  openDrawer: (drawer: DrawerRequest) => void;
  openConfigureEnvironment?: (bindingId: string, releaseId?: string, deliveryId?: string | null) => void;
}

export function buildOperationJump(
  operationId: string,
  _options?: {
    taskId?: string;
    workspaceId?: string;
    environmentId?: string;
    fallback?: OperationKind;
  },
): Omit<OperationJumpTarget, "nonce"> {
  return { operationId, autoQuery: true };
}
