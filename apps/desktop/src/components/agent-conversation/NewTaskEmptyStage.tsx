import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { AppNavigation } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  BudgetCurrency,
  CreateProjectTask,
  EngineeringRef,
  ModelConfigCatalogView,
  RepositoryListView,
  RepositoryView,
  SourceRevisionListView,
  SourceRevisionView,
} from "../../types";
import type { Hub } from "../../useHub";
import { validAmount } from "../DeploymentFields";
import {
  buildWorkflowPolicyForCreate,
  ReleaseOnlyPanel,
  TestOnlyPanel,
  useRegisterFlowRuntime,
  WorkflowModeTabs,
  WorkflowPolicyOptions,
  type CodeAfterOption,
  type LaunchMode,
  type ReleaseModeOption,
} from "../flow-launcher";
import { IconArrowUpRight, IconFolder, IconGitBranch, IconPlay, IconSparkles } from "../Icons";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import { repositoryLabel } from "../ProjectDeliveryFields";
import { EmptyStageAdvanced } from "./EmptyStageAdvanced";
import { EmptyStageChipBar, shortBranchName, type EmptyStagePopoverKind } from "./EmptyStagePopovers";

export interface NewTaskEmptyStageProps {
  hub: Hub;
  nav?: AppNavigation;
  initialMode?: LaunchMode;
  onTaskCreated: (taskId: string) => void;
  onOpenSettings?: (tab: "source" | "models") => void;
  onOpenRawDeclaration?: () => void;
  focusSignal?: number;
}

const REQUIRED_CREATE_PERMISSIONS = [
  "task.command",
  "project.manage",
  "workspace.write",
  "fact.archive",
  "operation.query",
] as const;

const TITLE_SOFT_LIMIT = 40;
const TITLE_HARD_LIMIT = 160;
const TITLE_PUNCT_MIN = 12;
const TITLE_PUNCT_MAX = 44;
const FALLBACK_TASK_TITLE = "新建任务";

const SENTENCE_END_PUNCT = new Set(["。", "！", "？", ".", "!", "?"]);
const CLAUSE_PUNCT = new Set(["；", ";", "，", ","]);
const KEEP_TRAILING_PUNCT = new Set(["！", "？", "!", "?"]);

function stripLeadingMarkdown(rawLine: string): string {
  let line = rawLine.trim();
  if (!line) return "";
  if (/^(?:`{3,}|~{3,})\s*[A-Za-z0-9_+#.-]*\s*$/.test(line)) return "";
  if (/^(?:[-*_]\s*){3,}$/.test(line)) return "";

  line = line.replace(/^(?:`{3,}|~{3,})\s*/, "").replace(/\s*(?:`{3,}|~{3,})$/, "").trim();

  let prev = "";
  while (line !== prev) {
    prev = line;
    line = line
      .replace(/^>+\s*/, "")
      .replace(/^#{1,6}(?:\s+|$)/, "")
      .replace(/^[-*+]\s+\[[ xX]\](?:\s+|$)/, "")
      .replace(/^[-*+]\s+/, "")
      .replace(/^\d+[.)]\s+/, "")
      .trim();
  }
  return line.replace(/\s+/g, " ").trim();
}

function isSentenceOrClausePunct(chars: string[], idx: number): "sentence" | "clause" | null {
  const ch = chars[idx];
  if (SENTENCE_END_PUNCT.has(ch)) {
    if (ch === ".") {
      const prev = idx > 0 ? chars[idx - 1] : "";
      const next = idx + 1 < chars.length ? chars[idx + 1] : "";
      if (/[A-Za-z0-9]/.test(prev) && /[A-Za-z0-9]/.test(next)) return null;
    }
    return "sentence";
  }
  if (CLAUSE_PUNCT.has(ch)) {
    if (ch === ",") {
      const prev = idx > 0 ? chars[idx - 1] : "";
      const next = idx + 1 < chars.length ? chars[idx + 1] : "";
      if (/[0-9]/.test(prev) && /[0-9]/.test(next)) return null;
    }
    return "clause";
  }
  return null;
}

export function deriveTitleFromGoal(goal: string): string {
  const lines = goal.replace(/\r\n?/g, "\n").split("\n");
  let firstMeaningful = "";
  for (const rawLine of lines) {
    const cleaned = stripLeadingMarkdown(rawLine);
    if (cleaned) {
      firstMeaningful = cleaned;
      break;
    }
  }
  if (!firstMeaningful) return FALLBACK_TASK_TITLE;

  const chars = Array.from(firstMeaningful);
  if (chars.length <= TITLE_SOFT_LIMIT) {
    return firstMeaningful;
  }

  const maxScan = Math.min(TITLE_PUNCT_MAX, chars.length);
  let firstSentenceIdx = -1;
  let lastClauseIdx = -1;
  for (let i = TITLE_PUNCT_MIN; i < maxScan; i += 1) {
    const kind = isSentenceOrClausePunct(chars, i);
    if (kind === "sentence" && firstSentenceIdx === -1) {
      firstSentenceIdx = i;
    } else if (kind === "clause") {
      lastClauseIdx = i;
    }
  }

  const cutIdx = firstSentenceIdx !== -1 ? firstSentenceIdx : lastClauseIdx;
  if (cutIdx !== -1) {
    const end = KEEP_TRAILING_PUNCT.has(chars[cutIdx]) ? cutIdx + 1 : cutIdx;
    const truncated = chars.slice(0, end).join("").trim();
    if (truncated) {
      return Array.from(truncated).slice(0, TITLE_HARD_LIMIT).join("");
    }
  }

  const fallback = `${chars.slice(0, TITLE_SOFT_LIMIT).join("").trimEnd()}…`;
  return Array.from(fallback).slice(0, TITLE_HARD_LIMIT).join("") || FALLBACK_TASK_TITLE;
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

export function NewTaskEmptyStage({
  hub,
  nav,
  initialMode = "full",
  onTaskCreated,
  onOpenSettings,
  onOpenRawDeclaration,
  focusSignal,
}: NewTaskEmptyStageProps) {
  useRegisterFlowRuntime(hub, nav);
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";
  const defaults = project?.automation;

  const projectDefaultCurrency: BudgetCurrency = defaults?.default_budget_currency ?? "USD";
  const projectHumanTestRequired = defaults?.default_human_test === "required";
  const projectSkipForbidden = projectHumanTestRequired && !defaults?.default_human_test_skip_allowed;

  const [launchMode, setLaunchMode] = useState<LaunchMode>(initialMode);
  const [codeAfterAction, setCodeAfterAction] = useState<CodeAfterOption>("merge");
  const [releaseMode, setReleaseMode] = useState<ReleaseModeOption>("inherit");
  const [deployBindingIds, setDeployBindingIds] = useState<string[]>([]);
  const [promotedRevisionId, setPromotedRevisionId] = useState<string | undefined>(undefined);
  const [promotedAcceptanceId, setPromotedAcceptanceId] = useState<string | null | undefined>(undefined);
  const [goal, setGoal] = useState("");
  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [selectedRevisionId, setSelectedRevisionId] = useState("");
  const [followLatest, setFollowLatest] = useState(false);
  const [targetBranch, setTargetBranch] = useState("");
  const [humanTest, setHumanTest] = useState<"required" | "disabled">(
    initialMode === "code_only" ? "disabled" : (projectHumanTestRequired ? "required" : "disabled"),
  );
  const [skipAllowed, setSkipAllowed] = useState(
    initialMode === "code_only" ? false : (projectHumanTestRequired ? Boolean(defaults?.default_human_test_skip_allowed) : false),
  );
  const [writableGlobsText, setWritableGlobsText] = useState("");
  const [budgetAmount, setBudgetAmount] = useState(defaults?.default_budget_amount ?? "10");
  const [budgetCurrency, setBudgetCurrency] = useState<BudgetCurrency>(projectDefaultCurrency);
  const [currencyTouched, setCurrencyTouched] = useState(false);
  const [openPopover, setOpenPopover] = useState<EmptyStagePopoverKind>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [settingDefaultModelId, setSettingDefaultModelId] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState("");
  const goalRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    setSelectedRepoId("");
    setSelectedRevisionId("");
    setTargetBranch("");
    setReleaseMode("inherit");
    setDeployBindingIds([]);
    setCodeAfterAction("merge");
    setPromotedRevisionId(undefined);
    setPromotedAcceptanceId(undefined);
    setBudgetAmount(defaults?.default_budget_amount ?? "10");
    setBudgetCurrency(defaults?.default_budget_currency ?? "USD");
    setCurrencyTouched(false);
    const req = defaults?.default_human_test === "required";
    setHumanTest(launchMode === "code_only" ? "disabled" : (req ? "required" : "disabled"));
    setSkipAllowed(launchMode === "code_only" ? false : (req ? Boolean(defaults?.default_human_test_skip_allowed) : false));
    setErrorCode("");
  }, [
    projectId,
    defaults?.default_budget_amount,
    defaults?.default_budget_currency,
    defaults?.default_human_test,
    defaults?.default_human_test_skip_allowed,
  ]);

  const handleModeChange = (nextMode: LaunchMode) => {
    setLaunchMode(nextMode);
    setOpenPopover(null);
    setErrorCode("");
    if (nextMode === "code_only") {
      setHumanTest("disabled");
      setSkipAllowed(false);
    } else if (nextMode === "full") {
      setHumanTest(projectHumanTestRequired ? "required" : "disabled");
      setSkipAllowed(projectHumanTestRequired ? Boolean(defaults?.default_human_test_skip_allowed) : false);
    }
  };

  useEffect(() => {
    if (focusSignal) goalRef.current?.focus();
  }, [focusSignal]);

  useLayoutEffect(() => {
    const el = goalRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(76, Math.min(240, el.scrollHeight))}px`;
  }, [goal]);

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0empty-stage-repos`,
    deps: [hub.domainRevs.project],
  });

  const repos = useMemo(() => reposQuery.data?.items ?? [], [reposQuery.data]);
  const selectedRepo = useMemo(
    () => (repos.length === 0 ? undefined : repos.find(r => r.repository_id === selectedRepoId) ?? repos[0]),
    [repos, selectedRepoId],
  );
  const activeRepoId = selectedRepo?.repository_id ?? "";

  useEffect(() => {
    if (activeRepoId && selectedRepoId !== activeRepoId) setSelectedRepoId(activeRepoId);
  }, [activeRepoId, selectedRepoId]);

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectBase && activeRepoId ? `${projectBase}/source-revisions?repository_id=${encodeURIComponent(activeRepoId)}` : undefined,
    enabled: Boolean(projectBase && activeRepoId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeRepoId}\0empty-stage-revs`,
    deps: [hub.domainRevs.project],
  });

  const revisions = useMemo(() => revisionsQuery.data?.items ?? [], [revisionsQuery.data]);
  useEffect(() => {
    if (revisions.length === 0) { setSelectedRevisionId(""); return; }
    const preferred = selectedRepo?.latest_source_revision_id || revisions[0].source_revision_id;
    setSelectedRevisionId(prev => (prev && revisions.some(rev => rev.source_revision_id === prev) ? prev : preferred));
  }, [revisions, selectedRepo?.latest_source_revision_id]);

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectBase ? `${projectBase}/model-configs` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0empty-stage-models`,
    deps: [hub.domainRevs.project],
  });

  const modelCatalog = modelsQuery.data ?? null;
  const effectiveModel = modelCatalog?.effective_default ?? null;
  const modelCurrency = useMemo<BudgetCurrency | null>(() => {
    if (!modelCatalog || !effectiveModel) return null;
    const pool = [...modelCatalog.project_configs, ...modelCatalog.global_configs];
    const cfg = pool.find(item => item.config_id === effectiveModel.config_id);
    const spec = cfg?.models.find(m => m.model_id === effectiveModel.model_name) ?? cfg?.models[0];
    return spec?.pricing.currency ?? null;
  }, [modelCatalog, effectiveModel]);

  const activeCurrency: BudgetCurrency = currencyTouched ? budgetCurrency : (modelCurrency ?? projectDefaultCurrency);
  const selectedRevision = useMemo(
    () => revisions.find(r => r.source_revision_id === selectedRevisionId) ?? revisions[0],
    [revisions, selectedRevisionId],
  );
  const sourceRef = useMemo(
    () => (selectedRepo && selectedRevision ? revisionToSourceRef(selectedRepo, selectedRevision) : undefined),
    [selectedRepo, selectedRevision],
  );
  const writableGlobs = useMemo(
    () => writableGlobsText.split(/\r?\n/).map(line => line.trim()).filter(Boolean),
    [writableGlobsText],
  );

  if (!project) {
    return (
      <section className="ch-empty-stage" aria-label="新建任务启动页">
        <div className="ch-empty-stage-inner">
          <div className="ch-empty-stage-header">
            <h1 className="ch-empty-stage-title">请先选择或新建一个项目</h1>
            <p className="ch-muted">选定项目后即可直接在这里发起构建任务。</p>
          </div>
        </div>
      </section>
    );
  }

  const createLockKey = `project:${project.project_id}:create-task`;
  const missingPermReason = REQUIRED_CREATE_PERMISSIONS.map(perm => hub.whyCannot(perm, createLockKey)).find(Boolean);
  const sourcesLoading = (reposQuery.loading && !reposQuery.data)
    || (Boolean(activeRepoId) && revisionsQuery.loading && !revisionsQuery.data);
  const noRepo = Boolean(reposQuery.data) && repos.length === 0;
  const noModel = Boolean(modelsQuery.data) && !effectiveModel;

  let disabledReason = missingPermReason;
  if (!goal.trim()) disabledReason ??= "请先描述要构建的目标或要解决的问题";
  if (sourcesLoading) disabledReason ??= "正在读取项目代码仓库…";
  if (!selectedRepo || !sourceRef) disabledReason ??= "请先为项目接入代码仓库并登记源码版本";
  if (!validAmount(budgetAmount)) disabledReason ??= "请填写有效的任务预算金额";
  if (writableGlobs.length > 128) disabledReason ??= "可写路径规则最多 128 条";

  const defaultBranch = defaults?.delivery_policy?.target_branch ?? selectedRepo?.target_branch ?? null;
  const effectiveTargetBranch = targetBranch.trim() || defaultBranch;

  const handleSetDefaultModel = async (configId: string) => {
    if (!projectBase || settingDefaultModelId) return;
    setSettingDefaultModelId(configId);
    setErrorCode("");
    try {
      const outcome = await hub.command(`${projectBase}/model-configs/default`, { config_id: configId }, "POST", {
        lockKey: `project:${projectId}:default-model`,
        suppressErrorToast: true,
      });
      if (outcome.ok) modelsQuery.reload();
      else if (outcome.error) setErrorCode(outcome.error);
    } finally {
      setSettingDefaultModelId(null);
    }
  };

  const handleSubmit = async () => {
    if (submitting || disabledReason || !sourceRef) return;
    if (launchMode !== "full" && launchMode !== "code_only") return;
    const trimmedGoal = goal.trim();
    if (!trimmedGoal) return;
    const resolvedTitle = deriveTitleFromGoal(trimmedGoal);
    const workflow = buildWorkflowPolicyForCreate({
      mode: launchMode,
      afterCode: codeAfterAction,
      releaseMode,
      deploymentBindingIds: deployBindingIds,
    });

    // 严格遵守 CreateProjectTask 契约（extra="forbid"），绝不附加未定义字段
    const payload: CreateProjectTask = {
      title: resolvedTitle,
      goal: trimmedGoal,
      budget: { amount: budgetAmount, currency: activeCurrency },
      resource_policy: "project-development",
      human_test: humanTest,
      skip_allowed: humanTest === "required" ? skipAllowed : false,
      expected_project_revision: project.revision,
      source_ref: sourceRef,
      follow_latest: followLatest,
      target_branch: effectiveTargetBranch ?? null,
      ...(workflow ? { workflow } : {}),
      ...(writableGlobs.length > 0 ? { writable_globs: writableGlobs } : {}),
    };

    setSubmitting(true);
    setErrorCode("");
    try {
      const outcome = await hub.command(
        `${projectBase}/project-tasks`,
        payload as unknown as Record<string, unknown>,
        "POST",
        { lockKey: createLockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        const result = outcome.receipt?.result;
        const taskObj = (result?.task as Record<string, unknown> | undefined) ?? result;
        const createdId = typeof taskObj?.task_id === "string" ? taskObj.task_id : "";
        setGoal("");
        if (createdId) onTaskCreated(createdId);
      } else if (outcome.error) {
        setErrorCode(outcome.error);
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleGoalKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!e.nativeEvent.isComposing && (e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      void handleSubmit();
    }
  };

  const isTaskMode = launchMode === "full" || launchMode === "code_only";
  const stageHeading = launchMode === "code_only"
    ? `在 ${project.name} 中只改代码`
    : launchMode === "test_only"
      ? `在 ${project.name} 中独立测试代码`
      : launchMode === "release_only"
        ? `在 ${project.name} 中直接发布版本`
        : `要在 ${project.name} 中构建什么？`;

  return (
    <section className="ch-empty-stage" aria-label="新建任务启动页">
      <div className="ch-empty-stage-inner">
        <header className="ch-empty-stage-header">
          <h1 className="ch-empty-stage-title">{stageHeading}</h1>
          <div className="ch-empty-stage-meta">
            <span className="ch-empty-stage-meta-item">
              <IconFolder size={14} />
              <span className="ch-mono">{selectedRepo ? repositoryLabel(selectedRepo) : "未接入仓库"}</span>
            </span>
            <span>·</span>
            <span className="ch-empty-stage-meta-item">
              <IconGitBranch size={14} />
              <span className="ch-mono">{shortBranchName(effectiveTargetBranch)}</span>
            </span>
            {isTaskMode && (
              <>
                <span>·</span>
                <span className="ch-empty-stage-meta-item">
                  <IconSparkles size={14} />
                  <span>{effectiveModel?.model_name ?? (modelsQuery.loading ? "读取模型中…" : "未配置默认模型")}</span>
                </span>
              </>
            )}
          </div>
        </header>

        <WorkflowModeTabs value={launchMode} onChange={handleModeChange} />

        {noRepo && (
          <Callout
            tone="warn"
            title="项目尚未接入代码仓库"
            action={onOpenSettings ? (
              <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onOpenSettings("source")}>
                <span>前往代码仓库设置</span>
                <IconArrowUpRight size={14} />
              </button>
            ) : undefined}
          >
            请先导入 Git 仓库或创建空白仓库，再在这里发起任务、测试或发布。
          </Callout>
        )}

        {isTaskMode && noModel && (
          <Callout
            tone="warn"
            title="尚未配置生效默认模型"
            action={onOpenSettings ? (
              <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onOpenSettings("models")}>
                <span>前往模型配置</span>
                <IconArrowUpRight size={14} />
              </button>
            ) : undefined}
          >
            当前项目和全局均没有生效的默认模型，请先配置后再启动 Agent 构建。
          </Callout>
        )}

        {launchMode === "test_only" ? (
          <TestOnlyPanel
            hub={hub}
            initialSourceRevisionId={promotedRevisionId}
            onPromoteToRelease={(revId, accId) => {
              setPromotedRevisionId(revId);
              setPromotedAcceptanceId(accId);
              setLaunchMode("release_only");
            }}
          />
        ) : launchMode === "release_only" ? (
          <ReleaseOnlyPanel
            hub={hub}
            nav={nav}
            initialSourceRevisionId={promotedRevisionId}
            initialSourceAcceptanceId={promotedAcceptanceId}
          />
        ) : (
          <>
            {errorCode && <ErrorNotice code={errorCode} prefix="创建任务失败" />}

            <div className="ch-empty-composer">
              <textarea
                ref={goalRef}
                className="ch-empty-goal-textarea"
                value={goal}
                maxLength={4096}
                rows={3}
                placeholder={
                  launchMode === "code_only"
                    ? "描述要修改的代码、修复的问题或重构范围…"
                    : "描述目标、改动范围或要排查的问题…"
                }
                aria-label="任务需求描述"
                onChange={e => { setGoal(e.target.value); if (errorCode) setErrorCode(""); }}
                onKeyDown={handleGoalKeyDown}
              />
              <div className="ch-empty-composer-foot">
                <span className="ch-field-hint">
                  {hub.stackHealth?.worker.online === false
                    ? "后台 Worker 当前离线，提交后将排队等待恢复。"
                    : "按 Ctrl+Enter 直接创建并启动主会话"}
                </span>
                <ActionButton
                  type="button"
                  variant="primary"
                  disabled={submitting || Boolean(disabledReason)}
                  disabledReason={disabledReason}
                  onClick={() => void handleSubmit()}
                >
                  <IconPlay size={14} />
                  <span>
                    {submitting
                      ? "正在创建…"
                      : launchMode === "code_only"
                        ? "开始改代码"
                        : "开始构建"}
                  </span>
                </ActionButton>
              </div>
            </div>

            <WorkflowPolicyOptions
              mode={launchMode}
              afterCode={codeAfterAction}
              releaseMode={releaseMode}
              selectedBindingIds={deployBindingIds}
              environments={hub.environments}
              onChangeAfterCode={setCodeAfterAction}
              onChangeReleaseMode={setReleaseMode}
              onChangeBindingIds={setDeployBindingIds}
            />

            <EmptyStageChipBar
              openPopover={openPopover}
              onTogglePopover={setOpenPopover}
              repos={repos}
              selectedRepo={selectedRepo}
              revisions={revisions}
              selectedRevision={selectedRevision}
              followLatest={followLatest}
              onSelectRepo={setSelectedRepoId}
              onSelectRevision={setSelectedRevisionId}
              onToggleFollowLatest={setFollowLatest}
              modelCatalog={modelCatalog}
              canSetProjectDefaultModel={Boolean(modelCatalog?.can_manage_project && hub.can("project.manage"))}
              settingDefaultModelId={settingDefaultModelId}
              onSetProjectDefaultModel={id => void handleSetDefaultModel(id)}
              budgetAmount={budgetAmount}
              budgetCurrency={activeCurrency}
              modelCurrency={modelCurrency}
              onChangeBudgetAmount={setBudgetAmount}
              onChangeBudgetCurrency={next => { setCurrencyTouched(true); setBudgetCurrency(next); }}
              advancedOpen={advancedOpen}
              onToggleAdvanced={() => setAdvancedOpen(v => !v)}
            />

            {advancedOpen && (
              <EmptyStageAdvanced
                hub={hub}
                targetBranch={targetBranch}
                defaultBranch={defaultBranch}
                humanTest={humanTest}
                skipAllowed={skipAllowed}
                projectHumanTestRequired={projectHumanTestRequired}
                projectSkipForbidden={projectSkipForbidden}
                codeOnlyMode={launchMode === "code_only"}
                writableGlobsText={writableGlobsText}
                onChangeTargetBranch={setTargetBranch}
                onChangeHumanTest={setHumanTest}
                onChangeSkipAllowed={setSkipAllowed}
                onChangeWritableGlobsText={setWritableGlobsText}
                onOpenRawDeclaration={onOpenRawDeclaration}
              />
            )}
          </>
        )}
      </div>
    </section>
  );
}
