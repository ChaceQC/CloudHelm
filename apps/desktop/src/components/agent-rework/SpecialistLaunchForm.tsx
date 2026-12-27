import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId } from "../../lib/format";
import { ROLE_LABELS, statusInfo } from "../../lib/status";
import type { ModelConfigCatalogView, ModelConfigView, PendingCommand, ReasoningEffort } from "../../types";
import type { Hub } from "../../useHub";
import { IconEye, IconFileCheck, IconPlay } from "../Icons";
import { ActionButton, ErrorNotice } from "../Primitives";
import { buildSpecialistPayload, getSpecialistLaunchBlockReason, listResumableRoleSessions, type SelectOption, type SetupEvidenceOption } from "./reworkOptions";
import { ResumableSpecialistSelect, SpecialistModelAdvancedFields, SpecialistModelConfigPickers } from "./SpecialistModelFields";
import { CHECK_STEP_PATTERN, isValidLoopbackUrl, SHA256_DIGEST_RE, VerifierSetupFields } from "./VerifierSetupFields";

export interface SpecialistLaunchFormProps {
  hub: Hub;
  taskId: string;
  agent: AgentSummary;
  currency: string;
  canRead: boolean;
  taskProgressOpen: boolean;
  role: "reviewer" | "verifier";
  onRoleChange: (next: "reviewer" | "verifier") => void;
  initialResumeTarget?: { role: "reviewer" | "verifier"; sessionId: string } | null;
  onClearResumeTarget?: () => void;
  catalog: ModelConfigCatalogView | null;
  availableConfigs: ModelConfigView[];
  candidateOptions: SelectOption[];
  verificationOptions: SelectOption[];
  setupEvidenceOptions: SetupEvidenceOption[];
  launching: boolean;
  launchError: string;
  launchPending: PendingCommand | null;
  onRetryPending: () => void;
  onSubmit: (targetRole: "reviewer" | "verifier", body: Record<string, unknown>) => Promise<boolean>;
}

export function SpecialistLaunchForm(props: SpecialistLaunchFormProps) {
  const {
    hub, taskId, agent, currency, canRead, taskProgressOpen, role, onRoleChange,
    initialResumeTarget, onClearResumeTarget, catalog, availableConfigs, candidateOptions,
    verificationOptions, setupEvidenceOptions, launching, launchError, launchPending,
    onRetryPending, onSubmit,
  } = props;
  const [resumeSessionId, setResumeSessionId] = useState(initialResumeTarget?.sessionId ?? "");
  const [workItemId, setWorkItemId] = useState(agent.work_items[0]?.work_item_id ?? "");
  const [candidateId, setCandidateId] = useState("");
  const [manualCandidate, setManualCandidate] = useState(false);
  const [verificationReportId, setVerificationReportId] = useState("");
  const [manualVerificationReport, setManualVerificationReport] = useState(false);
  const [roundId, setRoundId] = useState("verify-round-1");
  const [includeSetup, setIncludeSetup] = useState(true);
  const [setupStep, setSetupStep] = useState("commands");
  const [setupBaseUrl, setSetupBaseUrl] = useState("http://127.0.0.1:58080");
  const [selectedSetupEvidenceKey, setSelectedSetupEvidenceKey] = useState("");
  const [manualSetupEvidence, setManualSetupEvidence] = useState(false);
  const [setupEvidenceId, setSetupEvidenceId] = useState("");
  const [setupEvidenceRevision, setSetupEvidenceRevision] = useState("1");
  const [setupEvidenceAuthority, setSetupEvidenceAuthority] = useState("");
  const [setupEvidenceDigest, setSetupEvidenceDigest] = useState("");
  const [maxTokensText, setMaxTokensText] = useState("8192");
  const [humanMessage, setHumanMessage] = useState("");
  const [selectedConfigId, setSelectedConfigId] = useState("");
  const [selectedModelName, setSelectedModelName] = useState("");
  const [reasoningEffort, setReasoningEffort] = useState<"" | ReasoningEffort>("");
  const [serviceTier, setServiceTier] = useState("");

  useEffect(() => {
    setCandidateId("");
    setVerificationReportId("");
    setSelectedSetupEvidenceKey("");
    setSetupEvidenceId("");
  }, [taskId]);

  useEffect(() => {
    if (initialResumeTarget) {
      onRoleChange(initialResumeTarget.role);
      setResumeSessionId(initialResumeTarget.sessionId);
    }
  }, [initialResumeTarget?.role, initialResumeTarget?.sessionId]);

  useEffect(() => {
    if (catalog?.effective_default && !selectedConfigId) {
      setSelectedConfigId(catalog.effective_default.config_id);
      setSelectedModelName(catalog.effective_default.model_name);
    }
  }, [catalog, selectedConfigId]);

  useEffect(() => {
    if (!manualCandidate && !candidateId && candidateOptions.length > 0) setCandidateId(candidateOptions[0].value);
  }, [manualCandidate, candidateId, candidateOptions]);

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
    setSetupEvidenceId(matched?.object_id ?? "");
    setSetupEvidenceRevision(matched?.revision ?? "1");
    setSetupEvidenceAuthority(matched?.authority ?? "");
    setSetupEvidenceDigest(matched?.digest ?? "");
  };

  const resumableRoleSessions = useMemo(() => listResumableRoleSessions(agent, role), [agent, role]);
  const selectedResumeSession = useMemo(
    () => resumableRoleSessions.find(s => s.session_id === resumeSessionId) ?? null,
    [resumableRoleSessions, resumeSessionId],
  );
  const isContinuing = selectedResumeSession !== null;

  useEffect(() => {
    if (selectedResumeSession?.work_item_id) setWorkItemId(selectedResumeSession.work_item_id);
    else if (!workItemId && agent.work_items[0]) setWorkItemId(agent.work_items[0].work_item_id);
  }, [selectedResumeSession?.session_id, selectedResumeSession?.work_item_id, agent.work_items, workItemId]);

  const selectedConfig = availableConfigs.find(i => i.config_id === selectedConfigId) ?? availableConfigs[0] ?? null;
  const selectedModel = selectedConfig?.models.find(i => i.model_id === selectedModelName) ?? selectedConfig?.models[0] ?? null;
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

  const launchDisabledReason = getSpecialistLaunchBlockReason({
    commandReason: hub.whyCannot("task.command"),
    archiveReason: hub.whyCannot("fact.archive"),
    canRead,
    role,
    taskProgressOpen,
    isContinuing,
    hasModelSelection: Boolean(selectedConfig && selectedModel),
    currencyMismatch,
    modelCurrency: selectedModel?.pricing.currency,
    taskCurrency: currency,
    maxTokensExceeded,
    maxOutputLimit,
    serviceTierInvalid,
    workItemId,
    candidateId,
    roundId,
    setupStepInvalid: role === "verifier" && includeSetup && !CHECK_STEP_PATTERN.test(setupStep.trim()),
    setupBaseUrlInvalid: role === "verifier" && includeSetup && !isValidLoopbackUrl(setupBaseUrl),
    setupEvidenceMissing: role === "verifier" && includeSetup && (!setupEvidenceId.trim() || !setupEvidenceRevision.trim()),
    setupDigestInvalid: Boolean(role === "verifier" && includeSetup && setupEvidenceDigest.trim() && !SHA256_DIGEST_RE.test(setupEvidenceDigest.trim())),
  });

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (launchDisabledReason || launching) return;
    const body = buildSpecialistPayload({
      role,
      isContinuing,
      resumeSessionId: selectedResumeSession?.session_id,
      resumeSessionVersion: selectedResumeSession?.version,
      resumeWorkItemId: selectedResumeSession?.work_item_id,
      workItemId,
      candidateId,
      verificationReportId,
      roundId,
      includeSetup,
      setupStep,
      setupBaseUrl,
      setupEvidenceId,
      setupEvidenceRevision,
      setupEvidenceAuthority,
      setupEvidenceDigest,
      parsedMaxTokens,
      configId: selectedConfig?.config_id,
      modelId: selectedModel?.model_id,
      reasoningEffort,
      serviceTier: trimmedServiceTier,
      humanMessage,
    });
    const ok = await onSubmit(role, body);
    if (ok) {
      setHumanMessage("");
      setResumeSessionId("");
      onClearResumeTarget?.();
    }
  };

  const retryBusy = launchPending ? hub.isBusy(`retry:${launchPending.idempotency_key}`) : false;

  return (
    <form className="ch-stack" onSubmit={handleSubmit}>
      <div className="ch-row-between ch-row-wrap">
        <strong>发起只读审查或独立验收</strong>
        <div className="ch-btn-group">
          <button type="button" className={`ch-btn ch-btn-sm ${role === "reviewer" ? "ch-btn-primary" : ""}`} onClick={() => { onRoleChange("reviewer"); setResumeSessionId(""); onClearResumeTarget?.(); }}>
            <IconEye size={12} /><span>{ROLE_LABELS.reviewer}</span>
          </button>
          <button type="button" className={`ch-btn ch-btn-sm ${role === "verifier" ? "ch-btn-primary" : ""}`} onClick={() => { onRoleChange("verifier"); setResumeSessionId(""); onClearResumeTarget?.(); }}>
            <IconFileCheck size={12} /><span>{ROLE_LABELS.verifier}</span>
          </button>
        </div>
      </div>

      <ResumableSpecialistSelect
        role={role}
        sessions={resumableRoleSessions}
        selectedSessionId={selectedResumeSession?.session_id ?? ""}
        onSelectSession={next => {
          setResumeSessionId(next);
          if (!next) onClearResumeTarget?.();
        }}
      />

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">目标工作项</span>
          <select className="ch-select" value={workItemId} onChange={e => setWorkItemId(e.target.value)} disabled={isContinuing} required>
            {agent.work_items.map(item => (
              <option key={item.work_item_id} value={item.work_item_id}>
                {item.goal}（{statusInfo(item.state).label} · {shortenId(item.work_item_id, 8, 4)}）
              </option>
            ))}
          </select>
        </label>

        <div className="ch-field">
          <div className="ch-row-between">
            <span className="ch-field-label">候选版本</span>
            <label className="ch-manual-toggle">
              <input type="checkbox" checked={manualCandidate} onChange={e => setManualCandidate(e.target.checked)} />
              <span>手动输入 ID</span>
            </label>
          </div>
          {!manualCandidate && candidateOptions.length > 0 ? (
            <select className="ch-select" value={candidateOptions.some(o => o.value === candidateId) ? candidateId : ""} onChange={e => setCandidateId(e.target.value)} required>
              <option value="" disabled>请选择候选版本</option>
              {candidateOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
            </select>
          ) : (
            <input className="ch-input ch-input-mono" value={candidateId} onChange={e => setCandidateId(e.target.value)} placeholder="例如 fixed-candidate-..." required />
          )}
        </div>
      </div>

      <div className={isContinuing ? "ch-form-row" : "ch-form-row-3"}>
        {role === "reviewer" ? (
          <div className="ch-field">
            <div className="ch-row-between">
              <span className="ch-field-label">关联验收报告（可选）</span>
              <label className="ch-manual-toggle">
                <input type="checkbox" checked={manualVerificationReport} onChange={e => setManualVerificationReport(e.target.checked)} />
                <span>手动输入 ID</span>
              </label>
            </div>
            {!manualVerificationReport ? (
              <select className="ch-select" value={verificationOptions.some(o => o.value === verificationReportId) ? verificationReportId : ""} onChange={e => setVerificationReportId(e.target.value)}>
                <option value="">不关联验收报告</option>
                {verificationOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            ) : (
              <input className="ch-input ch-input-mono" value={verificationReportId} onChange={e => setVerificationReportId(e.target.value)} placeholder="可留空" />
            )}
          </div>
        ) : (
          <label className="ch-field">
            <span className="ch-field-label">验收轮次</span>
            <input className="ch-input ch-input-mono" value={roundId} onChange={e => setRoundId(e.target.value)} placeholder="verify-round-1" required />
          </label>
        )}

        {!isContinuing && (
          <SpecialistModelConfigPickers
            availableConfigs={availableConfigs}
            selectedConfig={selectedConfig}
            selectedModel={selectedModel}
            onSelectConfig={(id, defaultModel) => {
              setSelectedConfigId(id);
              if (defaultModel) setSelectedModelName(defaultModel);
            }}
            onSelectModel={setSelectedModelName}
          />
        )}
      </div>

      {role === "verifier" && (
        <VerifierSetupFields
          includeSetup={includeSetup} onIncludeSetupChange={setIncludeSetup}
          setupStep={setupStep} onSetupStepChange={setSetupStep}
          setupBaseUrl={setupBaseUrl} onSetupBaseUrlChange={setSetupBaseUrl}
          manualSetupEvidence={manualSetupEvidence} onManualSetupEvidenceChange={setManualSetupEvidence}
          setupEvidenceOptions={setupEvidenceOptions} selectedSetupEvidenceKey={selectedSetupEvidenceKey} onSelectSetupEvidence={applySetupEvidenceOption}
          setupEvidenceId={setupEvidenceId} onSetupEvidenceIdChange={setSetupEvidenceId}
          setupEvidenceRevision={setupEvidenceRevision} onSetupEvidenceRevisionChange={setSetupEvidenceRevision}
          setupEvidenceAuthority={setupEvidenceAuthority} onSetupEvidenceAuthorityChange={setSetupEvidenceAuthority}
          setupEvidenceDigest={setupEvidenceDigest} onSetupEvidenceDigestChange={setSetupEvidenceDigest}
        />
      )}

      <label className="ch-field">
        <span className="ch-field-label">审查 / 验收补充关注点（可选）</span>
        <input className="ch-input" maxLength={4096} placeholder={role === "reviewer" ? "例如：重点检查鉴权逻辑与事务异常回滚" : "例如：说明本轮重点核验项"} value={humanMessage} onChange={e => setHumanMessage(e.target.value)} />
      </label>

      {!isContinuing && (
        <SpecialistModelAdvancedFields
          selectedConfig={selectedConfig}
          selectedModel={selectedModel}
          currency={currency}
          currencyMismatch={currencyMismatch}
          advancedHasError={advancedHasError}
          maxOutputLimit={maxOutputLimit}
          maxTokensText={maxTokensText}
          onMaxTokensChange={setMaxTokensText}
          reasoningEffort={reasoningEffort}
          onReasoningEffortChange={setReasoningEffort}
          serviceTier={serviceTier}
          onServiceTierChange={setServiceTier}
        />
      )}

      {launchError && (
        <ErrorNotice code={launchError} prefix="专家 Agent 启动失败" action={launchPending ? <button type="button" className="ch-btn ch-btn-sm" disabled={retryBusy} onClick={onRetryPending}>{retryBusy ? "核对中…" : "核对结果"}</button> : undefined} />
      )}

      <div className="ch-row-end">
        <ActionButton type="submit" variant="primary" disabled={launching || Boolean(launchDisabledReason)} disabledReason={launchDisabledReason}>
          <IconPlay size={12} />
          <span>{launching ? "提交中…" : isContinuing ? `继续${ROLE_LABELS[role]}会话` : role === "reviewer" ? "启动只读审查" : "启动独立验收"}</span>
        </ActionButton>
      </div>
    </form>
  );
}
