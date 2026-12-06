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

export function AgentSpecialistAndRework({
  hub,
  task,
  nav,
  agent,
  version,
  currency,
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
  const [role, setRole] = useState<"reviewer" | "verifier">("reviewer");
  const [workItemId, setWorkItemId] = useState(agent.work_items[0]?.work_item_id ?? "");
  const [candidateId, setCandidateId] = useState("");
  const [verificationReportId, setVerificationReportId] = useState("");
  const [roundId, setRoundId] = useState("verify-round-1");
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
    && Boolean(selectedConfig && selectedModel)
    && !serviceTierInvalid
    && Boolean(workItemId && candidateId.trim())
    && (role === "reviewer" || Boolean(roundId.trim()));

  const launchDisabledReason = hub.whyCannot("task.command")
    ?? (!canRead ? "缺少 resource.read 或 operation.query 权限" : undefined)
    ?? (role === "verifier" ? hub.whyCannot("fact.archive") : undefined)
    ?? (!taskProgressOpen ? "当前 Task 不处于可推进状态（需进行中、输入有效且未关闭）" : undefined)
    ?? (!selectedConfig || !selectedModel ? "尚无已启用的项目级或全局模型配置" : undefined)
    ?? (serviceTierInvalid ? "自定义服务档位标识格式无效" : undefined)
    ?? (!candidateId.trim() ? "请先填写已固定的 candidate_id" : undefined)
    ?? (role === "verifier" && !roundId.trim() ? "请填写验证轮次 round_id" : undefined);

  const submitSpecialist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canLaunchSpecialist) return;
    setLaunchError("");
    setLaunching(true);
    const body: Record<string, unknown> = {
      ...version,
      work_item_id: workItemId,
      candidate_id: candidateId.trim(),
      max_duration_seconds: maxDuration,
      max_output_tokens: maxTokens,
      per_request_cost_upper_bound: perRequestCost.trim(),
    };
    if (role === "reviewer" && verificationReportId.trim()) {
      body.verification_report_id = verificationReportId.trim();
    }
    if (role === "verifier") {
      body.round_id = roundId.trim();
    }
    if (selectedConfig) body.model_config_id = selectedConfig.config_id;
    if (selectedModel) body.model_name = selectedModel.model_id;
    if (reasoningEffort) body.reasoning_effort = reasoningEffort;
    if (trimmedServiceTier) body.service_tier = trimmedServiceTier;
    if (humanMessage.trim()) body.human_message = humanMessage.trim();

    const targetRoute = role === "reviewer" ? `${route}/review-runs` : `${route}/verification-runs`;
    const outcome = await hub.command(targetRoute, body);
    setLaunching(false);
    if (outcome.ok) {
      setHumanMessage("");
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
            <strong style={{ fontSize: 13 }}>专家 Agent 独立执行（只读审查 / 受控验证）</strong>
            <span className="ch-muted">
              只读审查仅产出结构化发现，不可替代合并审批；验证 Agent 在受控轮次内执行正式验收并登记报告。
            </span>
          </div>
          <div className="ch-btn-group">
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "reviewer" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("reviewer"); setMaxDuration(180); }}
            >
              <IconEye size={12} />
              <span>{ROLE_LABELS.reviewer}</span>
            </button>
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${role === "verifier" ? "ch-btn-primary" : ""}`}
              onClick={() => { setRole("verifier"); setMaxDuration(300); }}
            >
              <IconFileCheck size={12} />
              <span>{ROLE_LABELS.verifier}</span>
            </button>
          </div>
        </div>

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">目标工作项</span>
            <select className="ch-select" value={workItemId} onChange={e => setWorkItemId(e.target.value)} required>
              {agent.work_items.map(item => (
                <option key={item.work_item_id} value={item.work_item_id}>
                  {item.goal}（{statusInfo(item.state).label} · {shortenId(item.work_item_id, 10, 4)}）
                </option>
              ))}
            </select>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">固定候选 ID (`candidate_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={candidateId}
              onChange={e => setCandidateId(e.target.value)}
              placeholder="例如 candidate-..."
              required
            />
          </label>
        </div>

        <div className="ch-form-row-3">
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
              <span className="ch-field-label">受控验证轮次 (`round_id`)</span>
              <input
                className="ch-input ch-input-mono"
                value={roundId}
                onChange={e => setRoundId(e.target.value)}
                placeholder="verify-round-1"
                required
              />
            </label>
          )}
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
        </div>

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
            <span className="ch-field-label">输出 Token 上限</span>
            <input className="ch-input ch-input-mono" type="number" min={1} max={1000000} value={maxTokens}
              onChange={e => setMaxTokens(Number(e.target.value))} required />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">单次预留上限（{currency}）</span>
            <input className="ch-input ch-input-mono" value={perRequestCost}
              onChange={e => setPerRequestCost(e.target.value)} required />
          </label>
        </div>

        <label className="ch-field">
          <span className="ch-field-label">审查 / 验证补充关注点（可选）</span>
          <input
            className="ch-input"
            maxLength={4096}
            placeholder={role === "reviewer" ? "例如：重点检查鉴权边界与事务异常回滚" : "例如：说明本轮重点核验项"}
            value={humanMessage}
            onChange={e => setHumanMessage(e.target.value)}
          />
        </label>

        {launchError && <ErrorNotice code={launchError} prefix="专家 Agent 启动失败" />}

        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <ActionButton type="submit" variant="primary" disabled={launching || !canLaunchSpecialist} disabledReason={launchDisabledReason}>
            <IconPlay size={12} />
            <span>{launching ? "提交中…" : role === "reviewer" ? "启动只读审查 Run" : "启动受控验证 Run"}</span>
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
