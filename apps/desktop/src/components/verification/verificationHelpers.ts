import { explainCode, statusInfo } from "../../lib/status";
import type { VerificationCheckResult, VerificationPhase, VerificationView } from "../../types";

export const CHECK_SECTION_LABELS: Record<string, string> = {
  commands: "命令检查",
  http_checks: "HTTP 检查",
  build: "镜像构建",
  migrate: "数据库迁移",
  e2e: "端到端测试",
  smoke: "冒烟测试",
  unit: "单元测试",
  integration: "集成测试",
  lint: "静态检查",
};

export const CHECK_KIND_LABELS: Record<string, string> = {
  command: "命令",
  http: "HTTP",
  custom: "自定义",
};

const APPLICABILITY_LABELS: Record<string, string> = {
  valid: "当前适用",
  needs_review: "需重新复核",
  superseded: "已替代",
  invalid: "已失效",
};

const VERIFICATION_REASON_LABELS: Record<string, string> = {
  exact_verified_inputs: "与当前有效输入及候选版本一致",
  verification_not_passed: "存在未通过的检查项",
  verification_inputs_need_review: "任务输入、候选版本或验收环境已变化，需重新验证",
  exact_fixed_inputs: "与当前锁定输入一致",
  task_inputs_or_control_changed: "任务输入或控制状态已变化",
  verification_not_applicable: "该报告不再适用于当前候选版本",
  verification_evidence_mismatch: "验收证据与报告记录不一致",
  controlled_verification_required: "缺少必需的正式验收证据",
  missing_required_checks: "缺少必需的检查项结果",
  integrity_error: "验收证据完整性校验未通过",
};

const CHECK_FAILURE_DIAGNOSIS: Record<string, { title: string; hint: string }> = {
  project_descriptor_required: {
    title: "仓库根目录缺少 cloudhelm.project.json，无法解析构建与验收配置",
    hint: "请在仓库根目录补齐 cloudhelm.project.json、compose.yaml 和对应 Dockerfile，提交新候选后再重新构建验收。",
  },
  workspace_project_descriptor_invalid: {
    title: "cloudhelm.project.json 格式或字段校验未通过",
    hint: "请核对 schema_revision、services、compose_path 等字段，修正并提交新候选后再试。",
  },
  build_dockerfile_missing: {
    title: "compose.yaml 声明的 Dockerfile 不存在，镜像构建未启动",
    hint: "请补齐缺失的 Dockerfile 或修正 compose.yaml 中的 build.context / dockerfile 路径后重新提交候选。",
  },
  build_context_path_invalid: {
    title: "compose.yaml 中的构建上下文路径不合法",
    hint: "请改为仓库内的相对路径后重新提交候选并再次构建验收。",
  },
  build_dockerfile_path_invalid: {
    title: "compose.yaml 中的 Dockerfile 路径不合法",
    hint: "请改为仓库内的相对路径后重新提交候选并再次构建验收。",
  },
  final_build_failed: {
    title: "合并前镜像构建失败，未能生成正式验收报告",
    hint: "请打开下方构建记录查看失败日志，修复代码、依赖或 Dockerfile 后重新构建并验收。",
  },
  verification_product_source_required: {
    title: "当前发起人与项目验收资产登记人不一致，未能自动启动验收",
    hint: "请由具备项目管理与验收权限的成员前往合并队列手动触发构建并验收。",
  },
  service_count_out_of_bounds: {
    title: "Compose 服务数量超出支持范围",
    hint: "请检查 compose.yaml 中的服务定义后重新提交候选。",
  },
  undeclared_controlled_variable: {
    title: "Compose 文件中引用了未声明的受控运行变量",
    hint: "请在 x-cloudhelm 配置中补充变量声明后重新提交候选。",
  },
  verification_unknown: {
    title: "最近一次正式验收执行结果尚未确认",
    hint: "请先核对原构建与验收操作状态，确认执行已结束后再决定是否重新触发。",
  },
};

export interface FailedVerificationEntries {
  checks: Array<{ sectionLabel: string; check: VerificationCheckResult }>;
  sections: VerificationPhase[];
}

export function diagnoseCheckFailure(rawCode: string | null | undefined): { title: string; hint: string } {
  const code = (rawCode ?? "").trim();
  if (!code) {
    return {
      title: "最近一次构建或自动验收未通过",
      hint: "请查看下方构建日志或前往合并队列核对状态后重新触发构建并验收。",
    };
  }
  if (CHECK_FAILURE_DIAGNOSIS[code]) return CHECK_FAILURE_DIAGNOSIS[code];
  if (code.startsWith("compose_")) {
    return {
      title: "Compose 编排配置校验未通过，未能完成镜像构建",
      hint: "请检查 compose.yaml 中的服务、端口、环境变量与 x-cloudhelm 声明，修复后重新提交候选。",
    };
  }
  if (VERIFICATION_REASON_LABELS[code]) {
    return {
      title: VERIFICATION_REASON_LABELS[code],
      hint: "请结合最近一次代码改动与验收环境排查原因，修正后重新构建并验收。",
    };
  }
  const explained = explainCode(code);
  if (explained.title !== "操作未能完成" && explained.title !== code) {
    return {
      title: explained.title,
      hint: explained.hint ?? "请前往合并队列核对集成状态，或查看构建日志排查后重跑。",
    };
  }
  return {
    title: "最近一次构建或正式验收执行失败",
    hint: "请打开构建记录查看详细输出，或前往合并队列重新构建并验收。",
  };
}

export function isVerificationAttentionCode(code: string | undefined): boolean {
  if (!code) return false;
  return Boolean(
    CHECK_FAILURE_DIAGNOSIS[code]
    || code.startsWith("compose_")
    || code.startsWith("verification_")
    || code.startsWith("build_"),
  );
}

export function translateApplicability(raw: string | undefined): string {
  if (!raw) return "状态未知";
  return APPLICABILITY_LABELS[raw] ?? statusInfo(raw).label;
}

export function translateReasonCode(raw: string | undefined): string {
  if (!raw) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (VERIFICATION_REASON_LABELS[trimmed]) return VERIFICATION_REASON_LABELS[trimmed];
  const explained = explainCode(trimmed).title;
  if (explained !== trimmed) return explained;
  return "验收条件未满足，请核对最新代码与环境后重新验收";
}

export function sectionHasFailure(section: VerificationPhase): boolean {
  if (section.failed_check_ids.length > 0 || section.integrity_errors.length > 0 || Boolean(section.failure_detail)) {
    return true;
  }
  if (section.exit_code !== null && section.exit_code !== 0) {
    return true;
  }
  return Boolean(section.checks?.some(chk => chk.status === "failed" || chk.status === "error"));
}

export function formatDuration(ms: number | null): string | null {
  if (ms === null || Number.isNaN(ms)) return null;
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} 秒`;
  return `${ms} ms`;
}

export function extractFailedEntries(view: VerificationView | null): FailedVerificationEntries {
  if (!view) return { checks: [], sections: [] };
  const checks: Array<{ sectionLabel: string; check: VerificationCheckResult }> = [];
  const sections: VerificationPhase[] = [];
  for (const section of view.report.phases) {
    const sectionLabel = CHECK_SECTION_LABELS[section.phase] ?? section.phase;
    const failedChecks = (section.checks ?? []).filter(chk => chk.status === "failed" || chk.status === "error");
    if (failedChecks.length > 0) {
      for (const check of failedChecks) {
        checks.push({ sectionLabel, check });
      }
    } else if (sectionHasFailure(section)) {
      sections.push(section);
    }
  }
  return { checks, sections };
}
