import { useEffect, useMemo, useRef, useState } from "react";
import { clearDraft, makeDraftKey, readDraft, writeDraft } from "../lib/drafts";
import { useCommandAction } from "../lib/useCommandAction";
import type { HumanTestSession, PendingCommand } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { ActionButton, ErrorNotice } from "./Primitives";

type ConclusionChoice = "" | "passed" | "changes_requested" | "skipped";

type ConclusionDraft = {
  choice: ConclusionChoice;
  summary: string;
  steps: string;
  expected: string;
  actual: string;
  skipReason: string;
};

const EMPTY_DRAFT: ConclusionDraft = {
  choice: "",
  summary: "",
  steps: "",
  expected: "",
  actual: "",
  skipReason: "",
};

const VALID_CHOICES = new Set<ConclusionChoice>(["", "passed", "changes_requested", "skipped"]);

function isConclusionDraftEmpty(draft: ConclusionDraft): boolean {
  return !draft.choice
    && !draft.summary
    && !draft.steps
    && !draft.expected
    && !draft.actual
    && !draft.skipReason;
}

function hasFeedbackContent(draft: ConclusionDraft): boolean {
  return Boolean(
    draft.summary.trim()
    || draft.steps.trim()
    || draft.expected.trim()
    || draft.actual.trim(),
  );
}

function loadConclusionDraft(key: string): { draft: ConclusionDraft; restored: boolean } {
  const saved = readDraft<Partial<ConclusionDraft>>(key);
  if (!saved || typeof saved !== "object") {
    return { draft: EMPTY_DRAFT, restored: false };
  }
  const choice: ConclusionChoice = typeof saved.choice === "string" && VALID_CHOICES.has(saved.choice as ConclusionChoice)
    ? (saved.choice as ConclusionChoice)
    : "";
  const draft: ConclusionDraft = {
    choice,
    summary: typeof saved.summary === "string" ? saved.summary : "",
    steps: typeof saved.steps === "string" ? saved.steps : "",
    expected: typeof saved.expected === "string" ? saved.expected : "",
    actual: typeof saved.actual === "string" ? saved.actual : "",
    skipReason: typeof saved.skipReason === "string" ? saved.skipReason : "",
  };
  if (isConclusionDraftEmpty(draft)) {
    clearDraft(key);
    return { draft: EMPTY_DRAFT, restored: false };
  }
  return { draft, restored: true };
}

export function HumanTestConclusionForm({
  hub,
  route,
  guard,
  session,
  taskId,
  current,
  assigned,
  active,
  onSubmitted,
}: {
  hub: Hub;
  route: string;
  guard: Record<string, unknown>;
  session: HumanTestSession;
  taskId?: string;
  current: boolean;
  assigned: boolean;
  active: boolean;
  onSubmitted?: () => void;
}) {
  const draftKey = useMemo(
    () => makeDraftKey("human-test-conclusion", taskId, session.session_id),
    [taskId, session.session_id],
  );
  const initial = useMemo(() => loadConclusionDraft(draftKey), []);
  const [form, setForm] = useState<ConclusionDraft>(initial.draft);
  const [restored, setRestored] = useState<boolean>(initial.restored);
  const [notesOpen, setNotesOpen] = useState<boolean>(() => hasFeedbackContent(initial.draft));

  const submitAction = useCommandAction(hub);
  const submitLockKey = `human-test:${session.session_id}:conclusion`;
  const submitting = submitAction.isRunning("conclusion");

  const mountedRef = useRef(true);
  const formRef = useRef<ConclusionDraft>(form);
  formRef.current = form;
  const draftKeyRef = useRef<string>(draftKey);
  draftKeyRef.current = draftKey;
  const prevKeyRef = useRef<string>(draftKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (prevKeyRef.current === draftKey) return;
    prevKeyRef.current = draftKey;
    const loaded = loadConclusionDraft(draftKey);
    formRef.current = loaded.draft;
    setForm(loaded.draft);
    setRestored(loaded.restored);
    setNotesOpen(hasFeedbackContent(loaded.draft));
    submitAction.clearError();
  }, [draftKey]);

  const patchForm = (patch: Partial<ConclusionDraft>) => {
    const next: ConclusionDraft = { ...formRef.current, ...patch };
    formRef.current = next;
    setForm(next);
    setRestored(false);
    if (isConclusionDraftEmpty(next)) {
      clearDraft(draftKeyRef.current);
    } else {
      writeDraft<ConclusionDraft>(draftKeyRef.current, next);
    }
  };

  const resetDraft = () => {
    clearDraft(draftKeyRef.current);
    formRef.current = EMPTY_DRAFT;
    setForm(EMPTY_DRAFT);
    setRestored(false);
    setNotesOpen(false);
    submitAction.clearError();
  };

  const { choice: rawChoice, summary, steps, expected, actual, skipReason } = form;
  const skipAllowed = session.policy.skip_allowed;
  const choice: ConclusionChoice = !skipAllowed && rawChoice === "skipped" ? "" : rawChoice;
  const hasDraftContent = !isConclusionDraftEmpty(form);
  const isChangesRequested = choice === "changes_requested";
  const showOptionalNotesToggle = choice === "passed" || choice === "skipped";

  const summaryRequired = isChangesRequested || Boolean(steps.trim() || expected.trim() || actual.trim());
  const conclusionAction = choice === "passed"
    ? "human_test.pass"
    : choice === "changes_requested" ? "human_test.request_changes" : "human_test.skip";

  const skipDisabled = !skipAllowed ? "当前任务策略要求必须完成人工测试，不支持跳过"
    : session.state === "completed" ? "本轮已提交结论" : hub.whyCannot("human_test.skip", submitLockKey);
  const inactiveReason = session.state === "expired" || session.state === "cancelled"
    ? "本轮已结束，不能再提交通过或需要修改。"
    : session.verification_mode === "artifact_review" ? "本轮尚未就绪，暂不能提交通过或需要修改。"
      : !session.environment_id ? "本轮未启动预览，无法提交通过或需要修改。"
        : "打开预览完成体验并确认进入测试后，即可提交通过或需要修改。";
  const concludeReason = !choice ? "请先选择测试结论"
    : !assigned ? "仅本轮指定测试人可提交结论"
      : !current ? "正在同步本轮测试状态，请稍候"
        : (choice === "skipped" ? skipDisabled : hub.whyCannot(conclusionAction, submitLockKey))
          ?? (choice === "skipped" && !skipReason.trim() ? "请填写跳过原因"
            : choice !== "skipped" && !active ? inactiveReason
              : summaryRequired && !summary.trim() ? "请填写问题摘要" : undefined);

  const activePending: PendingCommand | null = submitAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === submitAction.pendingConflict?.idempotency_key)
    ? submitAction.pendingConflict
    : null;

  const submitLabel = submitting
    ? "提交中…"
    : choice === "passed"
      ? "提交通过结论"
      : choice === "changes_requested"
        ? "提交修改反馈"
        : choice === "skipped"
          ? "确认跳过人工测试"
          : "请先选择测试结论";

  const feedbackFields = (
    <div className="ch-stack">
      <label className="ch-field">
        <span className="ch-field-label">
          <span>{isChangesRequested ? "问题摘要（必填）" : "反馈摘要"}{!isChangesRequested && summaryRequired ? "（必填）" : !isChangesRequested ? "（选填）" : ""}</span>
        </span>
        <textarea
          className="ch-textarea"
          rows={3}
          disabled={submitting}
          value={summary}
          onChange={e => patchForm({ summary: e.target.value })}
          maxLength={4096}
          required={summaryRequired}
          placeholder={isChangesRequested
            ? "简明描述发现的问题及需要修改的内容"
            : "补充本次测试的观察记录或备注（可留空）"}
        />
      </label>

      <label className="ch-field">
        <span className="ch-field-label">复现步骤（选填）</span>
        <textarea
          className="ch-textarea"
          disabled={submitting}
          value={steps}
          onChange={e => patchForm({ steps: e.target.value })}
          maxLength={8192}
          rows={2}
          placeholder="记录触发该问题的关键操作步骤"
        />
      </label>

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">预期结果（选填）</span>
          <textarea
            className="ch-textarea"
            disabled={submitting}
            value={expected}
            onChange={e => patchForm({ expected: e.target.value })}
            maxLength={4096}
            rows={2}
            placeholder="期望界面或接口如何表现"
          />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">实际结果（选填）</span>
          <textarea
            className="ch-textarea"
            disabled={submitting}
            value={actual}
            onChange={e => patchForm({ actual: e.target.value })}
            maxLength={4096}
            rows={2}
            placeholder="实际看到的现象或报错信息"
          />
        </label>
      </div>
    </div>
  );

  return (
    <form
      className="ch-card"
      onSubmit={async e => {
        e.preventDefault();
        if (concludeReason || !choice || submitting) return;
        const submitKey = draftKeyRef.current;
        const feedback = summary.trim()
          ? {
            summary: summary.trim(),
            steps: steps.trim() || null,
            expected: expected.trim() || null,
            actual: actual.trim() || null,
            attachment_refs: [],
          }
          : null;
        const outcome = await submitAction.run(
          `${route}/conclusion`,
          {
            ...guard,
            conclusion: choice,
            feedback,
            skip_reason: choice === "skipped" ? skipReason.trim() : null,
          },
          "POST",
          { actionKey: "conclusion", lockKey: submitLockKey },
        );
        if (outcome.ok) {
          clearDraft(submitKey);
          if (mountedRef.current && draftKeyRef.current === submitKey) {
            formRef.current = EMPTY_DRAFT;
            setForm(EMPTY_DRAFT);
            setRestored(false);
            setNotesOpen(false);
          }
          onSubmitted?.();
        }
      }}
    >
      <div className="ch-section-head ch-row-wrap">
        <div className="ch-row ch-row-wrap">
          <span className="ch-ht-step-badge" aria-hidden="true">3</span>
          <h4 className="ch-section-title">提交测试结论</h4>
          {restored && hasDraftContent && (
            <span className="ch-code-tag" role="status">已恢复本地草稿</span>
          )}
        </div>
        {hasDraftContent && (
          <button type="button" className="ch-btn ch-btn-sm" disabled={submitting} onClick={resetDraft}>
            清空草稿
          </button>
        )}
      </div>

      {!active && assigned && <p className="ch-muted">{inactiveReason}</p>}

      <div className={skipAllowed ? "ch-choice-grid" : "ch-form-row"} role="radiogroup" aria-label="人工测试结论">
        <button
          type="button"
          role="radio"
          aria-checked={choice === "passed"}
          disabled={!assigned || !active || !hub.can("human_test.pass", submitLockKey) || submitting}
          className={`ch-choice-card ${choice === "passed" ? "selected pass" : ""}`}
          onClick={() => patchForm({ choice: "passed" })}
        >
          <span className="ch-radio-choice-head">
            <span className="ch-radio-dot" aria-hidden="true" />
            <span>通过</span>
          </span>
          <span className="ch-muted">功能与交互符合预期，可以进入后续流程</span>
        </button>

        <button
          type="button"
          role="radio"
          aria-checked={choice === "changes_requested"}
          disabled={!assigned || !active || !hub.can("human_test.request_changes", submitLockKey) || submitting}
          className={`ch-choice-card ${choice === "changes_requested" ? "selected changes" : ""}`}
          onClick={() => patchForm({ choice: "changes_requested" })}
        >
          <span className="ch-radio-choice-head">
            <span className="ch-radio-dot" aria-hidden="true" />
            <span>需要修改</span>
          </span>
          <span className="ch-muted">发现问题需要返工，需填写问题反馈</span>
        </button>

        {skipAllowed && (
          <button
            type="button"
            role="radio"
            aria-checked={choice === "skipped"}
            disabled={!assigned || !!skipDisabled || submitting}
            title={skipDisabled}
            className={`ch-choice-card ${choice === "skipped" ? "selected skip" : ""}`}
            onClick={() => patchForm({ choice: "skipped" })}
          >
            <span className="ch-radio-choice-head">
              <span className="ch-radio-dot" aria-hidden="true" />
              <span>跳过</span>
            </span>
            <span className="ch-muted">
              {skipDisabled ?? "按策略跳过本轮测试，需填写跳过原因"}
            </span>
          </button>
        )}
      </div>

      {choice === "skipped" && (
        <label className="ch-field">
          <span className="ch-field-label">跳过原因（必填）</span>
          <input
            className="ch-input"
            disabled={submitting}
            value={skipReason}
            onChange={e => patchForm({ skipReason: e.target.value })}
            maxLength={160}
            required
            placeholder="说明按策略跳过本轮人工测试的原因"
          />
        </label>
      )}

      {/* 仅选中「需要修改」时展开必填反馈与 Bug 复现步骤；选「通过」或「跳过」时默认折叠 */}
      {isChangesRequested && feedbackFields}

      {showOptionalNotesToggle && (
        <details
          className="ch-disclosure"
          open={notesOpen}
          onToggle={e => setNotesOpen(e.currentTarget.open)}
        >
          <summary>
            <span>补充测试备注（选填）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body">
            {feedbackFields}
          </div>
        </details>
      )}

      {submitAction.error && (
        <ErrorNotice
          code={submitAction.error}
          prefix="提交测试结论失败"
          action={activePending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(`retry:${activePending.idempotency_key}`)}
              disabledReason={hub.whyCannot(undefined, `retry:${activePending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(activePending).then(res => {
                  if (res.ok) {
                    submitAction.clearError();
                    clearDraft(draftKeyRef.current);
                    if (mountedRef.current) {
                      formRef.current = EMPTY_DRAFT;
                      setForm(EMPTY_DRAFT);
                      setRestored(false);
                      setNotesOpen(false);
                    }
                    onSubmitted?.();
                  } else if (res.error) {
                    submitAction.setError(res.error);
                  }
                });
              }}
            >
              {hub.isBusy(`retry:${activePending.idempotency_key}`) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}

      <div className="ch-row-between ch-row-wrap">
        {!skipAllowed ? (
          <p className="ch-muted">当前任务策略要求必须完成人工测试，不支持跳过</p>
        ) : <span />}
        <ActionButton
          type="submit"
          variant={isChangesRequested ? "default" : "primary"}
          className={isChangesRequested ? "ch-btn-warn" : ""}
          disabled={submitting || !!concludeReason}
          disabledReason={concludeReason}
        >
          {submitLabel}
        </ActionButton>
      </div>
    </form>
  );
}
