export type AppPage = "tasks" | "merge_queue" | "plans" | "delivery" | "targets" | "models" | "members" | "operations" | "events" | "connection";

export type TaskTab = "overview" | "agent" | "verification" | "human_test";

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

export interface AppNavigation {
  goPage: (page: AppPage) => void;
  openTask: (taskId: string, tab?: TaskTab) => void;
  openVerification: (taskId: string, reportId?: string) => void;
  openMergeQueue: (entryId?: string, taskId?: string) => void;
  openPlan: (planId: string) => void;
  openObject: (objectId: string) => void;
  openOperation: (target: Omit<OperationJumpTarget, "nonce">) => void;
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
    planId?: string;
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
  if (kind === "source") {
    return { kind, operationId, autoQuery: true };
  }
  const targetPlanId = options?.planId ?? (operationId.toLowerCase().startsWith("plan-") ? operationId : undefined);
  return { kind: "deployment", operationId: targetPlanId ?? operationId, autoQuery: !!targetPlanId };
}
