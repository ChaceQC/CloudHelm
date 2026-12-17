import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "./api";
import { IconEye, IconPlus, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge } from "./components/Primitives";
import { HumanTestRound } from "./HumanTestRound";
import { shortenId } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import type { HumanTestOptions, HumanTestSession, Task } from "./types";
import type { Hub } from "./useHub";

const taskGuard = (task: Task) => ({
  expected_version: task.version,
  expected_control_revision: task.control_revision,
  expected_input_validity_revision: task.input_validity_revision,
});

const preparationHints: Record<string, string> = {
  human_test_verification_required: "请先通过正式验收，并在任务中采用当前候选的验收报告。",
  project_integration_required: "请先将候选提交到项目合并队列，完成最终验收和合入。",
  project_integration_not_accepted: "最终候选尚未获批并合入。请先查看合并队列。",
  preview_profile_not_supported: "当前候选没有可用的预览配方。目前支持示例便签项目。",
  formal_preview_not_registered: "当前 Hub 未启用正式预览。请连接已登记隔离路线和 HTTPS 入口的 Hub。",
  formal_preview_runner_not_registered: "请联系管理员核对预览 Runner 和存储登记。",
  formal_preview_runner_limits_unsupported: "预览配额不足。请联系管理员核对 Runner 和共享资源池的预览槽与资源上限。",
  preview_clock_unavailable: "Hub 本机单调时钟不可用或出现异常，已暂停开放预览。请检查运行环境并重启 Hub。",
};

export function HumanTestPanel({ hub, task }: { hub: Hub; task: Task; nav: AppNavigation }) {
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
  const blocker = currentOptions?.unavailable_reason;
  const skipOnly = !!blocker && !!currentOptions?.skip_allowed;
  const prepareDisabled = hub.whyCannot("operation.query")
    ?? (blocker ? (skipOnly ? undefined : "当前无法开启预览") : hub.whyCannot("operation.request"));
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
    void hub.query<HumanTestOptions>(`${route}/human-test-options`).then(value => {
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
    ++optionsQuery.current; setOptionsLoading(false); setOptionsError(""); setCandidate("");
  }, [optionScope]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="ch-section-head">
        <div>
          <h3 className="ch-section-title">
            <IconEye size={15} />
            <span>可选人工测试</span>
          </h3>
          <span className="ch-muted">在隔离窗口中测试已合入的候选，再回来提交结论。切换轮次或离开本页会关闭预览窗口。</span>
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
            disabledReason={!canRead ? "缺少 resource.read 权限" : undefined}
            onClick={loadSessions}
          >
            <IconRefresh size={12} />
            <span>{loading ? "查询中…" : "刷新轮次"}</span>
          </ActionButton>
        </div>
      </div>

      {!canRead && <Callout tone="warn">当前权限不能读取人工测试记录 (`resource.read`)。</Callout>}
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
                <Callout tone="warn" title={preparationHints[blocker] ?? "当前候选未满足最终合入与验收要求。"}>
                  {skipOnly && "当前策略允许创建未部署的轮次，由指定测试者另行填写跳过原因。"}
                  <span className="ch-code-tag">{blocker}</span>
                </Callout>
              )}
              {!blocker && prepareDisabled && <Callout tone="warn">{prepareDisabled}</Callout>}
              <label className="ch-field">
                <div className="ch-field-label">
                  <span>指定测试者用户 ID (`tester_id`)</span>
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
                    : "当前账户无 human_test.enter 权限，可作为任务发起人为其他活跃测试者指定本轮人测。"}
                </span>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">选择已合入的候选版本</span>
                <select className="ch-select" value={candidate} onChange={e => setCandidate(e.target.value)} required>
                  <option value="">请选择候选版本</option>
                  {currentOptions.candidates.map(item => (
                    <option key={item.candidate_id} value={item.candidate_id}>
                      {shortenId(item.label, 12, 6)}（{shortenId(item.candidate_id, 12, 6)}）
                    </option>
                  ))}
                </select>
              </label>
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
              {skipOnly ? "创建未部署的轮次" : "准备隔离预览"}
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
          session={selectedSession}
          latest={selectedSession === current?.[0]}
          fresh={freshSessions}
        />
      ) : current && current.length > 0 && (
        <Callout tone="info">请在上方点击一个轮次，展开查看其进度、倒计时、预览环境与访问撤销状态。</Callout>
      )}
    </div>
  );
}
