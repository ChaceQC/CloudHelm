import { Fragment, useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "./api";
import { IconCheck, IconChevronDown, IconChevronRight, IconCopy, IconFileCheck, IconRefresh, IconSearch } from "./components/Icons";
import { MarkdownView } from "./components/MarkdownView";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { VerificationEnvSection } from "./components/VerificationEnvSection";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { shortenId } from "./lib/format";
import type { AppNavigation, VerificationJumpTarget } from "./lib/navigation";
import { explainCode } from "./lib/status";
import { mergeItemName, useTaskMergeQueue } from "./lib/useTaskMergeQueue";
import type { FixedCandidateView, Task, VerificationListView, VerificationSummaryItem, VerificationView, WorkItem } from "./types";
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
  const [view, setView] = useState<VerificationView | null>(null);
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [candidate, setCandidate] = useState<FixedCandidateView | null>(null);
  const [viewMode, setViewMode] = useState<"structured" | "markdown">("structured");
  const [loading, setLoading] = useState(false);
  const [loadingMd, setLoadingMd] = useState(false);
  const [loadingCand, setLoadingCand] = useState(false);
  const [error, setError] = useState("");
  const [mdError, setMdError] = useState("");
  const [candError, setCandError] = useState("");
  const [copiedMd, setCopiedMd] = useState(false);
  const [history, setHistory] = useState<string[]>([]);
  const [reportList, setReportList] = useState<VerificationSummaryItem[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [acceptTarget, setAcceptTarget] = useState<WorkItem | null>(null);
  const [expandedPhases, setExpandedPhases] = useState<Record<string, boolean>>({});
  const lastNonce = useRef(0);

  const canRead = !!hub.snapshot?.available_actions.includes("resource.read")
    && !!hub.snapshot?.available_actions.includes("operation.query");
  const closed = task.ordinary_progress_closed || !!task.cancellation;
  const { acceptances, error: queueError } = useTaskMergeQueue(hub, canRead && !closed && view?.usable ? task : undefined);
  const toAccept = acceptances.filter(({ entry }) => entry.verification_report_id === view?.report.report_id);

  const loadReportList = () => {
    if (!canRead || !hub.generation) return;
    setLoadingList(true);
    void hub.query<VerificationListView>(`${taskPath(task.task_id)}/verifications`).then(
      data => {
        setReportList(data.items);
        setLoadingList(false);
        if (!jumpTarget?.reportId && !reportIdInput.trim() && data.items.length > 0) {
          setReportIdInput(data.items[0].report_id);
          loadReport(data.items[0].report_id);
        }
      },
      () => { setLoadingList(false); },
    );
  };

  useEffect(() => {
    loadReportList();
  }, [task.task_id, task.version, hub.generation, canRead]);

  const loadReport = (rawId: string) => {
    const clean = rawId.trim();
    if (!clean) return;
    setLoading(true);
    setError("");
    setMdError("");
    setCandError("");
    setView(null);
    setMarkdown(null);
    setCandidate(null);
    setExpandedPhases({});
    setViewMode("structured");
    void hub.query<VerificationView>(`${taskPath(task.task_id)}/verifications/${encodeURIComponent(clean)}`).then(data => {
      setView(data);
      setHistory(prev => [clean, ...prev.filter(x => x !== clean)].slice(0, 10));
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setLoading(false));
  };

  const loadMarkdown = (reportId: string) => {
    setViewMode("markdown");
    if (markdown !== null) return;
    setLoadingMd(true);
    setMdError("");
    void hub.query<{ markdown: string }>(`${taskPath(task.task_id)}/verifications/${encodeURIComponent(reportId)}/markdown`)
      .then(data => setMarkdown(data.markdown))
      .catch(reason => { if (!sessionChanged(reason)) setMdError(codeOf(reason)); })
      .finally(() => setLoadingMd(false));
  };

  const loadCandidate = (candidateId: string) => {
    setLoadingCand(true);
    setCandError("");
    void hub.query<FixedCandidateView>(`${taskPath(task.task_id)}/candidates/${encodeURIComponent(candidateId)}`)
      .then(data => setCandidate(data))
      .catch(reason => { if (!sessionChanged(reason)) setCandError(codeOf(reason)); })
      .finally(() => setLoadingCand(false));
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.taskId !== task.task_id || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    if (jumpTarget.reportId) {
      setReportIdInput(jumpTarget.reportId);
      loadReport(jumpTarget.reportId);
    }
  }, [jumpTarget?.nonce, task.task_id]);

  useEffect(() => {
    if (!copiedMd) return;
    const t = setTimeout(() => setCopiedMd(false), 1400);
    return () => clearTimeout(t);
  }, [copiedMd]);

  const selectDisabledReason = hub.whyCannot("task.command")
    ?? (closed ? "当前任务已暂停或正在取消"
      : !view ? "请先查询正式验收报告"
        : !view.usable ? `当前报告不可用 (${view.reason_code})`
          : view.report.evidence.result !== "passed" ? "仅全部通过的适用报告可选用" : undefined);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {!canRead && (
        <Callout tone="warn">当前账号需要同时具备读取项目资源和查询操作权限，才能查看正式验收报告。</Callout>
      )}

      <VerificationEnvSection hub={hub} projectId={task.project_id} />

      <div className="ch-card">
        <div className="ch-section-head">
          <div>
            <strong style={{ fontSize: 13 }}>当前任务已登记验收报告 ({reportList.length})</strong>
            <p className="ch-muted">点击报告查看阶段结果与详细内容。</p>
          </div>
          <button type="button" className="ch-btn ch-btn-sm" disabled={!canRead || loadingList} onClick={loadReportList}>
            <IconRefresh size={12} />
            <span>{loadingList ? "刷新中…" : "刷新列表"}</span>
          </button>
        </div>

        {reportList.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {reportList.map(item => (
              <button
                key={item.report_id}
                type="button"
                className="ch-card-subtle"
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  flexWrap: "wrap",
                  cursor: "pointer",
                  textAlign: "left",
                  borderColor: view?.report.report_id === item.report_id ? "var(--accent)" : undefined,
                }}
                onClick={() => { setReportIdInput(item.report_id); loadReport(item.report_id); }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <StatusBadge value={item.result} />
                  <StatusBadge value={item.applicability} />
                  <span className="ch-mono" style={{ fontSize: 12 }}>{shortenId(item.report_id, 18, 6)}</span>
                  <span className="ch-code-tag">轮次 {item.round_id}</span>
                  <span className="ch-muted" style={{ fontSize: 12 }}>
                    通过 {item.passed_count} / 失败 {item.failed_count}
                  </span>
                </div>
                <TimeText value={item.observed_at} />
              </button>
            ))}
          </div>
        )}
      </div>

      <details className="ch-disclosure">
        <summary>
          <span>按 Report ID 手动查询其他报告</span>
          <IconSearch size={13} />
        </summary>
        <form
          className="ch-disclosure-body"
          style={{ display: "flex", flexDirection: "column", gap: 8 }}
          onSubmit={e => { e.preventDefault(); loadReport(reportIdInput); }}
        >
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              className="ch-input ch-input-mono"
              aria-label="正式验收报告 ID"
              value={reportIdInput}
              onChange={e => setReportIdInput(e.target.value)}
              required
              maxLength={160}
              placeholder="输入 Report ID（例如 verification-...）"
            />
            <ActionButton type="submit" variant="primary" disabled={!canRead || loading || !reportIdInput.trim()}>
              <IconSearch size={13} />
              <span>{loading ? "查询中…" : "查询报告"}</span>
            </ActionButton>
          </div>
          {history.length > 0 && (
            <div className="ch-preset-row">
              <span className="ch-muted" style={{ fontSize: 11, alignSelf: "center" }}>本会话查询：</span>
              {history.map(id => (
                <button
                  key={id}
                  type="button"
                  className={`ch-preset-btn ch-mono ${view?.report.report_id === id ? "active" : ""}`}
                  onClick={() => { setReportIdInput(id); loadReport(id); }}
                >
                  {shortenId(id, 14, 6)}
                </button>
              ))}
            </div>
          )}
        </form>
      </details>

      {error && <ErrorNotice code={error} prefix="查询正式验收报告失败" />}

      {!view && !loading && !error && (
        <EmptyState
          icon={<IconFileCheck size={20} />}
          title="尚未加载验收报告"
          description="输入 Report ID 查询，或从合并队列审查、请求记录与完成报告中点击 Report ID 直接跳转至此。"
        />
      )}

      {view && (
        <>
          <div className="ch-card">
            <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <IdChip value={view.report.report_id} label="报告" />
                <StatusBadge value={view.report.evidence.result} />
                <StatusBadge value={view.applicability} />
                <span className={`ch-valid-pill ${view.usable ? "ok" : "bad"}`}>
                  {view.usable ? "当前可用" : `不可用 · ${explainCode(view.reason_code).title}`}
                </span>
              </div>

              <div className="ch-btn-group">
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!hub.can("task.command") || !!selectDisabledReason}
                  disabledReason={selectDisabledReason}
                  onClick={() => {
                    void hub.command(`${taskPath(task.task_id)}/verification-selection`, {
                      expected_version: task.version,
                      expected_control_revision: task.control_revision,
                      expected_input_validity_revision: task.input_validity_revision,
                      report_id: view.report.report_id,
                    });
                  }}
                >
                  选用为当前正式报告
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
                  disabled={loading}
                  onClick={() => loadReport(view.report.report_id)}
                >
                  <IconRefresh size={12} />
                  <span>重查</span>
                </button>
              </div>
            </div>

            {queueError && <ErrorNotice code={queueError} prefix="核对报告对应的工作项失败" />}
            {!view.usable && (
              <Callout tone="warn" title={`当前报告已失效：${explainCode(view.reason_code).title}`}>
                请基于最新代码或环境重新验收。
              </Callout>
            )}

            <div className="ch-stat-strip">
              <div className="ch-stat-tile">
                <span className="ch-stat-label">预期必需检查</span>
                <span className="ch-stat-value ch-mono">{view.report.expected_check_ids.length}</span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">通过</span>
                <span className="ch-stat-value ch-mono" style={{ color: "var(--success-fg)" }}>{view.report.passed_check_ids.length}</span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">失败</span>
                <span className="ch-stat-value ch-mono" style={{ color: view.report.failed_check_ids.length ? "var(--danger-fg)" : undefined }}>
                  {view.report.failed_check_ids.length}
                </span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">缺失 / 完整性问题</span>
                <span className="ch-stat-value ch-mono" style={{ color: (view.report.missing_check_ids.length + view.report.integrity_errors.length) ? "var(--warn-fg)" : undefined }}>
                  {view.report.missing_check_ids.length} / {view.report.integrity_errors.length}
                </span>
              </div>
            </div>

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
              <div className="ch-preset-row" role="tablist" aria-label="报告视图模式">
                <button
                  type="button"
                  className={`ch-preset-btn ${viewMode === "structured" ? "active" : ""}`}
                  onClick={() => setViewMode("structured")}
                >
                  结构化阶段详情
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
                    { label: "观察时间", value: <TimeText value={view.report.evidence.observed_at} /> },
                    { label: "控制 / 输入修订", value: `r${view.report.control_revision} / r${view.report.input_validity_revision}` },
                    { label: "资产包摘要", value: <IdChip value={view.report.asset_bundle_digest} /> },
                    { label: "输入集摘要", value: <IdChip value={view.report.input_set.set_digest} /> },
                  ]}
                />

                {view.report.integrity_errors.length > 0 && (
                  <Callout tone="danger" title="证据完整性异常">
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
                      {view.report.integrity_errors.map(err => <span className="ch-code-tag" key={err}>{err}</span>)}
                    </div>
                  </Callout>
                )}

                {view.report.phases.length > 0 && (
                  <div className="ch-table-wrap">
                    <table className="ch-table">
                      <thead>
                        <tr>
                          <th>阶段</th>
                          <th className="num">通过</th>
                          <th className="num">失败</th>
                          <th className="num">退出码</th>
                          <th>完整性问题</th>
                          <th>观察时间</th>
                        </tr>
                      </thead>
                      <tbody>
                        {view.report.phases.map(phase => {
                          const checks = phase.checks ?? [];
                          const hasDetails = checks.length > 0 || Boolean(phase.stdout_tail || phase.stderr_tail);
                          const isExpanded = !!expandedPhases[phase.phase_id];
                          const phaseLabel = PHASE_LABELS[phase.phase]
                            ? `${PHASE_LABELS[phase.phase]} (${phase.phase})`
                            : phase.phase;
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
                                  {phase.failure_detail && <div className="ch-mono">{phase.failure_detail}</div>}
                                </td>
                                <td className="num" style={{ color: "var(--success-fg)" }}>{phase.passed_check_ids.length}</td>
                                <td className="num" style={{ color: phase.failed_check_ids.length ? "var(--danger-fg)" : undefined }}>
                                  {phase.failed_check_ids.length}
                                </td>
                                <td className="num">{phase.exit_code ?? "—"}</td>
                                <td>
                                  {phase.integrity_errors.length > 0
                                    ? phase.integrity_errors.map(e => <span className="ch-code-tag" key={e}>{e}</span>)
                                    : <span className="ch-muted">无</span>}
                                </td>
                                <td><TimeText value={phase.observed_at} /></td>
                              </tr>
                              {hasDetails && isExpanded && (
                                <tr>
                                  <td colSpan={6} style={{ background: "var(--surface-subtle, transparent)", padding: 10 }}>
                                    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                                      {checks.length > 0 && (
                                        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                                          {checks.map(chk => (
                                            <div key={chk.check_id} className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                                              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                                                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                                  <StatusBadge value={chk.status === "error" ? "failed" : chk.status} label={chk.status === "error" ? "异常" : undefined} />
                                                  <span className="ch-code-tag">{CHECK_KIND_LABELS[chk.kind] ?? chk.kind}</span>
                                                  <strong className="ch-mono" style={{ fontSize: 12 }}>{chk.check_id}</strong>
                                                </div>
                                                <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }} className="ch-muted">
                                                  {chk.exit_code !== null && <span>退出码 {chk.exit_code}</span>}
                                                  {chk.http_status !== null && <span>HTTP {chk.http_status}</span>}
                                                  {chk.duration_ms !== null && <span>{chk.duration_ms} ms</span>}
                                                </div>
                                              </div>
                                              <div style={{ fontSize: 12, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{chk.summary}</div>
                                              {chk.stdout_tail && (
                                                <div>
                                                  <span className="ch-muted" style={{ fontSize: 11 }}>stdout（末尾截断）</span>
                                                  <pre className="ch-pre" style={{ maxHeight: 160, overflow: "auto", margin: "4px 0 0" }}>{chk.stdout_tail}</pre>
                                                </div>
                                              )}
                                              {chk.stderr_tail && (
                                                <div>
                                                  <span className="ch-muted" style={{ fontSize: 11 }}>stderr（末尾截断）</span>
                                                  <pre className="ch-pre" style={{ maxHeight: 160, overflow: "auto", margin: "4px 0 0" }}>{chk.stderr_tail}</pre>
                                                </div>
                                              )}
                                            </div>
                                          ))}
                                        </div>
                                      )}
                                      {phase.stdout_tail && (
                                        <div>
                                          <span className="ch-muted" style={{ fontSize: 11 }}>阶段 stdout（末尾截断）</span>
                                          <pre className="ch-pre" style={{ maxHeight: 180, overflow: "auto", margin: "4px 0 0" }}>{phase.stdout_tail}</pre>
                                        </div>
                                      )}
                                      {phase.stderr_tail && (
                                        <div>
                                          <span className="ch-muted" style={{ fontSize: 11 }}>阶段 stderr（末尾截断）</span>
                                          <pre className="ch-pre" style={{ maxHeight: 180, overflow: "auto", margin: "4px 0 0" }}>{phase.stderr_tail}</pre>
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

                {/* Linked Fixed Candidate inspection */}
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
                          { label: "验证环境配置", value: <IdChip value={candidate.record.environment_ref.object_id} /> },
                          { label: "输入集摘要", value: <IdChip value={candidate.record.input_set.set_digest} /> },
                        ]}
                      />
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                        {candidate.applicability.map((app, i) => (
                          <span className="ch-code-tag" key={i}>
                            证据 #{i + 1}：{app.applicability}{app.reason_code ? ` (${app.reason_code})` : ""}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </div>

                <JsonDrawer value={view} title="查看完整正式验收报告 JSON" />
              </div>
            ) : (
              <div>
                {loadingMd && <p className="ch-muted">正在加载可读 Markdown 报告…</p>}
                {mdError && <ErrorNotice code={mdError} prefix="读取可读 Markdown 失败" />}
                {markdown !== null && <MarkdownView content={markdown} />}
              </div>
            )}
          </div>
        </>
      )}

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
