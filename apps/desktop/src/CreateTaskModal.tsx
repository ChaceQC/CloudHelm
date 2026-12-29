import { useEffect, useMemo, useState } from "react";
import { bodyOf, codeOf, objectPath } from "./api";
import {
  BudgetFields, DevelopmentPolicies, validAmount, type DeploymentBudget, type PolicySelection,
} from "./components/DeploymentFields";
import {
  buildWorkflowPolicyForCreate,
  useRegisterFlowRuntime,
  WorkflowPolicyOptions,
  type CodeAfterOption,
  type ReleaseModeOption,
} from "./components/flow-launcher";
import {
  IconArrowUpRight, IconCheck, IconChevronDown, IconCode, IconFolder, IconPlay, IconRefresh,
} from "./components/Icons";
import { ModalShell } from "./components/ModalShell";
import { ActionButton, Callout, ErrorNotice, SegmentedControl, TimeText } from "./components/Primitives";
import { DeliveryDestination, repositoryLabel } from "./components/ProjectDeliveryFields";
import { formatLocalTime } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { useProjectPreview } from "./lib/preview";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import type {
  BudgetCurrency, CreateProjectTask, EngineeringRef, ModelConfigCatalogView,
  RepositoryListView, RepositoryView, SourceRevisionListView, SourceRevisionView,
} from "./types";
import type { Hub } from "./useHub";
import "./styles/inbox-create.css";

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

function shortBranch(ref?: string | null): string {
  return ref?.replace(/^refs\/heads\//, "") || "未登记";
}

function repoDisplayLabel(item: RepositoryView): string {
  const branch = shortBranch(item.target_branch);
  const sha = item.latest_commit?.slice(0, 7) ?? item.latest_commit_summary?.sha?.slice(0, 7) ?? "";
  return `${branch} · ${repositoryLabel(item)}${sha ? ` (${sha})` : ""}`;
}

function revisionToSourceRef(repo: RepositoryView, rev: SourceRevisionView): EngineeringRef {
  if (rev.source_ref) return rev.source_ref;
  return {
    kind: "source",
    object_id: repo.source.source_id,
    revision: rev.commit_sha,
    authority: "projects",
    digest: rev.file_manifest_digest,
    digest_algorithm: "sha256",
  };
}

export function CreateTaskModal({
  hub,
  nav,
  close,
  onCreated,
}: {
  hub: Hub;
  nav?: AppNavigation;
  close: () => void;
  onCreated?: (taskId: string) => void;
}) {
  useRegisterFlowRuntime(hub, nav);
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";
  const defaults = project?.automation;

  const defaultBudgetAmount = defaults?.default_budget_amount ?? "10";
  const projectDefaultCurrency: BudgetCurrency = defaults?.default_budget_currency ?? "USD";
  const defaultHumanTest: "disabled" | "required" =
    defaults?.default_human_test === "required" ? "required" : "disabled";
  const defaultSkipAllowed = defaultHumanTest === "required"
    ? Boolean(defaults?.default_human_test_skip_allowed)
    : false;

  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [workflowMode, setWorkflowMode] = useState<"full" | "code_only">("full");
  const [codeAfterAction, setCodeAfterAction] = useState<CodeAfterOption>("merge");
  const [releaseMode, setReleaseMode] = useState<ReleaseModeOption>("inherit");
  const [deployBindingIds, setDeployBindingIds] = useState<string[]>([]);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [mode, setMode] = useState<"auto" | "declaration">("auto");
  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [selectedRevisionId, setSelectedRevisionId] = useState("");
  const [followLatest, setFollowLatest] = useState(false);
  const [targetBranch, setTargetBranch] = useState("");
  const [paths, setPaths] = useState("");
  const [policies, setPolicies] = useState<PolicySelection>({
    human_test: defaultHumanTest,
    skip_allowed: defaultSkipAllowed,
  });
  const [budget, setBudget] = useState<DeploymentBudget>({
    amount: defaultBudgetAmount,
    currency: projectDefaultCurrency,
  });
  const [currencyTouched, setCurrencyTouched] = useState(false);
  const [declaration, setDeclaration] = useState("");
  const createAction = useCommandAction(hub);

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0create-task-repos`,
    deps: [hub.domainRevs.project],
  });

  const registeredRepos = useMemo(
    () => reposQuery.data?.items ?? [],
    [reposQuery.data],
  );

  const selectedRepo = useMemo(() => {
    if (registeredRepos.length === 0) return undefined;
    if (selectedRepoId) {
      const matched = registeredRepos.find(item => item.repository_id === selectedRepoId);
      if (matched) return matched;
    }
    return registeredRepos[0];
  }, [registeredRepos, selectedRepoId]);

  const activeRepoId = selectedRepo?.repository_id ?? "";

  useEffect(() => {
    if (!activeRepoId) return;
    setSelectedRepoId(prev => (
      prev && registeredRepos.some(item => item.repository_id === prev)
        ? prev
        : activeRepoId
    ));
  }, [activeRepoId, registeredRepos]);

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectBase && activeRepoId
      ? `${projectBase}/source-revisions?repository_id=${encodeURIComponent(activeRepoId)}`
      : undefined,
    enabled: Boolean(projectBase && activeRepoId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeRepoId}\0create-task-revisions`,
    deps: [hub.domainRevs.project],
  });

  const availableRevisions = useMemo<SourceRevisionView[]>(
    () => revisionsQuery.data?.items ?? [],
    [revisionsQuery.data],
  );

  useEffect(() => {
    if (availableRevisions.length === 0) {
      setSelectedRevisionId("");
      return;
    }
    const defaultRev = selectedRepo?.latest_source_revision_id || availableRevisions[0].source_revision_id;
    setSelectedRevisionId(prev => (
      prev && availableRevisions.some(rev => rev.source_revision_id === prev)
        ? prev
        : defaultRev
    ));
  }, [activeRepoId, availableRevisions, selectedRepo?.latest_source_revision_id]);

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectBase ? `${projectBase}/model-configs` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0create-task-models`,
    deps: [hub.domainRevs.project],
  });

  const effectiveModelInfo = useMemo(() => {
    const catalog = modelsQuery.data;
    const sel = catalog?.effective_default;
    if (!catalog || !sel) return null;
    const preferredPool = sel.scope_kind === "project" ? catalog.project_configs : catalog.global_configs;
    const config = preferredPool.find(cfg => cfg.config_id === sel.config_id)
      ?? [...catalog.project_configs, ...catalog.global_configs].find(cfg => cfg.config_id === sel.config_id)
      ?? null;
    const spec = config?.models.find(m => m.model_id === sel.model_name)
      ?? config?.models[0]
      ?? null;
    return { selection: sel, config, spec };
  }, [modelsQuery.data]);

  const modelCurrency: BudgetCurrency | null = effectiveModelInfo?.spec?.pricing.currency ?? null;
  const baselineCurrency: BudgetCurrency = modelCurrency ?? projectDefaultCurrency;
  const activeCurrency: BudgetCurrency = currencyTouched ? budget.currency : baselineCurrency;
  const effectiveBudget: DeploymentBudget = { amount: budget.amount, currency: activeCurrency };

  const selectedRevision = useMemo(
    () => availableRevisions.find(rev => rev.source_revision_id === selectedRevisionId) ?? availableRevisions[0],
    [availableRevisions, selectedRevisionId],
  );
  const sourceRef = useMemo(
    () => (selectedRepo && selectedRevision ? revisionToSourceRef(selectedRepo, selectedRevision) : undefined),
    [selectedRepo, selectedRevision],
  );
  const preview = useProjectPreview(
    hub,
    mode === "auto" && !followLatest ? sourceRef : undefined,
    selectedRevision?.source_revision_id,
  );
  const writableGlobs = paths.split("\n").map(path => path.trim()).filter(Boolean);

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
      const parsedSourceRef = parsed.source_ref as Record<string, unknown>;
      if (!COMMIT_SHA_RE.test(String(parsedSourceRef.revision))) {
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

  const policy = project.automation?.delivery_policy;
  const defaultTargetBranch = policy?.target_branch ?? selectedRepo?.target_branch;
  const effectiveTargetBranch = targetBranch.trim() || defaultTargetBranch;
  const sourcesLoading = (reposQuery.loading && !reposQuery.data)
    || (Boolean(activeRepoId) && revisionsQuery.loading && !revisionsQuery.data);
  const noRegisteredSource = Boolean(reposQuery.data) && registeredRepos.length === 0;
  const noAvailableModel = Boolean(modelsQuery.data) && !modelsQuery.data?.effective_default;
  const workerOffline = hub.stackHealth?.worker.online === false;
  const createLockKey = `project:${project.project_id}:create-task`;
  const submitting = createAction.isRunning(createLockKey) || hub.isBusy(createLockKey);
  const liveCreatePending = createAction.pendingConflict
    ? hub.pending.find(item => item.idempotency_key === createAction.pendingConflict!.idempotency_key) ?? null
    : null;

  let disabledReason = hub.whyCannot("task.command", createLockKey);
  if (mode === "declaration") {
    if (!jsonValidation?.ok) disabledReason ??= jsonValidation?.message ?? "请填写任务声明 JSON";
  } else {
    disabledReason ??= hub.whyCannot("project.manage", createLockKey)
      ?? hub.whyCannot("fact.archive", createLockKey)
      ?? hub.whyCannot("operation.query", createLockKey)
      ?? hub.whyCannot("workspace.write", createLockKey);
    if (sourcesLoading) disabledReason ??= "正在读取项目代码仓库…";
    if (!selectedRepo || !sourceRef) disabledReason ??= "请先为项目接入代码仓库并完成源码版本登记";
    if (!validAmount(budget.amount)) disabledReason ??= "请填写有效的任务预算";
    if (!policies.human_test) disabledReason ??= "请选择人工测试策略";
    if (writableGlobs.length > 128) {
      disabledReason ??= "允许修改的路径规则最多 128 条";
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason || submitting) return;
    const endpoint = mode === "declaration" ? "tasks" : "project-tasks";
    let body: Record<string, unknown>;
    if (mode === "declaration") {
      body = {
        expected_project_revision: project.revision,
        declaration: jsonValidation?.declaration,
      };
    } else {
      const humanTest: CreateProjectTask["human_test"] =
        policies.human_test === "required" ? "required" : "disabled";
      const workflow = buildWorkflowPolicyForCreate({
        mode: workflowMode,
        afterCode: codeAfterAction,
        releaseMode,
        deploymentBindingIds: deployBindingIds,
      });
      const projectTaskBody: CreateProjectTask = {
        expected_project_revision: project.revision,
        title: title.trim(),
        goal: goal.trim(),
        budget: effectiveBudget,
        source_ref: sourceRef!,
        follow_latest: followLatest,
        human_test: humanTest,
        skip_allowed: humanTest === "required" ? !!policies.skip_allowed : false,
        resource_policy: "project-development",
        ...(workflow ? { workflow } : {}),
        ...(writableGlobs.length ? { writable_globs: writableGlobs } : {}),
        target_branch: effectiveTargetBranch ?? null,
      };
      body = projectTaskBody;
    }

    const route = objectPath(project.project_id, endpoint, "").slice(0, -1);
    const outcome = await createAction.run(route, body, "POST", {
      lockKey: createLockKey,
      actionKey: createLockKey,
    });
    if (outcome.ok) {
      const result = outcome.receipt?.result;
      const taskObj = (result?.task as Record<string, unknown> | undefined) ?? result;
      const createdId = typeof taskObj?.task_id === "string" ? taskObj.task_id : "";
      close();
      if (createdId) {
        if (onCreated) onCreated(createdId);
        else nav?.openTask(createdId, "overview");
      }
    }
  };

  const isDirty = title.trim() !== ""
    || goal.trim() !== ""
    || declaration.trim() !== ""
    || targetBranch.trim() !== ""
    || workflowMode !== "full"
    || releaseMode !== "inherit"
    || deployBindingIds.length > 0
    || followLatest
    || paths !== ""
    || policies.human_test !== defaultHumanTest
    || Boolean(policies.skip_allowed) !== defaultSkipAllowed
    || budget.amount !== defaultBudgetAmount
    || activeCurrency !== baselineCurrency;

  const handleWorkflowModeChange = (next: "full" | "code_only") => {
    setWorkflowMode(next);
    if (next === "code_only") {
      setPolicies({ human_test: "disabled", skip_allowed: false });
    } else {
      setPolicies({ human_test: defaultHumanTest, skip_allowed: defaultSkipAllowed });
    }
  };

  const currentSha = sourceRef?.revision.slice(0, 7) ?? "";
  const matchedLatestCommit = selectedRevision?.commit_summary
    ?? (selectedRepo?.latest_commit_summary && sourceRef?.revision === selectedRepo.latest_commit_summary.sha
      ? selectedRepo.latest_commit_summary
      : null);
  const humanTestSummary = policies.human_test === "required"
    ? (policies.skip_allowed ? "需人工测试，允许填写原因后跳过" : "需人工测试，不可跳过")
    : "无需人工测试";
  const acceptance = preview.acceptance;
  const checks = (acceptance?.commands?.length ?? 0) + (acceptance?.http_checks?.length ?? 0);
  const modelName = effectiveModelInfo?.selection.model_name
    ?? (modelsQuery.loading ? "正在读取模型…" : noAvailableModel ? "未配置默认模型" : "模型未知");
  const writableSummary = writableGlobs.length === 0
    ? "按项目设置确定可写范围"
    : `限定 ${writableGlobs.length} 条路径`;

  const showSourceGate = mode === "auto" && noRegisteredSource;

  const goSourceSettings = () => {
    close();
    nav?.openSettings("source");
  };

  const goModelSettings = () => {
    close();
    nav?.openSettings("models");
  };

  return (
    <ModalShell
      title="新建需求"
      titleId="ch-create-task-title"
      size={mode === "declaration" ? "lg" : "md"}
      headerExtra={(
        <span
          className="ch-field-hint"
          style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
        >
          项目 · {project.name}
        </span>
      )}
      asForm={!showSourceGate}
      onSubmit={showSourceGate ? undefined : handleSubmit}
      dirty={isDirty}
      busy={submitting}
      onClose={close}
      bodyClassName="ch-form-stack"
      footer={requestClose => (
        showSourceGate ? (
          <button type="button" className="ch-btn" onClick={requestClose}>关闭</button>
        ) : (
          <>
            <div style={{ marginRight: "auto", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              {workerOffline ? (
                <span className="ch-worker-pill">
                  <span className="ch-worker-pill-dot" />
                  Worker 离线，提交将排队
                </span>
              ) : (
                <span className="ch-field-hint">
                  {mode === "declaration" ? "JSON 声明将创建为草稿任务。" : "提交后会直接进入任务详情查看实时进度。"}
                </span>
              )}
            </div>
            <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
            <ActionButton
              type="submit"
              variant="primary"
              disabled={submitting || !!disabledReason}
              disabledReason={disabledReason}
            >
              <IconPlay size={12} />
              <span>
                {submitting
                  ? "正在提交…"
                  : mode === "auto"
                    ? (workflowMode === "code_only" ? "开始改代码" : "提交并开始开发")
                    : "提交 JSON 声明"}
              </span>
            </ActionButton>
          </>
        )
      )}
    >
      {sourcesLoading && mode === "auto" ? (
        <div className="ch-create-gate">
          <p className="ch-muted" style={{ margin: 0 }}>正在检查项目代码仓库与默认模型…</p>
        </div>
      ) : ((reposQuery.error && !reposQuery.data) || (revisionsQuery.error && !revisionsQuery.data)) && mode === "auto" ? (
        <ErrorNotice
          code={reposQuery.error || revisionsQuery.error}
          prefix="读取项目代码仓库失败"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => { reposQuery.reload(); revisionsQuery.reload(); }}>
              <IconRefresh size={12} />
              <span>重试</span>
            </button>
          )}
        />
      ) : showSourceGate ? (
        <div className="ch-create-gate">
          <div className="ch-create-gate-icon">
            <IconFolder size={22} />
          </div>
          <h3 className="ch-create-gate-title">请先为项目接入代码仓库</h3>
          <p className="ch-create-gate-desc">
            请先在设置中导入 Git 仓库或创建空白仓库，再回来提交研发需求。
          </p>
          <button type="button" className="ch-btn ch-btn-primary" onClick={goSourceSettings}>
            <span>前往代码仓库设置</span>
            <IconArrowUpRight size={13} />
          </button>
        </div>
      ) : mode === "auto" ? (
        <>
          {noAvailableModel && (
            <Callout
              tone="warn"
              title="尚未配置可用 AI 模型"
              action={(
                <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={goModelSettings}>
                  <span>前往配置模型</span>
                  <IconArrowUpRight size={12} />
                </button>
              )}
            >
              当前项目和全局均没有生效的默认模型，请先配置模型再让 Agent 开始开发。
            </Callout>
          )}

          <SegmentedControl<"full" | "code_only">
            ariaLabel="任务执行模式"
            value={workflowMode}
            onChange={handleWorkflowModeChange}
            options={[
              { value: "full", label: "全流程" },
              { value: "code_only", label: "只改代码" },
            ]}
          />

          <label className="ch-field">
            <span className="ch-field-label">需求标题</span>
            <input
              className="ch-input"
              value={title}
              onChange={e => setTitle(e.target.value)}
              required
              autoFocus
              maxLength={160}
              placeholder="例如：为帮助页增加关键词搜索"
            />
          </label>

          <label className="ch-field">
            <span className="ch-field-label">需求描述</span>
            <textarea
              className="ch-textarea"
              value={goal}
              onChange={e => setGoal(e.target.value)}
              required
              maxLength={4096}
              rows={4}
              placeholder="写清需要实现的功能、页面交互、接口调整或验收要求"
            />
          </label>

          <WorkflowPolicyOptions
            compact
            mode={workflowMode}
            afterCode={codeAfterAction}
            releaseMode={releaseMode}
            selectedBindingIds={deployBindingIds}
            environments={hub.environments}
            onChangeAfterCode={setCodeAfterAction}
            onChangeReleaseMode={setReleaseMode}
            onChangeBindingIds={setDeployBindingIds}
          />

          <div className="ch-create-summary-bar">
            <strong>本次交付目标</strong>
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-ghost"
              aria-expanded={advancedOpen}
              onClick={() => setAdvancedOpen(prev => !prev)}
            >
              <span>{advancedOpen ? "收起自定义" : "自定义"}</span>
              <IconChevronDown
                size={13}
                style={{
                  transform: advancedOpen ? "rotate(180deg)" : undefined,
                  transition: "transform 120ms ease",
                }}
              />
            </button>
            <dl className="ch-create-summary-items">
              <dt>仓库</dt>
              <dd className="ch-mono">{selectedRepo && repositoryLabel(selectedRepo)} · {selectedRepo?.subdirectory || "根目录"}</dd>
              <dt>开发起点</dt>
              <dd className="ch-mono">{followLatest ? `提交需求时 ${shortBranch(effectiveTargetBranch)} 的最新提交` : currentSha}</dd>
              <dt>合入分支</dt>
              <dd><strong className="ch-mono">{shortBranch(effectiveTargetBranch)}</strong> · {writableSummary}</dd>
              <dt>模型预算</dt>
              <dd>{modelName} · 上限 {effectiveBudget.amount || "—"} {effectiveBudget.currency}</dd>
              <dt>自动验收</dt>
              <dd>
                {workflowMode === "code_only" ? (
                  "已跳过镜像构建与自动验收"
                ) : (
                  <>
                    {policy?.acceptance === "required" ? "必须声明验收项" : "按项目声明"}
                    {acceptance && (acceptance.mode === "none" ? " · 所选提交未声明验收项" : ` · 所选提交有 ${checks} 项检查`)}
                  </>
                )}
              </dd>
              <dt>人工测试</dt>
              <dd>{humanTestSummary}</dd>
              <dt>交付终点</dt>
              <dd className="ch-field">
                {workflowMode === "code_only" ? (
                  <strong>
                    {codeAfterAction === "keep_candidate"
                      ? "只留改动，暂不自动合入目标分支。"
                      : "改完直接合入目标分支，跳过镜像构建和发布。"}
                  </strong>
                ) : releaseMode === "manual" ? (
                  <strong>验收并合入分支后结束，暂不打包发布。</strong>
                ) : releaseMode === "pack_only" ? (
                  <strong>验收合入后只打包到版本库，不部署。</strong>
                ) : releaseMode === "deploy" ? (
                  <strong>
                    打包后部署到
                    {deployBindingIds.length > 0
                      ? ` ${deployBindingIds.map(id => hub.environments.find(e => e.binding_id === id)?.environment_id || id).join("、")}`
                      : "项目默认环境"}
                    。
                  </strong>
                ) : (
                  <DeliveryDestination hub={hub} settings={project.automation} />
                )}
              </dd>
            </dl>
            <span className="ch-field-hint">验收配置和可写范围取自开发起点。任务创建后，分支更新不会改变开发起点。</span>
          </div>
          {preview.hint && <span className="ch-field-hint">{preview.hint}</span>}
          {preview.error && <ErrorNotice code={preview.error} prefix="读取所选提交的验收配置失败" tone="warn" />}

          {advancedOpen && (
            <div className="ch-create-advanced-box">
              {registeredRepos.length > 1 && (
                <label className="ch-field">
                  <span className="ch-field-label">已登记的代码仓库</span>
                  <select
                    className="ch-select ch-select-sm"
                    value={activeRepoId}
                    onChange={e => setSelectedRepoId(e.target.value)}
                  >
                    {registeredRepos.map(item => (
                      <option key={item.repository_id} value={item.repository_id}>
                        {repoDisplayLabel(item)}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <label className="ch-check">
                <input type="checkbox" checked={followLatest} onChange={e => setFollowLatest(e.target.checked)} />
                <span>从提交需求时目标分支的最新提交开始开发</span>
              </label>
              {!followLatest && <label className="ch-field">
                <span className="ch-field-label">开发起点</span>
                <select
                  className="ch-select ch-select-sm ch-input-mono"
                  value={selectedRevision?.source_revision_id ?? ""}
                  onChange={e => setSelectedRevisionId(e.target.value)}
                  disabled={availableRevisions.length === 0}
                >
                  {availableRevisions.map((rev, idx) => {
                    const summary = rev.commit_summary;
                    const label = summary
                      ? `${rev.commit_sha.slice(0, 7)} · ${summary.subject}（${formatLocalTime(summary.authored_at)}）`
                      : idx === 0
                        ? `${rev.commit_sha.slice(0, 7)}（最近提交）`
                        : `${rev.commit_sha.slice(0, 7)}（${rev.commit_sha.slice(0, 12)}）`;
                    return (
                      <option key={rev.source_revision_id} value={rev.source_revision_id}>{label}</option>
                    );
                  })}
                </select>
                {matchedLatestCommit && (
                  <div className="ch-create-commit-note">
                    <span className="ch-code-inline">{matchedLatestCommit.sha.slice(0, 7)}</span>
                    <span>{matchedLatestCommit.subject}</span>
                    <span>·</span>
                    <TimeText value={matchedLatestCommit.authored_at} />
                  </div>
                )}
              </label>}

              <label className="ch-field">
                <span className="ch-field-label">目标分支（选填）</span>
                <input
                  className="ch-input ch-input-sm ch-input-mono"
                  value={targetBranch}
                  maxLength={200}
                  placeholder={`留空则合入默认分支 ${shortBranch(defaultTargetBranch)}`}
                  onChange={e => setTargetBranch(e.target.value)}
                />
              </label>

              <DevelopmentPolicies
                settings={project.automation}
                value={policies}
                onChange={setPolicies}
                preview={preview.preview}
                acceptance={preview.acceptance}
                followLatest={followLatest}
              />

              <label className="ch-field">
                <span className="ch-field-label">允许修改的路径范围（Glob 规则）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  value={paths}
                  rows={3}
                  spellCheck={false}
                  onChange={e => setPaths(e.target.value)}
                  placeholder={"**/*\nsrc/**\nbackend/**/*.py"}
                />
                <span className="ch-field-hint">
                  留空使用开发起点的项目描述。每行一条规则，可缩小允许修改的范围。受保护的文件始终不可写。
                </span>
              </label>

              <BudgetFields
                label="任务预算上限"
                value={effectiveBudget}
                onChange={next => {
                  if (next.currency !== activeCurrency) setCurrencyTouched(true);
                  setBudget(next);
                }}
                currencyHint={
                  modelCurrency
                    ? effectiveBudget.currency === modelCurrency
                      ? `已自动对齐默认模型（${effectiveModelInfo?.selection.model_name}）计价币种 ${modelCurrency}。`
                      : `当前默认模型（${effectiveModelInfo?.selection.model_name}）按 ${modelCurrency} 计价，建议使用相同币种。`
                    : undefined
                }
              />
              <div className="ch-preset-row">
                {BUDGET_PRESETS.map(amount => (
                  <button
                    key={amount}
                    type="button"
                    className={`ch-preset-btn ${effectiveBudget.amount === amount ? "active" : ""}`}
                    onClick={() => setBudget(prev => ({ ...prev, amount }))}
                  >
                    {amount} {effectiveBudget.currency}
                  </button>
                ))}
              </div>

              <div className="ch-create-advanced-foot">
                <span>需要自定义源码与策略引用？</span>
                <button
                  type="button"
                  className="ch-create-text-link"
                  onClick={() => {
                    setMode("declaration");
                    createAction.clearError();
                  }}
                >
                  <IconCode size={12} />
                  <span>使用 JSON 声明创建</span>
                </button>
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="ch-field">
          <div className="ch-field-label">
            <span>TaskDeclaration JSON</span>
            <div className="ch-btn-group">
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  setMode("auto");
                  createAction.clearError();
                }}
              >
                返回表单模式
              </button>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => setDeclaration(DECLARATION_TEMPLATE)}
              >
                <IconCode size={12} />
                <span>填入模板</span>
              </button>
            </div>
          </div>
          <textarea
            className="ch-textarea ch-input-mono"
            value={declaration}
            onChange={e => setDeclaration(e.target.value)}
            required
            autoFocus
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

      {createAction.error && (
        <ErrorNotice
          code={createAction.error}
          prefix="提交未完成"
          action={liveCreatePending ? (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={hub.isBusy(`retry:${liveCreatePending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(liveCreatePending).then(outcome => {
                  if (outcome.ok) createAction.clearError();
                  else if (outcome.error) createAction.setError(outcome.error);
                });
              }}
            >
              {hub.isBusy(`retry:${liveCreatePending.idempotency_key}`) ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}
    </ModalShell>
  );
}
