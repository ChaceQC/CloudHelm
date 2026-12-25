import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "./api";
import { IconCheck, IconChevronDown, IconChevronRight, IconCopy, IconFileCheck, IconRefresh, IconSearch } from "./components/Icons";
import { MarkdownView } from "./components/MarkdownView";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { VerificationEnvSection } from "./components/VerificationEnvSection";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { shortenId } from "./lib/format";
import type { AppNavigation, VerificationJumpTarget } from "./lib/navigation";
import { explainCode, statusInfo } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import { mergeItemName, useTaskMergeQueue } from "./lib/useTaskMergeQueue";
import "./styles/phase4-merge-test.css";
import type {
  FixedCandidateView, Task, VerificationCheckResult, VerificationListView, VerificationPhase, VerificationView, WorkItem,
} from "./types";
import type { Hub } from "./useHub";

const PHASE_LABELS: Record<string, string> = {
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

const CHECK_KIND_LABELS: Record<string, string> = {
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

function translateApplicability(raw: string | undefined): string {
  if (!raw) return "状态未知";
  return APPLICABILITY_LABELS[raw] ?? statusInfo(raw).label;
}

function translateReasonCode(raw: string | undefined): string {
  if (!raw) return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (VERIFICATION_REASON_LABELS[trimmed]) return VERIFICATION_REASON_LABELS[trimmed];
  const explained = explainCode(trimmed).title;
  if (explained !== trimmed) return explained;
  return "验收条件未满足，请核对最新代码与环境后重新验收";
}

function phaseHasFailure(phase: VerificationPhase): boolean {
  if (phase.failed_check_ids.length > 0 || phase.integrity_errors.length > 0 || Boolean(phase.failure_detail)) {
    return true;
  }
  if (phase.exit_code !== null && phase.exit_code !== 0) {
    return true;
  }
  return Boolean(phase.checks?.some(chk => chk.status === "failed" || chk.status === "error"));
}

function formatDuration(ms: number | null): string | null {
  if (ms === null || Number.isNaN(ms)) return null;
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} 秒`;
  return `${ms} ms`;
}

export function VerificationPanel({
  hub,
  task,
  jumpTarget,
  nav,
}: {
  hub: Hub;
  task: Task;
  jumpTarget?: VerificationJumpTarget | null;
  nav: AppNavigation;
}) {
  const [reportIdInput, setReportIdInput] = useState("");
  const [activeReportId, setActiveReportId] = useState("");
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [candidate, setCandidate] = useState<FixedCandidateView | null>(null);
  const [viewMode, setViewMode] = useState<"structured" | "markdown">("structured");
  const [loadingMd, setLoadingMd] = useState(false);
  const [loadingCand, setLoadingCand] = useState(false);
  const [mdError, setMdError] = useState("");
  const [candError, setCandError] = useState("");
  const [copiedMd, setCopiedMd] = useState(false);
  const [history, setHistory] = useState<string[]>([]);
  const [acceptTarget, setAcceptTarget] = useState<WorkItem | null>(null);
  const [expandedPhases, setExpandedPhases] = useState<Record<string, boolean>>({});
  const lastNonce = useRef(0);
  const mdSeqRef = useRef(0);
  const candSeqRef = useRef(0);
  const autoExpandedReportRef = useRef("");

  const selectAction = useCommandAction(hub);

  const canRead = !!hub.snapshot?.available_actions.includes("resource.read")
    && !!hub.snapshot?.available_actions.includes("operation.query");
  const closed = task.ordinary_progress_closed || !!task.cancellation;

  const listQuery = useScopedQuery<VerificationListView>({
    hub,
    route: `${taskPath(task.task_id)}/verifications`,
    enabled: canRead,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  const reportQuery = useScopedQuery<VerificationView>({
    hub,
    route: activeReportId
      ? `${taskPath(task.task_id)}/verifications/${encodeURIComponent(activeReportId)}`
      : undefined,
    enabled: canRead && Boolean(activeReportId),
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0${activeReportId}`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  const reportList = listQuery.data?.items ?? [];
  const view = reportQuery.data ?? null;

  const { acceptances, error: queueError } = useTaskMergeQueue(hub, canRead && !closed && view?.usable ? task : undefined);
  const toAccept = acceptances.filter(({ entry }) => entry.verification_report_id === view?.report.report_id);

  // 切换任务时重置本面板本地状态
  useEffect(() => {
    setReportIdInput("");
    setActiveReportId("");
    setMarkdown(null);
    setCandidate(null);
    setMdError("");
    setCandError("");
    setExpandedPhases({});
    autoExpandedReportRef.current = "";
    setViewMode("structured");
    setAcceptTarget(null);
    selectAction.clearError();
  }, [task.task_id, hub.generation]);

  // 切换当前报告时重置附属详情（后台静默刷新同一报告时不触发）
  useEffect(() => {
    ++mdSeqRef.current;
    ++candSeqRef.current;
    setMarkdown(null);
    setCandidate(null);
    setMdError("");
    setCandError("");
    setLoadingMd(false);
    setLoadingCand(false);
    setExpandedPhases({});
    autoExpandedReportRef.current = "";
    setViewMode("structured");
    selectAction.clearError();
  }, [activeReportId, task.task_id]);

  // 首次获取列表后自动选中最新一条报告
  useEffect(() => {
    if (!jumpTarget?.reportId && !activeReportId && !reportIdInput.trim() && reportList.length > 0) {
      const firstId = reportList[0].report_id;
      setReportIdInput(firstId);
      setActiveReportId(firstId);
    }
  }, [reportList, jumpTarget?.reportId, activeReportId, reportIdInput]);

  // 报告加载完成后，自动默认展开所有包含失败检查项或报错的阶段
  useEffect(() => {
    if (!view) return;
    const rid = view.report.report_id;
    setHistory(prev => [rid, ...prev.filter(x => x !== rid)].slice(0, 10));
    if (autoExpandedReportRef.current === rid) return;
    autoExpandedReportRef.current = rid;
    const initialExpanded: Record<string, boolean> = {};
    for (const phase of view.report.phases) {
      if (phaseHasFailure(phase)) {
        initialExpanded[phase.phase_id] = true;
      }
    }
    setExpandedPhases(initialExpanded);
  }, [view]);

  const failedEntries = useMemo(() => {
    if (!view) return { checks: [] as Array<{ phaseLabel: string; check: VerificationCheckResult }>, phases: [] as VerificationPhase[] };
    const checks: Array<{ phaseLabel: string; check: VerificationCheckResult }> = [];
    const phases: VerificationPhase[] = [];
    for (const phase of view.report.phases) {
      const phaseLabel = PHASE_LABELS[phase.phase] ?? phase.phase;
      const phaseFailedChecks = (phase.checks ?? []).filter(chk => chk.status === "failed" || chk.status === "error");
      if (phaseFailedChecks.length > 0) {
        for (const check of phaseFailedChecks) {
          checks.push({ phaseLabel, check });
        }
      } else if (phaseHasFailure(phase)) {
        phases.push(phase);
      }
    }
    return { checks, phases };
  }, [view]);

  const openReport = (rawId: string) => {
    const clean = rawId.trim();
    if (!clean) return;
    if (clean === activeReportId) {
      reportQuery.reload();
    } else {
      setActiveReportId(clean);
    }
  };

  const loadMarkdown = (reportId: string) => {
    setViewMode("markdown");
    if (markdown !== null) return;
    const seq = ++mdSeqRef.current;
    setLoadingMd(true);
    setMdError("");
    void hub.query<{ markdown: string }>(
      `${taskPath(task.task_id)}/verifications/${encodeURIComponent(reportId)}/markdown`,
      () => mdSeqRef.current === seq,
    )
      .then(data => { if (mdSeqRef.current === seq) setMarkdown(data.markdown); })
      .catch(reason => { if (mdSeqRef.current === seq && !sessionChanged(reason)) setMdError(codeOf(reason)); })
      .finally(() => { if (mdSeqRef.current === seq) setLoadingMd(false); });
  };

  const loadCandidate = (candidateId: string) => {
    const seq = ++candSeqRef.current;
    setLoadingCand(true);
    setCandError("");
    void hub.query<FixedCandidateView>(
      `${taskPath(task.task_id)}/candidates/${encodeURIComponent(candidateId)}`,
      () => candSeqRef.current === seq,
    )
      .then(data => { if (candSeqRef.current === seq) setCandidate(data); })
      .catch(reason => { if (candSeqRef.current === seq && !sessionChanged(reason)) setCandError(codeOf(reason)); })
      .finally(() => { if (candSeqRef.current === seq) setLoadingCand(false); });
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.taskId !== task.task_id || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    if (jumpTarget.reportId) {
      setReportIdInput(jumpTarget.reportId);
      openReport(jumpTarget.reportId);
    }
  }, [jumpTarget?.nonce, task.task_id]);

  useEffect(() => {
    if (!copiedMd) return;
    const t = setTimeout(() => setCopiedMd(false), 1400);
    return () => clearTimeout(t);
  }, [copiedMd]);

  const selectLockKey = `task:${task.task_id}:verification-selection`;
  const selecting = selectAction.isRunning("select");
  const activeSelectPending = selectAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === selectAction.pendingConflict?.idempotency_key)
    ? selectAction.pendingConflict
    : null;

  const reasonText = view ? translateReasonCode(view.reason_code) : "";
  const selectDisabledReason = hub.whyCannot("task.command", selectLockKey)
    ?? (closed ? "当前任务已暂停或正在取消"
      : !view ? "请先选择正式验收报告"
        : !view.usable ? `当前报告不可用：${reasonText}`
          : view.report.evidence.result !== "passed" ? "仅全部通过且适用的报告可选用" : undefined);

  const isEmptyNoReports = !view && !reportQuery.loading && !reportQuery.error && !listQuery.loading && reportList.length === 0;
  const hasFailedOverview = failedEntries.checks.length > 0 || failedEntries.phases.length > 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {!canRead && (
        <Callout tone="warn">当前账号需要同时具备读取项目资源和查询操作权限，才能查看正式验收报告。</Callout>
      )}

      {listQuery.error && <ErrorNotice code={listQuery.error} prefix="读取验收报告列表失败" />}
      {listQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={listQuery.refreshError}
          prefix="后台刷新验收列表失败（已保留上次结果）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={listQuery.reload}>
              重试
            </button>
          )}
        />
      )}

      {/* 多份报告时在首屏顶部提供紧凑切换条；0 份或 1 份时不叠多余框 */}
      {reportList.length > 1 && (
        <div className="ch-section" style={{ gap: 8 }}>
          <div className="ch-section-head">
            <strong style={{ fontSize: 12 }}>验收报告历史（{reportList.length} 份）</strong>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={!canRead || listQuery.loading || listQuery.refreshing}
              onClick={listQuery.reload}
            >
              <IconRefresh size={12} />
              <span>{listQuery.loading || listQuery.refreshing ? "刷新中…" : "刷新列表"}</span>
            </button>
          </div>
          <div className="ch-round-strip" role="tablist" aria-label="切换验收报告">
            {reportList.map((item, idx) => {
              const selected = view?.report.report_id === item.report_id || activeReportId === item.report_id;
              return (
                <button
                  key={item.report_id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={`ch-round-pill ${selected ? "active" : ""}`}
                  onClick={() => { setReportIdInput(item.report_id); openReport(item.report_id); }}
                >
                  <span className="ch-code-tag">{idx === 0 ? "最新" : `#${reportList.length - idx}`}</span>
                  <StatusBadge value={item.result} />
                  <StatusBadge value={item.applicability} label={translateApplicability(item.applicability)} />
                  <span className="ch-muted" style={{ fontSize: 12 }}>
                    通过 {item.passed_count} / 失败 {item.failed_count}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {reportQuery.error && <ErrorNotice code={reportQuery.error} prefix="读取正式验收报告失败" />}
      {reportQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={reportQuery.refreshError}
          prefix="后台刷新验收报告失败（已保留当前报告）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={reportQuery.reload}>
              重试
            </button>
          )}
        />
      )}

      {!view && (reportQuery.loading || listQuery.loading) && (
        <EmptyState
          icon={<IconFileCheck size={20} />}
          title="正在加载正式验收报告…"
        />
      )}

      {/* 无验收报告时只渲染 1 个干净的 EmptyState，避免多层空框叠加 */}
      {isEmptyNoReports && !listQuery.error && (
        <EmptyState
          icon={<IconFileCheck size={20} />}
          title="暂无正式验收报告"
          description="候选版本构建并完成正式验收后，验收状态与检查明细会自动显示在这里。"
          action={canRead ? (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={listQuery.loading || listQuery.refreshing}
              onClick={listQuery.reload}
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          ) : undefined}
        />
      )}

      {/* 首屏：本次任务验收状态、通过/失败检查数与默认展开的失败项 */}
      {view && (
        <div className="ch-card">
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <StatusBadge value={view.report.evidence.result} />
              <StatusBadge value={view.applicability} label={translateApplicability(view.applicability)} />
              <span className={`ch-valid-pill ${view.usable ? "ok" : "bad"}`}>
                {view.usable ? "可用于当前任务" : `暂不可用 · ${reasonText}`}
              </span>
              <IdChip value={view.report.report_id} label="报告" />
            </div>

            <div className="ch-btn-group">
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!hub.can("task.command", selectLockKey) || selecting || !!selectDisabledReason}
                disabledReason={selectDisabledReason}
                onClick={() => {
                  void selectAction.run(
                    `${taskPath(task.task_id)}/verification-selection`,
                    {
                      expected_version: task.version,
                      expected_control_revision: task.control_revision,
                      expected_input_validity_revision: task.input_validity_revision,
                      report_id: view.report.report_id,
                    },
                    "POST",
                    { actionKey: "select", lockKey: selectLockKey },
                  );
                }}
              >
                {selecting ? "选用中…" : "选用为当前正式报告"}
              </ActionButton>
              {toAccept.map(({ item }) => (
                <ActionButton
                  key={item.work_item_id}
                  size="sm"
                  title={item.goal}
                  disabled={!!selectDisabledReason}
                  disabledReason={selectDisabledReason}
                  onClick={() => setAcceptTarget(item)}
                >
                  用此报告接受{mergeItemName(item.assignment?.key)}
                </ActionButton>
              ))}
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={reportQuery.loading || reportQuery.refreshing}
                onClick={() => { listQuery.reload(); reportQuery.reload(); }}
              >
                <IconRefresh size={12} />
                <span>{reportQuery.refreshing ? "刷新中…" : "刷新"}</span>
              </button>
            </div>
          </div>

          {selectAction.error && (
            <ErrorNotice
              code={selectAction.error}
              prefix="选用正式报告失败"
              action={activeSelectPending ? (
                <ActionButton
                  size="sm"
                  disabled={!hub.connectedLive || hub.isBusy(`retry:${activeSelectPending.idempotency_key}`)}
                  disabledReason={hub.whyCannot(undefined, `retry:${activeSelectPending.idempotency_key}`)}
                  onClick={() => {
                    void hub.retry(activeSelectPending).then(res => {
                      if (res.ok) selectAction.clearError();
                      else if (res.error) selectAction.setError(res.error);
                    });
                  }}
                >
                  {hub.isBusy(`retry:${activeSelectPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
                </ActionButton>
              ) : undefined}
            />
          )}

          {queueError && <ErrorNotice code={queueError} prefix="核对报告对应的工作项失败" />}
          {!view.usable && (
            <Callout tone="warn" title={`当前报告暂不可用：${reasonText}`}>
              请基于最新代码或验收环境重新运行正式验收。
            </Callout>
          )}

          <div className="ch-stat-strip">
            <div className="ch-stat-tile">
              <span className="ch-stat-label">必需检查总数</span>
              <span className="ch-stat-value ch-mono">{view.report.expected_check_ids.length}</span>
            </div>
            <div className="ch-stat-tile">
              <span className="ch-stat-label">通过检查</span>
              <span className="ch-stat-value ch-mono" style={{ color: "var(--success-fg)" }}>
                {view.report.passed_check_ids.length}
              </span>
            </div>
            <div className="ch-stat-tile">
              <span className="ch-stat-label">失败检查</span>
              <span className="ch-stat-value ch-mono" style={{ color: view.report.failed_check_ids.length ? "var(--danger-fg)" : undefined }}>
                {view.report.failed_check_ids.length}
              </span>
            </div>
            <div className="ch-stat-tile">
              <span className="ch-stat-label">缺失 / 完整性异常</span>
              <span className="ch-stat-value ch-mono" style={{ color: (view.report.missing_check_ids.length + view.report.integrity_errors.length) ? "var(--warn-fg)" : undefined }}>
                {view.report.missing_check_ids.length} / {view.report.integrity_errors.length}
              </span>
            </div>
          </div>

          {view.report.integrity_errors.length > 0 && (
            <Callout tone="danger" title="验收证据完整性异常">
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
                {view.report.integrity_errors.map(err => (
                  <span className="ch-code-tag" key={err} title={err}>{translateReasonCode(err)}</span>
                ))}
              </div>
            </Callout>
          )}

          {/* 失败检查项默认直接展开在首屏 */}
          {hasFailedOverview && (
            <div className="ch-verify-failed-list" aria-label="未通过的检查项明细">
              <div className="ch-section-head">
                <strong style={{ fontSize: 13, color: "var(--danger-fg)" }}>
                  未通过检查项（{failedEntries.checks.length + failedEntries.phases.length}）
                </strong>
                <span className="ch-muted" style={{ fontSize: 12 }}>已默认展开日志尾部，便于直接排查</span>
              </div>

              {failedEntries.checks.map(({ phaseLabel, check }) => {
                const duration = formatDuration(check.duration_ms);
                return (
                  <div key={`${phaseLabel}:${check.check_id}`} className="ch-verify-failed-item">
                    <div className="ch-verify-failed-head">
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <StatusBadge value="failed" label={check.status === "error" ? "执行异常" : "失败"} />
                        <span className="ch-code-tag">{phaseLabel}</span>
                        <span className="ch-code-tag">{CHECK_KIND_LABELS[check.kind] ?? check.kind}</span>
                        <strong className="ch-mono" style={{ fontSize: 12 }}>{check.check_id}</strong>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12 }} className="ch-muted">
                        {check.exit_code !== null && <span>退出码 {check.exit_code}</span>}
                        {check.http_status !== null && <span>HTTP {check.http_status}</span>}
                        {duration && <span>耗时 {duration}</span>}
                      </div>
                    </div>
                    {check.summary && (
                      <div style={{ fontSize: 12, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{check.summary}</div>
                    )}
                    {check.stderr_tail && (
                      <div>
                        <span className="ch-muted" style={{ fontSize: 12 }}>错误输出（stderr 末尾）</span>
                        <pre className="ch-verify-log-pre">{check.stderr_tail}</pre>
                      </div>
                    )}
                    {check.stdout_tail && (
                      <div>
                        <span className="ch-muted" style={{ fontSize: 12 }}>标准输出（stdout 末尾）</span>
                        <pre className="ch-verify-log-pre">{check.stdout_tail}</pre>
                      </div>
                    )}
                  </div>
                );
              })}

              {failedEntries.phases.map(phase => {
                const phaseLabel = PHASE_LABELS[phase.phase] ?? phase.phase;
                return (
                  <div key={phase.phase_id} className="ch-verify-failed-item">
                    <div className="ch-verify-failed-head">
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <StatusBadge value="failed" label="阶段未通过" />
                        <strong style={{ fontSize: 13 }}>{phaseLabel}</strong>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12 }} className="ch-muted">
                        {phase.exit_code !== null && <span>退出码 {phase.exit_code}</span>}
                        <TimeText value={phase.observed_at} />
                      </div>
                    </div>
                    {phase.failure_detail && (
                      <div className="ch-mono" style={{ fontSize: 12, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                        {phase.failure_detail}
                      </div>
                    )}
                    {phase.stderr_tail && (
                      <div>
                        <span className="ch-muted" style={{ fontSize: 12 }}>阶段错误输出（stderr 末尾）</span>
                        <pre className="ch-verify-log-pre">{phase.stderr_tail}</pre>
                      </div>
                    )}
                    {phase.stdout_tail && (
                      <div>
                        <span className="ch-muted" style={{ fontSize: 12 }}>阶段标准输出（stdout 末尾）</span>
                        <pre className="ch-verify-log-pre">{phase.stdout_tail}</pre>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
            <div className="ch-preset-row" role="tablist" aria-label="报告视图模式">
              <button
                type="button"
                className={`ch-preset-btn ${viewMode === "structured" ? "active" : ""}`}
                onClick={() => setViewMode("structured")}
              >
                阶段与检查明细
              </button>
              <button
                type="button"
                className={`ch-preset-btn ${viewMode === "markdown" ? "active" : ""}`}
                onClick={() => loadMarkdown(view.report.report_id)}
              >
                可读 Markdown 报告
              </button>
            </div>
            {viewMode === "markdown" && markdown && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  void navigator.clipboard?.writeText(markdown).then(() => setCopiedMd(true)).catch(() => {});
                }}
              >
                {copiedMd ? <IconCheck size={12} /> : <IconCopy size={12} />}
                <span>{copiedMd ? "已复制 Markdown" : "复制原始 Markdown"}</span>
              </button>
            )}
          </div>

          {viewMode === "structured" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              {view.report.phases.length > 0 && (
                <div className="ch-table-wrap">
                  <table className="ch-table">
                    <thead>
                      <tr>
                        <th>验收阶段</th>
                        <th className="num">通过</th>
                        <th className="num">失败</th>
                        <th className="num">退出码</th>
                        <th>完整性</th>
                        <th>完成时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      {view.report.phases.map(phase => {
                        const checks = phase.checks ?? [];
                        const hasDetails = checks.length > 0 || Boolean(phase.stdout_tail || phase.stderr_tail);
                        const isExpanded = !!expandedPhases[phase.phase_id];
                        const phaseLabel = PHASE_LABELS[phase.phase] ?? phase.phase;
                        return (
                          <Fragment key={phase.phase_id}>
                            <tr>
                              <td style={{ fontWeight: 500 }}>
                                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                  {hasDetails && (
                                    <button
                                      type="button"
                                      className="ch-btn ch-btn-ghost ch-btn-sm"
                                      style={{ padding: "2px 6px" }}
                                      aria-expanded={isExpanded}
                                      onClick={() => setExpandedPhases(prev => ({
                                        ...prev,
                                        [phase.phase_id]: !prev[phase.phase_id],
                                      }))}
                                    >
                                      {isExpanded ? <IconChevronDown size={12} /> : <IconChevronRight size={12} />}
                                      <span>{checks.length > 0 ? `${checks.length} 项明细` : "输出日志"}</span>
                                    </button>
                                  )}
                                  <span>{phaseLabel}</span>
                                </div>
                                {phase.failure_detail && (
                                  <div className="ch-mono" style={{ fontSize: 12, marginTop: 4 }}>{phase.failure_detail}</div>
                                )}
                              </td>
                              <td className="num" style={{ color: "var(--success-fg)" }}>{phase.passed_check_ids.length}</td>
                              <td className="num" style={{ color: phase.failed_check_ids.length ? "var(--danger-fg)" : undefined }}>
                                {phase.failed_check_ids.length}
                              </td>
                              <td className="num">{phase.exit_code ?? "—"}</td>
                              <td>
                                {phase.integrity_errors.length > 0
                                  ? phase.integrity_errors.map(e => (
                                    <span className="ch-code-tag" key={e} title={e}>{translateReasonCode(e)}</span>
                                  ))
                                  : <span className="ch-muted">正常</span>}
                              </td>
                              <td><TimeText value={phase.observed_at} /></td>
                            </tr>
                            {hasDetails && isExpanded && (
                              <tr>
                                <td colSpan={6} style={{ background: "var(--bg-subtle)", padding: 10 }}>
                                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                                    {checks.length > 0 && (
                                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                                        {checks.map(chk => {
                                          const duration = formatDuration(chk.duration_ms);
                                          return (
                                            <div key={chk.check_id} className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                                              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                                                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                                  <StatusBadge
                                                    value={chk.status === "error" ? "failed" : chk.status}
                                                    label={chk.status === "error" ? "执行异常" : undefined}
                                                  />
                                                  <span className="ch-code-tag">{CHECK_KIND_LABELS[chk.kind] ?? chk.kind}</span>
                                                  <strong className="ch-mono" style={{ fontSize: 12 }}>{chk.check_id}</strong>
                                                </div>
                                                <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }} className="ch-muted">
                                                  {chk.exit_code !== null && <span>退出码 {chk.exit_code}</span>}
                                                  {chk.http_status !== null && <span>HTTP {chk.http_status}</span>}
                                                  {duration && <span>{duration}</span>}
                                                </div>
                                              </div>
                                              <div style={{ fontSize: 12, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{chk.summary}</div>
                                              {chk.stderr_tail && (
                                                <div>
                                                  <span className="ch-muted" style={{ fontSize: 12 }}>错误输出（stderr 末尾）</span>
                                                  <pre className="ch-verify-log-pre">{chk.stderr_tail}</pre>
                                                </div>
                                              )}
                                              {chk.stdout_tail && (
                                                <div>
                                                  <span className="ch-muted" style={{ fontSize: 12 }}>标准输出（stdout 末尾）</span>
                                                  <pre className="ch-verify-log-pre">{chk.stdout_tail}</pre>
                                                </div>
                                              )}
                                            </div>
                                          );
                                        })}
                                      </div>
                                    )}
                                    {phase.stderr_tail && (
                                      <div>
                                        <span className="ch-muted" style={{ fontSize: 12 }}>阶段错误输出（stderr 末尾）</span>
                                        <pre className="ch-verify-log-pre">{phase.stderr_tail}</pre>
                                      </div>
                                    )}
                                    {phase.stdout_tail && (
                                      <div>
                                        <span className="ch-muted" style={{ fontSize: 12 }}>阶段标准输出（stdout 末尾）</span>
                                        <pre className="ch-verify-log-pre">{phase.stdout_tail}</pre>
                                      </div>
                                    )}
                                  </div>
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              <details className="ch-disclosure">
                <summary>
                  <span>报告溯源与候选版本核对</span>
                  <IconChevronDown size={14} />
                </summary>
                <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  <KeyValueGrid
                    items={[
                      { label: "候选版本", value: <IdChip value={view.report.candidate_id} /> },
                      {
                        label: "构建操作",
                        value: (
                          <IdChip
                            value={view.report.build_operation_id}
                            onClick={() => nav.openOperation({
                              kind: "build",
                              ownerId: task.task_id,
                              operationId: view.report.build_operation_id,
                              autoQuery: true,
                            })}
                          />
                        ),
                      },
                      { label: "验证轮次", value: <IdChip value={view.report.round_id} /> },
                      { label: "候选源码提交", value: <IdChip value={view.report.source_ref.revision} /> },
                      { label: "验收时间", value: <TimeText value={view.report.evidence.observed_at} /> },
                      { label: "控制 / 输入修订", value: `r${view.report.control_revision} / r${view.report.input_validity_revision}` },
                      { label: "资产包摘要", value: <IdChip value={view.report.asset_bundle_digest} /> },
                      { label: "输入集摘要", value: <IdChip value={view.report.input_set.set_digest} /> },
                    ]}
                  />

                  <div className="ch-card-subtle">
                    <div className="ch-section-head">
                      <span className="ch-field-label">关联候选版本核对</span>
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm"
                        disabled={loadingCand}
                        onClick={() => loadCandidate(view.report.candidate_id)}
                      >
                        {loadingCand ? "查询中…" : candidate ? "刷新候选详情" : "查看候选版本"}
                      </button>
                    </div>
                    {candError && <ErrorNotice code={candError} prefix="读取候选版本失败" />}
                    {candidate && (
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        <KeyValueGrid
                          items={[
                            { label: "候选版本 ID", value: <IdChip value={candidate.record.candidate_id} /> },
                            { label: "创建时间", value: <TimeText value={candidate.record.created_at} /> },
                            { label: "验收环境配置", value: <IdChip value={candidate.record.environment_ref.object_id} /> },
                            { label: "输入集摘要", value: <IdChip value={candidate.record.input_set.set_digest} /> },
                          ]}
                        />
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                          {candidate.applicability.map((app, i) => {
                            const statusValue = typeof app.status === "string" ? app.status : app.applicability;
                            const translatedReason = translateReasonCode(app.reason_code);
                            return (
                              <span className="ch-code-tag" key={i}>
                                证据 #{i + 1}：{translateApplicability(statusValue)}
                                {translatedReason ? ` · ${translatedReason}` : ""}
                              </span>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>

                  <JsonDrawer value={view} title="查看完整正式验收报告 JSON" />
                </div>
              </details>
            </div>
          ) : (
            <div>
              {loadingMd && <p className="ch-muted">正在加载可读 Markdown 报告…</p>}
              {mdError && <ErrorNotice code={mdError} prefix="读取可读 Markdown 失败" />}
              {markdown !== null && <MarkdownView content={markdown} />}
            </div>
          )}
        </div>
      )}

      {/* 底部高级折叠区：手动按 ID 查询 & 项目验收环境配置 */}
      <details className="ch-disclosure">
        <summary>
          <span>按报告 ID 手动查询其他报告</span>
          <IconChevronDown size={14} />
        </summary>
        <form
          className="ch-disclosure-body"
          style={{ display: "flex", flexDirection: "column", gap: 8 }}
          onSubmit={e => { e.preventDefault(); openReport(reportIdInput); }}
        >
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              className="ch-input ch-input-mono"
              aria-label="正式验收报告 ID"
              value={reportIdInput}
              onChange={e => setReportIdInput(e.target.value)}
              required
              maxLength={160}
              placeholder="输入报告 ID（例如 verification-...）"
            />
            <ActionButton
              type="submit"
              variant="primary"
              disabled={!canRead || reportQuery.loading || !reportIdInput.trim()}
            >
              <IconSearch size={13} />
              <span>{reportQuery.loading ? "查询中…" : "查询报告"}</span>
            </ActionButton>
          </div>
          {history.length > 0 && (
            <div className="ch-preset-row">
              <span className="ch-muted" style={{ fontSize: 12, alignSelf: "center" }}>最近查看：</span>
              {history.map(id => (
                <button
                  key={id}
                  type="button"
                  className={`ch-preset-btn ch-mono ${view?.report.report_id === id ? "active" : ""}`}
                  onClick={() => { setReportIdInput(id); openReport(id); }}
                >
                  {shortenId(id, 14, 6)}
                </button>
              ))}
            </div>
          )}
        </form>
      </details>

      <VerificationEnvSection hub={hub} projectId={task.project_id} />

      {acceptTarget && (
        <WorkItemAcceptModal
          hub={hub}
          task={task}
          workItem={acceptTarget}
          initialReport={view}
          close={() => setAcceptTarget(null)}
        />
      )}
    </div>
  );
}
