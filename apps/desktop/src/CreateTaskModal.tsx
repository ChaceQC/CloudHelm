import { useEffect, useMemo, useState } from "react";
import { bodyOf, codeOf, objectPath, sessionChanged } from "./api";
import type { AnalysisList } from "./components/deploymentAnalysis";
import { BudgetFields, DevelopmentPolicies, validAmount, type DeploymentBudget, type PolicySelection } from "./components/DeploymentFields";
import { IconCheck, IconChevronDown, IconClose, IconCode, IconPlay } from "./components/Icons";
import { ActionButton, ErrorNotice, SegmentedControl } from "./components/Primitives";
import { SourceImportSelector } from "./components/SourceImportSelector";
import { useProjectPreview } from "./lib/preview";
import type { CollaborationMode, EngineeringRef, SourceImportView } from "./types";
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
  const [advancedOpen, setAdvancedOpen] = useState(true);
  const [mode, setMode] = useState<"auto" | "declaration">("auto");
  const [sourceId, setSourceId] = useState("");
  const [source, setSource] = useState<SourceImportView>();
  const [commits, setCommits] = useState<EngineeringRef[]>();
  const [commit, setCommit] = useState("");
  const [commitError, setCommitError] = useState("");
  const [targetBranch, setTargetBranch] = useState("");
  const [paths, setPaths] = useState("**/*");
  const [policies, setPolicies] = useState<PolicySelection>({ human_test: "", skip_allowed: false });
  const [budget, setBudget] = useState<DeploymentBudget>({
    amount: defaults?.default_budget_amount ?? "10", currency: defaults?.default_budget_currency ?? "USD",
  });
  const [declaration, setDeclaration] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const sourceRef = commits?.find(ref =>
    ref.object_id === source?.registration?.source_ref.object_id && ref.revision === commit);
  const preview = useProjectPreview(hub, sourceRef, source?.operation_id);
  const writableGlobs = paths.split("\n").map(path => path.trim()).filter(Boolean);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  useEffect(() => {
    if (!project || !source?.registration) {
      setCommits(undefined);
      setCommit("");
      return;
    }
    const { object_id } = source.registration.source_ref;
    let active = true;
    setCommitError("");
    setCommits(undefined);
    void hub.query<AnalysisList>(
      objectPath(project.project_id, "deployment-analyses", "").slice(0, -1),
      () => active,
    ).then(
      data => {
        const refs = data.sources.filter(ref => ref.object_id === object_id);
        setCommits(refs);
        setCommit(refs[0]?.revision ?? "");
      },
      reason => {
        if (!sessionChanged(reason)) setCommitError(codeOf(reason));
      },
    );
    return () => { active = false; };
  }, [project?.project_id, hub.generation, source]);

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
        return { ok: false, message: "源码提交版本号须为 40 或 64 位小写十六进制完整 commit SHA" };
      }
      const b = parsed.budget as Record<string, unknown> | null | undefined;
      if (!b || typeof b !== "object" || !validAmount(String(b.amount ?? "")) || !["USD", "CNY"].includes(String(b.currency))) {
        return { ok: false, message: "budget 须包含合法十进制 amount 与 USD/CNY currency" };
      }
      return { ok: true, message: "JSON 格式校验通过", declaration: parsed };
    } catch (reason) {
      return { ok: false, message: codeOf(reason) };
    }
  }, [mode, declaration]);

  if (!project) return null;

  let disabledReason = hub.whyCannot("task.command");
  if (mode === "declaration") {
    if (!jsonValidation?.ok) disabledReason ??= jsonValidation?.message ?? "请填写任务声明";
  } else {
    disabledReason ??= hub.whyCannot("project.manage") ?? hub.whyCannot("fact.archive")
      ?? hub.whyCannot("operation.query") ?? hub.whyCannot("workspace.write");
    if (!source) disabledReason ??= "请先选择已登记的源码";
    if (!validAmount(budget.amount)) disabledReason ??= "请填写有效的任务预算";
    if (source && !sourceRef) disabledReason ??= "请选择已登记的开发提交";
    if (!policies.human_test) disabledReason ??= "请选择人工测试要求";
    if (!writableGlobs.length || writableGlobs.length > 128) disabledReason ??= "请填写 1 至 128 条允许修改的路径规则（默认 **/* 表示全仓可写）";
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason) return;
    setError("");
    const endpoint = mode === "declaration" ? "tasks" : "project-tasks";
    const trimmedBranch = targetBranch.trim();
    const body = mode === "declaration" ? {
      expected_project_revision: project.revision, declaration: jsonValidation?.declaration,
    } : {
      expected_project_revision: project.revision, title: title.trim(), goal: goal.trim(),
      collaboration_mode: collaborationMode, budget,
      source_ref: sourceRef,
      human_test: policies.human_test,
      skip_allowed: policies.human_test === "required" ? !!policies.skip_allowed : false,
      resource_policy: "project-development",
      writable_globs: writableGlobs,
      ...(trimmedBranch ? { target_branch: trimmedBranch } : {}),
    };

    setSubmitting(true);
    const route = objectPath(project.project_id, endpoint, "").slice(0, -1);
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
              项目 · {project.name}　默认预算 {defaultBudgetText}
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {mode === "auto" && (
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
                  placeholder="例如，为帮助页增加搜索功能"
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
                      协调 Agent 按允许修改的范围分工，再并行开发与组合
                    </span>
                  </button>
                </div>
              </div>
            </>
          )}

          <details
            className="ch-disclosure"
            open={advancedOpen || mode === "declaration"}
            onToggle={e => setAdvancedOpen(e.currentTarget.open)}
          >
            <summary>
              <span>高级选项（源码、开发范围、预算、JSON 声明）</span>
              <IconChevronDown size={14} />
            </summary>
            <div className="ch-disclosure-body ch-form-stack">
              <div className="ch-field">
                <span className="ch-field-label">提交方式</span>
                <div>
                  <SegmentedControl
                    value={mode}
                    onChange={next => {
                      setMode(next);
                      if (next === "declaration") setSource(undefined);
                      setError("");
                    }}
                    ariaLabel="提交方式"
                    options={[
                      { value: "auto", label: "自动模式（默认）" },
                      { value: "declaration", label: "手动 JSON 声明" },
                    ]}
                  />
                </div>
              </div>

              {mode === "auto" ? (
                <>
                  <SourceImportSelector
                    hub={hub}
                    projectId={project.project_id}
                    projectRevision={project.revision}
                    sourceId={sourceId}
                    onChangeSourceId={(id, selected) => {
                      setSourceId(id);
                      setSource(selected);
                      if (selected) setAdvancedOpen(true);
                    }}
                  />
                  {source && (
                    <>
                      <label className="ch-field">
                        <span className="ch-field-label">开发提交</span>
                        <select className="ch-select ch-input-mono" value={commit}
                          onChange={e => setCommit(e.target.value)} disabled={!commits?.length}>
                          {!commits?.length && (
                            <option value="">{commits || commitError ? "暂无可选提交，请刷新源码列表" : "正在读取已登记的提交…"}</option>
                          )}
                          {commits?.map(ref => (
                            <option key={ref.revision} value={ref.revision}>{ref.revision}</option>
                          ))}
                        </select>
                        <span className="ch-field-hint">默认选择最近登记的提交。</span>
                      </label>
                      {commitError && <ErrorNotice code={commitError} prefix="读取开发提交失败" />}
                      <label className="ch-field">
                        <span className="ch-field-label">目标分支（选填）</span>
                        <input
                          className="ch-input ch-input-sm ch-input-mono"
                          value={targetBranch}
                          maxLength={200}
                          placeholder={source.source.target_branch ? `留空则使用默认分支 ${source.source.target_branch}` : "留空则使用源码默认分支"}
                          onChange={e => setTargetBranch(e.target.value)}
                        />
                        <span className="ch-field-hint">可指定合入到其他分支（如 release/v1），留空则使用源码登记的默认分支。</span>
                      </label>
                      <DevelopmentPolicies
                        value={policies}
                        onChange={setPolicies}
                        preview={preview.preview}
                        acceptance={preview.acceptance}
                      />
                      {preview.hint && <span className="ch-field-hint">{preview.hint}</span>}
                      {preview.error && <ErrorNotice code={preview.error} prefix="读取项目配置失败" tone="warn" />}
                      <label className="ch-field">
                        <span className="ch-field-label">允许开发 Agent 修改的范围（Glob 规则）</span>
                        <textarea className="ch-textarea ch-input-mono" value={paths} rows={3} spellCheck={false}
                          onChange={e => setPaths(e.target.value)} placeholder={"**/*\nsrc/**\nbackend/**/*.py"} />
                        <span className="ch-field-hint">
                          默认 **/* 表示全仓可写（.git、.env 和私钥文件自动受保护）。可按需收窄为每行一条相对路径或 Glob 规则，例如 src/**、backend/**/*.py，最多 128 条。
                        </span>
                      </label>
                    </>
                  )}
                  <BudgetFields label="任务预算上限" value={budget} onChange={setBudget} />
                  <div className="ch-preset-row">
                    {BUDGET_PRESETS.map(amount => (
                      <button key={amount} type="button"
                        className={`ch-preset-btn ${budget.amount === amount ? "active" : ""}`}
                        onClick={() => setBudget({ ...budget, amount })}>
                        {amount} {budget.currency}
                      </button>
                    ))}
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
            {mode === "declaration" ? "JSON 声明创建的任务为草稿状态。"
              : !source ? "请先在高级选项中选择或导入 Git 源码。"
              : "提交后开始开发，人工测试方式以最终候选版本为准。"}
          </span>
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!disabledReason}
            disabledReason={disabledReason}
          >
            <IconPlay size={12} />
            <span>{submitting ? "正在提交…" : mode === "auto" ? "提交并开始开发" : "提交 JSON 声明"}</span>
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
