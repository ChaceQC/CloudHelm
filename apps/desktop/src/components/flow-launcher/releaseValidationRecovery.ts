import { codeOf } from "../../api";
import { explainCode, STEP_KIND_LABELS } from "../../lib/status";
import type {
  CreateProjectTask,
  DeliveryProgress,
  DeliveryStep,
  EngineeringRef,
  ProjectOperationDetailView,
  RepositoryListView,
  RepositoryView,
  SourceRevisionListView,
  SourceRevisionView,
  StartProjectDeliveryRequest,
  StartReleaseValidationRequest,
} from "../../types";
import type { Hub } from "../../useHub";

export interface ReleaseValidationServiceDiagnostic {
  service: string;
  state?: string | null;
  exit_code?: number | null;
  oom_killed?: boolean;
  health_status?: string | null;
  error?: string | null;
  logs_tail?: string | null;
}

export interface ReleaseValidationDiagnostic {
  schema_revision?: string;
  failed_step?: string | null;
  step_label?: string | null;
  reason_code?: string | null;
  underlying_reason_code?: string | null;
  summary?: string | null;
  services?: ReleaseValidationServiceDiagnostic[];
}

export interface RetryReleaseValidationParams {
  hub: Hub;
  projectId: string;
  releaseCheckOpId?: string | null;
  delivery?: DeliveryProgress | null;
  detailView?: ProjectOperationDetailView | null;
}

export interface RetryReleaseValidationResult {
  ok: boolean;
  operationId?: string;
  deliveryId?: string;
  fallbackToDelivery?: boolean;
  error?: string;
}

export interface CreateAiFixTaskParams {
  hub: Hub;
  projectId: string;
  taskTitle?: string | null;
  taskId?: string | null;
  releaseCheckOpId?: string | null;
  delivery?: DeliveryProgress | null;
  detailView?: ProjectOperationDetailView | null;
}

export interface CreateAiFixTaskResult {
  ok: boolean;
  taskId?: string;
  error?: string;
}

const MAX_FIX_TITLE_CHARS = 80;
const MAX_FIX_GOAL_CHARS = 3000;
const MAX_SERVICE_LOG_TAIL_CHARS = 900;

export function readNonEmptyString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  return value as Record<string, unknown>;
}

function sliceChars(text: string, maxChars: number): string {
  const chars = Array.from(text);
  if (chars.length <= maxChars) return text;
  return chars.slice(0, maxChars).join("");
}

function tailChars(text: string, maxChars: number): string {
  const chars = Array.from(text);
  if (chars.length <= maxChars) return text;
  return `…（已省略前文）\n${chars.slice(chars.length - maxChars).join("")}`;
}

export function getReleaseCheckOperationId(
  releaseCheck: DeliveryStep | null | undefined,
): string | null {
  if (!releaseCheck) return null;
  const candidate = releaseCheck as DeliveryStep & { operation_id?: string | null };
  return readNonEmptyString(candidate.operation_id) ?? readNonEmptyString(candidate.object_id);
}

export function parseReleaseValidationDiagnostic(raw: unknown): ReleaseValidationDiagnostic | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const rawServices = Array.isArray(obj.services) ? obj.services : [];
  const services: ReleaseValidationServiceDiagnostic[] = [];
  for (const item of rawServices) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const svc = item as Record<string, unknown>;
    const service = readNonEmptyString(svc.service);
    if (!service) continue;
    services.push({
      service,
      state: readNonEmptyString(svc.state),
      exit_code: typeof svc.exit_code === "number" && Number.isFinite(svc.exit_code) ? svc.exit_code : null,
      oom_killed: svc.oom_killed === true,
      health_status: readNonEmptyString(svc.health_status),
      error: readNonEmptyString(svc.error),
      logs_tail: typeof svc.logs_tail === "string" && svc.logs_tail.trim() ? svc.logs_tail : null,
    });
  }
  const parsed: ReleaseValidationDiagnostic = {
    schema_revision: readNonEmptyString(obj.schema_revision) ?? undefined,
    failed_step: readNonEmptyString(obj.failed_step),
    step_label: readNonEmptyString(obj.step_label),
    reason_code: readNonEmptyString(obj.reason_code),
    underlying_reason_code: readNonEmptyString(obj.underlying_reason_code),
    summary: readNonEmptyString(obj.summary),
    services,
  };
  const hasAnySignal = Boolean(
    parsed.failed_step
    || parsed.step_label
    || parsed.reason_code
    || parsed.underlying_reason_code
    || parsed.summary
    || services.length > 0,
  );
  return hasAnySignal ? parsed : null;
}

async function resolveOperationDetailView(
  hub: Hub,
  projectId: string,
  operationId: string | null,
  existing?: ProjectOperationDetailView | null,
): Promise<ProjectOperationDetailView | null> {
  if (existing) return existing;
  if (!operationId || !projectId) return null;
  try {
    const fetched = await hub.query<ProjectOperationDetailView>(
      `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(operationId)}`,
    );
    if (fetched && typeof fetched === "object" && "detail" in fetched && fetched.detail && typeof fetched.detail === "object") {
      return fetched;
    }
  } catch {
    // 补全详情失败时不阻断后续降级处理
  }
  return null;
}

function buildValidationRequestPayload(
  detail: Record<string, unknown>,
  detailView: ProjectOperationDetailView | null,
  delivery: DeliveryProgress | null | undefined,
  expectedProjectRevision: number,
  buildOperationId: string,
): StartReleaseValidationRequest {
  const deliveryId = readNonEmptyString(detail.delivery_id)
    ?? readNonEmptyString(detailView?.summary?.delivery_id)
    ?? readNonEmptyString(delivery?.delivery_id);
  const taskId = readNonEmptyString(detail.task_id)
    ?? readNonEmptyString(detailView?.summary?.task_id)
    ?? readNonEmptyString(delivery?.task_id);
  const rawSourceKind = readNonEmptyString(detail.source_kind);
  const sourceKind: "task_merge" | "source_revision" =
    rawSourceKind === "source_revision"
      ? "source_revision"
      : rawSourceKind === "task_merge"
        ? "task_merge"
        : taskId
          ? "task_merge"
          : "source_revision";

  const acceptanceRef = asRecord(detail.acceptance_ref);
  const accObjectId = readNonEmptyString(acceptanceRef.object_id);
  const accRevision = readNonEmptyString(acceptanceRef.revision);
  const isBuildVerifiedRef = accRevision === "build-verified-r1" || Boolean(accObjectId?.startsWith("build-verified-"));

  let reportId: string | null = null;
  let sourceAcceptanceId: string | null = null;

  if (sourceKind === "task_merge") {
    if (accRevision === "verification-r2" && accObjectId && !isBuildVerifiedRef) {
      reportId = accObjectId;
    } else if (!isBuildVerifiedRef) {
      const explicitReportId = readNonEmptyString(detail.report_id);
      if (explicitReportId && !explicitReportId.startsWith("build-verified-")) {
        reportId = explicitReportId;
      }
    }
  } else {
    if (accObjectId && !isBuildVerifiedRef) {
      sourceAcceptanceId = accObjectId;
    } else {
      const explicitSourceAccId = readNonEmptyString(detail.source_acceptance_id);
      if (explicitSourceAccId && !explicitSourceAccId.startsWith("build-verified-")) {
        sourceAcceptanceId = explicitSourceAccId;
      }
    }
  }

  return {
    build_operation_id: buildOperationId,
    source_kind: sourceKind,
    expected_project_revision: expectedProjectRevision,
    ...(deliveryId ? { delivery_id: deliveryId } : {}),
    ...(sourceKind === "task_merge" && reportId ? { report_id: reportId } : {}),
    ...(sourceKind === "source_revision" && sourceAcceptanceId ? { source_acceptance_id: sourceAcceptanceId } : {}),
  };
}

/** 重新发起发布前运行验证；缺少构建操作 ID 时若具备源码版本则自动兜底重新发起交付。 */
export async function retryReleaseValidation(
  params: RetryReleaseValidationParams,
): Promise<RetryReleaseValidationResult> {
  const { hub, projectId, delivery, detailView } = params;
  if (!projectId) {
    return { ok: false, error: "当前项目未就绪，无法重试发布验证" };
  }

  const effectiveOpId = readNonEmptyString(params.releaseCheckOpId)
    ?? getReleaseCheckOperationId(delivery?.release_check);
  const resolvedDetailView = await resolveOperationDetailView(hub, projectId, effectiveOpId, detailView);
  const detail = asRecord(resolvedDetailView?.detail);

  const buildOperationId = readNonEmptyString(detail.build_operation_id)
    ?? readNonEmptyString(delivery?.build_operation_id)
    ?? readNonEmptyString(delivery?.build_step?.object_id);
  const sourceRevisionId = readNonEmptyString(detail.source_revision_id)
    ?? readNonEmptyString(delivery?.source_revision_id);
  const expectedProjectRevision = hub.project?.revision ?? delivery?.project_revision ?? 1;
  const projectBase = `/api/projects/${encodeURIComponent(projectId)}`;

  if (buildOperationId) {
    const payload = buildValidationRequestPayload(
      detail,
      resolvedDetailView,
      delivery,
      expectedProjectRevision,
      buildOperationId,
    );
    try {
      const outcome = await hub.command(
        `${projectBase}/release-validations`,
        payload as unknown as Record<string, unknown>,
        "POST",
        {
          lockKey: `project:${projectId}:release-validation:retry:${buildOperationId}`,
          suppressErrorToast: true,
        },
      );
      if (!outcome.ok) {
        return { ok: false, error: outcome.error ?? "release_validation_retry_failed" };
      }
      const res = outcome.receipt?.result;
      return {
        ok: true,
        operationId: readNonEmptyString(res?.operation_id) ?? undefined,
        deliveryId: readNonEmptyString(res?.delivery_id) ?? payload.delivery_id ?? undefined,
      };
    } catch (reason) {
      return { ok: false, error: codeOf(reason) };
    }
  }

  if (sourceRevisionId) {
    const fallbackPayload: StartProjectDeliveryRequest = {
      source_revision_id: sourceRevisionId,
      auto_run_acceptance: true,
    };
    try {
      const outcome = await hub.command(
        `${projectBase}/deliveries`,
        fallbackPayload as unknown as Record<string, unknown>,
        "POST",
        {
          lockKey: `project:${projectId}:delivery:retry:${sourceRevisionId}`,
          suppressErrorToast: true,
        },
      );
      if (!outcome.ok) {
        return { ok: false, error: outcome.error ?? "delivery_retry_failed" };
      }
      const res = outcome.receipt?.result;
      return {
        ok: true,
        deliveryId: readNonEmptyString(res?.delivery_id) ?? undefined,
        fallbackToDelivery: true,
      };
    } catch (reason) {
      return { ok: false, error: codeOf(reason) };
    }
  }

  return { ok: false, error: "缺少可复用的构建操作或源码版本，请前往交付详情检查后重试" };
}

function revisionToSourceRef(repo: RepositoryView, rev: SourceRevisionView): EngineeringRef {
  if (rev.source_ref) return rev.source_ref;
  return {
    kind: "source",
    object_id: repo.source.source_id,
    revision: rev.commit_sha,
    authority: "projects",
    digest: rev.file_manifest_digest,
    digest_algorithm: "sha256",
  };
}

function buildFixTaskTitle(rawTitle: string): string {
  const prefix = "修复发布验证失败：";
  const maxBody = MAX_FIX_TITLE_CHARS - Array.from(prefix).length;
  const cleaned = rawTitle.replace(/\s+/g, " ").trim() || "发布验证";
  const chars = Array.from(cleaned);
  if (chars.length <= maxBody) return `${prefix}${cleaned}`;
  return `${prefix}${chars.slice(0, Math.max(1, maxBody - 1)).join("")}…`;
}

function formatServiceDiagnosticBlock(svc: ReleaseValidationServiceDiagnostic, logBudget: number): string {
  const metaParts: string[] = [];
  if (svc.state) metaParts.push(`状态 ${svc.state}`);
  if (typeof svc.exit_code === "number") metaParts.push(`退出码 ${svc.exit_code}`);
  if (svc.oom_killed) metaParts.push("内存超限 (OOM)");
  if (svc.health_status) metaParts.push(`健康状态 ${svc.health_status}`);

  const lines = [`- 服务 ${svc.service}${metaParts.length > 0 ? `（${metaParts.join("，")}）` : ""}`];
  if (svc.error) lines.push(`  报错：${svc.error}`);
  if (svc.logs_tail && logBudget > 60) {
    lines.push("  容器末尾日志：");
    lines.push(tailChars(svc.logs_tail.trim(), logBudget));
  }
  return lines.join("\n");
}

function buildFixTaskGoal(params: {
  rawTitle: string;
  taskId: string | null;
  releaseCheckOpId: string | null;
  buildOperationId: string | null;
  reasonCode: string | null;
  diagnostic: ReleaseValidationDiagnostic | null;
}): string {
  const { rawTitle, taskId, releaseCheckOpId, buildOperationId, reasonCode, diagnostic } = params;
  const lines: string[] = [
    `原任务「${rawTitle}」${taskId ? `（${taskId}）` : ""}的代码已合入，但发布前运行验证未通过。请根据以下失败信息定位并修复问题，修复后确保镜像构建和发布前运行验证全部通过。`,
  ];

  if (reasonCode) {
    const explained = explainCode(reasonCode);
    const label = explained.title !== reasonCode ? `${explained.title}（${reasonCode}）` : reasonCode;
    lines.push(`- 失败原因：${label}`);
    if (diagnostic?.summary) {
      lines.push(`- 诊断摘要：${diagnostic.summary}`);
    } else if (explained.description) {
      lines.push(`- 原因说明：${explained.description}`);
    }
  } else if (diagnostic?.summary) {
    lines.push(`- 诊断摘要：${diagnostic.summary}`);
  }

  if (diagnostic) {
    const stepLabel = diagnostic.step_label
      ?? (diagnostic.failed_step ? (STEP_KIND_LABELS[diagnostic.failed_step] ?? diagnostic.failed_step) : null);
    if (stepLabel) {
      const stepDetail = diagnostic.failed_step && diagnostic.failed_step !== stepLabel
        ? `${stepLabel}（${diagnostic.failed_step}）`
        : stepLabel;
      lines.push(`- 失败步骤：${stepDetail}`);
    }
    if (diagnostic.underlying_reason_code) {
      const under = explainCode(diagnostic.underlying_reason_code);
      const underText = under.title !== diagnostic.underlying_reason_code
        ? `${under.title}（${diagnostic.underlying_reason_code}）`
        : diagnostic.underlying_reason_code;
      lines.push(`- 底层原因：${underText}`);
    }
    const services = diagnostic.services ?? [];
    if (services.length > 0) {
      lines.push("", "异常服务与容器日志：");
      const perServiceBudget = Math.max(
        240,
        Math.min(MAX_SERVICE_LOG_TAIL_CHARS, Math.floor(1600 / services.length)),
      );
      for (const svc of services) {
        lines.push(formatServiceDiagnosticBlock(svc, perServiceBudget));
      }
    }
  } else {
    if (buildOperationId) lines.push(`- 关联构建操作：${buildOperationId}`);
    if (releaseCheckOpId) lines.push(`- 失败验证操作：${releaseCheckOpId}`);
    lines.push(
      "",
      "该记录未附带容器日志，请重点排查 Dockerfile、compose.yaml、nginx/服务监听地址（如 IPv6/端口）、只读目录权限和健康检查配置，修复后确保镜像构建和发布前运行验证全部通过。",
    );
  }

  const full = lines.join("\n").trim();
  if (Array.from(full).length <= MAX_FIX_GOAL_CHARS) return full;
  return `${sliceChars(full, MAX_FIX_GOAL_CHARS - 10)}\n…（日志已截断）`;
}

/** 收集失败发布验证的诊断日志，自动创建并启动一个后续 AI 修复任务。 */
export async function createAiFixTaskForValidationFailure(
  params: CreateAiFixTaskParams,
): Promise<CreateAiFixTaskResult> {
  const { hub, projectId, delivery, detailView } = params;
  if (!projectId) {
    return { ok: false, error: "当前项目未就绪，无法创建修复任务" };
  }

  const projectBase = `/api/projects/${encodeURIComponent(projectId)}`;
  const effectiveOpId = readNonEmptyString(params.releaseCheckOpId)
    ?? getReleaseCheckOperationId(delivery?.release_check);
  const resolvedDetailView = await resolveOperationDetailView(hub, projectId, effectiveOpId, detailView);
  const detail = asRecord(resolvedDetailView?.detail);
  const diagnostic = parseReleaseValidationDiagnostic(detail.diagnostic);

  let selectedRepo: RepositoryView | undefined;
  let selectedRevision: SourceRevisionView | undefined;
  try {
    const repoList = await hub.query<RepositoryListView>(`${projectBase}/repositories`);
    const repos = repoList?.items ?? [];
    const preferredSourceId = readNonEmptyString(delivery?.source_id);
    selectedRepo = (preferredSourceId
      ? repos.find(r => r.repository_id === preferredSourceId || r.source.source_id === preferredSourceId)
      : undefined) ?? repos[0];
    if (!selectedRepo) {
      return { ok: false, error: "项目尚未接入代码仓库，无法自动创建修复任务" };
    }

    const revList = await hub.query<SourceRevisionListView>(
      `${projectBase}/source-revisions?repository_id=${encodeURIComponent(selectedRepo.repository_id)}`,
    );
    const revisions = revList?.items ?? [];
    const preferredRevId = readNonEmptyString(selectedRepo.latest_source_revision_id)
      ?? readNonEmptyString(detail.source_revision_id)
      ?? readNonEmptyString(delivery?.source_revision_id);
    selectedRevision = (preferredRevId
      ? revisions.find(rev => rev.source_revision_id === preferredRevId)
      : undefined) ?? revisions[0];
    if (!selectedRevision) {
      return { ok: false, error: "未找到已登记的源码提交，无法自动创建修复任务" };
    }
  } catch (reason) {
    return { ok: false, error: codeOf(reason) };
  }

  const rawTitle = readNonEmptyString(params.taskTitle)
    ?? readNonEmptyString(resolvedDetailView?.summary?.owner_name)
    ?? readNonEmptyString(hub.project?.name)
    ?? "发布验证";
  const effectiveTaskId = readNonEmptyString(params.taskId)
    ?? readNonEmptyString(detail.task_id)
    ?? readNonEmptyString(resolvedDetailView?.summary?.task_id)
    ?? readNonEmptyString(delivery?.task_id);
  const buildOperationId = readNonEmptyString(detail.build_operation_id)
    ?? readNonEmptyString(delivery?.build_operation_id)
    ?? readNonEmptyString(delivery?.build_step?.object_id);
  const reasonCode = diagnostic?.reason_code
    ?? readNonEmptyString(detail.revoked_reason)
    ?? readNonEmptyString(detail.reason_code)
    ?? readNonEmptyString(resolvedDetailView?.summary?.code)
    ?? readNonEmptyString(delivery?.release_check?.reason_code);

  const sourceRef = revisionToSourceRef(selectedRepo, selectedRevision);
  const title = buildFixTaskTitle(rawTitle);
  const goal = buildFixTaskGoal({
    rawTitle,
    taskId: effectiveTaskId,
    releaseCheckOpId: effectiveOpId,
    buildOperationId,
    reasonCode,
    diagnostic,
  });

  const automation = hub.project?.automation;
  const targetBranch = readNonEmptyString(delivery?.target_branch)
    ?? readNonEmptyString(automation?.delivery_policy?.target_branch)
    ?? readNonEmptyString(selectedRepo.target_branch);

  const payload: CreateProjectTask = {
    title,
    goal,
    budget: {
      amount: readNonEmptyString(automation?.default_budget_amount) ?? "10",
      currency: automation?.default_budget_currency ?? "USD",
    },
    resource_policy: "project-development",
    human_test: "disabled",
    skip_allowed: false,
    expected_project_revision: hub.project?.revision ?? delivery?.project_revision ?? 1,
    source_ref: sourceRef,
    follow_latest: true,
    target_branch: targetBranch ?? null,
  };

  try {
    const outcome = await hub.command(
      `${projectBase}/project-tasks`,
      payload as unknown as Record<string, unknown>,
      "POST",
      {
        lockKey: `project:${projectId}:ai-fix-release-validation:${effectiveOpId ?? effectiveTaskId ?? "latest"}`,
        suppressErrorToast: true,
      },
    );
    if (!outcome.ok) {
      return { ok: false, error: outcome.error ?? "create_ai_fix_task_failed" };
    }
    const result = outcome.receipt?.result;
    const taskObj = asRecord(result?.task ?? result);
    const createdTaskId = readNonEmptyString(taskObj.task_id);
    if (!createdTaskId) {
      return { ok: false, error: "任务已创建但未返回任务编号，请刷新任务列表查看" };
    }
    return { ok: true, taskId: createdTaskId };
  } catch (reason) {
    return { ok: false, error: codeOf(reason) };
  }
}
