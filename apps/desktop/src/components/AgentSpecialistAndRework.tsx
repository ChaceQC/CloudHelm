import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { taskPath } from "../api";
import { shortenId, workItemName } from "../lib/format";
import { effectiveModelDefaults, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import type { AppNavigation } from "../lib/navigation";
import { ROLE_LABELS, statusInfo } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type {
  CommandReceipt,
  HumanTestSession,
  ModelConfigCatalogView,
  ModelConfigView,
  ProjectOperationListView,
  ReasoningEffort,
  ReworkIssueView,
  Task,
  TaskReworkView,
  VerificationEnvironmentListView,
  VerificationListView,
} from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconChevronDown, IconEye, IconFileCheck, IconPlay, IconRefresh } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge } from "./Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "./ServiceTierField";

const SOURCE_LABELS: Record<ReworkIssueView["source_kind"], string> = {
  review: "代码审查",
  verification: "正式验证",
  integration: "集成检查",
  human_test: "人工测试",
};

const PHASE_PRESETS = ["commands", "http_checks", "e2e", "build", "migrate"];
const PHASE_PATTERN = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const LOOPBACK_URL_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]+)\/?$/i;
const SHA256_DIGEST_RE = /^sha256:[0-9a-f]{64}$/;

function isValidVerificationBaseUrl(value: string): boolean {
  const m = LOOPBACK_URL_RE.exec(value.trim());
  if (!m) return false;
  const port = Number(m[1]);
  return Number.isInteger(port) && port >= 1 && port <= 65535;
}

interface SelectOption {
  value: string;
  label: string;
}

interface SetupEvidenceOption {
  key: string;
  label: string;
  object_id: string;
  revision: string;
  authority: string;
  digest: string;
}

export function AgentSpecialistAndRework({
  hub,
  task,
  nav,
  agent,
  version,
  currency,
  initialResumeTarget,
  onClearResumeTarget,
  onRunQueued,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  agent: AgentSummary;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  currency: string;
  initialResumeTarget?: { role: "reviewer" | "verifier"; sessionId: string } | null;
  onClearResumeTarget?: () => void;
  onRunQueued: (receipt?: CommandReceipt) => void;
}) {
  const route = taskPath(task.task_id);
  const canRead = !!hub.snapshot?.available_actions.includes("operation.query")
    && hub.snapshot.available_actions.includes("resource.read");
  const canQuery = !!hub.generation && canRead;
  const taskProgressOpen = (currency === "USD" || currency === "CNY")
    && task.state === "active"
    && task.input_status === "valid"
    && !task.ordinary_progress_closed
    && !task.cancellation;

  // Specialist launch state
  const [role, setRole] = useState<"reviewer" | "verifier">(initialResumeTarget?.role ?? "reviewer");
  const [resumeSessionId, setResumeSessionId] = useState(initialResumeTarget?.sessionId ?? "");
  const [workItemId, setWorkItemId] = useState(agent.work_items[0]?.work_item_id ?? "");
  const [candidateId, setCandidateId] = useState("");
  const [manualCandidate, setManualCandidate] = useState(false);
  const [verificationReportId, setVerificationReportId] = useState("");
  const [manualVerificationReport, setManualVerificationReport] = useState(false);
  const [roundId, setRoundId] = useState("verify-round-1");
  const [includeSetup, setIncludeSetup] = useState(true);
  const [setupPhase, setSetupPhase] = useState("commands");
  const [setupBaseUrl, setSetupBaseUrl] = useState("http://127.0.0.1:58080");
  const [selectedSetupEvidenceKey, setSelectedSetupEvidenceKey] = useState("");
  const [manualSetupEvidence, setManualSetupEvidence] = useState(false);
  const [setupEvidenceId, setSetupEvidenceId] = useState("");
  const [setupEvidenceRevision, setSetupEvidenceRevision] = useState("1");
  const [setupEvidenceAuthority, setSetupEvidenceAuthority] = useState("");
  const [setupEvidenceDigest, setSetupEvidenceDigest] = useState("");
  const [maxTokensText, setMaxTokensText] = useState("8192");
  const [humanMessage, setHumanMessage] = useState("");
  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);
  const [selectedConfigId, setSelectedConfigId] = useState("");
  const [selectedModelName, setSelectedModelName] = useState("");
  const [reasoningEffort, setReasoningEffort] = useState<"" | ReasoningEffort>("");
  const [serviceTier, setServiceTier] = useState("");

  // Rework state
  const [receiveMode, setReceiveMode] = useState<"review" | "verification">("review");
  const [receiveSourceId, setReceiveSourceId] = useState("");
  const [manualReceiveSource, setManualReceiveSource] = useState(false);
  const [resolvingIssueId, setResolvingIssueId] = useState<string | null>(null);
  const [manualResolveIds, setManualResolveIds] = useState(false);
  const [resolveReportId, setResolveReportId] = useState("");
  const [resolveBuildOpId, setResolveBuildOpId] = useState("");
  const [resolveReviewRunId, setResolveReviewRunId] = useState("");
  const [resolveHumanSessionId, setResolveHumanSessionId] = useState("");

  const launchAction = useCommandAction(hub);
  const receiveAction = useCommandAction(hub);
  const resolveAction = useCommandAction(hub);

  const reworkQuery = useScopedQuery<TaskReworkView>({
    hub,
    route: `${route}/rework`,
    enabled: canQuery,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}`,
    deps: [hub.domainRevs.tasks],
  });
  const rework = reworkQuery.data ?? null;
  const reworkLoading = reworkQuery.loading || reworkQuery.refreshing;
  const reworkError = reworkQuery.error;
  const reworkRefreshError = reworkQuery.refreshError;
  const loadRework = reworkQuery.reload;

  // Server-backed option lists
  const mergeQueue = useTaskMergeQueue(hub, canQuery ? task : undefined);

  const verificationsQuery = useScopedQuery<VerificationListView>({
    hub,
    route: `${route}/verifications`,
    enabled: canQuery,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0verifications`,
    deps: [task.version, hub.domainRevs.tasks, hub.domainRevs.mergeQueue],
  });

  const verificationEnvsQuery = useScopedQuery<VerificationEnvironmentListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/verification-environments`,
    enabled: canQuery && role === "verifier",
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0verification-envs`,
    deps: [hub.domainRevs.tasks],
  });

  const buildOpsQuery = useScopedQuery<ProjectOperationListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/operations?limit=50&kind=build`,
    enabled: canQuery && resolvingIssueId !== null,
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0build-ops`,
    deps: [hub.domainRevs.tasks, hub.domainRevs.mergeQueue],
  });

  const humanTestsQuery = useScopedQuery<HumanTestSession[]>({
    hub,
    route: `${route}/human-tests`,
    enabled: canQuery && resolvingIssueId !== null,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0human-tests`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  useEffect(() => {
    launchAction.clearError();
    receiveAction.clearError();
    resolveAction.clearError();
    setResolvingIssueId(null);
    setCandidateId("");
    setVerificationReportId("");
    setReceiveSourceId("");
    setSelectedSetupEvidenceKey("");
  }, [task.task_id, launchAction.clearError, receiveAction.clearError, resolveAction.clearError]);

  useEffect(() => {
    if (initialResumeTarget) {
      setRole(initialResumeTarget.role);
      setResumeSessionId(initialResumeTarget.sessionId);
    }
  }, [initialResumeTarget?.role, initialResumeTarget?.sessionId]);

  const workItemLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of task.work_items) {
      map.set(
        item.work_item_id,
        item.assignment ? workItemName(item.assignment.key) : shortenId(item.work_item_id, 6, 4),
      );
    }
    return map;
  }, [task.work_items]);

  const candidateOptions = useMemo<SelectOption[]>(() => {
    const seen = new Set<string>();
    const options: SelectOption[] = [];
    const add = (id: string | null | undefined, label: string) => {
      if (!id || seen.has(id)) return;
      seen.add(id);
      options.push({ value: id, label });
    };

    const entries = mergeQueue.view?.entries ?? [];
    for (const entry of entries) {
      const c = entry.candidate;
      const itemLabel = workItemLabelById.get(c.binding.work_item_id) ?? shortenId(c.binding.work_item_id, 6, 4);
      const commit = c.candidate_commit ? ` · ${c.candidate_commit.slice(0, 7)}` : "";
      add(c.candidate_id, `${itemLabel} · ${shortenId(c.candidate_id, 10, 4)}${commit}（${statusInfo(entry.state).label}）`);
    }
    for (const c of mergeQueue.view?.candidates ?? []) {
      const itemLabel = workItemLabelById.get(c.binding.work_item_id) ?? shortenId(c.binding.work_item_id, 6, 4);
      const commit = c.candidate_commit ? ` · ${c.candidate_commit.slice(0, 7)}` : "";
      add(c.candidate_id, `${itemLabel} · ${shortenId(c.candidate_id, 10, 4)}${commit}`);
    }
    if (task.latest_composition?.candidate_id) {
      add(
        task.latest_composition.candidate_id,
        `联调集成候选 · ${shortenId(task.latest_composition.candidate_id, 10, 4)}`,
      );
    }
    for (const item of task.work_items) {
      if (item.submitted_candidate_id) {
        const itemLabel = workItemLabelById.get(item.work_item_id) ?? shortenId(item.work_item_id, 6, 4);
        add(item.submitted_candidate_id, `${itemLabel} · ${shortenId(item.submitted_candidate_id, 10, 4)}`);
      }
    }
    for (const report of verificationsQuery.data?.items ?? []) {
      add(report.candidate_id, `已验收候选 · ${shortenId(report.candidate_id, 10, 4)}`);
    }
    return options;
  }, [mergeQueue.view, task.latest_composition, task.work_items, verificationsQuery.data, workItemLabelById]);

  const verificationOptions = useMemo<SelectOption[]>(() => {
    return (verificationsQuery.data?.items ?? []).map(item => {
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
  }, [verificationsQuery.data]);

  const setupEvidenceOptions = useMemo<SetupEvidenceOption[]>(() => {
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

    for (const env of verificationEnvsQuery.data?.items ?? []) {
      addRef(env.reference, env.description || "验证环境证据");
    }
    for (const report of verificationsQuery.data?.items ?? []) {
      addRef(report.evidence_ref, `验证报告证据 (${report.round_id})`);
    }
    for (const item of agent.work_items) {
      const caps = item.capabilities;
      for (const pre of caps.prerequisites) {
        if (pre.evidence_ref.kind === "evidence") {
          addRef(pre.evidence_ref, `前置证据 (${pre.kind})`);
        }
      }
      for (const capKey of ["managed_source", "build", "formal_preview", "human_test"] as const) {
        for (const ref of caps[capKey].evidence_refs ?? []) {
          if (ref.kind === "evidence") addRef(ref, `能力证据 (${capKey})`);
        }
      }
    }
    return list;
  }, [verificationEnvsQuery.data, verificationsQuery.data, agent.work_items]);

  const reviewRunOptions = useMemo<SelectOption[]>(() => {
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
  }, [agent.sessions]);

  const buildOpOptions = useMemo<SelectOption[]>(() => {
    const seen = new Set<string>();
    const options: SelectOption[] = [];
    const ops = [...(buildOpsQuery.data?.items ?? [])].sort((a, b) => {
      const aMine = a.task_id === task.task_id ? 0 : 1;
      const bMine = b.task_id === task.task_id ? 0 : 1;
      return aMine - bMine;
    });
    for (const op of ops) {
      if (seen.has(op.operation_id)) continue;
      seen.add(op.operation_id);
      const scopeTag = op.task_id === task.task_id ? "本任务" : "项目";
      const summary = op.summary ? ` · ${op.summary}` : "";
      options.push({
        value: op.operation_id,
        label: `[${scopeTag}] ${statusInfo(op.state).label}${summary} · ${shortenId(op.operation_id, 10, 4)}`,
      });
    }
    for (const entry of mergeQueue.view?.entries ?? []) {
      const opId = entry.build_operation_id;
      if (!opId || seen.has(opId)) continue;
      seen.add(opId);
      options.push({
        value: opId,
        label: `[本任务] 合并队列构建 · ${shortenId(opId, 10, 4)}`,
      });
    }
    return options;
  }, [buildOpsQuery.data, mergeQueue.view, task.task_id]);

  const humanTestOptions = useMemo<SelectOption[]>(() => {
    return (humanTestsQuery.data ?? []).map(session => {
      const statusText = session.conclusion
        ? statusInfo(session.conclusion.conclusion).label
        : statusInfo(session.state).label;
      const tester = session.tester_display_name ? ` · ${session.tester_display_name}` : "";
      return {
        value: session.session_id,
        label: `${session.round_id} · ${statusText}${tester} · ${shortenId(session.session_id, 8, 4)}`,
      };
    });
  }, [humanTestsQuery.data]);

  // 自动预选首个候选版本（仅非手动模式且尚未填值）
  useEffect(() => {
    if (!manualCandidate && !candidateId && candidateOptions.length > 0) {
      setCandidateId(candidateOptions[0].value);
    }
  }, [manualCandidate, candidateId, candidateOptions]);

  // 自动预选首个准备证据（验证者模式且尚未填值）
  useEffect(() => {
    if (role !== "verifier" || !includeSetup || manualSetupEvidence) return;
    if (!setupEvidenceId && setupEvidenceOptions.length > 0) {
      const first = setupEvidenceOptions[0];
      setSelectedSetupEvidenceKey(first.key);
      setSetupEvidenceId(first.object_id);
      setSetupEvidenceRevision(first.revision);
      setSetupEvidenceAuthority(first.authority);
      setSetupEvidenceDigest(first.digest);
    }
  }, [role, includeSetup, manualSetupEvidence, setupEvidenceId, setupEvidenceOptions]);

  const applySetupEvidenceOption = (key: string) => {
    setSelectedSetupEvidenceKey(key);
    const matched = setupEvidenceOptions.find(opt => opt.key === key);
    if (!matched) {
      setSetupEvidenceId("");
      setSetupEvidenceRevision("1");
      setSetupEvidenceAuthority("");
      setSetupEvidenceDigest("");
      return;
    }
    setSetupEvidenceId(matched.object_id);
    setSetupEvidenceRevision(matched.revision);
    setSetupEvidenceAuthority(matched.authority);
    setSetupEvidenceDigest(matched.digest);
  };

  const resumableRoleSessions = useMemo(
    () => agent.sessions.filter(s => {
      if (s.policy?.role !== role || !s.work_item_id) return false;
      const active = ["queued", "running"].includes(s.state)
        || s.runs.some(r => ["queued", "running"].includes(r.state));
      const terminal = ["completed", "failed", "cancelled"].includes(s.state);
      const waiting = agent.waits.some(w => s.runs.some(r => r.run_id === w.from_run_id));
      return !active && !terminal && !waiting;
    }),
    [agent.sessions, agent.waits, role],
  );

  const selectedResumeSession = useMemo(
    () => resumableRoleSessions.find(s => s.session_id === resumeSessionId) ?? null,
    [resumableRoleSessions, resumeSessionId],
  );
  const isContinuing = selectedResumeSession !== null;

  useEffect(() => {
    if (selectedResumeSession?.work_item_id) {
      setWorkItemId(selectedResumeSession.work_item_id);
    }
  }, [selectedResumeSession?.session_id, selectedResumeSession?.work_item_id]);

  useEffect(() => {
    if (!workItemId && agent.work_items[0]) {
      setWorkItemId(agent.work_items[0].work_item_id);
    }
  }, [agent.work_items, workItemId]);

  useEffect(() => {
    if (!canQuery) return;
    let cancelled = false;
    void hub.query<ModelConfigCatalogView>(
      `/api/projects/${encodeURIComponent(task.project_id)}/model-configs`,
      () => !cancelled,
    ).then(value => {
      if (cancelled) return;
      setCatalog(value);
      if (value.effective_default) {
        setSelectedConfigId(value.effective_default.config_id);
        setSelectedModelName(value.effective_default.model_name);
      }
    }, () => {});
    return () => { cancelled = true; };
  }, [hub, task.project_id, canQuery]);

  const availableConfigs = useMemo<ModelConfigView[]>(() => {
    if (!catalog) return [];
    return [
      ...catalog.project_configs.filter(item => item.enabled),
      ...catalog.global_configs.filter(item => item.enabled),
    ];
  }, [catalog]);

  const selectedConfig = availableConfigs.find(item => item.config_id === selectedConfigId) ?? availableConfigs[0] ?? null;
  const selectedModel = selectedConfig?.models.find(item => item.model_id === selectedModelName) ?? selectedConfig?.models[0] ?? null;
  const modelDefaults = effectiveModelDefaults(selectedConfig, selectedModel);
  const trimmedServiceTier = serviceTier.trim().toLowerCase();
  const serviceTierInvalid = Boolean(trimmedServiceTier && !/^[a-z0-9_-]{1,48}$/.test(trimmedServiceTier));
  const maxOutputLimit = selectedModel?.max_output_tokens ?? 1000000;
  const parsedMaxTokens = /^\d+$/.test(maxTokensText.trim()) ? Number(maxTokensText.trim()) : NaN;
  const maxTokensExceeded = !isContinuing && (!Number.isInteger(parsedMaxTokens) || parsedMaxTokens < 1 || parsedMaxTokens > maxOutputLimit);
  const currencyMismatch = Boolean(
    !isContinuing
    && selectedModel
    && (selectedModel.pricing.basis === "custom" || selectedModel.pricing.basis === "official_snapshot")
    && selectedModel.pricing.currency !== currency,
  );
  const advancedHasError = !isContinuing && (serviceTierInvalid || maxTokensExceeded);

  useEffect(() => {
    if (!selectedModel || isContinuing) return;
    const currentVal = Number(maxTokensText.trim());
    if (Number.isFinite(currentVal) && currentVal > selectedModel.max_output_tokens) {
      setMaxTokensText(String(selectedModel.max_output_tokens));
    }
  }, [selectedModel?.model_id, selectedModel?.max_output_tokens, isContinuing]);

  const setupPhaseInvalid = role === "verifier" && includeSetup && !PHASE_PATTERN.test(setupPhase.trim());
  const setupBaseUrlInvalid = role === "verifier" && includeSetup && !isValidVerificationBaseUrl(setupBaseUrl);
  const setupEvidenceMissing = role === "verifier" && includeSetup && (!setupEvidenceId.trim() || !setupEvidenceRevision.trim());
  const setupDigestInvalid = Boolean(
    role === "verifier" && includeSetup && setupEvidenceDigest.trim() && !SHA256_DIGEST_RE.test(setupEvidenceDigest.trim()),
  );

  const canLaunchSpecialist = hub.can("task.command")
    && canRead
    && (role === "reviewer" || hub.can("fact.archive"))
    && taskProgressOpen
    && (isContinuing || (Boolean(selectedConfig && selectedModel) && !serviceTierInvalid && !currencyMismatch && !maxTokensExceeded))
    && Boolean(workItemId && candidateId.trim())
    && (role === "reviewer" || (Boolean(roundId.trim()) && !setupPhaseInvalid && !setupBaseUrlInvalid && !setupEvidenceMissing && !setupDigestInvalid));

  const launchDisabledReason = hub.whyCannot("task.command")
    ?? (!canRead ? "当前账号没有读取项目资源或查询操作的权限" : undefined)
    ?? (role === "verifier" ? hub.whyCannot("fact.archive") : undefined)
    ?? (!taskProgressOpen ? "当前任务不处于可推进状态（需进行中、输入有效且未关闭）" : undefined)
    ?? (!isContinuing && (!selectedConfig || !selectedModel) ? "尚无已启用的项目级或全局模型配置" : undefined)
    ?? (currencyMismatch ? `所选模型计价币种 (${selectedModel?.pricing.currency}) 与任务预算币种 (${currency}) 不一致` : undefined)
    ?? (maxTokensExceeded ? `输出 Token 上限须在 1～${maxOutputLimit.toLocaleString()} 之间` : undefined)
    ?? (!isContinuing && serviceTierInvalid ? "自定义服务档位标识格式无效" : undefined)
    ?? (!candidateId.trim() ? "请先选择或填写候选版本" : undefined)
    ?? (role === "verifier" && !roundId.trim() ? "请填写验证轮次" : undefined)
    ?? (setupPhaseInvalid ? "阶段标识须以小写字母或数字开头，仅含小写字母、数字和 . _ -，长度 1～64" : undefined)
    ?? (setupBaseUrlInvalid ? "目标服务本地地址须为本机回环地址，如 http://127.0.0.1:58080" : undefined)
    ?? (setupEvidenceMissing ? "请选择准备证据或手动填写证据 ID 与修订号" : undefined)
    ?? (setupDigestInvalid ? "证据摘要须为 sha256:<64位小写十六进制>" : undefined);

  const launching = launchAction.isRunning("launch");
  const receiving = receiveAction.isRunning("receive");

  const renderPendingRetry = (action: ReturnType<typeof useCommandAction>) => {
    const pending = action.pendingConflict
      ? hub.pending.find(item => item.idempotency_key === action.pendingConflict!.idempotency_key) ?? null
      : null;
    if (!pending) return undefined;
    const retryBusy = hub.isBusy(`retry:${pending.idempotency_key}`);
    return (
      <button
        type="button"
        className="ch-btn ch-btn-sm"
        disabled={retryBusy}
        onClick={() => {
          void hub.retry(pending).then(outcome => {
            if (outcome.ok) action.clearError();
            else if (outcome.error) action.setError(outcome.error);
          });
        }}
      >
        {retryBusy ? "核对中…" : "核对结果"}
      </button>
    );
  };

  const submitSpecialist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canLaunchSpecialist || launching) return;
    const body: Record<string, unknown> = {
      ...version,
      work_item_id: isContinuing ? selectedResumeSession.work_item_id : workItemId,
      candidate_id: candidateId.trim(),
    };
    if (isContinuing) {
      body.session_id = selectedResumeSession.session_id;
      body.expected_session_version = selectedResumeSession.version;
    } else {
      body.max_output_tokens = parsedMaxTokens;
      if (selectedConfig) body.model_config_id = selectedConfig.config_id;
      if (selectedModel) body.model_name = selectedModel.model_id;
      if (reasoningEffort) body.reasoning_effort = reasoningEffort;
      if (trimmedServiceTier) body.service_tier = trimmedServiceTier;
    }
    if (role === "reviewer" && verificationReportId.trim()) {
      body.verification_report_id = verificationReportId.trim();
    }
    if (role === "verifier") {
      body.round_id = roundId.trim();
      if (includeSetup) {
        const trimmedDigest = setupEvidenceDigest.trim();
        const trimmedAuthority = setupEvidenceAuthority.trim();
        body.setup = {
          phase: setupPhase.trim(),
          base_url: setupBaseUrl.trim(),
          setup_evidence_ref: {
            kind: "evidence",
            object_id: setupEvidenceId.trim(),
            revision: setupEvidenceRevision.trim(),
            ...(trimmedAuthority ? { authority: trimmedAuthority } : {}),
            ...(trimmedDigest ? { digest: trimmedDigest, digest_algorithm: "sha256" } : {}),
          },
        };
      }
    }
    if (humanMessage.trim()) body.human_message = humanMessage.trim();

    const targetRoute = role === "reviewer" ? `${route}/review-runs` : `${route}/verification-runs`;
    const outcome = await launchAction.run(targetRoute, body, "POST", {
      actionKey: "launch",
      lockKey: `specialist:${task.task_id}:${role}`,
    });
    if (outcome.ok) {
      setHumanMessage("");
      setResumeSessionId("");
      onClearResumeTarget?.();
      onRunQueued(outcome.receipt);
    }
  };

  const submitReceiveRework = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!receiveSourceId.trim() || receiving) return;
    const body: Record<string, unknown> = {
      ...version,
      ...(receiveMode === "review"
        ? { source_run_id: receiveSourceId.trim() }
        : { verification_report_id: receiveSourceId.trim() }),
    };
    const outcome = await receiveAction.run(`${route}/rework/receive`, body, "POST", {
      actionKey: "receive",
      lockKey: `rework-receive:${task.task_id}`,
    });
    if (outcome.ok) {
      setReceiveSourceId("");
      loadRework();
    }
  };

  const submitResolveRework = async (issueId: string) => {
    const trimmedReport = resolveReportId.trim();
    const trimmedBuild = resolveBuildOpId.trim();
    const actionKey = `resolve:${issueId}`;
    if ((!trimmedReport && !trimmedBuild) || resolveAction.isRunning(actionKey)) return;
    const body: Record<string, unknown> = {
      ...version,
      issue_id: issueId,
      ...(trimmedReport ? { verification_report_id: trimmedReport } : {}),
      ...(trimmedBuild ? { build_operation_id: trimmedBuild } : {}),
    };
    if (resolveReviewRunId.trim()) body.review_run_id = resolveReviewRunId.trim();
    if (resolveHumanSessionId.trim()) body.human_test_session_id = resolveHumanSessionId.trim();
    const outcome = await resolveAction.run(`${route}/rework/resolve`, body, "POST", {
      actionKey,
      lockKey: `rework-resolve:${task.task_id}:${issueId}`,
    });
    if (outcome.ok) {
      setResolvingIssueId(null);
      setResolveReportId("");
      setResolveBuildOpId("");
      setResolveReviewRunId("");
      setResolveHumanSessionId("");
      loadRework();
    }
  };

  const issues = rework?.issues ?? [];
  const openCount = issues.filter(item => item.state !== "resolved").length;
  const receiveOptions = receiveMode === "review" ? reviewRunOptions : verificationOptions;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Specialist Launch Card */}
      <form className="ch-card" onSubmit={submitSpecialist}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>专家 Agent 独立执行（只读审查 / 独立验证）</strong>
          <div className="ch-btn-group">
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "reviewer" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("reviewer"); setResumeSessionId(""); onClearResumeTarget?.(); }}
            >
              <IconEye size={12} />
              <span>{ROLE_LABELS.reviewer}</span>
            </button>
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "verifier" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("verifier"); setResumeSessionId(""); onClearResumeTarget?.(); }}
            >
              <IconFileCheck size={12} />
              <span>{ROLE_LABELS.verifier}</span>
            </button>
          </div>
        </div>

        {resumableRoleSessions.length > 0 && (
          <label className="ch-field">
            <span className="ch-field-label">会话启动方式（支持继续已有{ROLE_LABELS[role]}会话）</span>
            <select
              className="ch-select"
              value={selectedResumeSession?.session_id ?? ""}
              onChange={e => {
                setResumeSessionId(e.target.value);
                if (!e.target.value) onClearResumeTarget?.();
              }}
            >
              <option value="">新建{ROLE_LABELS[role]}会话</option>
              {resumableRoleSessions.map(s => (
                <option key={s.session_id} value={s.session_id}>
                  继续 {shortenId(s.session_id, 10, 4)}（{statusInfo(s.state).label} · {s.policy?.model_name ?? ""}）
                </option>
              ))}
            </select>
            {isContinuing && (
              <span className="ch-field-hint">
                继续执行会沿用原会话的模型与预算，需选择对应的候选版本{role === "verifier" ? "与验证轮次" : "（及可选的验证报告）"}。
              </span>
            )}
          </label>
        )}

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">目标工作项</span>
            <select
              className="ch-select"
              value={workItemId}
              onChange={e => setWorkItemId(e.target.value)}
              disabled={isContinuing}
              required
            >
              {agent.work_items.map(item => (
                <option key={item.work_item_id} value={item.work_item_id}>
                  {item.goal}（{statusInfo(item.state).label} · {shortenId(item.work_item_id, 8, 4)}）
                </option>
              ))}
            </select>
          </label>

          {/* 1. 候选版本选择器 + 手动输入开关 */}
          <div className="ch-field">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <span className="ch-field-label">候选版本</span>
              <label className="ch-manual-toggle">
                <input
                  type="checkbox"
                  checked={manualCandidate}
                  onChange={e => setManualCandidate(e.target.checked)}
                />
                <span>手动输入 ID</span>
              </label>
            </div>
            {!manualCandidate && candidateOptions.length > 0 ? (
              <select
                className="ch-select"
                value={candidateOptions.some(o => o.value === candidateId) ? candidateId : ""}
                onChange={e => setCandidateId(e.target.value)}
                required
              >
                <option value="" disabled>请选择候选版本</option>
                {candidateOptions.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            ) : (
              <>
                <input
                  className="ch-input ch-input-mono"
                  value={candidateId}
                  onChange={e => setCandidateId(e.target.value)}
                  placeholder="例如 fixed-candidate-..."
                  required
                />
                {!manualCandidate && candidateOptions.length === 0 && (
                  <span className="ch-field-hint">当前暂无已登记候选版本，可直接输入候选 ID。</span>
                )}
              </>
            )}
          </div>
        </div>

        <div className={isContinuing ? "ch-form-row" : "ch-form-row-3"}>
          {role === "reviewer" ? (
            /* 2. 验证报告选择器 + 手动输入开关 */
            <div className="ch-field">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="ch-field-label">关联验证报告（可选）</span>
                <label className="ch-manual-toggle">
                  <input
                    type="checkbox"
                    checked={manualVerificationReport}
                    onChange={e => setManualVerificationReport(e.target.checked)}
                  />
                  <span>手动输入 ID</span>
                </label>
              </div>
              {!manualVerificationReport ? (
                <select
                  className="ch-select"
                  value={verificationOptions.some(o => o.value === verificationReportId) ? verificationReportId : ""}
                  onChange={e => setVerificationReportId(e.target.value)}
                >
                  <option value="">不关联验证报告</option>
                  {verificationOptions.map(opt => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </select>
              ) : (
                <input
                  className="ch-input ch-input-mono"
                  value={verificationReportId}
                  onChange={e => setVerificationReportId(e.target.value)}
                  placeholder="可留空"
                />
              )}
            </div>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">验证轮次</span>
              <input
                className="ch-input ch-input-mono"
                value={roundId}
                onChange={e => setRoundId(e.target.value)}
                placeholder="verify-round-1"
                required
              />
            </label>
          )}

          {!isContinuing && (
            <>
              <label className="ch-field">
                <span className="ch-field-label">模型配置</span>
                <select
                  className="ch-select"
                  value={selectedConfig?.config_id ?? ""}
                  onChange={e => {
                    const next = availableConfigs.find(c => c.config_id === e.target.value);
                    setSelectedConfigId(e.target.value);
                    if (next) setSelectedModelName(next.default_model_name);
                  }}
                >
                  {availableConfigs.map(cfg => (
                    <option key={cfg.config_id} value={cfg.config_id}>{cfg.display_name}</option>
                  ))}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">模型</span>
                <select className="ch-select" value={selectedModel?.model_id ?? ""} onChange={e => setSelectedModelName(e.target.value)}>
                  {(selectedConfig?.models ?? []).map(m => (
                    <option key={m.model_id} value={m.model_id}>{m.display_name || m.model_id}</option>
                  ))}
                </select>
              </label>
            </>
          )}
        </div>

        {/* 3. 验证准备证据选择器 + 手动输入开关 */}
        {role === "verifier" && (
          <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={includeSetup}
                onChange={e => setIncludeSetup(e.target.checked)}
              />
              <span>附加验证阶段准备信息（运行验证阶段时必需；仅汇总报告时可取消勾选）</span>
            </label>
            {includeSetup && (
              <>
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">验证阶段标识</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupPhase}
                      onChange={e => setSetupPhase(e.target.value)}
                      maxLength={64}
                      placeholder="例如 commands、http_checks、e2e"
                      required
                    />
                    <div className="ch-preset-row">
                      {PHASE_PRESETS.map(preset => (
                        <button
                          key={preset}
                          type="button"
                          className={`ch-preset-btn ch-mono ${setupPhase.trim() === preset ? "active" : ""}`}
                          onClick={() => setSetupPhase(preset)}
                        >
                          {preset}
                        </button>
                      ))}
                    </div>
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">目标服务本地地址</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupBaseUrl}
                      onChange={e => setSetupBaseUrl(e.target.value)}
                      placeholder="http://127.0.0.1:58080"
                      required
                    />
                  </label>
                </div>

                <div className="ch-field">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span className="ch-field-label">准备证据引用</span>
                    <label className="ch-manual-toggle">
                      <input
                        type="checkbox"
                        checked={manualSetupEvidence}
                        onChange={e => setManualSetupEvidence(e.target.checked)}
                      />
                      <span>手动输入 ID</span>
                    </label>
                  </div>

                  {!manualSetupEvidence && setupEvidenceOptions.length > 0 ? (
                    <>
                      <select
                        className="ch-select"
                        value={selectedSetupEvidenceKey}
                        onChange={e => applySetupEvidenceOption(e.target.value)}
                        required
                      >
                        <option value="" disabled>请选择已登记的准备证据</option>
                        {setupEvidenceOptions.map(opt => (
                          <option key={opt.key} value={opt.key}>{opt.label}</option>
                        ))}
                      </select>
                      {setupEvidenceId && (
                        <span className="ch-field-hint ch-mono">
                          已选：{setupEvidenceId} (r{setupEvidenceRevision})
                          {setupEvidenceAuthority ? ` · ${setupEvidenceAuthority}` : ""}
                        </span>
                      )}
                    </>
                  ) : (
                    <>
                      {!manualSetupEvidence && setupEvidenceOptions.length === 0 && (
                        <span className="ch-field-hint">当前项目尚无已登记的验证环境或证据记录，请手动填写。</span>
                      )}
                      <div className="ch-form-row-3">
                        <label className="ch-field">
                          <span className="ch-field-label">准备证据 ID</span>
                          <input
                            className="ch-input ch-input-mono"
                            value={setupEvidenceId}
                            onChange={e => setSetupEvidenceId(e.target.value)}
                            placeholder="例如 env-setup-ev-1"
                            required
                          />
                        </label>
                        <label className="ch-field">
                          <span className="ch-field-label">证据修订</span>
                          <input
                            className="ch-input ch-input-mono"
                            value={setupEvidenceRevision}
                            onChange={e => setSetupEvidenceRevision(e.target.value)}
                            placeholder="1"
                            required
                          />
                        </label>
                        <label className="ch-field">
                          <span className="ch-field-label">证据来源（可选）</span>
                          <input
                            className="ch-input ch-input-mono"
                            value={setupEvidenceAuthority}
                            onChange={e => setSetupEvidenceAuthority(e.target.value)}
                            placeholder="可留空"
                          />
                        </label>
                      </div>
                      <label className="ch-field">
                        <span className="ch-field-label">证据摘要（可选，格式为 sha256:...）</span>
                        <input
                          className="ch-input ch-input-mono"
                          value={setupEvidenceDigest}
                          onChange={e => setSetupEvidenceDigest(e.target.value)}
                          placeholder="sha256:..."
                        />
                      </label>
                    </>
                  )}
                </div>
              </>
            )}
          </div>
        )}

        {!isContinuing && currencyMismatch && (
          <Callout tone="warn">
            所选模型计价币种（{selectedModel?.pricing.currency}）与当前任务预算币种（{currency}）不一致，请改选同币种、免费或未定价模型。
          </Callout>
        )}

        <label className="ch-field">
          <span className="ch-field-label">审查 / 验证补充关注点（可选）</span>
          <input
            className="ch-input"
            maxLength={4096}
            placeholder={role === "reviewer" ? "例如：重点检查鉴权逻辑与事务异常回滚" : "例如：说明本轮重点核验项"}
            value={humanMessage}
            onChange={e => setHumanMessage(e.target.value)}
          />
        </label>

        {!isContinuing && (
          <details className="ch-disclosure" open={advancedHasError || undefined}>
            <summary>
              <span>高级模型参数（推理强度 · 档位 · Token 上限 {maxTokensText || "—"}）</span>
              <IconChevronDown size={13} />
            </summary>
            <div className="ch-disclosure-body ch-form-stack">
              <div className="ch-form-row">
                <ReasoningEffortSelect
                  label="推理强度"
                  value={reasoningEffort}
                  onChange={setReasoningEffort}
                  emptyLabel={`跟随默认（当前：${reasoningEffortLabel(modelDefaults.reasoningEffort)}）`}
                />
                <ServiceTierSelect
                  label="服务档位"
                  value={serviceTier}
                  onChange={setServiceTier}
                  apiProtocol={selectedConfig?.api_protocol}
                  emptyLabel={`跟随默认（当前：${serviceTierLabel(modelDefaults.serviceTier)}）`}
                />
              </div>

              <label className="ch-field">
                <span className="ch-field-label">输出 Token 上限（≤ {maxOutputLimit.toLocaleString()}）</span>
                <input
                  className="ch-input ch-input-mono"
                  type="text"
                  inputMode="numeric"
                  value={maxTokensText}
                  onChange={e => setMaxTokensText(e.target.value.replace(/[^\d]/g, ""))}
                  onBlur={() => {
                    if (!maxTokensText.trim()) setMaxTokensText(String(Math.min(8192, maxOutputLimit)));
                  }}
                />
              </label>
            </div>
          </details>
        )}

        {launchAction.error && (
          <ErrorNotice
            code={launchAction.error}
            prefix="专家 Agent 启动失败"
            action={renderPendingRetry(launchAction)}
          />
        )}

        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <ActionButton type="submit" variant="primary" disabled={launching || !canLaunchSpecialist} disabledReason={launchDisabledReason}>
            <IconPlay size={12} />
            <span>
              {launching
                ? "提交中…"
                : isContinuing
                  ? `继续${ROLE_LABELS[role]}会话`
                  : role === "reviewer" ? "启动只读审查" : "启动独立验证"}
            </span>
          </ActionButton>
        </div>
      </form>

      {/* Rework Queue Card */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <strong style={{ fontSize: 13 }}>返工项追踪 ({issues.length})</strong>
            {openCount > 0 && <StatusBadge value="open" label={`${openCount} 项未关闭`} />}
          </div>
          <ActionButton size="sm" disabled={!canQuery || reworkLoading} onClick={loadRework}>
            <IconRefresh size={12} />
            <span>{reworkLoading ? "刷新中…" : "刷新返工"}</span>
          </ActionButton>
        </div>

        {/* Receive Rework Form */}
        <form onSubmit={submitReceiveRework} className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
            <span style={{ fontSize: 12, fontWeight: 600 }}>从审查记录或验证报告登记返工</span>
            <label className="ch-manual-toggle">
              <input
                type="checkbox"
                checked={manualReceiveSource}
                onChange={e => setManualReceiveSource(e.target.checked)}
              />
              <span>手动输入 ID</span>
            </label>
          </div>
          <div className="ch-form-row-3">
            <select
              className="ch-select"
              value={receiveMode}
              onChange={e => {
                setReceiveMode(e.target.value as "review" | "verification");
                setReceiveSourceId("");
              }}
            >
              <option value="review">按审查 Run 登记</option>
              <option value="verification">按验证报告登记</option>
            </select>

            {!manualReceiveSource && receiveOptions.length > 0 ? (
              <select
                className="ch-select"
                value={receiveOptions.some(o => o.value === receiveSourceId) ? receiveSourceId : ""}
                onChange={e => setReceiveSourceId(e.target.value)}
                required
              >
                <option value="" disabled>
                  {receiveMode === "review" ? "请选择审查 Run" : "请选择验证报告"}
                </option>
                {receiveOptions.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            ) : (
              <input
                className="ch-input ch-input-mono"
                value={receiveSourceId}
                onChange={e => setReceiveSourceId(e.target.value)}
                placeholder={receiveMode === "review" ? "输入审查 run_id" : "输入验证报告 ID"}
                required
              />
            )}

            <ActionButton
              type="submit"
              disabled={receiving || !hub.can("task.command", `rework-receive:${task.task_id}`) || !taskProgressOpen || !receiveSourceId.trim()}
              disabledReason={receiving ? "正在登记返工…" : hub.whyCannot("task.command", `rework-receive:${task.task_id}`) ?? (!taskProgressOpen ? "任务当前不可推进" : undefined)}
            >
              <span>{receiving ? "登记中…" : "登记返工"}</span>
            </ActionButton>
          </div>
          {!manualReceiveSource && receiveOptions.length === 0 && (
            <span className="ch-field-hint">
              {receiveMode === "review"
                ? "当前任务还没有审查记录，可先启动只读审查或直接输入 Run ID。"
                : "当前任务还没有验证报告，可先执行验证或直接输入报告 ID。"}
            </span>
          )}
          {receiveAction.error && (
            <ErrorNotice
              code={receiveAction.error}
              prefix="接收返工失败"
              action={renderPendingRetry(receiveAction)}
            />
          )}
        </form>

        {reworkError && <ErrorNotice code={reworkError} prefix="返工列表查询失败" />}
        {!reworkError && reworkRefreshError && (
          <ErrorNotice code={reworkRefreshError} prefix="后台刷新返工列表失败（仍显示上次结果）" tone="warn" />
        )}
        {resolveAction.error && (
          <ErrorNotice
            code={resolveAction.error}
            prefix="关闭返工失败"
            action={renderPendingRetry(resolveAction)}
          />
        )}

        {issues.length === 0 ? (
          <EmptyState
            icon={<IconCheckCircle size={17} />}
            title="暂无返工记录"
            description="当只读审查、正式验证或人工测试发现问题并登记返工后，条目将展示在此处。"
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {issues.map(issue => {
              const isResolving = resolvingIssueId === issue.issue_id;
              return (
                <div className="ch-card-subtle" key={issue.issue_id} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <StatusBadge value={issue.state} />
                      <StatusBadge value={issue.severity} />
                      <span className="ch-code-tag">{SOURCE_LABELS[issue.source_kind]}</span>
                      <strong style={{ fontSize: 12 }}>{issue.title}</strong>
                      {issue.previous_issue_ids.length > 0 && (
                        <span className="ch-code-tag">复发 ×{issue.previous_issue_ids.length + 1}</span>
                      )}
                    </div>
                    {issue.state !== "resolved" && (
                      <ActionButton
                        size="sm"
                        disabled={!hub.can("task.command") || !taskProgressOpen}
                        disabledReason={hub.whyCannot("task.command") ?? (!taskProgressOpen ? "任务当前不可推进" : undefined)}
                        onClick={() => {
                          if (isResolving) {
                            setResolvingIssueId(null);
                          } else {
                            setResolvingIssueId(issue.issue_id);
                            setResolveReportId("");
                            setResolveBuildOpId("");
                            setResolveReviewRunId("");
                            setResolveHumanSessionId("");
                            setManualResolveIds(false);
                          }
                        }}
                      >
                        <span>{isResolving ? "收起关闭表单" : "提交关闭证据"}</span>
                      </ActionButton>
                    )}
                  </div>
                  <MarkdownView content={issue.reason} />
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <IdChip value={issue.issue_id} label="Issue" />
                    <IdChip value={issue.candidate_id} label="候选" />
                    {issue.path && <span className="ch-code-inline">{issue.path}{issue.line ? `:${issue.line}` : ""}</span>}
                    {issue.check_ids.map(cid => <span className="ch-code-tag" key={cid}>{cid}</span>)}
                    {issue.source_kind === "verification" && (
                      <IdChip
                        value={issue.source_id}
                        label="原验证报告"
                        onClick={() => nav.openVerification(task.task_id, issue.source_id)}
                      />
                    )}
                  </div>

                  {/* 4. 关闭返工证据选择器 + 手动输入开关 */}
                  {isResolving && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <span className="ch-muted" style={{ fontSize: 12 }}>
                          请选择新的验证报告或构建操作（二选一），如来源为审查或人测可补充对应记录。
                        </span>
                        <label className="ch-manual-toggle">
                          <input
                            type="checkbox"
                            checked={manualResolveIds}
                            onChange={e => setManualResolveIds(e.target.checked)}
                          />
                          <span>手动输入 ID</span>
                        </label>
                      </div>

                      {!manualResolveIds ? (
                        <>
                          <div className="ch-form-row">
                            <label className="ch-field">
                              <span className="ch-field-label">新验证报告（与构建操作二选一）</span>
                              <select
                                className="ch-select"
                                value={resolveReportId}
                                onChange={e => setResolveReportId(e.target.value)}
                              >
                                <option value="">不选择验证报告</option>
                                {verificationOptions.map(opt => (
                                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                                ))}
                              </select>
                            </label>
                            <label className="ch-field">
                              <span className="ch-field-label">构建操作（无自动验收时选择）</span>
                              <select
                                className="ch-select"
                                value={resolveBuildOpId}
                                onChange={e => setResolveBuildOpId(e.target.value)}
                              >
                                <option value="">不选择构建操作</option>
                                {buildOpOptions.map(opt => (
                                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                                ))}
                              </select>
                            </label>
                          </div>
                          <div className="ch-form-row">
                            <label className="ch-field">
                              <span className="ch-field-label">复审 Run（可选）</span>
                              <select
                                className="ch-select"
                                value={resolveReviewRunId}
                                onChange={e => setResolveReviewRunId(e.target.value)}
                              >
                                <option value="">不关联复审 Run</option>
                                {reviewRunOptions.map(opt => (
                                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                                ))}
                              </select>
                            </label>
                            <label className="ch-field">
                              <span className="ch-field-label">人工测试会话（可选）</span>
                              <select
                                className="ch-select"
                                value={resolveHumanSessionId}
                                onChange={e => setResolveHumanSessionId(e.target.value)}
                              >
                                <option value="">不关联人工测试会话</option>
                                {humanTestOptions.map(opt => (
                                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                                ))}
                              </select>
                            </label>
                          </div>
                        </>
                      ) : (
                        <>
                          <div className="ch-form-row">
                            <input
                              className="ch-input ch-input-mono"
                              placeholder="新验证报告 ID（与构建操作 ID 二选一）"
                              value={resolveReportId}
                              onChange={e => setResolveReportId(e.target.value)}
                            />
                            <input
                              className="ch-input ch-input-mono"
                              placeholder="构建操作 ID（无自动验收时填写）"
                              value={resolveBuildOpId}
                              onChange={e => setResolveBuildOpId(e.target.value)}
                            />
                          </div>
                          <div className="ch-form-row">
                            <input
                              className="ch-input ch-input-mono"
                              placeholder="复审 Run ID（可选）"
                              value={resolveReviewRunId}
                              onChange={e => setResolveReviewRunId(e.target.value)}
                            />
                            <input
                              className="ch-input ch-input-mono"
                              placeholder="人工测试会话 ID（可选）"
                              value={resolveHumanSessionId}
                              onChange={e => setResolveHumanSessionId(e.target.value)}
                            />
                          </div>
                        </>
                      )}

                      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                        <button
                          type="button"
                          className="ch-btn ch-btn-sm"
                          disabled={resolveAction.isRunning(`resolve:${issue.issue_id}`)}
                          onClick={() => setResolvingIssueId(null)}
                        >
                          取消
                        </button>
                        <ActionButton
                          size="sm"
                          variant="primary"
                          disabled={resolveAction.isRunning(`resolve:${issue.issue_id}`) || (!resolveReportId.trim() && !resolveBuildOpId.trim())}
                          onClick={() => void submitResolveRework(issue.issue_id)}
                        >
                          <span>{resolveAction.isRunning(`resolve:${issue.issue_id}`) ? "提交中…" : "确认关闭返工"}</span>
                        </ActionButton>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
