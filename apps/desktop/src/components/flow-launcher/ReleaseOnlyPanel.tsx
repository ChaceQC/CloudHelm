import { useEffect, useMemo, useState } from "react";
import type { AppNavigation } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  ReleasePage,
  RepositoryListView,
  SourceRevisionListView,
  StartProjectDeliveryRequest,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconArrowUpRight, IconRocket } from "../Icons";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import { FallbackDeliveryModal } from "./FallbackDeliveryModal";
import { ReleaseOriginFields } from "./ReleaseOriginFields";
import { useActiveNav } from "./runtimeBridge";
import { parseBuildArgsText } from "./workflowMeta";
import "./flow-launcher.css";

type ReleaseOrigin = "source_revision" | "release";
type StopAfterOption = NonNullable<StartProjectDeliveryRequest["stop_after"]>;

export interface ReleaseOnlyPanelProps {
  hub: Hub;
  nav?: AppNavigation | null;
  initialOrigin?: ReleaseOrigin;
  initialSourceRevisionId?: string;
  initialReleaseId?: string;
  initialSourceAcceptanceId?: string | null;
  onDeliveryStarted?: (deliveryId: string) => void;
}

export function ReleaseOnlyPanel({
  hub,
  nav,
  initialOrigin,
  initialSourceRevisionId,
  initialReleaseId,
  initialSourceAcceptanceId,
  onDeliveryStarted,
}: ReleaseOnlyPanelProps) {
  const resolvedNav = useActiveNav(nav);
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";
  const environments = hub.environments;

  const [origin, setOrigin] = useState<ReleaseOrigin>(
    initialOrigin ?? (initialReleaseId ? "release" : "source_revision"),
  );
  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [selectedRevisionId, setSelectedRevisionId] = useState(initialSourceRevisionId ?? "");
  const [selectedReleaseId, setSelectedReleaseId] = useState(initialReleaseId ?? "");
  const [stopAfter, setStopAfter] = useState<StopAfterOption>("deploy");
  const [bindingIds, setBindingIds] = useState<string[]>([]);
  const [autoRunAcceptance, setAutoRunAcceptance] = useState(true);
  const [buildArgsText, setBuildArgsText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorCode, setErrorCode] = useState("");
  const [startedDeliveryId, setStartedDeliveryId] = useState("");
  const [fallbackModalDeliveryId, setFallbackModalDeliveryId] = useState("");

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub, route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase), resetKey: `${hub.generation ?? ""}\0${projectId}\0release-only-repos`,
    deps: [hub.domainRevs.project],
  });
  const repos = useMemo(() => reposQuery.data?.items ?? [], [reposQuery.data]);

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub, route: projectBase ? `${projectBase}/source-revisions` : undefined,
    enabled: Boolean(projectBase), resetKey: `${hub.generation ?? ""}\0${projectId}\0release-only-revs`,
    deps: [hub.domainRevs.project],
  });
  const allRevisions = useMemo(() => revisionsQuery.data?.items ?? [], [revisionsQuery.data]);

  const releasesQuery = useScopedQuery<ReleasePage>({
    hub, route: projectBase ? `${projectBase}/releases?limit=50` : undefined,
    enabled: Boolean(projectBase && origin === "release"), resetKey: `${hub.generation ?? ""}\0${projectId}\0release-only-releases`,
    deps: [hub.domainRevs.releases],
  });
  const deployableReleases = useMemo(
    () => (releasesQuery.data?.items ?? []).filter(rel => rel.valid !== false && !rel.revoked_at),
    [releasesQuery.data],
  );

  useEffect(() => {
    if (!initialSourceRevisionId) return;
    setOrigin("source_revision");
    setSelectedRevisionId(initialSourceRevisionId);
    const matched = allRevisions.find(rev => rev.source_revision_id === initialSourceRevisionId);
    if (matched) setSelectedRepoId(matched.repository_id);
  }, [initialSourceRevisionId, allRevisions]);

  useEffect(() => {
    if (!initialReleaseId) return;
    setOrigin("release");
    setSelectedReleaseId(initialReleaseId);
  }, [initialReleaseId]);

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
    if (selectedRevisionId && repoRevisions.some(rev => rev.source_revision_id === selectedRevisionId)) return;
    const preferred = selectedRepo?.latest_source_revision_id && repoRevisions.some(
      rev => rev.source_revision_id === selectedRepo.latest_source_revision_id,
    )
      ? selectedRepo.latest_source_revision_id
      : repoRevisions[0].source_revision_id;
    setSelectedRevisionId(preferred);
  }, [repoRevisions, selectedRevisionId, selectedRepo?.latest_source_revision_id]);

  useEffect(() => {
    if (deployableReleases.length === 0) return;
    if (selectedReleaseId && deployableReleases.some(r => r.object_id === selectedReleaseId)) return;
    setSelectedReleaseId(deployableReleases[0].object_id);
  }, [deployableReleases, selectedReleaseId]);

  const parsedBuildArgs = useMemo(() => parseBuildArgsText(buildArgsText), [buildArgsText]);
  if (!project) return null;

  const lockKey = `project:${project.project_id}:start-delivery`;
  const missingPermReason = hub.whyCannot("project.manage", lockKey) ?? hub.whyCannot("resource.read", lockKey);

  let disabledReason = missingPermReason;
  if (origin === "source_revision") {
    if (!selectedRevisionId) disabledReason ??= "请先选择要发布的代码提交";
    if (parsedBuildArgs.error) disabledReason ??= parsedBuildArgs.error;
  } else if (!selectedReleaseId) {
    disabledReason ??= "请先选择一个有效的发布版本";
  }

  const toggleBinding = (bindingId: string) => {
    setBindingIds(prev => (prev.includes(bindingId) ? prev.filter(id => id !== bindingId) : [...prev, bindingId]));
  };

  const matchedAcceptanceId = origin === "source_revision"
    && initialSourceAcceptanceId
    && selectedRevisionId === initialSourceRevisionId
    ? initialSourceAcceptanceId
    : undefined;

  const openDeliveryView = (deliveryId: string) => {
    if (resolvedNav?.openDelivery) resolvedNav.openDelivery(deliveryId);
    else setFallbackModalDeliveryId(deliveryId);
  };

  const handleSubmit = async () => {
    if (submitting || disabledReason) return;
    const payload: StartProjectDeliveryRequest = origin === "source_revision"
      ? {
          source_revision_id: selectedRevisionId,
          stop_after: stopAfter,
          auto_run_acceptance: autoRunAcceptance,
          ...(stopAfter === "deploy" && bindingIds.length > 0 ? { binding_ids: bindingIds } : {}),
          ...(Object.keys(parsedBuildArgs.args).length > 0 ? { build_args: parsedBuildArgs.args } : {}),
          ...(matchedAcceptanceId ? { source_acceptance_id: matchedAcceptanceId } : {}),
        }
      : {
          release_id: selectedReleaseId,
          stop_after: stopAfter,
          ...(stopAfter === "deploy" && bindingIds.length > 0 ? { binding_ids: bindingIds } : {}),
        };

    setSubmitting(true);
    setErrorCode("");
    try {
      const outcome = await hub.command(
        `${projectBase}/deliveries`,
        payload as unknown as Record<string, unknown>,
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        const deliveryId = typeof outcome.receipt?.result?.delivery_id === "string"
          ? outcome.receipt.result.delivery_id
          : "";
        if (deliveryId) {
          setStartedDeliveryId(deliveryId);
          onDeliveryStarted?.(deliveryId);
          openDeliveryView(deliveryId);
        }
      } else if (outcome.error) {
        setErrorCode(outcome.error);
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="ch-flow-panel-card">
      <div className="ch-field">
        <span className="ch-field-label">发布来源</span>
        <div className="ch-flow-option-grid">
          <label className={`ch-flow-radio-card${origin === "source_revision" ? " selected" : ""}`}>
            <input
              type="radio"
              name="ch-release-only-origin"
              checked={origin === "source_revision"}
              onChange={() => { setOrigin("source_revision"); setErrorCode(""); }}
            />
            <span className="ch-flow-radio-body">
              <span className="ch-flow-radio-title">从已有代码提交</span>
              <span className="ch-flow-radio-desc">直接构建、验证并打包指定提交</span>
            </span>
          </label>
          <label className={`ch-flow-radio-card${origin === "release" ? " selected" : ""}`}>
            <input
              type="radio"
              name="ch-release-only-origin"
              checked={origin === "release"}
              onChange={() => { setOrigin("release"); setStopAfter("deploy"); setErrorCode(""); }}
            />
            <span className="ch-flow-radio-body">
              <span className="ch-flow-radio-title">从已有版本</span>
              <span className="ch-flow-radio-desc">复用版本库里已打包的有效 Release</span>
            </span>
          </label>
        </div>
      </div>

      <ReleaseOriginFields
        origin={origin}
        repos={repos}
        activeRepoId={activeRepoId}
        repoRevisions={repoRevisions}
        selectedRevisionId={selectedRevisionId}
        matchedAcceptanceId={matchedAcceptanceId}
        autoRunAcceptance={autoRunAcceptance}
        buildArgsText={buildArgsText}
        buildArgsError={parsedBuildArgs.error}
        deployableReleases={deployableReleases}
        releasesLoading={releasesQuery.loading}
        selectedReleaseId={selectedReleaseId}
        onSelectRepo={repoId => { setSelectedRepoId(repoId); setSelectedRevisionId(""); }}
        onSelectRevision={setSelectedRevisionId}
        onChangeAutoRunAcceptance={setAutoRunAcceptance}
        onChangeBuildArgsText={setBuildArgsText}
        onSelectRelease={setSelectedReleaseId}
      />

      <div className="ch-field">
        <span className="ch-field-label">发布终点</span>
        <div className="ch-flow-option-grid">
          {([
            ["deploy", "部署到指定环境", "打包或选用版本后直接准备部署上线"],
            ["release", "只打包到版本库（不部署）", "完成验证并生成 Release 后即停下"],
          ] as const).map(([val, label, desc]) => (
            <label key={val} className={`ch-flow-radio-card${stopAfter === val ? " selected" : ""}`}>
              <input
                type="radio"
                name="ch-release-only-stop-after"
                checked={stopAfter === val}
                onChange={() => setStopAfter(val)}
              />
              <span className="ch-flow-radio-body">
                <span className="ch-flow-radio-title">{label}</span>
                <span className="ch-flow-radio-desc">{desc}</span>
              </span>
            </label>
          ))}
        </div>
      </div>

      {stopAfter === "deploy" && (
        <div className="ch-stack-xs">
          <span className="ch-field-label">目标部署环境（选填）</span>
          <span className="ch-field-hint">
            {environments.length > 0
              ? "勾选本次要部署的环境；不勾选则沿用项目默认部署环境。"
              : "当前项目尚未绑定部署环境，留空提交将按项目默认策略处理。"}
          </span>
          {environments.length > 0 && (
            <div className="ch-flow-env-chips" role="group" aria-label="选择发布目标环境">
              {environments.map(env => {
                const checked = bindingIds.includes(env.binding_id);
                return (
                  <label key={env.binding_id} className={`ch-flow-env-chip${checked ? " selected" : ""}`}>
                    <input type="checkbox" checked={checked} onChange={() => toggleBinding(env.binding_id)} />
                    <span>{env.environment_id || env.binding_id}</span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}

      {errorCode && <ErrorNotice code={errorCode} prefix="发起发布失败" />}

      {startedDeliveryId && (
        <Callout
          tone="success"
          title={stopAfter === "release" ? "打包交付已发起" : "发布交付已发起"}
          action={(
            <button
              type="button"
              className="ch-btn ch-btn-xs ch-btn-primary"
              onClick={() => openDeliveryView(startedDeliveryId)}
            >
              <span>查看交付进度</span>
              <IconArrowUpRight size={12} />
            </button>
          )}
        >
          交付编号 <span className="ch-code-inline">{startedDeliveryId}</span>，后台正在推进。
        </Callout>
      )}

      <div className="ch-flow-panel-foot">
        <span className="ch-field-hint">无需创建研发任务，直接走项目级交付通道。</span>
        <ActionButton
          type="button"
          variant="primary"
          disabled={submitting || Boolean(disabledReason)}
          disabledReason={disabledReason}
          onClick={() => void handleSubmit()}
        >
          <IconRocket size={14} />
          <span>{submitting ? "正在提交…" : stopAfter === "release" ? "立即打包" : "立即发布"}</span>
        </ActionButton>
      </div>

      <FallbackDeliveryModal
        hub={hub}
        deliveryId={fallbackModalDeliveryId}
        nav={resolvedNav}
        onSelectDelivery={setFallbackModalDeliveryId}
        onClose={() => setFallbackModalDeliveryId("")}
      />
    </div>
  );
}
