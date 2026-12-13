import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { codeOf, sessionChanged, taskPath } from "../api";
import { IconCheckCircle, IconEye, IconFileCheck, IconPlay, IconRefresh } from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge } from "./Primitives";
import { ReasoningEffortSelect, ServiceTierSelect } from "./ServiceTierField";
import { shortenId } from "../lib/format";
import { effectiveModelDefaults, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import type { AppNavigation } from "../lib/navigation";
import { ROLE_LABELS, statusInfo } from "../lib/status";
import type {
  ModelConfigCatalogView, ModelConfigView, ReasoningEffort, ReworkIssueView, Task, TaskReworkView,
} from "../types";
import type { Hub } from "../useHub";

const SOURCE_LABELS: Record<ReworkIssueView["source_kind"], string> = {
  review: "代码审查",
  verification: "正式验证",
  human_test: "人工测试",
};

type VerificationPhaseName = "baseline" | "seed" | "verify-persisted" | "not-ready";
const VERIFICATION_PHASES: { value: VerificationPhaseName; label: string }[] = [
  { value: "baseline", label: "baseline（基线空库）" },
  { value: "seed", label: "seed（写入种子）" },
  { value: "verify-persisted", label: "verify-persisted（重启后持久化核验）" },
  { value: "not-ready", label: "not-ready（失联/未就绪探针）" },
];
const LOOPBACK_URL_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]+)\/?$/i;
const SHA256_DIGEST_RE = /^sha256:[0-9a-f]{64}$/;

function isValidVerificationBaseUrl(value: string): boolean {
  const m = LOOPBACK_URL_RE.exec(value.trim());
  if (!m) return false;
  const port = Number(m[1]);
  return Number.isInteger(port) && port >= 1 && port <= 65535;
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
  onRunQueued: () => void;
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
  const [verificationReportId, setVerificationReportId] = useState("");
  const [roundId, setRoundId] = useState("verify-round-1");
  const [includeSetup, setIncludeSetup] = useState(true);
  const [setupPhase, setSetupPhase] = useState<VerificationPhaseName>("baseline");
  const [setupBaseUrl, setSetupBaseUrl] = useState("http://127.0.0.1:58080");
  const [setupEvidenceId, setSetupEvidenceId] = useState("");
  const [setupEvidenceRevision, setSetupEvidenceRevision] = useState("1");
  const [setupEvidenceAuthority, setSetupEvidenceAuthority] = useState("");
  const [setupEvidenceDigest, setSetupEvidenceDigest] = useState("");
  const [maxDuration, setMaxDuration] = useState(180);
  const [maxTokens, setMaxTokens] = useState(8192);
  const [perRequestCost, setPerRequestCost] = useState("2.0");
  const [humanMessage, setHumanMessage] = useState("");
  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);
  const [selectedConfigId, setSelectedConfigId] = useState("");
  const [selectedModelName, setSelectedModelName] = useState("");
  const [reasoningEffort, setReasoningEffort] = useState<"" | ReasoningEffort>("");
  const [serviceTier, setServiceTier] = useState("");
  const [launchError, setLaunchError] = useState("");
  const [launching, setLaunching] = useState(false);

  // Rework state
  const [rework, setRework] = useState<TaskReworkView | null>(null);
  const [reworkLoading, setReworkLoading] = useState(false);
  const [reworkError, setReworkError] = useState("");
  const [receiveMode, setReceiveMode] = useState<"review" | "verification">("review");
  const [receiveSourceId, setReceiveSourceId] = useState("");
  const [receiveError, setReceiveError] = useState("");
  const [resolvingIssueId, setResolvingIssueId] = useState<string | null>(null);
  const [resolveReportId, setResolveReportId] = useState("");
  const [resolveReviewRunId, setResolveReviewRunId] = useState("");
  const [resolveHumanSessionId, setResolveHumanSessionId] = useState("");
  const [resolveError, setResolveError] = useState("");

  useEffect(() => {
    if (initialResumeTarget) {
      setRole(initialResumeTarget.role);
      setResumeSessionId(initialResumeTarget.sessionId);
    }
  }, [initialResumeTarget?.role, initialResumeTarget?.sessionId]);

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

  const loadRework = () => {
    if (!canQuery) return;
    setReworkLoading(true);
    setReworkError("");
    void hub.query<TaskReworkView>(`${route}/rework`).then(
      value => { setRework(value); setReworkLoading(false); },
      reason => {
        setReworkLoading(false);
        if (!sessionChanged(reason)) setReworkError(codeOf(reason));
      },
    );
  };

  useEffect(() => {
    if (canQuery) loadRework();
  }, [task.task_id, hub.generation, canQuery]);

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
  const currencyMismatch = Boolean(
    !isContinuing
    && selectedModel
    && (selectedModel.pricing.basis === "custom" || selectedModel.pricing.basis === "official_snapshot")
    && selectedModel.pricing.currency !== currency,
  );
  const maxTokensExceeded = !isContinuing && (maxTokens < 1 || maxTokens > maxOutputLimit);

  useEffect(() => {
    if (!selectedModel || isContinuing) return;
    if (maxTokens > selectedModel.max_output_tokens) {
      setMaxTokens(selectedModel.max_output_tokens);
    }
    if (selectedModel.pricing.basis === "free" && perRequestCost === "2.0") {
      setPerRequestCost("0");
    }
  }, [selectedModel?.model_id, selectedModel?.max_output_tokens, selectedModel?.pricing.basis, isContinuing]);

  const setupBaseUrlInvalid = role === "verifier" && includeSetup && !isValidVerificationBaseUrl(setupBaseUrl);
  const setupEvidenceMissing = role === "verifier" && includeSetup && (!setupEvidenceId.trim() || !setupEvidenceRevision.trim());
  const setupDigestInvalid = Boolean(
    role === "verifier" && includeSetup && setupEvidenceDigest.trim() && !SHA256_DIGEST_RE.test(setupEvidenceDigest.trim()),
  );

  const reviewRunOptions = useMemo(
    () => agent.sessions
      .filter(s => s.policy?.role === "reviewer")
      .flatMap(s => s.runs.map(r => ({ run_id: r.run_id, state: r.state }))),
    [agent.sessions],
  );

  const canLaunchSpecialist = hub.can("task.command")
    && canRead
    && (role === "reviewer" || hub.can("fact.archive"))
    && taskProgressOpen
    && (isContinuing || (Boolean(selectedConfig && selectedModel) && !serviceTierInvalid && !currencyMismatch && !maxTokensExceeded))
    && Boolean(workItemId && candidateId.trim())
    && (role === "reviewer" || (Boolean(roundId.trim()) && !setupBaseUrlInvalid && !setupEvidenceMissing && !setupDigestInvalid));

  const launchDisabledReason = hub.whyCannot("task.command")
    ?? (!canRead ? "缺少 resource.read 或 operation.query 权限" : undefined)
    ?? (role === "verifier" ? hub.whyCannot("fact.archive") : undefined)
    ?? (!taskProgressOpen ? "当前 Task 不处于可推进状态（需进行中、输入有效且未关闭）" : undefined)
    ?? (!isContinuing && (!selectedConfig || !selectedModel) ? "尚无已启用的项目级或全局模型配置" : undefined)
    ?? (currencyMismatch ? `所选模型计价币种 (${selectedModel?.pricing.currency}) 与 Task 预算币种 (${currency}) 不一致` : undefined)
    ?? (maxTokensExceeded ? `输出 Token 上限须在 1～${maxOutputLimit.toLocaleString()} 之间` : undefined)
    ?? (!isContinuing && serviceTierInvalid ? "自定义服务档位标识格式无效" : undefined)
    ?? (!candidateId.trim() ? "请先填写候选版本 ID (candidate_id)" : undefined)
    ?? (role === "verifier" && !roundId.trim() ? "请填写验证轮次 round_id" : undefined)
    ?? (setupBaseUrlInvalid ? "验证服务 base_url 须为本机回环地址，如 http://127.0.0.1:58080" : undefined)
    ?? (setupEvidenceMissing ? "请填写 setup_evidence_ref 的证据对象 ID 与修订号" : undefined)
    ?? (setupDigestInvalid ? "setup_evidence_ref.digest 须为 sha256:<64位小写十六进制>" : undefined);

  const submitSpecialist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canLaunchSpecialist) return;
    setLaunchError("");
    setLaunching(true);
    const body: Record<string, unknown> = {
      ...version,
      work_item_id: isContinuing ? selectedResumeSession.work_item_id : workItemId,
      candidate_id: candidateId.trim(),
    };
    if (isContinuing) {
      body.session_id = selectedResumeSession.session_id;
      body.expected_session_version = selectedResumeSession.version;
    } else {
      body.max_duration_seconds = maxDuration;
      body.max_output_tokens = maxTokens;
      body.per_request_cost_upper_bound = perRequestCost.trim();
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
          phase: setupPhase,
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
    const outcome = await hub.command(targetRoute, body);
    setLaunching(false);
    if (outcome.ok) {
      setHumanMessage("");
      setResumeSessionId("");
      onClearResumeTarget?.();
      onRunQueued();
    } else if (outcome.error) {
      setLaunchError(outcome.error);
    }
  };

  const submitReceiveRework = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!receiveSourceId.trim()) return;
    setReceiveError("");
    const body: Record<string, unknown> = {
      ...version,
      ...(receiveMode === "review"
        ? { source_run_id: receiveSourceId.trim() }
        : { verification_report_id: receiveSourceId.trim() }),
    };
    const outcome = await hub.command(`${route}/rework/receive`, body);
    if (outcome.ok) {
      setReceiveSourceId("");
      loadRework();
    } else if (outcome.error) {
      setReceiveError(outcome.error);
    }
  };

  const submitResolveRework = async (issueId: string) => {
    if (!resolveReportId.trim()) return;
    setResolveError("");
    const body: Record<string, unknown> = {
      ...version,
      issue_id: issueId,
      verification_report_id: resolveReportId.trim(),
    };
    if (resolveReviewRunId.trim()) body.review_run_id = resolveReviewRunId.trim();
    if (resolveHumanSessionId.trim()) body.human_test_session_id = resolveHumanSessionId.trim();
    const outcome = await hub.command(`${route}/rework/resolve`, body);
    if (outcome.ok) {
      setResolvingIssueId(null);
      setResolveReportId("");
      setResolveReviewRunId("");
      setResolveHumanSessionId("");
      loadRework();
    } else if (outcome.error) {
      setResolveError(outcome.error);
    }
  };

  const issues = rework?.issues ?? [];
  const openCount = issues.filter(item => item.state !== "resolved").length;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Specialist Launch Card */}
      <form className="ch-card" onSubmit={submitSpecialist}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <strong style={{ fontSize: 13 }}>专家 Agent 独立执行（只读审查 / 独立验证）</strong>
            <span className="ch-muted">
              只读审查仅生成结构化问题清单，合并仍需单独审批；验证 Agent 在独立轮次内执行正式验收并登记报告。
            </span>
          </div>
          <div className="ch-btn-group">
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "reviewer" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("reviewer"); setResumeSessionId(""); setMaxDuration(180); onClearResumeTarget?.(); }}
            >
              <IconEye size={12} />
              <span>{ROLE_LABELS.reviewer}</span>
            </button>
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "verifier" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("verifier"); setResumeSessionId(""); setMaxDuration(300); onClearResumeTarget?.(); }}
            >
              <IconFileCheck size={12} />
              <span>{ROLE_LABELS.verifier}</span>
            </button>
          </div>
        </div>

        {resumableRoleSessions.length > 0 && (
          <label className="ch-field">
            <span className="ch-field-label">Session 启动方式（支持继续已有{ROLE_LABELS[role]} Session）</span>
            <select
              className="ch-select"
              value={selectedResumeSession?.session_id ?? ""}
              onChange={e => {
                setResumeSessionId(e.target.value);
                if (!e.target.value) onClearResumeTarget?.();
              }}
            >
              <option value="">新建 {ROLE_LABELS[role]} Session</option>
              {resumableRoleSessions.map(s => (
                <option key={s.session_id} value={s.session_id}>
                  继续 {shortenId(s.session_id, 14, 6)}（v{s.version} · {statusInfo(s.state).label} · {s.policy?.model_name ?? ""}）
                </option>
              ))}
            </select>
            {isContinuing && (
              <span className="ch-field-hint">
                继续执行会沿用原 Session 的模型与预算配置，需填写原绑定的 candidate_id{role === "verifier" ? " 与 round_id（可切换下一阶段的 setup）" : "（及原关联验证报告 ID）"}。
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
                  {item.goal}（{statusInfo(item.state).label} · {shortenId(item.work_item_id, 10, 4)}）
                </option>
              ))}
            </select>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">候选版本 ID (`candidate_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={candidateId}
              onChange={e => setCandidateId(e.target.value)}
              placeholder="例如 fixed-candidate-..."
              required
            />
          </label>
        </div>

        <div className={isContinuing ? "ch-form-row" : "ch-form-row-3"}>
          {role === "reviewer" ? (
            <label className="ch-field">
              <span className="ch-field-label">关联验证报告 ID（可选）</span>
              <input
                className="ch-input ch-input-mono"
                value={verificationReportId}
                onChange={e => setVerificationReportId(e.target.value)}
                placeholder="可留空"
              />
            </label>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">验证轮次 (`round_id`)</span>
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

        {role === "verifier" && (
          <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={includeSetup}
                onChange={e => setIncludeSetup(e.target.checked)}
              />
              <span>附加验证阶段准备信息（`setup`，执行 `verification.run_phase` 必需；仅汇总报告时可取消勾选）</span>
            </label>
            {includeSetup && (
              <>
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">准备阶段 (`setup.phase`)</span>
                    <select
                      className="ch-select"
                      value={setupPhase}
                      onChange={e => setSetupPhase(e.target.value as VerificationPhaseName)}
                    >
                      {VERIFICATION_PHASES.map(p => (
                        <option key={p.value} value={p.value}>{p.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">目标服务本地地址 (`setup.base_url`)</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupBaseUrl}
                      onChange={e => setSetupBaseUrl(e.target.value)}
                      placeholder="http://127.0.0.1:58080"
                      required
                    />
                  </label>
                </div>
                <div className="ch-form-row-3">
                  <label className="ch-field">
                    <span className="ch-field-label">准备证据 ID (`setup_evidence_ref.object_id`)</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupEvidenceId}
                      onChange={e => setSetupEvidenceId(e.target.value)}
                      placeholder="例如 env-setup-ev-1"
                      required
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">证据修订 (`revision`)</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupEvidenceRevision}
                      onChange={e => setSetupEvidenceRevision(e.target.value)}
                      placeholder="1"
                      required
                    />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">证据来源 (`authority`，可选)</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={setupEvidenceAuthority}
                      onChange={e => setSetupEvidenceAuthority(e.target.value)}
                      placeholder="可留空"
                    />
                  </label>
                </div>
                <label className="ch-field">
                  <span className="ch-field-label">证据摘要 (`digest`，可选 `sha256:...`)</span>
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
        )}

        {!isContinuing && (
          <>
            <div className="ch-form-row">
              <ReasoningEffortSelect
                label="推理强度（Reasoning Effort）"
                value={reasoningEffort}
                onChange={setReasoningEffort}
                emptyLabel={`跟随默认（当前：${reasoningEffortLabel(modelDefaults.reasoningEffort)}）`}
              />
              <ServiceTierSelect
                label="服务档位（Service Tier）"
                value={serviceTier}
                onChange={setServiceTier}
                apiProtocol={selectedConfig?.api_protocol}
                emptyLabel={`跟随默认（当前：${serviceTierLabel(modelDefaults.serviceTier)}）`}
              />
            </div>

            <div className="ch-form-row-3">
              <label className="ch-field">
                <span className="ch-field-label">时长上限（秒）</span>
                <input className="ch-input ch-input-mono" type="number" min={1} max={86400} value={maxDuration}
                  onChange={e => setMaxDuration(Number(e.target.value))} required />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">输出 Token 上限（≤ {maxOutputLimit.toLocaleString()}）</span>
                <input className="ch-input ch-input-mono" type="number" min={1} max={maxOutputLimit} value={maxTokens}
                  onChange={e => setMaxTokens(Number(e.target.value))} required />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">单次预留上限（{currency}）</span>
                <input className="ch-input ch-input-mono" value={perRequestCost}
                  onChange={e => setPerRequestCost(e.target.value)} required />
              </label>
            </div>

            {currencyMismatch && (
              <Callout tone="warn">
                所选模型计价币种（{selectedModel?.pricing.currency}）与当前 Task 预算币种（{currency}）不一致，请改选同币种、免费或未定价模型。
              </Callout>
            )}
          </>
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

        {launchError && <ErrorNotice code={launchError} prefix="专家 Agent 启动失败" />}

        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <ActionButton type="submit" variant="primary" disabled={launching || !canLaunchSpecialist} disabledReason={launchDisabledReason}>
            <IconPlay size={12} />
            <span>
              {launching
                ? "提交中…"
                : isContinuing
                  ? `继续${ROLE_LABELS[role]} Session`
                  : role === "reviewer" ? "启动只读审查 Run" : "启动独立验证 Run"}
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
          <span style={{ fontSize: 12, fontWeight: 600 }}>从审查 Run 或验证报告接收返工</span>
          <div className="ch-form-row-3">
            <select className="ch-select" value={receiveMode} onChange={e => setReceiveMode(e.target.value as "review" | "verification")}>
              <option value="review">按审查 Run ID 接收</option>
              <option value="verification">按验证报告 ID 接收</option>
            </select>
            <input
              className="ch-input ch-input-mono"
              value={receiveSourceId}
              onChange={e => setReceiveSourceId(e.target.value)}
              placeholder={receiveMode === "review" ? "输入 reviewer run_id" : "输入 verification_report_id"}
              required
            />
            <ActionButton
              type="submit"
              disabled={!hub.can("task.command") || !taskProgressOpen || !receiveSourceId.trim()}
              disabledReason={hub.whyCannot("task.command") ?? (!taskProgressOpen ? "Task 当前不可推进" : undefined)}
            >
              <span>登记返工</span>
            </ActionButton>
          </div>
          {receiveMode === "review" && reviewRunOptions.length > 0 && (
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", fontSize: 12 }}>
              <span className="ch-muted">快捷填入审查 Run：</span>
              {reviewRunOptions.map(opt => (
                <button
                  key={opt.run_id}
                  type="button"
                  className="ch-preset-btn"
                  onClick={() => setReceiveSourceId(opt.run_id)}
                >
                  {shortenId(opt.run_id, 14, 4)} ({statusInfo(opt.state).label})
                </button>
              ))}
            </div>
          )}
          {receiveError && <ErrorNotice code={receiveError} prefix="接收返工失败" />}
        </form>

        {reworkError && <ErrorNotice code={reworkError} prefix="返工列表查询失败" />}
        {resolveError && <ErrorNotice code={resolveError} prefix="关闭返工失败" />}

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
                        disabledReason={hub.whyCannot("task.command") ?? (!taskProgressOpen ? "Task 当前不可推进" : undefined)}
                        onClick={() => setResolvingIssueId(isResolving ? null : issue.issue_id)}
                      >
                        <span>{isResolving ? "收起关闭表单" : "提交关闭证据"}</span>
                      </ActionButton>
                    )}
                  </div>
                  <div style={{ fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>{issue.reason}</div>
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
                  {isResolving && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
                      <Callout tone="info">关闭返工须绑定新的已通过验证报告（若来源为审查或人测，按需补充复审 Run 或人测 Session）。</Callout>
                      <div className="ch-form-row-3">
                        <input
                          className="ch-input ch-input-mono"
                          placeholder="新验证报告 ID (必填)"
                          value={resolveReportId}
                          onChange={e => setResolveReportId(e.target.value)}
                        />
                        <input
                          className="ch-input ch-input-mono"
                          placeholder="复审 Run ID (可选)"
                          value={resolveReviewRunId}
                          onChange={e => setResolveReviewRunId(e.target.value)}
                        />
                        <input
                          className="ch-input ch-input-mono"
                          placeholder="人测 Session ID (可选)"
                          value={resolveHumanSessionId}
                          onChange={e => setResolveHumanSessionId(e.target.value)}
                        />
                      </div>
                      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                        <button type="button" className="ch-btn ch-btn-sm" onClick={() => setResolvingIssueId(null)}>取消</button>
                        <ActionButton
                          size="sm"
                          variant="primary"
                          disabled={!resolveReportId.trim()}
                          onClick={() => void submitResolveRework(issue.issue_id)}
                        >
                          <span>确认关闭返工</span>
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
