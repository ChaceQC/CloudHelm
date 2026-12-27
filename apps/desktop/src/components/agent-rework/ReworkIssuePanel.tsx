import { useEffect, useState } from "react";
import type { AppNavigation } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import type { PendingCommand, ReworkIssueView, Task } from "../../types";
import type { Hub } from "../../useHub";
import { IconCheckCircle, IconChevronDown, IconRefresh } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge } from "../Primitives";
import type { SelectOption } from "./reworkOptions";
import { ReworkResolveForm } from "./ReworkResolveForm";

const SOURCE_LABELS: Record<ReworkIssueView["source_kind"], string> = {
  review: "代码审查",
  verification: "正式验收",
  integration: "集成检查",
  human_test: "人工测试",
};

export function ReworkIssuePanel({
  hub,
  task,
  nav,
  canQuery,
  taskProgressOpen,
  issues,
  openCount,
  reworkLoading,
  reworkError,
  reworkRefreshError,
  onReload,
  reviewRunOptions,
  verificationOptions,
  buildOpOptions,
  humanTestOptions,
  receiving,
  receiveError,
  receivePending,
  onRetryReceivePending,
  onReceive,
  isResolvingIssue,
  resolveError,
  resolvePending,
  onRetryResolvePending,
  onResolve,
  onToggleResolveOpen,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  canQuery: boolean;
  taskProgressOpen: boolean;
  issues: ReworkIssueView[];
  openCount: number;
  reworkLoading: boolean;
  reworkError: string;
  reworkRefreshError: string;
  onReload: () => void;
  reviewRunOptions: SelectOption[];
  verificationOptions: SelectOption[];
  buildOpOptions: SelectOption[];
  humanTestOptions: SelectOption[];
  receiving: boolean;
  receiveError: string;
  receivePending: PendingCommand | null;
  onRetryReceivePending: () => void;
  onReceive: (mode: "review" | "verification", sourceId: string) => Promise<boolean>;
  isResolvingIssue: (issueId: string) => boolean;
  resolveError: string;
  resolvePending: PendingCommand | null;
  onRetryResolvePending: () => void;
  onResolve: (
    issueId: string,
    payload: { verification_report_id?: string; build_operation_id?: string; review_run_id?: string; human_test_session_id?: string },
  ) => Promise<boolean>;
  onToggleResolveOpen: (open: boolean) => void;
}) {
  const { isExpert } = useUxMode();
  const [receiveMode, setReceiveMode] = useState<"review" | "verification">("review");
  const [receiveSourceId, setReceiveSourceId] = useState("");
  const [manualReceiveSource, setManualReceiveSource] = useState(false);
  const [resolvingIssueId, setResolvingIssueId] = useState<string | null>(null);

  useEffect(() => {
    setResolvingIssueId(null);
    setReceiveSourceId("");
    onToggleResolveOpen(false);
  }, [task.task_id]);

  const receiveOptions = receiveMode === "review" ? reviewRunOptions : verificationOptions;
  const receiveRetryBusy = receivePending ? hub.isBusy(`retry:${receivePending.idempotency_key}`) : false;
  const resolveRetryBusy = resolvePending ? hub.isBusy(`retry:${resolvePending.idempotency_key}`) : false;

  const submitReceive = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!receiveSourceId.trim() || receiving) return;
    const ok = await onReceive(receiveMode, receiveSourceId.trim());
    if (ok) setReceiveSourceId("");
  };

  const receiveFormBody = (
    <form onSubmit={submitReceive} className="ch-stack-sm">
      <div className="ch-row-between ch-row-wrap">
        <span className="ch-muted">从审查记录或验收报告手工登记返工问题</span>
        <label className="ch-manual-toggle">
          <input type="checkbox" checked={manualReceiveSource} onChange={e => setManualReceiveSource(e.target.checked)} />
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
          <option value="verification">按验收报告登记</option>
        </select>
        {!manualReceiveSource && receiveOptions.length > 0 ? (
          <select
            className="ch-select"
            value={receiveOptions.some(o => o.value === receiveSourceId) ? receiveSourceId : ""}
            onChange={e => setReceiveSourceId(e.target.value)}
            required
          >
            <option value="" disabled>{receiveMode === "review" ? "请选择审查 Run" : "请选择验收报告"}</option>
            {receiveOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            value={receiveSourceId}
            onChange={e => setReceiveSourceId(e.target.value)}
            placeholder={receiveMode === "review" ? "输入审查 run_id" : "输入验收报告 ID"}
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
            ? "当前任务还没有审查记录，可先发起只读审查或直接输入 Run ID。"
            : "当前任务还没有验收报告，可先执行验收或直接输入报告 ID。"}
        </span>
      )}
      {receiveError && (
        <ErrorNotice
          code={receiveError}
          prefix="登记返工失败"
          action={receivePending ? (
            <button type="button" className="ch-btn ch-btn-sm" disabled={receiveRetryBusy} onClick={onRetryReceivePending}>
              {receiveRetryBusy ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}
    </form>
  );

  return (
    <section className="ch-card">
      <div className="ch-row-between ch-row-wrap">
        <div className="ch-row">
          <h3 className="ch-section-title">返工问题清单 ({issues.length})</h3>
          {openCount > 0 && <StatusBadge value="open" label={`${openCount} 项未关闭`} />}
        </div>
        <ActionButton size="sm" disabled={!canQuery || reworkLoading} onClick={onReload}>
          <IconRefresh size={12} />
          <span>{reworkLoading ? "刷新中…" : "刷新返工"}</span>
        </ActionButton>
      </div>

      {reworkError && <ErrorNotice code={reworkError} prefix="读取返工列表失败" />}
      {!reworkError && reworkRefreshError && (
        <ErrorNotice code={reworkRefreshError} prefix="后台刷新返工列表失败（仍显示上次结果）" tone="warn" />
      )}
      {resolveError && (
        <ErrorNotice
          code={resolveError}
          prefix="关闭返工失败"
          action={resolvePending ? (
            <button type="button" className="ch-btn ch-btn-sm" disabled={resolveRetryBusy} onClick={onRetryResolvePending}>
              {resolveRetryBusy ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}

      {issues.length === 0 ? (
        <EmptyState
          icon={<IconCheckCircle size={17} />}
          title="暂无返工问题"
          description="当代码审查、正式验收或人工测试发现需要修改的问题并登记返工后，条目会显示在这里。"
        />
      ) : (
        <div className="ch-stack-sm">
          {issues.map(issue => {
            const isResolving = resolvingIssueId === issue.issue_id;
            return (
              <div className="ch-card-subtle ch-stack-xs" key={issue.issue_id}>
                <div className="ch-row-between ch-row-wrap">
                  <div className="ch-row ch-row-wrap ch-gap-xs">
                    <StatusBadge value={issue.state} />
                    <StatusBadge value={issue.severity} />
                    <span className="ch-code-tag">{SOURCE_LABELS[issue.source_kind]}</span>
                    <strong>{issue.title}</strong>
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
                        const nextId = isResolving ? null : issue.issue_id;
                        setResolvingIssueId(nextId);
                        onToggleResolveOpen(nextId !== null);
                      }}
                    >
                      <span>{isResolving ? "收起关闭表单" : "提交关闭证据"}</span>
                    </ActionButton>
                  )}
                </div>

                <MarkdownView content={issue.reason} />

                <div className="ch-row ch-row-wrap ch-gap-xs">
                  {issue.path && <span className="ch-code-inline">{issue.path}{issue.line ? `:${issue.line}` : ""}</span>}
                  {issue.check_ids.map(cid => <span className="ch-code-tag" key={cid}>{cid}</span>)}
                  {issue.source_kind === "verification" && (
                    <IdChip value={issue.source_id} label="原验收报告" onClick={() => nav.openVerification(task.task_id, issue.source_id)} />
                  )}
                  {isExpert && <IdChip value={issue.issue_id} label="问题" />}
                  {isExpert && <IdChip value={issue.candidate_id} label="候选" />}
                </div>

                {isResolving && (
                  <ReworkResolveForm
                    submitting={isResolvingIssue(issue.issue_id)}
                    verificationOptions={verificationOptions}
                    buildOpOptions={buildOpOptions}
                    reviewRunOptions={reviewRunOptions}
                    humanTestOptions={humanTestOptions}
                    onCancel={() => { setResolvingIssueId(null); onToggleResolveOpen(false); }}
                    onSubmit={async payload => {
                      const ok = await onResolve(issue.issue_id, payload);
                      if (ok) {
                        setResolvingIssueId(null);
                        onToggleResolveOpen(false);
                      }
                      return ok;
                    }}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}

      {isExpert ? (
        <div className="ch-card-subtle">{receiveFormBody}</div>
      ) : (
        <details className="ch-disclosure">
          <summary><span>手动登记新的返工问题</span><IconChevronDown size={13} /></summary>
          <div className="ch-disclosure-body">{receiveFormBody}</div>
        </details>
      )}
    </section>
  );
}
