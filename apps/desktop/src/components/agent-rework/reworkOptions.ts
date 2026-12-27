import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId, workItemName } from "../../lib/format";
import { statusInfo } from "../../lib/status";
import type {
  HumanTestSession,
  ProjectOperationListView,
  Task,
  TaskMergeQueueView,
  VerificationEnvironmentListView,
  VerificationListView,
} from "../../types";

export interface SelectOption {
  value: string;
  label: string;
}

export interface SetupEvidenceOption {
  key: string;
  label: string;
  object_id: string;
  revision: string;
  authority: string;
  digest: string;
}

export function buildCandidateOptions(
  task: Task,
  mergeQueueView: TaskMergeQueueView | null,
  verifications: VerificationListView | undefined,
): SelectOption[] {
  const workItemLabelById = new Map<string, string>();
  for (const item of task.work_items) {
    workItemLabelById.set(
      item.work_item_id,
      item.assignment ? workItemName(item.assignment.key) : shortenId(item.work_item_id, 6, 4),
    );
  }
  const seen = new Set<string>();
  const options: SelectOption[] = [];
  const add = (id: string | null | undefined, label: string) => {
    if (!id || seen.has(id)) return;
    seen.add(id);
    options.push({ value: id, label });
  };
  for (const entry of mergeQueueView?.entries ?? []) {
    const c = entry.candidate;
    const itemLabel = workItemLabelById.get(c.binding.work_item_id) ?? shortenId(c.binding.work_item_id, 6, 4);
    const commit = c.candidate_commit ? ` · ${c.candidate_commit.slice(0, 7)}` : "";
    add(c.candidate_id, `${itemLabel} · ${shortenId(c.candidate_id, 10, 4)}${commit}（${statusInfo(entry.state).label}）`);
  }
  for (const c of mergeQueueView?.candidates ?? []) {
    const itemLabel = workItemLabelById.get(c.binding.work_item_id) ?? shortenId(c.binding.work_item_id, 6, 4);
    const commit = c.candidate_commit ? ` · ${c.candidate_commit.slice(0, 7)}` : "";
    add(c.candidate_id, `${itemLabel} · ${shortenId(c.candidate_id, 10, 4)}${commit}`);
  }
  if (task.latest_composition?.candidate_id) {
    add(task.latest_composition.candidate_id, `联调集成候选 · ${shortenId(task.latest_composition.candidate_id, 10, 4)}`);
  }
  for (const item of task.work_items) {
    if (item.submitted_candidate_id) {
      const itemLabel = workItemLabelById.get(item.work_item_id) ?? shortenId(item.work_item_id, 6, 4);
      add(item.submitted_candidate_id, `${itemLabel} · ${shortenId(item.submitted_candidate_id, 10, 4)}`);
    }
  }
  for (const report of verifications?.items ?? []) {
    add(report.candidate_id, `已验收候选 · ${shortenId(report.candidate_id, 10, 4)}`);
  }
  return options;
}

export function buildVerificationOptions(verifications: VerificationListView | undefined): SelectOption[] {
  return (verifications?.items ?? []).map(item => {
    const resultText = item.result === "passed"
      ? `通过 ${item.passed_count} 项`
      : item.result === "failed"
        ? `未通过（败 ${item.failed_count} / 过 ${item.passed_count}）`
        : statusInfo(item.result).label;
    return {
      value: item.report_id,
      label: `${item.round_id} · ${resultText}${item.usable ? "" : " · 待更新"} · ${shortenId(item.report_id, 10, 4)}`,
    };
  });
}

export function buildSetupEvidenceOptions(
  agent: AgentSummary,
  envs: VerificationEnvironmentListView | undefined,
  verifications: VerificationListView | undefined,
): SetupEvidenceOption[] {
  const seen = new Set<string>();
  const list: SetupEvidenceOption[] = [];
  const addRef = (
    ref: { object_id: string; revision: string; authority?: string | null; digest?: string | null },
    prefix: string,
  ) => {
    const key = `${ref.object_id}\0${ref.revision}`;
    if (!ref.object_id || seen.has(key)) return;
    seen.add(key);
    list.push({
      key,
      label: `${prefix} · ${shortenId(ref.object_id, 10, 4)} (r${ref.revision})`,
      object_id: ref.object_id,
      revision: ref.revision,
      authority: ref.authority ?? "",
      digest: ref.digest ?? "",
    });
  };
  for (const env of envs?.items ?? []) addRef(env.reference, env.description || "验收环境证据");
  for (const report of verifications?.items ?? []) addRef(report.evidence_ref, `验收报告证据 (${report.round_id})`);
  for (const item of agent.work_items) {
    for (const pre of item.capabilities.prerequisites) {
      if (pre.evidence_ref.kind === "evidence") addRef(pre.evidence_ref, `前置证据 (${pre.kind})`);
    }
    for (const capKey of ["managed_source", "build", "formal_preview", "human_test"] as const) {
      for (const ref of item.capabilities[capKey].evidence_refs ?? []) {
        if (ref.kind === "evidence") addRef(ref, `能力证据 (${capKey})`);
      }
    }
  }
  return list;
}

export function buildReviewRunOptions(agent: AgentSummary): SelectOption[] {
  const out: SelectOption[] = [];
  for (const session of agent.sessions) {
    if (session.policy?.role !== "reviewer") continue;
    const sorted = [...session.runs].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
    const idxMap = new Map(sorted.map((r, i) => [r.run_id, i + 1]));
    for (const run of session.runs) {
      const round = idxMap.get(run.run_id) ?? 1;
      out.push({
        value: run.run_id,
        label: `第 ${round} 轮审查 · ${statusInfo(run.state, "run").label} · ${shortenId(run.run_id, 10, 4)}`,
      });
    }
  }
  return out;
}

export function buildBuildOpOptions(
  taskId: string,
  buildOps: ProjectOperationListView | undefined,
  mergeQueueView: TaskMergeQueueView | null,
): SelectOption[] {
  const seen = new Set<string>();
  const options: SelectOption[] = [];
  const ops = [...(buildOps?.items ?? [])].sort(
    (a, b) => (a.task_id === taskId ? 0 : 1) - (b.task_id === taskId ? 0 : 1),
  );
  for (const op of ops) {
    if (seen.has(op.operation_id)) continue;
    seen.add(op.operation_id);
    const scopeTag = op.task_id === taskId ? "本任务" : "项目";
    const summary = op.summary ? ` · ${op.summary}` : "";
    options.push({
      value: op.operation_id,
      label: `[${scopeTag}] ${statusInfo(op.state).label}${summary} · ${shortenId(op.operation_id, 10, 4)}`,
    });
  }
  for (const entry of mergeQueueView?.entries ?? []) {
    const opId = entry.build_operation_id;
    if (!opId || seen.has(opId)) continue;
    seen.add(opId);
    options.push({ value: opId, label: `[本任务] 合并队列构建 · ${shortenId(opId, 10, 4)}` });
  }
  return options;
}

export function buildHumanTestOptions(sessions: HumanTestSession[] | undefined): SelectOption[] {
  return (sessions ?? []).map(session => {
    const statusText = session.conclusion ? statusInfo(session.conclusion.conclusion).label : statusInfo(session.state).label;
    const tester = session.tester_display_name ? ` · ${session.tester_display_name}` : "";
    return {
      value: session.session_id,
      label: `${session.round_id} · ${statusText}${tester} · ${shortenId(session.session_id, 8, 4)}`,
    };
  });
}

export function listResumableRoleSessions(
  agent: AgentSummary,
  role: "reviewer" | "verifier",
): AgentSummary["sessions"] {
  return agent.sessions.filter(s => {
    if (s.policy?.role !== role || !s.work_item_id) return false;
    const active = ["queued", "running"].includes(s.state) || s.runs.some(r => ["queued", "running"].includes(r.state));
    const terminal = ["completed", "failed", "cancelled"].includes(s.state);
    const waiting = agent.waits.some(w => s.runs.some(r => r.run_id === w.from_run_id));
    return !active && !terminal && !waiting;
  });
}

export function buildSpecialistPayload(params: {
  role: "reviewer" | "verifier";
  isContinuing: boolean;
  resumeSessionId?: string;
  resumeSessionVersion?: number;
  resumeWorkItemId?: string | null;
  workItemId: string;
  candidateId: string;
  verificationReportId: string;
  roundId: string;
  includeSetup: boolean;
  setupStep: string;
  setupBaseUrl: string;
  setupEvidenceId: string;
  setupEvidenceRevision: string;
  setupEvidenceAuthority: string;
  setupEvidenceDigest: string;
  parsedMaxTokens: number;
  configId?: string;
  modelId?: string;
  reasoningEffort: string;
  serviceTier: string;
  humanMessage: string;
}): Record<string, unknown> {
  const body: Record<string, unknown> = {
    work_item_id: params.isContinuing ? params.resumeWorkItemId : params.workItemId,
    candidate_id: params.candidateId.trim(),
  };
  if (params.isContinuing) {
    body.session_id = params.resumeSessionId;
    body.expected_session_version = params.resumeSessionVersion;
  } else {
    body.max_output_tokens = params.parsedMaxTokens;
    if (params.configId) body.model_config_id = params.configId;
    if (params.modelId) body.model_name = params.modelId;
    if (params.reasoningEffort) body.reasoning_effort = params.reasoningEffort;
    if (params.serviceTier) body.service_tier = params.serviceTier;
  }
  if (params.role === "reviewer" && params.verificationReportId.trim()) {
    body.verification_report_id = params.verificationReportId.trim();
  }
  if (params.role === "verifier") {
    body.round_id = params.roundId.trim();
    if (params.includeSetup) {
      const trimmedDigest = params.setupEvidenceDigest.trim();
      const trimmedAuthority = params.setupEvidenceAuthority.trim();
      body.setup = {
        phase: params.setupStep.trim(),
        base_url: params.setupBaseUrl.trim(),
        setup_evidence_ref: {
          kind: "evidence",
          object_id: params.setupEvidenceId.trim(),
          revision: params.setupEvidenceRevision.trim(),
          ...(trimmedAuthority ? { authority: trimmedAuthority } : {}),
          ...(trimmedDigest ? { digest: trimmedDigest, digest_algorithm: "sha256" } : {}),
        },
      };
    }
  }
  if (params.humanMessage.trim()) body.human_message = params.humanMessage.trim();
  return body;
}

export function getSpecialistLaunchBlockReason(params: {
  commandReason?: string;
  archiveReason?: string;
  canRead: boolean;
  role: "reviewer" | "verifier";
  taskProgressOpen: boolean;
  isContinuing: boolean;
  hasModelSelection: boolean;
  currencyMismatch: boolean;
  modelCurrency?: string;
  taskCurrency: string;
  maxTokensExceeded: boolean;
  maxOutputLimit: number;
  serviceTierInvalid: boolean;
  workItemId: string;
  candidateId: string;
  roundId: string;
  setupStepInvalid: boolean;
  setupBaseUrlInvalid: boolean;
  setupEvidenceMissing: boolean;
  setupDigestInvalid: boolean;
}): string | undefined {
  return params.commandReason
    ?? (!params.canRead ? "当前账号没有读取项目资源或查询操作的权限" : undefined)
    ?? (params.role === "verifier" ? params.archiveReason : undefined)
    ?? (!params.taskProgressOpen ? "当前任务不处于可推进状态（需进行中、输入有效且未关闭）" : undefined)
    ?? (!params.isContinuing && !params.hasModelSelection ? "尚无已启用的项目级或全局模型配置" : undefined)
    ?? (params.currencyMismatch ? `所选模型计价币种 (${params.modelCurrency}) 与任务预算币种 (${params.taskCurrency}) 不一致` : undefined)
    ?? (params.maxTokensExceeded ? `输出 Token 上限须在 1～${params.maxOutputLimit.toLocaleString()} 之间` : undefined)
    ?? (!params.isContinuing && params.serviceTierInvalid ? "自定义服务档位标识格式无效" : undefined)
    ?? (!params.workItemId || !params.candidateId.trim() ? "请先选择目标工作项和候选版本" : undefined)
    ?? (params.role === "verifier" && !params.roundId.trim() ? "请填写验收轮次" : undefined)
    ?? (params.setupStepInvalid ? "检查项标识格式无效（1～64 位小写字母、数字及 . _ -）" : undefined)
    ?? (params.setupBaseUrlInvalid ? "目标服务本地地址须为本机回环地址，如 http://127.0.0.1:58080" : undefined)
    ?? (params.setupEvidenceMissing ? "请选择准备证据或手动填写证据 ID 与修订号" : undefined)
    ?? (params.setupDigestInvalid ? "证据摘要须为 sha256:<64位小写十六进制>" : undefined);
}
