import { useEffect, useMemo, useState } from "react";
import { taskPath } from "./api";
import { IconCheck, IconChevronDown, IconEye, IconPlus, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge } from "./components/Primitives";
import { StandalonePreviewCard } from "./components/StandalonePreviewCard";
import { HumanTestRound } from "./HumanTestRound";
import { shortenId } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { formatPreviewEntrySummary, PREVIEW_MODE_LABELS, PREVIEW_START_HINTS, useProjectPreview } from "./lib/preview";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import "./styles/phase4-merge-test.css";
import type { HumanTestOptions, HumanTestSession, Task } from "./types";
import type { Hub } from "./useHub";

const taskGuard = (task: Task) => ({
  expected_version: task.version,
  expected_control_revision: task.control_revision,
  expected_input_validity_revision: task.input_validity_revision,
});

type StepState = "done" | "active" | "pending";

export function HumanTestPanel({ hub, task, nav }: { hub: Hub; task: Task; nav: AppNavigation }) {
  const identity = hub.identity?.session_id ?? "";
  const currentUserId = hub.identity?.user_id ?? "";
  const project = hub.snapshot?.project.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const route = taskPath(task.task_id);

  const sessionsResetKey = JSON.stringify([hub.generation ?? "", identity, project, task.task_id]);
  const optionsResetKey = JSON.stringify([
    sessionsResetKey,
    task.version,
    task.control_revision,
    task.input_validity_revision,
  ]);

  const [startFormOpen, setStartFormOpen] = useState(false);
  const [candidate, setCandidate] = useState("");
  const [testerIdInput, setTesterIdInput] = useState("");
  const [manualTesterMode, setManualTesterMode] = useState(false);
  const [selectedSessionId, setSelectedSession] = useState("");
  const [manualRefreshing, setManualRefreshing] = useState(false);
  const [tempPreviewOpen, setTempPreviewOpen] = useState(false);

  const startAction = useCommandAction(hub);

  const sessionsQuery = useScopedQuery<HumanTestSession[]>({
    hub,
    route: `${route}/human-tests`,
    enabled: Boolean(identity && project && canRead),
    resetKey: sessionsResetKey,
    deps: [task.version, task.control_revision, task.input_validity_revision, hub.domainRevs.tasks],
  });

  const optionsQuery = useScopedQuery<HumanTestOptions>({
    hub,
    route: `${route}/human-test-options`,
    enabled: Boolean(canRead && hub.connection === "live"),
    resetKey: optionsResetKey,
    deps: [hub.domainRevs.tasks],
  });

  useEffect(() => {
    setStartFormOpen(false);
    setCandidate("");
    setTesterIdInput("");
    setManualTesterMode(false);
    setSelectedSession("");
    setManualRefreshing(false);
    setTempPreviewOpen(false);
    startAction.clearError();
  }, [sessionsResetKey]);

  useEffect(() => {
    if (!sessionsQuery.loading && !sessionsQuery.refreshing) {
      setManualRefreshing(false);
    }
  }, [sessionsQuery.loading, sessionsQuery.refreshing]);

  useEffect(() => {
    const list = sessionsQuery.data;
    if (!list || list.length === 0) return;
    setSelectedSession(prev => (prev && list.some(s => s.session_id === prev) ? prev : list[0].session_id));
  }, [sessionsQuery.data]);

  const currentOptions = optionsQuery.data ?? null;
  const availableTesters = currentOptions?.available_testers ?? [];

  // 默认选中当前用户（优先在 available_testers 中匹配），否则按服务端默认 tester_id 或首位可选测试人
  useEffect(() => {
    if (!currentOptions) return;
    const testers = currentOptions.available_testers ?? [];
    setTesterIdInput(prev => {
      if (prev.trim()) return prev;
      if (currentUserId && testers.some(t => t.user_id === currentUserId)) return currentUserId;
      if (currentOptions.tester_id && (testers.length === 0 || testers.some(t => t.user_id === currentOptions.tester_id))) {
        return currentOptions.tester_id;
      }
      if (testers.length > 0) return testers[0].user_id;
      return currentOptions.tester_id || currentUserId || "";
    });
    setCandidate(prev => {
      if (prev && currentOptions.candidates.some(c => c.candidate_id === prev)) return prev;
      return currentOptions.candidates.length === 1 ? currentOptions.candidates[0].candidate_id : "";
    });
  }, [currentOptions, currentUserId]);

  const current = canRead ? (sessionsQuery.data ?? null) : null;
  const selectedSession = current?.find(session => session.session_id === selectedSessionId) ?? current?.[0];
  const selectedCandidate = currentOptions?.candidates.find(item => item.candidate_id === candidate);
  const selectedIsArtifactReview = selectedCandidate?.verification_mode === "artifact_review";
  const selectedIsApiPreview = selectedCandidate?.preview_mode === "api_http";
  const blocker = currentOptions?.unavailable_reason;
  const skipOnly = !!blocker && !!currentOptions?.skip_allowed && !!currentOptions.candidates.length;
  const prepareDisabled = hub.whyCannot("operation.query")
    ?? (blocker && !skipOnly ? PREVIEW_START_HINTS[blocker] ?? "当前无法发起人工测试"
      : !skipOnly && selectedCandidate && !selectedIsArtifactReview ? hub.whyCannot("operation.request") : undefined);
  const sourcePreview = useProjectPreview(hub, currentOptions?.candidates.length === 0
    && task.declaration.source_ref.authority === "projects" ? task.declaration.source_ref : undefined);
  const noPreview = currentOptions?.candidates.length
    ? currentOptions.candidates.every(item => item.preview_mode === "none")
    : sourcePreview.preview?.mode === "none" || (current?.[0]?.verification_mode === "artifact_review"
      && current[0].input_validity_revision === task.input_validity_revision);
  const active = current?.some(item => ["preparing", "awaiting_human", "testing"].includes(item.state));

  const startLockKey = `human-test:${task.task_id}:start`;
  const starting = startAction.isRunning("start");
  const activeStartPending = startAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === startAction.pendingConflict?.idempotency_key)
    ? startAction.pendingConflict
    : null;

  const hasSessions = current !== null;
  const canStart = hub.can("task.command", startLockKey) && hasSessions && !active
    && ((task.state === "active" && !task.ordinary_progress_closed) || task.state === "completed")
    && task.input_status === "valid" && !task.cancellation;

  const startDisabledReason = hub.whyCannot("task.command", startLockKey)
    ?? (active ? "当前已有进行中的人工测试轮次"
      : !hasSessions ? (sessionsQuery.loading ? "正在加载人工测试记录" : "尚未加载人工测试记录")
        : task.input_status !== "valid" ? "当前输入尚未确认有效"
          : task.cancellation ? "任务已请求取消" : undefined);

  // 无历史轮次且可以启动时，直接展开步骤 ① 表单，减少一次多余点击
  const showStartCard = startFormOpen || (current !== null && current.length === 0 && canStart);

  // 计算 3 步向导当前状态
  const wizardSteps = useMemo((): Array<{ num: number; title: string; sub: string; state: StepState }> => {
    const step2Title = noPreview ? "核对产物与验收报告" : "打开预览并体验";
    const step2Sub = noPreview ? "确认改动与验收结果" : "在隔离窗口中验证功能";
    if (showStartCard || !selectedSession) {
      return [
        { num: 1, title: "选择候选并启动测试", sub: "指定测试人与候选版本", state: "active" },
        { num: 2, title: step2Title, sub: step2Sub, state: "pending" },
        { num: 3, title: "提交测试结论", sub: "通过、需修改或按策略跳过", state: "pending" },
      ];
    }
    if (selectedSession.conclusion || selectedSession.state === "completed") {
      return [
        { num: 1, title: "选择候选并启动测试", sub: "已完成启动", state: "done" },
        { num: 2, title: step2Title, sub: "已完成体验", state: "done" },
        { num: 3, title: "提交测试结论", sub: "已记录最终结论", state: "done" },
      ];
    }
    if (selectedSession.state === "testing") {
      return [
        { num: 1, title: "选择候选并启动测试", sub: "已完成启动", state: "done" },
        { num: 2, title: step2Title, sub: "测试体验进行中", state: "done" },
        { num: 3, title: "提交测试结论", sub: "体验完成后提交结论", state: "active" },
      ];
    }
    if (selectedSession.state === "preparing" || selectedSession.state === "awaiting_human") {
      return [
        { num: 1, title: "选择候选并启动测试", sub: "已完成启动", state: "done" },
        { num: 2, title: step2Title, sub: selectedSession.state === "preparing" ? "正在准备环境…" : "环境已就绪，等待体验", state: "active" },
        { num: 3, title: "提交测试结论", sub: "体验完成后提交结论", state: "pending" },
      ];
    }
    return [
      { num: 1, title: "选择候选并启动测试", sub: "本轮已结束", state: "done" },
      { num: 2, title: step2Title, sub: selectedSession.state === "expired" ? "本轮已过期" : "本轮已取消", state: "pending" },
      { num: 3, title: "提交测试结论", sub: "可开启新一轮测试", state: "pending" },
    ];
  }, [showStartCard, selectedSession, noPreview]);

  const useTesterDropdown = availableTesters.length > 0 && !manualTesterMode;

  const handleManualRefresh = () => {
    setManualRefreshing(true);
    sessionsQuery.reload();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h3 className="ch-section-title">
            <IconEye size={15} />
            <span>人工测试</span>
          </h3>
          <span className="ch-muted">
            {noPreview
              ? "按步骤核对已合入候选的验收报告与构建产物，并提交最终测试结论。"
              : "按步骤启动候选预览、打开隔离窗口体验，并提交最终测试结论。"}
          </span>
        </div>
        <div className="ch-btn-group">
          {!showStartCard && (
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!canStart || optionsQuery.loading}
              disabledReason={startDisabledReason}
              onClick={() => {
                startAction.clearError();
                setStartFormOpen(true);
                optionsQuery.reload();
              }}
            >
              <IconPlus size={12} />
              <span>{current && current.length > 0 ? "开启新一轮测试" : "选择候选并启动"}</span>
            </ActionButton>
          )}
          <ActionButton
            size="sm"
            disabled={!identity || !project || !canRead || sessionsQuery.loading || manualRefreshing}
            disabledReason={!canRead ? "当前账号没有读取项目与资源信息的权限" : undefined}
            onClick={handleManualRefresh}
          >
            <IconRefresh size={12} />
            <span>{sessionsQuery.loading || manualRefreshing ? "刷新中…" : "刷新"}</span>
          </ActionButton>
        </div>
      </div>

      {/* 清晰的 3 步向导条 */}
      <ol className="ch-ht-stepper" aria-label="人工测试步骤" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {wizardSteps.map(step => (
          <li key={step.num} className={`ch-ht-step ${step.state}`}>
            <span className="ch-ht-step-num" aria-hidden="true">
              {step.state === "done" ? <IconCheck size={12} /> : step.num}
            </span>
            <div className="ch-ht-step-text">
              <span className="ch-ht-step-title">{step.title}</span>
              <span className="ch-ht-step-sub">{step.sub}</span>
            </div>
          </li>
        ))}
      </ol>

      {!canRead && <Callout tone="warn">当前账号没有读取项目与资源信息的权限，无法查看人工测试记录。</Callout>}
      {sessionsQuery.error && <ErrorNotice code={sessionsQuery.error} prefix="读取人工测试记录失败" />}
      {sessionsQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={sessionsQuery.refreshError}
          prefix="后台刷新人工测试记录失败（已保留上次结果）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={handleManualRefresh}>
              重试
            </button>
          )}
        />
      )}

      {/* 步骤 ①：选择候选版本并启动测试 */}
      {showStartCard && (
        <form
          className="ch-card"
          onSubmit={e => {
            e.preventDefault();
            const cleanTesterId = testerIdInput.trim();
            if (!canStart || prepareDisabled || !selectedCandidate || !cleanTesterId || optionsQuery.error || optionsQuery.loading || starting) return;
            void startAction.run(
              `${route}/human-tests`,
              {
                ...taskGuard(task),
                candidate_id: selectedCandidate.candidate_id,
                tester_id: cleanTesterId,
                test_config_ref: selectedCandidate.test_config_ref,
                dataset_ref: selectedCandidate.dataset_ref,
              },
              "POST",
              { actionKey: "start", lockKey: startLockKey },
            ).then(outcome => {
              if (outcome.ok) {
                setStartFormOpen(false);
                const created = outcome.receipt?.result.session as HumanTestSession | undefined;
                if (created) setSelectedSession(created.session_id);
                sessionsQuery.reload();
              }
            });
          }}
        >
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="ch-ht-step-badge" aria-hidden="true">1</span>
              <strong style={{ fontSize: 13 }}>选择候选版本并启动测试</strong>
            </div>
            {current && current.length > 0 && (
              <button type="button" className="ch-btn ch-btn-sm" disabled={starting} onClick={() => setStartFormOpen(false)}>
                收起
              </button>
            )}
          </div>

          {optionsQuery.loading && !currentOptions && <p className="ch-muted" style={{ margin: 0 }}>正在读取可选候选版本与测试人…</p>}
          {optionsQuery.error && <ErrorNotice code={optionsQuery.error} prefix="读取可选候选失败" />}
          {optionsQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={optionsQuery.refreshError}
              prefix="刷新可选候选失败（已保留上次结果）"
              action={(
                <button type="button" className="ch-btn ch-btn-sm" onClick={optionsQuery.reload}>
                  重试
                </button>
              )}
            />
          )}

          {currentOptions && (
            <>
              {blocker && (
                <Callout tone="warn" title={PREVIEW_START_HINTS[blocker] ?? "当前候选尚未满足人工测试启动条件。"}>
                  {skipOnly && "当前策略允许创建未部署轮次，由指定测试人填写跳过原因。"}
                </Callout>
              )}
              {!blocker && prepareDisabled && <Callout tone="warn">{prepareDisabled}</Callout>}

              <div className="ch-form-row">
                <label className="ch-field">
                  <div className="ch-field-label">
                    <span>指定测试人</span>
                    {availableTesters.length > 0 && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-ghost ch-btn-sm"
                        style={{ height: 20, padding: "0 6px", fontSize: 12 }}
                        onClick={() => setManualTesterMode(v => !v)}
                      >
                        {manualTesterMode ? "改回列表选择" : "手动输入 ID"}
                      </button>
                    )}
                  </div>
                  {useTesterDropdown ? (
                    <select
                      className="ch-select"
                      aria-label="指定测试人"
                      value={availableTesters.some(t => t.user_id === testerIdInput) ? testerIdInput : ""}
                      onChange={e => setTesterIdInput(e.target.value)}
                      required
                    >
                      <option value="">请选择测试人</option>
                      {availableTesters.map(tester => (
                        <option key={tester.user_id} value={tester.user_id}>
                          {tester.display_name}{tester.user_id === currentUserId ? "（我）" : ""}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      className="ch-input ch-input-mono"
                      value={testerIdInput}
                      onChange={e => setTesterIdInput(e.target.value)}
                      required
                      maxLength={160}
                      placeholder={currentOptions.tester_id ?? "输入具备测试权限的用户 ID"}
                    />
                  )}
                  <span className="ch-field-hint">
                    {useTesterDropdown
                      ? "默认选中当前账号，也可指派给项目其他测试人员。"
                      : "输入具备人工测试权限的项目成员用户 ID。"}
                  </span>
                </label>

                <label className="ch-field">
                  <span className="ch-field-label">选择已合入候选版本</span>
                  <select
                    className="ch-select"
                    aria-label="选择已合入候选版本"
                    value={candidate}
                    onChange={e => setCandidate(e.target.value)}
                    required
                  >
                    <option value="">请选择候选版本</option>
                    {currentOptions.candidates.map(item => {
                      const modeTag = item.entries && item.entries.length > 1
                        ? `${PREVIEW_MODE_LABELS[item.preview_mode]} · ${item.entries.length} 个入口`
                        : PREVIEW_MODE_LABELS[item.preview_mode];
                      const basisTag = !item.verification_report_ref && item.build_operation_id ? " · 构建核验" : "";
                      return (
                        <option key={item.candidate_id} value={item.candidate_id}>
                          {shortenId(item.label, 12, 6)}（{modeTag}{basisTag}）
                        </option>
                      );
                    })}
                  </select>
                  <span className="ch-field-hint">
                    {currentOptions.candidates.length === 0
                      ? "暂无可测试的已合入候选版本，请先完成合并队列合入。"
                      : "仅列出当前任务已合入且可用于本轮人工测试的候选。"}
                  </span>
                </label>
              </div>

              {selectedCandidate && !blocker && (
                <Callout tone="info">
                  {selectedIsArtifactReview
                    ? "该候选未配置在线预览，启动后直接核对验收报告、构建产物与代码变更。"
                    : selectedCandidate.entries && selectedCandidate.entries.length > 1
                      ? `本候选提供 ${selectedCandidate.entries.length} 个在线预览入口：${selectedCandidate.entries.map(formatPreviewEntrySummary).join("、")}。`
                      : selectedIsApiPreview
                        ? `API 服务入口 ${selectedCandidate.entry_service}，就绪后可打开${selectedCandidate.docs_path ? `接口文档 ${selectedCandidate.docs_path}` : "调试页 /"}。`
                        : "预览就绪后，可在隔离窗口中直接测试网页应用。"}
                </Callout>
              )}
            </>
          )}

          {startAction.error && (
            <ErrorNotice
              code={startAction.error}
              prefix="启动人工测试失败"
              action={activeStartPending ? (
                <ActionButton
                  size="sm"
                  disabled={!hub.connectedLive || hub.isBusy(`retry:${activeStartPending.idempotency_key}`)}
                  disabledReason={hub.whyCannot(undefined, `retry:${activeStartPending.idempotency_key}`)}
                  onClick={() => {
                    void hub.retry(activeStartPending).then(res => {
                      if (res.ok) {
                        startAction.clearError();
                        setStartFormOpen(false);
                        sessionsQuery.reload();
                      } else if (res.error) {
                        startAction.setError(res.error);
                      }
                    });
                  }}
                >
                  {hub.isBusy(`retry:${activeStartPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
                </ActionButton>
              ) : undefined}
            />
          )}

          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              variant="primary"
              size="sm"
              disabled={!canStart || !!prepareDisabled || optionsQuery.loading || !!optionsQuery.error || !selectedCandidate || !testerIdInput.trim() || starting}
              disabledReason={startDisabledReason ?? prepareDisabled ?? (!selectedCandidate ? "请选择候选版本" : !testerIdInput.trim() ? "请选择或输入测试人" : undefined)}
            >
              {starting
                ? "正在启动…"
                : skipOnly ? "创建未部署测试轮次"
                  : selectedIsArtifactReview ? "启动产物核验"
                    : selectedIsApiPreview ? "启动接口预览测试" : "启动预览并开始测试"}
            </ActionButton>
          </div>
        </form>
      )}

      {/* 加载或不可启动时的空状态 */}
      {!current && sessionsQuery.loading ? (
        <EmptyState
          icon={<IconEye size={18} />}
          title="正在加载人工测试记录…"
        />
      ) : current && current.length === 0 && !showStartCard ? (
        <EmptyState
          icon={<IconEye size={18} />}
          title="尚未开始人工测试"
          description={startDisabledReason ?? "满足候选版本与权限条件后，点击上方「选择候选并启动」即可开始人工测试。"}
        />
      ) : current && current.length > 1 && (
        <div className="ch-section" style={{ gap: 8 }}>
          <div className="ch-section-head">
            <strong style={{ fontSize: 12 }}>测试轮次切换（{current.length} 轮）</strong>
            <span className="ch-muted" style={{ fontSize: 12 }}>最新轮次可操作，历史轮次只读</span>
          </div>
          <div className="ch-round-strip" role="tablist" aria-label="人工测试轮次">
            {current.map((session, index) => {
              const activePill = selectedSession?.session_id === session.session_id;
              const testerLabel = session.tester_display_name?.trim() || shortenId(session.tester.subject_id, 8, 4);
              return (
                <button
                  key={session.session_id}
                  type="button"
                  role="tab"
                  aria-selected={activePill}
                  className={`ch-round-pill ${activePill ? "active" : ""}`}
                  onClick={() => setSelectedSession(session.session_id)}
                >
                  <span className="ch-code-tag">{index === 0 ? "最新" : `第 ${current.length - index} 轮`}</span>
                  <span style={{ fontSize: 12 }}>{testerLabel}</span>
                  <StatusBadge value={session.state} />
                </button>
              );
            })}
          </div>
        </div>
      )}

      {selectedSession && (
        <HumanTestRound
          key={selectedSession.session_id}
          hub={hub}
          task={task}
          nav={nav}
          session={selectedSession}
          latest={selectedSession === current?.[0]}
          onRefresh={sessionsQuery.reload}
        />
      )}

      {/* 将临时预览（非人测）收进底部折叠区 */}
      <details
        className="ch-disclosure"
        open={tempPreviewOpen}
        onToggle={e => setTempPreviewOpen(e.currentTarget.open)}
      >
        <summary>
          <span>临时预览（非人测）</span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-disclosure-body">
          {tempPreviewOpen && (
            <StandalonePreviewCard
              hub={hub}
              task={task}
              options={currentOptions}
              hideStart={noPreview}
              embedded
            />
          )}
        </div>
      </details>
    </div>
  );
}
