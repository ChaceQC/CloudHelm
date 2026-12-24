import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "./api";
import { IconEye, IconPlus, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge } from "./components/Primitives";
import { StandalonePreviewCard } from "./components/StandalonePreviewCard";
import { HumanTestRound } from "./HumanTestRound";
import { shortenId } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { formatPreviewEntrySummary, PREVIEW_MODE_LABELS, PREVIEW_START_HINTS, useProjectPreview } from "./lib/preview";
import type { HumanTestOptions, HumanTestSession, Task } from "./types";
import type { Hub } from "./useHub";

const taskGuard = (task: Task) => ({
  expected_version: task.version,
  expected_control_revision: task.control_revision,
  expected_input_validity_revision: task.input_validity_revision,
});

export function HumanTestPanel({ hub, task, nav }: { hub: Hub; task: Task; nav: AppNavigation }) {
  const identity = hub.identity?.session_id ?? "";
  const project = hub.snapshot?.project.project_id ?? "";
  const captured = hub.snapshot?.captured_at ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const scope = JSON.stringify([identity, project, task.task_id]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const optionScope = JSON.stringify([scope, task.version, task.control_revision, task.input_validity_revision]);
  const optionScopeRef = useRef(optionScope);
  optionScopeRef.current = optionScope;
  const sessionQuery = useRef(0);
  const optionsQuery = useRef(0);

  const [sessions, setSessions] = useState<{ scope: string; captured: string; task: Task; value: HumanTestSession[] } | null>(null);
  const [options, setOptions] = useState<{ scope: string; value: HumanTestOptions } | null>(null);
  const [open, setOpen] = useState(false);
  const [candidate, setCandidate] = useState("");
  const [testerIdInput, setTesterIdInput] = useState("");
  const [selectedSessionId, setSelectedSession] = useState("");
  const [loading, setLoading] = useState(false);
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [error, setError] = useState("");
  const [optionsError, setOptionsError] = useState("");

  const route = taskPath(task.task_id);
  const current = canRead && sessions?.scope === scope ? sessions.value : null;
  const selectedSession = current?.find(session => session.session_id === selectedSessionId);
  const currentOptions = options?.scope === optionScope ? options.value : null;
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
  const freshSessions = sessions?.scope === scope && sessions.captured === captured && sessions.task === task && !loading && !error;
  const canStart = hub.can("task.command") && !!current && freshSessions && !active
    && ((task.state === "active" && !task.ordinary_progress_closed) || task.state === "completed")
    && task.input_status === "valid" && !task.cancellation;

  const startDisabledReason = hub.whyCannot("task.command")
    ?? (active ? "当前已有进行中的人工测试轮次"
      : !freshSessions ? "正在刷新人工测试记录"
        : task.input_status !== "valid" ? "当前输入尚未确认有效"
          : task.cancellation ? "任务已请求取消" : undefined);

  const loadSessions = () => {
    const req = ++sessionQuery.current;
    setLoading(true);
    void hub.query<HumanTestSession[]>(`${route}/human-tests`).then(value => {
      if (scopeRef.current === scope && sessionQuery.current === req) {
        setSessions({ scope, captured, task, value });
        setSelectedSession(prev => prev || value[0]?.session_id || "");
        setError("");
      }
    }).catch(reason => {
      if (scopeRef.current === scope && sessionQuery.current === req && !sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => {
      if (scopeRef.current === scope && sessionQuery.current === req) setLoading(false);
    });
  };

  const loadOptions = () => {
    const req = ++optionsQuery.current;
    setOptionsLoading(true);
    void hub.query<HumanTestOptions>(`${route}/human-test-options`,
      () => optionScopeRef.current === optionScope && optionsQuery.current === req).then(value => {
      if (optionScopeRef.current === optionScope && optionsQuery.current === req) {
        setOptions({ scope: optionScope, value });
        setTesterIdInput(prev => prev.trim() || value.tester_id || "");
        setOptionsError("");
      }
    }).catch(reason => {
      if (optionScopeRef.current === optionScope && optionsQuery.current === req && !sessionChanged(reason)) {
        setOptionsError(codeOf(reason));
      }
    }).finally(() => {
      if (optionScopeRef.current === optionScope && optionsQuery.current === req) setOptionsLoading(false);
    });
  };

  useEffect(() => {
    setSessions(null); setOptions(null); setOpen(false); setCandidate(""); setTesterIdInput(""); setSelectedSession("");
    setError(""); setOptionsError(""); setLoading(false); setOptionsLoading(false);
    return () => { ++sessionQuery.current; ++optionsQuery.current; };
  }, [scope]);

  useEffect(() => {
    if (identity && project && captured && canRead) loadSessions();
    return () => { ++sessionQuery.current; };
  }, [scope, captured, task, canRead]);

  useEffect(() => {
    setOptionsLoading(false); setOptionsError(""); setCandidate("");
    if (canRead && hub.connection === "live") loadOptions();
    return () => { ++optionsQuery.current; };
  }, [optionScope, canRead, hub.connection]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="ch-section-head">
        <div>
          <h3 className="ch-section-title">
            <IconEye size={15} />
            <span>人工测试</span>
          </h3>
          <span className="ch-muted">
            {noPreview
              ? "核对已合入候选的自动验证报告、构建产物与代码变更，再提交测试结论。"
              : "选择已合入的候选版本，按项目配置进行在线预览测试或核验产物与报告。"}
          </span>
        </div>
        <div className="ch-btn-group">
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!canStart || optionsLoading}
            disabledReason={startDisabledReason}
            onClick={() => { setOpen(true); loadOptions(); }}
          >
            <IconPlus size={12} />
            <span>选择候选并开启</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!identity || !project || !canRead || loading}
            disabledReason={!canRead ? "当前账号没有读取项目与资源信息的权限" : undefined}
            onClick={loadSessions}
          >
            <IconRefresh size={12} />
            <span>{loading ? "查询中…" : "刷新轮次"}</span>
          </ActionButton>
        </div>
      </div>

      {!canRead && <Callout tone="warn">当前账号没有读取项目与资源信息的权限，无法查看人工测试记录。</Callout>}
      {error && <ErrorNotice code={error} prefix="人工测试查询失败" />}

      {/* Explicit Start Human Test Form */}
      {open && (
        <form
          className="ch-card-subtle"
          onSubmit={e => {
            e.preventDefault();
            const cleanTesterId = testerIdInput.trim();
            if (!canStart || prepareDisabled || !selectedCandidate || !cleanTesterId || optionsError || optionsLoading) return;
            void hub.command(`${route}/human-tests`, {
              ...taskGuard(task),
              candidate_id: selectedCandidate.candidate_id,
              tester_id: cleanTesterId,
              test_config_ref: selectedCandidate.test_config_ref,
              dataset_ref: selectedCandidate.dataset_ref,
            }).then(outcome => {
              if (outcome.ok && scopeRef.current === scope) {
                setOpen(false);
                const created = outcome.receipt?.result.session as HumanTestSession | undefined;
                if (created) setSelectedSession(created.session_id);
              }
            });
          }}
        >
          <div className="ch-section-head">
            <strong style={{ fontSize: 13 }}>发起人工测试</strong>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setOpen(false)}>收起</button>
          </div>
          {optionsLoading && <p className="ch-muted">正在查询可用候选…</p>}
          {optionsError && <ErrorNotice code={optionsError} prefix="候选查询失败" />}
          {!currentOptions && !optionsLoading && !optionsError && (
            <p className="ch-muted">Task 版本已变化，请重新点击「选择候选并开启」查询最新可用候选。</p>
          )}
          {currentOptions && (
            <>
              {blocker && (
                <Callout tone="warn" title={PREVIEW_START_HINTS[blocker] ?? "当前候选未满足最终合入与验收要求。"}>
                  {skipOnly && "当前策略允许创建未部署的轮次，由指定测试者另行填写跳过原因。"}
                  <span className="ch-code-tag">{blocker}</span>
                </Callout>
              )}
              {!blocker && prepareDisabled && <Callout tone="warn">{prepareDisabled}</Callout>}
              <label className="ch-field">
                <div className="ch-field-label">
                  <span>指定测试者用户 ID</span>
                  {currentOptions.tester_id && testerIdInput.trim() !== currentOptions.tester_id && (
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm"
                      onClick={() => setTesterIdInput(currentOptions.tester_id ?? "")}
                    >
                      填入当前账户
                    </button>
                  )}
                </div>
                <input
                  className="ch-input ch-input-mono"
                  value={testerIdInput}
                  onChange={e => setTesterIdInput(e.target.value)}
                  required
                  maxLength={160}
                  placeholder={currentOptions.tester_id ?? "输入具备测试权限的活跃用户 ID"}
                />
                <span className="ch-field-hint">
                  {currentOptions.tester_id
                    ? "默认填入当前具备测试权限的账户；也可指定本项目其他活跃测试者 ID。"
                    : "当前账号没有进入人工测试的权限，但可作为任务发起人为其他测试人员指定本轮测试。"}
                </span>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">选择已合入的候选版本</span>
                <select className="ch-select" value={candidate} onChange={e => setCandidate(e.target.value)} required>
                  <option value="">请选择候选版本</option>
                  {currentOptions.candidates.map(item => {
                    const modeTag = item.entries && item.entries.length > 1
                      ? `${PREVIEW_MODE_LABELS[item.preview_mode]} · ${item.entries.length} 个入口`
                      : PREVIEW_MODE_LABELS[item.preview_mode];
                    const basisTag = !item.verification_report_ref && item.build_operation_id ? " · 构建核验" : "";
                    return (
                      <option key={item.candidate_id} value={item.candidate_id}>
                        {shortenId(item.label, 12, 6)}（{shortenId(item.candidate_id, 12, 6)} · {modeTag}{basisTag}）
                      </option>
                    );
                  })}
                </select>
              </label>
              {selectedCandidate && !blocker && (
                <Callout tone="info">
                  {selectedIsArtifactReview
                    ? "该候选无在线预览，发起后直接进入产物与验证核验，无需启动运行环境。"
                    : selectedCandidate.entries && selectedCandidate.entries.length > 1
                      ? `本候选提供 ${selectedCandidate.entries.length} 个在线预览入口：${selectedCandidate.entries.map(formatPreviewEntrySummary).join("、")}。`
                      : selectedIsApiPreview
                        ? `API 服务入口 ${selectedCandidate.entry_service}，健康检查 ${selectedCandidate.health_path}。就绪后可打开${selectedCandidate.docs_path ? `接口文档 ${selectedCandidate.docs_path}` : "调试页 /"}。`
                        : "预览就绪后，请在隔离窗口中测试网页应用。"}
                </Callout>
              )}
            </>
          )}
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              variant="primary"
              size="sm"
              disabled={!canStart || !!prepareDisabled || optionsLoading || !!optionsError || !selectedCandidate || !testerIdInput.trim()}
              disabledReason={startDisabledReason ?? prepareDisabled ?? (!selectedCandidate ? "请选择候选版本" : !testerIdInput.trim() ? "请输入指定测试者用户 ID" : undefined)}
            >
              {skipOnly ? "创建未部署的轮次"
                : selectedIsArtifactReview ? "发起产物核验"
                  : selectedIsApiPreview ? "准备接口预览" : "准备隔离预览"}
            </ActionButton>
          </div>
        </form>
      )}

      {/* Round Selector Pill Strip */}
      {current && current.length === 0 ? (
        <EmptyState
          icon={<IconEye size={18} />}
          title={freshSessions ? "尚未执行人工测试" : "人工测试记录待刷新"}
          description="满足候选版本与权限条件后，可点击上方「选择候选并开启」发起人工测试。"
        />
      ) : current && current.length > 0 && (
        <div className="ch-section">
          <div className="ch-section-head">
            <strong style={{ fontSize: 12 }}>选择人工测试轮次 ({current.length})</strong>
            <span className="ch-muted">最新轮次可操作，历史轮次仅支持只读查阅</span>
          </div>
          <div className="ch-round-strip" role="tablist" aria-label="人工测试轮次">
            {current.map((session, index) => {
              const activePill = selectedSession?.session_id === session.session_id;
              return (
                <button
                  key={session.session_id}
                  type="button"
                  role="tab"
                  aria-selected={activePill}
                  className={`ch-round-pill ${activePill ? "active" : ""}`}
                  onClick={() => setSelectedSession(session.session_id)}
                >
                  <span className="ch-code-tag">{index === 0 ? "最新" : `历史 #${current.length - index}`}</span>
                  <span className="ch-mono" style={{ fontSize: 12 }}>{shortenId(session.round_id, 10, 5)}</span>
                  <StatusBadge value={session.state} />
                </button>
              );
            })}
          </div>
        </div>
      )}

      {selectedSession ? (
        <HumanTestRound
          key={selectedSession.session_id}
          hub={hub}
          task={task}
          nav={nav}
          session={selectedSession}
          latest={selectedSession === current?.[0]}
          fresh={freshSessions}
        />
      ) : current && current.length > 0 && (
        <Callout tone="info">请在上方点击一个轮次，展开查看其进度、倒计时、预览环境或核验内容。</Callout>
      )}

      <StandalonePreviewCard hub={hub} task={task} options={currentOptions} hideStart={noPreview} />
    </div>
  );
}
