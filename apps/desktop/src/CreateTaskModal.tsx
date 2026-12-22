import { useEffect, useMemo, useState } from "react";
import { bodyOf, codeOf, objectPath, sessionChanged } from "./api";
import { IconCheck, IconChevronDown, IconClose, IconCode, IconPlay } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, SegmentedControl } from "./components/Primitives";
import { SourceImportSelector } from "./components/SourceImportSelector";
import type { CollaborationMode, SourceImportListView } from "./types";
import type { Hub } from "./useHub";

const DECLARATION_TEMPLATE = JSON.stringify({
  title: "示例任务标题",
  goal: "清晰描述本任务的交付目标与验收要求",
  requirement_ref: { kind: "requirement", object_id: "req-example", revision: "1" },
  acceptance_assets_ref: { kind: "acceptance_assets", object_id: "assets-example", revision: "1" },
  source_ref: { kind: "source", object_id: "source-example", revision: "0000000000000000000000000000000000000000" },
  budget: { amount: "10", currency: "USD" },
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
const BUDGET_PRESETS = ["5", "10", "20", "50"];

export function CreateTaskModal({
  hub,
  close,
  onCreated,
}: {
  hub: Hub;
  close: () => void;
  onCreated?: (taskId: string) => void;
}) {
  const project = hub.snapshot?.project;
  const defaults = project?.automation;

  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [collaborationMode, setCollaborationMode] = useState<CollaborationMode>(
    defaults?.default_collaboration_mode ?? "single",
  );
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [mode, setMode] = useState<"reference" | "declaration">("reference");
  const [sourceId, setSourceId] = useState("");
  const [sourceTouched, setSourceTouched] = useState(false);
  const [budget, setBudget] = useState(defaults?.default_budget_amount ?? "10");
  const [currency, setCurrency] = useState<"USD" | "CNY">(defaults?.default_budget_currency ?? "USD");
  const [budgetTouched, setBudgetTouched] = useState(false);
  const [declaration, setDeclaration] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  // Quietly detect if the project has no registered source yet so first-time users get a one-click helper.
  const [hasRegisteredSource, setHasRegisteredSource] = useState<boolean | null>(null);
  const [importingRef, setImportingRef] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  useEffect(() => {
    if (!project || !hub.generation) return;
    let active = true;
    void hub.query<SourceImportListView>(
      `/api/projects/${encodeURIComponent(project.project_id)}/source-imports`,
      () => active,
    ).then(
      data => {
        if (!active) return;
        const registered = data.items.filter(item => item.state === "registered");
        setHasRegisteredSource(registered.length > 0);
      },
      reason => {
        if (!sessionChanged(reason) && active) setHasRegisteredSource(null);
      },
    );
    return () => { active = false; };
  }, [project?.project_id, hub.generation]);

  const jsonValidation = useMemo(() => {
    if (mode !== "declaration" || !declaration.trim()) return null;
    try {
      const parsed = bodyOf(JSON.parse(declaration));
      const required = [
        "title", "goal", "requirement_ref", "acceptance_assets_ref",
        "source_ref", "budget", "resource_scope_ref", "human_test_policy_ref",
      ];
      const missing = required.filter(key => !(key in parsed));
      if (missing.length > 0) return { ok: false, message: `缺少必需字段：${missing.join(", ")}` };
      if (typeof parsed.title !== "string" || !parsed.title.trim() || typeof parsed.goal !== "string" || !parsed.goal.trim()) {
        return { ok: false, message: "title 与 goal 必须为非空字符串" };
      }
      for (const [field, expectedKind] of Object.entries(EXPECTED_REF_KINDS)) {
        const ref = parsed[field] as Record<string, unknown> | null | undefined;
        if (!ref || typeof ref !== "object" || Array.isArray(ref)) return { ok: false, message: `${field} 必须为引用对象` };
        if (ref.kind !== expectedKind) return { ok: false, message: `${field}.kind 必须为 "${expectedKind}"` };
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
      return { ok: true, message: "JSON 格式校验通过" };
    } catch (reason) {
      return { ok: false, message: codeOf(reason) };
    }
  }, [mode, declaration]);

  if (!project) return null;

  const quickImportReference = async () => {
    setError("");
    setImportingRef(true);
    const outcome = await hub.command(
      `/api/projects/${encodeURIComponent(project.project_id)}/source-imports`,
      { expected_project_revision: project.revision, reference_revision: "p0-reference-input-set-r1" },
    );
    setImportingRef(false);
    if (outcome.ok) {
      setAdvancedOpen(true);
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    let body: Record<string, unknown>;
    try {
      if (mode === "reference") {
        body = {
          expected_project_revision: project.revision,
          title: title.trim(),
          goal: goal.trim(),
          collaboration_mode: collaborationMode,
        };
        if (sourceTouched && sourceId.trim()) {
          body.source_operation_id = sourceId.trim();
        }
        if (budgetTouched && budget.trim()) {
          body.budget = { amount: budget.trim(), currency };
        }
      } else {
        body = {
          expected_project_revision: project.revision,
          declaration: bodyOf(JSON.parse(declaration)),
        };
      }
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }

    setSubmitting(true);
    const route = objectPath(project.project_id, mode === "reference" ? "reference-tasks" : "tasks", "").replace(/\/$/, "");
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok) {
      const result = outcome.receipt?.result;
      const taskObj = (result?.task as Record<string, unknown> | undefined) ?? result;
      const createdId = typeof taskObj?.task_id === "string" ? taskObj.task_id : "";
      close();
      if (createdId && onCreated) onCreated(createdId);
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const defaultBudgetText = `${defaults?.default_budget_amount ?? "10"} ${defaults?.default_budget_currency ?? "USD"}`;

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
            <h2 id="ch-create-task-title" className="ch-modal-title">新建需求</h2>
            <span className="ch-field-hint">
              项目：{project.name} · 默认预算 {defaultBudgetText}，提交后自动开始开发与验收
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {mode === "reference" && (
            <>
              <label className="ch-field">
                <span className="ch-field-label">需求标题</span>
                <input
                  className="ch-input"
                  value={title}
                  onChange={e => setTitle(e.target.value)}
                  required
                  autoFocus
                  maxLength={160}
                  placeholder="例如：为便签列表新增按标题和正文搜索"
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
                  placeholder="写清需要实现的功能、页面交互、接口变化或验收标准"
                />
              </label>

              <div className="ch-field">
                <span className="ch-field-label">协作方式</span>
                <div className="ch-collab-choices">
                  <button
                    type="button"
                    className={`ch-choice-card ${collaborationMode === "single" ? "selected skip" : ""}`}
                    onClick={() => setCollaborationMode("single")}
                  >
                    <strong>单开发自动</strong>
                    <span className="ch-muted" style={{ fontSize: 11 }}>
                      直接用默认模型开工，适合中小型需求，速度更快
                    </span>
                  </button>
                  <button
                    type="button"
                    className={`ch-choice-card ${collaborationMode === "multi" ? "selected skip" : ""}`}
                    onClick={() => setCollaborationMode("multi")}
                  >
                    <strong>多 Agent 自动协作</strong>
                    <span className="ch-muted" style={{ fontSize: 11 }}>
                      先由协调 Agent 自动拆前后端分工，再并行开发与自动组合
                    </span>
                  </button>
                </div>
              </div>

              {hasRegisteredSource === false && !sourceId && (
                <Callout
                  tone="warn"
                  title="当前项目还没有导入代码仓库"
                  action={
                    <ActionButton
                      type="button"
                      size="sm"
                      variant="primary"
                      disabled={importingRef || !hub.can("operation.request") || !hub.can("workspace.write")}
                      disabledReason={hub.whyCannot("operation.request") ?? hub.whyCannot("workspace.write")}
                      onClick={() => { void quickImportReference(); }}
                    >
                      {importingRef ? "导入中…" : "导入内置示例源码"}
                    </ActionButton>
                  }
                >
                  请先导入源码（也可以展开下方「高级选项」导入自己的 Git 仓库），登记完成后即可开始开发。
                </Callout>
              )}
            </>
          )}

          <details
            className="ch-disclosure"
            open={advancedOpen || mode === "declaration"}
            onToggle={e => setAdvancedOpen(e.currentTarget.open)}
          >
            <summary>
              <span>高级选项（指定源码、调整预算、JSON 声明）</span>
              <IconChevronDown size={14} />
            </summary>
            <div className="ch-disclosure-body ch-form-stack">
              <div className="ch-field">
                <span className="ch-field-label">提交方式</span>
                <div>
                  <SegmentedControl
                    value={mode}
                    onChange={next => { setMode(next); setError(""); }}
                    ariaLabel="提交方式"
                    options={[
                      { value: "reference", label: "自动模式（默认）" },
                      { value: "declaration", label: "手动 JSON 声明" },
                    ]}
                  />
                </div>
              </div>

              {mode === "reference" ? (
                <>
                  <SourceImportSelector
                    hub={hub}
                    projectId={project.project_id}
                    projectRevision={project.revision}
                    sourceId={sourceId}
                    onChangeSourceId={val => {
                      setSourceId(val);
                      setSourceTouched(true);
                      if (val) setHasRegisteredSource(true);
                    }}
                  />
                  <span className="ch-field-hint">
                    不手动指定时，后台会自动选取项目最新已登记的有效源码。
                  </span>

                  <div className="ch-form-row">
                    <div className="ch-field">
                      <span className="ch-field-label">
                        <span>任务预算上限</span>
                        <span className="ch-preset-row">
                          {BUDGET_PRESETS.map(val => (
                            <button
                              key={val}
                              type="button"
                              className={`ch-preset-btn ${budget === val ? "active" : ""}`}
                              onClick={() => { setBudget(val); setBudgetTouched(true); }}
                            >
                              {val}
                            </button>
                          ))}
                        </span>
                      </span>
                      <input
                        className="ch-input ch-input-mono"
                        value={budget}
                        onChange={e => { setBudget(e.target.value); setBudgetTouched(true); }}
                        inputMode="decimal"
                        pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
                      />
                    </div>
                    <label className="ch-field">
                      <span className="ch-field-label">币种</span>
                      <select
                        className="ch-select"
                        value={currency}
                        onChange={e => { setCurrency(e.target.value as "USD" | "CNY"); setBudgetTouched(true); }}
                      >
                        <option value="USD">USD（美元）</option>
                        <option value="CNY">CNY（人民币）</option>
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
                      <span>填入模板</span>
                    </button>
                  </div>
                  <textarea
                    className="ch-textarea ch-input-mono"
                    value={declaration}
                    onChange={e => setDeclaration(e.target.value)}
                    required
                    rows={12}
                    spellCheck={false}
                    placeholder="粘贴包含 requirement、acceptance_assets、source 和 policy 引用的 JSON 对象"
                  />
                  {jsonValidation && (
                    <span className={`ch-valid-pill ${jsonValidation.ok ? "ok" : "bad"}`}>
                      {jsonValidation.ok && <IconCheck size={12} />}
                      <span>{jsonValidation.message}</span>
                    </span>
                  )}
                </div>
              )}
            </div>
          </details>

          {error && <ErrorNotice code={error} prefix="提交未完成" />}
        </div>

        <div className="ch-modal-foot">
          <span className="ch-field-hint" style={{ marginRight: "auto" }}>
            {mode === "reference"
              ? "提交后立即开始后台自动开发与验收，关闭桌面端不会中断。"
              : "JSON 声明创建的任务为草稿状态。"}
          </span>
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !hub.can("task.command") || (mode === "declaration" && jsonValidation !== null && !jsonValidation.ok)}
            disabledReason={hub.whyCannot("task.command") ?? (jsonValidation && !jsonValidation.ok ? jsonValidation.message : undefined)}
          >
            <IconPlay size={12} />
            <span>{submitting ? "正在提交并启动…" : mode === "reference" ? "提交并开始开发" : "提交 JSON 声明"}</span>
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
