import { useState } from "react";
import type { HumanTestSession } from "../types";
import type { Hub } from "../useHub";
import { IconCheck } from "./Icons";
import { ActionButton, Callout } from "./Primitives";

export function HumanTestConclusionForm({
  hub,
  route,
  guard,
  session,
  current,
  assigned,
  active,
}: {
  hub: Hub;
  route: string;
  guard: Record<string, unknown>;
  session: HumanTestSession;
  current: boolean;
  assigned: boolean;
  active: boolean;
}) {
  const [choice, setChoice] = useState<"" | "passed" | "changes_requested" | "skipped">("");
  const [summary, setSummary] = useState("");
  const [steps, setSteps] = useState("");
  const [expected, setExpected] = useState("");
  const [actual, setActual] = useState("");
  const [skipReason, setSkipReason] = useState("");

  const summaryRequired = choice === "changes_requested" || !!(steps.trim() || expected.trim() || actual.trim());
  const conclusionAction = choice === "passed"
    ? "human_test.pass"
    : choice === "changes_requested" ? "human_test.request_changes" : "human_test.skip";

  const canConclude = current && assigned && !!choice && hub.can(conclusionAction)
    && (active || (choice === "skipped" && ["preparing", "awaiting_human", "testing", "expired", "cancelled"].includes(session.state)))
    && (choice !== "skipped" || (session.policy.skip_allowed && !!skipReason.trim()))
    && (!summaryRequired || !!summary.trim());

  const concludeReason = !choice ? "请先选择人工结论"
    : !assigned ? "仅指定测试者可提交人工结论"
      : hub.whyCannot(conclusionAction)
        ?? (choice === "skipped" && !session.policy.skip_allowed ? "当前任务策略不允许跳过人工测试"
          : choice === "skipped" && !skipReason.trim() ? "跳过人测必须填写跳过原因"
            : summaryRequired && !summary.trim() ? "当前选项或已填详情要求填写反馈摘要"
              : !active && choice !== "skipped" ? "请先进入预览、刷新访问状态并确认开始测试"
                : choice === "skipped" && !["preparing", "awaiting_human", "testing", "expired", "cancelled"].includes(session.state)
                  ? "当前轮次状态不支持跳过结论" : undefined);

  return (
    <form
      className="ch-card"
      onSubmit={e => {
        e.preventDefault();
        if (!canConclude || !choice) return;
        const feedback = summary.trim()
          ? {
            summary: summary.trim(),
            steps: steps.trim() || null,
            expected: expected.trim() || null,
            actual: actual.trim() || null,
            attachment_refs: [],
          }
          : null;
        void hub.command(`${route}/conclusion`, {
          ...guard,
          conclusion: choice,
          feedback,
          skip_reason: choice === "skipped" ? skipReason.trim() : null,
        });
      }}
    >
      <div className="ch-section-head">
        <h4 className="ch-section-title">提交人工结论</h4>
        <span className="ch-muted">由指定测试者按实际情况填写，Agent 不代填人类结论</span>
      </div>

      <Callout tone="warn">
        提交内容会写入本机命令日志并持久化到 Hub，请勿在反馈文本中输入凭据、密钥或敏感生产数据。
      </Callout>
      {!active && assigned && (
        <p className="ch-muted">
          {session.state === "expired" || session.state === "cancelled"
            ? "本轮已经结束，不能再提交通过或需要修改。"
            : "进入应用后，请先刷新访问状态并确认开始测试，才能提交通过或需要修改。"}
        </p>
      )}

      <div className="ch-choice-grid" role="radiogroup" aria-label="人工测试结论">
        <button
          type="button"
          role="radio"
          aria-checked={choice === "passed"}
          disabled={!assigned || !active || !hub.can("human_test.pass")}
          className={`ch-choice-card ${choice === "passed" ? "selected pass" : ""}`}
          onClick={() => setChoice("passed")}
        >
          <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {choice === "passed" && <IconCheck size={13} />}
            <span>通过 (passed)</span>
          </strong>
          <span className="ch-muted">当前候选经人工验证符合预期</span>
        </button>

        <button
          type="button"
          role="radio"
          aria-checked={choice === "changes_requested"}
          disabled={!assigned || !active || !hub.can("human_test.request_changes")}
          className={`ch-choice-card ${choice === "changes_requested" ? "selected changes" : ""}`}
          onClick={() => setChoice("changes_requested")}
        >
          <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {choice === "changes_requested" && <IconCheck size={13} />}
            <span>需要修改</span>
          </strong>
          <span className="ch-muted">发现问题需返工（须填反馈摘要）</span>
        </button>

        <button
          type="button"
          role="radio"
          aria-checked={choice === "skipped"}
          disabled={!assigned || !session.policy.skip_allowed || !hub.can("human_test.skip")}
          title={!session.policy.skip_allowed ? "当前任务策略不允许跳过人工测试" : undefined}
          className={`ch-choice-card ${choice === "skipped" ? "selected skip" : ""}`}
          onClick={() => setChoice("skipped")}
        >
          <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {choice === "skipped" && <IconCheck size={13} />}
            <span>跳过 (skipped)</span>
          </strong>
          <span className="ch-muted">
            {session.policy.skip_allowed ? "未完成人工验证（须填跳过原因）" : "当前策略不允许跳过"}
          </span>
        </button>
      </div>

      {choice === "skipped" && (
        <label className="ch-field">
          <span className="ch-field-label">跳过原因（必填）</span>
          <input
            className="ch-input"
            value={skipReason}
            onChange={e => setSkipReason(e.target.value)}
            maxLength={160}
            required
            placeholder="说明按策略跳过本轮人工测试的明确依据"
          />
        </label>
      )}

      <label className="ch-field">
        <span className="ch-field-label">
          <span>反馈摘要{summaryRequired ? "（必填）" : "（可选）"}</span>
        </span>
        <textarea
          className="ch-textarea"
          value={summary}
          onChange={e => setSummary(e.target.value)}
          maxLength={4096}
          required={summaryRequired}
          placeholder="概括测试观察结果或需要修改的核心问题"
        />
      </label>

      <label className="ch-field">
        <span className="ch-field-label">操作步骤（可选）</span>
        <textarea className="ch-textarea" value={steps} onChange={e => setSteps(e.target.value)} maxLength={8192} rows={2} />
      </label>

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">预期结果（可选）</span>
          <textarea className="ch-textarea" value={expected} onChange={e => setExpected(e.target.value)} maxLength={4096} rows={2} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">实际结果（可选）</span>
          <textarea className="ch-textarea" value={actual} onChange={e => setActual(e.target.value)} maxLength={4096} rows={2} />
        </label>
      </div>

      <div style={{ display: "flex", justifyContent: "flex-end" }}>
        <ActionButton type="submit" variant="primary" disabled={!canConclude} disabledReason={concludeReason}>
          提交所选结论
        </ActionButton>
      </div>
    </form>
  );
}
