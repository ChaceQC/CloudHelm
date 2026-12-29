import { useEffect, useMemo, useState } from "react";
import { formatLocalTime } from "../../lib/format";
import { apiProtocolShortLabel } from "../../lib/modelOptions";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  ModelConfigCatalogView,
  RepositoryListView,
  SourceRevisionListView,
  StartSourceVerificationRequest,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconPlay } from "../Icons";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import { repositoryLabel } from "../ProjectDeliveryFields";
import { SourceVerificationList } from "./SourceVerificationList";
import "./flow-launcher.css";

type VerificationMode = NonNullable<StartSourceVerificationRequest["mode"]>;

export interface TestOnlyPanelProps {
  hub: Hub;
  initialSourceRevisionId?: string;
  onPromoteToRelease?: (sourceRevisionId: string, acceptanceId?: string | null) => void;
  onStarted?: (verificationId: string) => void;
}

const REQUIRED_PERMISSIONS = ["project.manage", "resource.read", "fact.archive"] as const;

const MODE_CHOICES: Array<{ value: VerificationMode; label: string; desc: string }> = [
  { value: "acceptance", label: "项目验收测试", desc: "运行项目配置的验收命令或检查" },
  { value: "commands", label: "自定义测试命令", desc: "按行输入命令，在隔离环境执行" },
  { value: "ai_review", label: "AI 只读代码审查", desc: "让模型只读审查代码风险与建议" },
];

function shortBranch(ref?: string | null): string {
  return ref?.replace(/^refs\/heads\//, "") || "未登记";
}

export function TestOnlyPanel({
  hub,
  initialSourceRevisionId,
  onPromoteToRelease,
  onStarted,
}: TestOnlyPanelProps) {
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [selectedRevisionId, setSelectedRevisionId] = useState(initialSourceRevisionId ?? "");
  const [mode, setMode] = useState<VerificationMode>("acceptance");
  const [commandsText, setCommandsText] = useState("");
  const [prompt, setPrompt] = useState("");
  const [modelConfigId, setModelConfigId] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorCode, setErrorCode] = useState("");
  const [successNotice, setSuccessNotice] = useState("");
  const [reloadSignal, setReloadSignal] = useState(0);

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0test-only-repos`,
    deps: [hub.domainRevs.project],
  });
  const repos = useMemo(() => reposQuery.data?.items ?? [], [reposQuery.data]);

  const allRevisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectBase ? `${projectBase}/source-revisions` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0test-only-all-revs`,
    deps: [hub.domainRevs.project],
  });
  const allRevisions = useMemo(() => allRevisionsQuery.data?.items ?? [], [allRevisionsQuery.data]);

  // 若传入了预填 source_revision_id，自动同步对应仓库与提交
  useEffect(() => {
    if (!initialSourceRevisionId) return;
    setSelectedRevisionId(initialSourceRevisionId);
    const matched = allRevisions.find(rev => rev.source_revision_id === initialSourceRevisionId);
    if (matched) setSelectedRepoId(matched.repository_id);
  }, [initialSourceRevisionId, allRevisions]);

  const selectedRepo = useMemo(
    () => (repos.length === 0 ? undefined : repos.find(r => r.repository_id === selectedRepoId) ?? repos[0]),
    [repos, selectedRepoId],
  );
  const activeRepoId = selectedRepo?.repository_id ?? "";

  useEffect(() => {
    if (activeRepoId && !selectedRepoId) setSelectedRepoId(activeRepoId);
  }, [activeRepoId, selectedRepoId]);

  const repoRevisions = useMemo(() => {
    if (!activeRepoId) return allRevisions;
    const filtered = allRevisions.filter(rev => rev.repository_id === activeRepoId);
    return filtered.length > 0 ? filtered : allRevisions;
  }, [allRevisions, activeRepoId]);

  useEffect(() => {
    if (repoRevisions.length === 0) return;
    if (selectedRevisionId && repoRevisions.some(rev => rev.source_revision_id === selectedRevisionId)) {
      return;
    }
    const preferred = selectedRepo?.latest_source_revision_id && repoRevisions.some(
      rev => rev.source_revision_id === selectedRepo.latest_source_revision_id,
    )
      ? selectedRepo.latest_source_revision_id
      : repoRevisions[0].source_revision_id;
    setSelectedRevisionId(preferred);
  }, [repoRevisions, selectedRevisionId, selectedRepo?.latest_source_revision_id]);

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectBase ? `${projectBase}/model-configs` : undefined,
    enabled: Boolean(projectBase && mode === "ai_review"),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0test-only-models`,
    deps: [hub.domainRevs.project],
  });

  const enabledModels = useMemo(() => {
    const catalog = modelsQuery.data;
    if (!catalog) return [];
    return [
      ...catalog.project_configs.filter(c => c.enabled).map(cfg => ({ cfg, scope: "项目" })),
      ...catalog.global_configs.filter(c => c.enabled).map(cfg => ({ cfg, scope: "全局" })),
    ];
  }, [modelsQuery.data]);

  const parsedCommands = useMemo(
    () => commandsText.split(/\r?\n/).map(line => line.trim()).filter(Boolean),
    [commandsText],
  );

  if (!project) return null;

  const lockKey = `project:${project.project_id}:source-verification`;
  const missingPermReason = REQUIRED_PERMISSIONS.map(perm => hub.whyCannot(perm, lockKey)).find(Boolean);

  let disabledReason = missingPermReason;
  if (!selectedRevisionId) disabledReason ??= "请先选择要测试的代码提交";
  if (mode === "commands" && parsedCommands.length === 0) {
    disabledReason ??= "请至少输入一条测试命令（每行一条）";
  }
  if (mode === "commands" && parsedCommands.length > 16) {
    disabledReason ??= "一次最多执行 16 条自定义命令";
  }

  const handleSubmit = async () => {
    if (submitting || disabledReason || !selectedRevisionId) return;
    const payload: StartSourceVerificationRequest = {
      source_revision_id: selectedRevisionId,
      mode,
      ...(mode === "commands" ? { commands: parsedCommands } : {}),
      ...(mode === "ai_review" && prompt.trim() ? { prompt: prompt.trim() } : {}),
      ...(mode === "ai_review" && modelConfigId ? { model_config_id: modelConfigId } : {}),
    };

    setSubmitting(true);
    setErrorCode("");
    setSuccessNotice("");
    try {
      const outcome = await hub.command(
        `${projectBase}/source-verifications`,
        payload as unknown as Record<string, unknown>,
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        const verId = typeof outcome.receipt?.result?.verification_id === "string"
          ? outcome.receipt.result.verification_id
          : "";
        setSuccessNotice("独立测试已启动，可在下方列表实时查看状态与报告。");
        setReloadSignal(n => n + 1);
        if (verId) onStarted?.(verId);
      } else if (outcome.error) {
        setErrorCode(outcome.error);
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="ch-form-stack">
      <div className="ch-flow-panel-card">
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">代码仓库</span>
            <select
              className="ch-select ch-select-sm"
              aria-label="测试代码仓库"
              value={activeRepoId}
              disabled={repos.length === 0}
              onChange={e => {
                setSelectedRepoId(e.target.value);
                setSelectedRevisionId("");
              }}
            >
              {repos.length === 0 && <option value="">暂无已登记仓库</option>}
              {repos.map(repo => (
                <option key={repo.repository_id} value={repo.repository_id}>
                  {shortBranch(repo.target_branch)} · {repositoryLabel(repo)}
                </option>
              ))}
            </select>
          </label>

          <label className="ch-field">
            <span className="ch-field-label">源码提交</span>
            <select
              className="ch-select ch-select-sm ch-input-mono"
              aria-label="测试源码提交"
              value={selectedRevisionId}
              disabled={repoRevisions.length === 0}
              onChange={e => setSelectedRevisionId(e.target.value)}
            >
              {repoRevisions.length === 0 && <option value="">暂无已登记源码提交</option>}
              {repoRevisions.map(rev => (
                <option key={rev.source_revision_id} value={rev.source_revision_id}>
                  {rev.commit_sha.slice(0, 7)}
                  {rev.commit_summary
                    ? ` · ${rev.commit_summary.subject}（${formatLocalTime(rev.commit_summary.authored_at)}）`
                    : ` · ${shortBranch(rev.branch)}`}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="ch-field">
          <span className="ch-field-label">测试方式</span>
          <div className="ch-flow-option-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))" }}>
            {MODE_CHOICES.map(choice => (
              <label
                key={choice.value}
                className={`ch-flow-radio-card${mode === choice.value ? " selected" : ""}`}
              >
                <input
                  type="radio"
                  name="ch-test-only-mode"
                  checked={mode === choice.value}
                  onChange={() => {
                    setMode(choice.value);
                    setErrorCode("");
                  }}
                />
                <span className="ch-flow-radio-body">
                  <span className="ch-flow-radio-title">{choice.label}</span>
                  <span className="ch-flow-radio-desc">{choice.desc}</span>
                </span>
              </label>
            ))}
          </div>
        </div>

        {mode === "commands" && (
          <label className="ch-field">
            <span className="ch-field-label">自定义测试命令（每行一条，最多 16 条）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={4}
              spellCheck={false}
              aria-label="自定义测试命令"
              value={commandsText}
              placeholder={"pytest -q\nnpm run lint"}
              onChange={e => setCommandsText(e.target.value)}
            />
          </label>
        )}

        {mode === "ai_review" && (
          <div className="ch-form-stack">
            <label className="ch-field">
              <span className="ch-field-label">审查关注点（选填）</span>
              <textarea
                className="ch-textarea"
                rows={3}
                maxLength={4096}
                aria-label="审查关注点"
                value={prompt}
                placeholder="例如：重点排查权限校验、SQL 注入与并发竞态问题"
                onChange={e => setPrompt(e.target.value)}
              />
            </label>

            <label className="ch-field">
              <span className="ch-field-label">审查模型（选填）</span>
              <select
                className="ch-select ch-select-sm"
                aria-label="审查模型"
                value={modelConfigId}
                onChange={e => setModelConfigId(e.target.value)}
              >
                <option value="">
                  {modelsQuery.data?.effective_default
                    ? `沿用项目默认模型（${modelsQuery.data.effective_default.model_name}）`
                    : "沿用项目默认模型"}
                </option>
                {enabledModels.map(({ cfg, scope }) => (
                  <option key={cfg.config_id} value={cfg.config_id}>
                    [{scope}] {cfg.display_name} · {cfg.default_model_name}（{apiProtocolShortLabel(cfg.api_protocol)}）
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}

        {errorCode && <ErrorNotice code={errorCode} prefix="发起独立测试失败" />}
        {successNotice && <Callout tone="success">{successNotice}</Callout>}

        <div className="ch-flow-panel-foot">
          <span className="ch-field-hint">
            直接基于只读源码提交执行，不创建开发工作区，也不会改动分支代码。
          </span>
          <ActionButton
            type="button"
            variant="primary"
            disabled={submitting || Boolean(disabledReason)}
            disabledReason={disabledReason}
            onClick={() => void handleSubmit()}
          >
            <IconPlay size={14} />
            <span>{submitting ? "正在启动…" : "开始测试"}</span>
          </ActionButton>
        </div>
      </div>

      <SourceVerificationList
        hub={hub}
        revisions={allRevisions}
        reloadSignal={reloadSignal}
        onPromoteToRelease={onPromoteToRelease}
      />
    </div>
  );
}
