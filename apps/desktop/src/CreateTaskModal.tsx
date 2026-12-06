import { useEffect, useMemo, useState } from "react";
import { bodyOf, codeOf, objectPath } from "./api";
import { IconCheck, IconClose, IconCode } from "./components/Icons";
import { ActionButton, ErrorNotice } from "./components/Primitives";
import type { Hub } from "./useHub";

const DECLARATION_TEMPLATE = JSON.stringify({
  title: "示例任务标题",
  goal: "清晰描述本任务的交付目标与验收要求",
  requirement_ref: { kind: "requirement", object_id: "req-example", revision: "1" },
  acceptance_assets_ref: { kind: "acceptance_assets", object_id: "assets-example", revision: "1" },
  source_ref: { kind: "source", object_id: "source-example", revision: "0000000000000000000000000000000000000000" },
  budget: { amount: "5", currency: "USD" },
  resource_scope_ref: { kind: "policy", object_id: "resource-policy-example", revision: "1" },
  human_test_policy_ref: { kind: "policy", object_id: "human-test-policy-example", revision: "1" },
}, null, 2);

const EXPECTED_REF_KINDS: Record<string, string> = {
  requirement_ref: "requirement",
  acceptance_assets_ref: "acceptance_assets",
  source_ref: "source",
  resource_scope_ref: "policy",
  human_test_policy_ref: "policy",
};
const COMMIT_SHA_RE = /^[0-9a-f]{40}([0-9a-f]{24})?$/;
const BUDGET_AMOUNT_RE = /^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$/;

const BUDGET_PRESETS = ["1", "5", "10", "20"];

export function CreateTaskModal({ hub, close }: { hub: Hub; close: () => void }) {
  const [mode, setMode] = useState<"reference" | "declaration">("reference");
  const [sourceId, setSourceId] = useState("");
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [budget, setBudget] = useState("5");
  const [currency, setCurrency] = useState<"USD" | "CNY">("USD");
  const [declaration, setDeclaration] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const project = hub.snapshot?.project;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  const jsonValidation = useMemo(() => {
    if (mode !== "declaration" || !declaration.trim()) return null;
    try {
      const parsed = bodyOf(JSON.parse(declaration));
      const required = [
        "title", "goal", "requirement_ref", "acceptance_assets_ref",
        "source_ref", "budget", "resource_scope_ref", "human_test_policy_ref",
      ];
      const missing = required.filter(key => !(key in parsed));
      if (missing.length > 0) {
        return { ok: false, message: `缺少必需字段：${missing.join(", ")}` };
      }
      if (typeof parsed.title !== "string" || !parsed.title.trim() || typeof parsed.goal !== "string" || !parsed.goal.trim()) {
        return { ok: false, message: "title 与 goal 必须为非空字符串" };
      }
      for (const [field, expectedKind] of Object.entries(EXPECTED_REF_KINDS)) {
        const ref = parsed[field] as Record<string, unknown> | null | undefined;
        if (!ref || typeof ref !== "object" || Array.isArray(ref)) {
          return { ok: false, message: `${field} 必须为引用对象` };
        }
        if (ref.kind !== expectedKind) {
          return { ok: false, message: `${field}.kind 必须为 "${expectedKind}"` };
        }
        if (typeof ref.object_id !== "string" || !ref.object_id.trim() || typeof ref.revision !== "string" || !ref.revision.trim()) {
          return { ok: false, message: `${field} 缺少有效的 object_id 或 revision` };
        }
      }
      const sourceRef = parsed.source_ref as Record<string, unknown>;
      if (!COMMIT_SHA_RE.test(String(sourceRef.revision))) {
        return { ok: false, message: "source_ref.revision 须为 40 或 64 位小写十六进制完整 commit SHA" };
      }
      const b = parsed.budget as Record<string, unknown> | null | undefined;
      if (!b || typeof b !== "object" || !BUDGET_AMOUNT_RE.test(String(b.amount ?? "")) || !["USD", "CNY"].includes(String(b.currency))) {
        return { ok: false, message: "budget 须包含合法十进制 amount 与 USD/CNY currency" };
      }
      return { ok: true, message: "JSON 与基础契约结构有效（提交时仍以服务端已登记引用为准）" };
    } catch (reason) {
      return { ok: false, message: codeOf(reason) };
    }
  }, [mode, declaration]);

  if (!project) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    let body: Record<string, unknown>;
    try {
      body = mode === "reference"
        ? {
          expected_project_revision: project.revision,
          source_operation_id: sourceId.trim(),
          title: title.trim(),
          goal: goal.trim(),
          budget: { amount: budget.trim(), currency },
        }
        : {
          expected_project_revision: project.revision,
          declaration: bodyOf(JSON.parse(declaration)),
        };
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }

    setSubmitting(true);
    const route = objectPath(project.project_id, mode === "reference" ? "reference-tasks" : "tasks", "").replace(/\/$/, "");
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok) {
      close();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-create-task-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-create-task-title" className="ch-modal-title">提交新任务</h2>
            <span className="ch-field-hint">项目：{project.name}（修订 r{project.revision}）</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-field">
            <span className="ch-field-label">输入方式</span>
            <div className="ch-preset-row">
              <button
                type="button"
                className={`ch-preset-btn ${mode === "reference" ? "active" : ""}`}
                onClick={() => { setMode("reference"); setError(""); }}
              >
                已登记的参照源码
              </button>
              <button
                type="button"
                className={`ch-preset-btn ${mode === "declaration" ? "active" : ""}`}
                onClick={() => { setMode("declaration"); setError(""); }}
              >
                完整 TaskDeclaration JSON
              </button>
            </div>
          </div>

          {mode === "reference" ? (
            <>
              <label className="ch-field">
                <span className="ch-field-label">已完成的源码导入 Operation ID</span>
                <input
                  className="ch-input ch-input-mono"
                  value={sourceId}
                  onChange={e => setSourceId(e.target.value)}
                  required
                  maxLength={160}
                  placeholder="例如 source-import-..."
                />
              </label>

              <label className="ch-field">
                <span className="ch-field-label">任务标题</span>
                <input
                  className="ch-input"
                  value={title}
                  onChange={e => setTitle(e.target.value)}
                  required
                  maxLength={160}
                  placeholder="简明概括本次工程目标"
                />
              </label>

              <label className="ch-field">
                <span className="ch-field-label">目标说明</span>
                <textarea
                  className="ch-textarea"
                  value={goal}
                  onChange={e => setGoal(e.target.value)}
                  required
                  maxLength={4096}
                  rows={4}
                  placeholder="描述需要实现的功能、边界或验收口径"
                />
              </label>

              <div className="ch-form-row">
                <div className="ch-field">
                  <span className="ch-field-label">
                    <span>预算上限</span>
                    <span className="ch-preset-row">
                      {BUDGET_PRESETS.map(val => (
                        <button
                          key={val}
                          type="button"
                          className={`ch-preset-btn ${budget === val ? "active" : ""}`}
                          onClick={() => setBudget(val)}
                        >
                          {val}
                        </button>
                      ))}
                    </span>
                  </span>
                  <input
                    className="ch-input ch-input-mono"
                    value={budget}
                    onChange={e => setBudget(e.target.value)}
                    required
                    inputMode="decimal"
                    pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
                  />
                </div>
                <label className="ch-field">
                  <span className="ch-field-label">币种</span>
                  <select className="ch-select" value={currency} onChange={e => setCurrency(e.target.value as "USD" | "CNY")}>
                    <option value="USD">USD（美元 · 匹配 USD/免费/未定价模型）</option>
                    <option value="CNY">CNY（人民币 · 匹配 CNY/免费/未定价模型）</option>
                  </select>
                </label>
              </div>
            </>
          ) : (
            <div className="ch-field">
              <div className="ch-field-label">
                <span>TaskDeclaration JSON</span>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => setDeclaration(DECLARATION_TEMPLATE)}
                >
                  <IconCode size={12} />
                  <span>填入骨架模板</span>
                </button>
              </div>
              <textarea
                className="ch-textarea ch-input-mono"
                value={declaration}
                onChange={e => setDeclaration(e.target.value)}
                required
                rows={13}
                spellCheck={false}
                placeholder="粘贴包含已登记 requirement、acceptance_assets、source 和 policy 引用的 JSON 对象"
              />
              {jsonValidation && (
                <span className={`ch-valid-pill ${jsonValidation.ok ? "ok" : "bad"}`}>
                  {jsonValidation.ok && <IconCheck size={12} />}
                  <span>{jsonValidation.message}</span>
                </span>
              )}
            </div>
          )}

          {error && <ErrorNotice code={error} prefix="提交未完成" />}
        </div>

        <div className="ch-modal-foot">
          <span className="ch-field-hint" style={{ marginRight: "auto" }}>
            创建后任务为草稿状态，需单独点击「启动任务」推进。
          </span>
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !hub.can("task.command") || (mode === "declaration" && jsonValidation !== null && !jsonValidation.ok)}
            disabledReason={hub.whyCannot("task.command") ?? (jsonValidation && !jsonValidation.ok ? jsonValidation.message : undefined)}
          >
            {submitting ? "正在提交并等待回执…" : "提交任务"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
