import type {
  InboxPipelineItem,
  Task,
  TaskCompletionReport,
  TaskMergeQueueView,
  TaskWorkflowPolicy,
} from "../../types";
import type { DeliveryProgressView } from "../DeliveryProgress";

export type LaunchMode = "full" | "code_only" | "test_only" | "release_only";
export type WorkflowStageKey = "start" | "develop" | "verify" | "merge" | "release" | "deploy";
export type ReleaseModeOption = TaskWorkflowPolicy["release_mode"];
export type CodeAfterOption = TaskWorkflowPolicy["after_code"];

export const WORKFLOW_STAGE_LABELS: Record<WorkflowStageKey, string> = {
  start: "启动",
  develop: "开发",
  verify: "验收",
  merge: "合入",
  release: "发布",
  deploy: "部署",
};

export const LEGACY_PIPELINE_LABELS = ["启动", "开发", "验收", "合入", "准备发布"] as const;

export const SOURCE_VERIFICATION_MODE_LABELS: Record<"acceptance" | "commands" | "ai_review", string> = {
  acceptance: "项目验收测试",
  commands: "自定义命令",
  ai_review: "AI 代码审查",
};

const BUILD_ARG_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;

export function describeWorkflowBadges(workflow?: TaskWorkflowPolicy | null): string[] {
  if (!workflow) return [];
  const badges: string[] = [];
  if (workflow.mode === "code_only") {
    badges.push("只改代码");
    if (workflow.after_code === "keep_candidate") {
      badges.push("只留改动");
    }
    return badges;
  }
  if (workflow.after_code === "keep_candidate") {
    badges.push("只留改动");
  }
  if (workflow.release_mode === "manual") {
    badges.push("仅合入不发布");
  } else if (workflow.release_mode === "pack_only") {
    badges.push("只打包不部署");
  } else if (workflow.release_mode === "deploy") {
    badges.push("指定环境部署");
  }
  return badges;
}

export function buildWorkflowPolicyForCreate(options: {
  mode: "full" | "code_only";
  afterCode: CodeAfterOption;
  releaseMode: ReleaseModeOption;
  deploymentBindingIds: readonly string[];
}): TaskWorkflowPolicy | undefined {
  if (options.mode === "code_only") {
    return {
      mode: "code_only",
      after_code: options.afterCode,
      run_build: false,
      run_acceptance: false,
      release_mode: "manual",
      deployment_binding_ids: null,
    };
  }
  if (options.releaseMode === "inherit") {
    return undefined;
  }
  const uniqueBindings = [...new Set(options.deploymentBindingIds.filter(Boolean))];
  return {
    mode: "full",
    after_code: "merge",
    run_build: true,
    run_acceptance: true,
    release_mode: options.releaseMode,
    deployment_binding_ids:
      options.releaseMode === "deploy" && uniqueBindings.length > 0
        ? uniqueBindings
        : null,
  };
}

export function resolvePipelineStepLabels(item: InboxPipelineItem): {
  labels: string[];
  stepTotal: number;
  stepIndex: number;
} {
  const rawStages = Array.isArray(item.workflow_stages) && item.workflow_stages.length > 0
    ? item.workflow_stages
    : null;
  if (!rawStages) {
    const total = item.step_total && item.step_total > 0 ? item.step_total : LEGACY_PIPELINE_LABELS.length;
    const labels = [...LEGACY_PIPELINE_LABELS].slice(0, Math.min(total, LEGACY_PIPELINE_LABELS.length));
    return {
      labels: labels.length > 0 ? labels : [...LEGACY_PIPELINE_LABELS],
      stepTotal: labels.length > 0 ? labels.length : LEGACY_PIPELINE_LABELS.length,
      stepIndex: Math.max(1, Math.min(item.step_index, labels.length || LEGACY_PIPELINE_LABELS.length)),
    };
  }
  const labels = rawStages.map(stage => WORKFLOW_STAGE_LABELS[stage] ?? stage);
  const stepTotal = item.step_total && item.step_total > 0 ? Math.min(item.step_total, labels.length) : labels.length;
  const visibleLabels = labels.slice(0, stepTotal);
  return {
    labels: visibleLabels,
    stepTotal: visibleLabels.length,
    stepIndex: Math.max(1, Math.min(item.step_index, visibleLabels.length)),
  };
}

export function parseBuildArgsText(raw: string): {
  args: Record<string, string>;
  error: string | null;
} {
  const args: Record<string, string> = {};
  const lines = raw.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const trimmed = lines[i].trim();
    if (!trimmed) continue;
    const eqIdx = trimmed.indexOf("=");
    if (eqIdx <= 0) {
      return { args: {}, error: `第 ${i + 1} 行格式应为 KEY=VALUE` };
    }
    const key = trimmed.slice(0, eqIdx).trim();
    const val = trimmed.slice(eqIdx + 1).trim();
    if (!BUILD_ARG_KEY_RE.test(key)) {
      return { args: {}, error: `构建参数名「${key}」格式不正确（仅允许字母、数字和下划线且不能以数字开头）` };
    }
    args[key] = val;
  }
  if (Object.keys(args).length > 32) {
    return { args: {}, error: "构建参数最多填写 32 项" };
  }
  return { args, error: null };
}

export function resolveTaskSourceRevisionId(
  task: Task,
  mergeView?: TaskMergeQueueView | null,
  delivery?: DeliveryProgressView | null,
  report?: TaskCompletionReport | null,
): string | undefined {
  if (delivery?.source_revision_id) return delivery.source_revision_id;
  const mergedEntry = mergeView?.entries.find(e => e.state === "merged");
  if (mergedEntry?.candidate.source_revision_id) return mergedEntry.candidate.source_revision_id;
  if (mergeView?.candidates[0]?.source_revision_id) return mergeView.candidates[0].source_revision_id;
  const integratedObjId = report?.basis.integrated_source_ref?.object_id;
  if (integratedObjId && integratedObjId.startsWith("srev-")) return integratedObjId;
  const declObjId = task.declaration.source_ref?.object_id;
  if (declObjId && declObjId.startsWith("srev-")) return declObjId;
  return undefined;
}
