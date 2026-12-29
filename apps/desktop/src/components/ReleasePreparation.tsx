import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type {
  BuildListView,
  ReleaseSourceKind,
  SourceAcceptanceRecord,
  SourceRevisionListView,
  Task,
  TaskPage,
  VerificationListView,
  VerificationSummaryItem,
} from "../types";
import type { Hub } from "../useHub";
import {
  ReleaseValidationProgress,
  useReleaseValidation,
  type ReleaseDraft,
} from "./ProductCheck";
import { IconFileCheck, IconPlay, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, SegmentedControl, StatusBadge } from "./Primitives";

export function ReleasePreparation({ hub, setDraft }: {
  hub: Hub; setDraft: (value: ReleaseDraft | null) => void;
}) {
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const [sourceKind, setSourceKind] = useState<ReleaseSourceKind>(() =>
    (hub.counts?.tasks_total ?? 0) > 0 ? "task_merge" : "source_revision",
  );
  const [taskId, setTaskId] = useState("");
  const [reportId, setReportId] = useState("");
  const [taskBuildOpId, setTaskBuildOpId] = useState("");
  const [reports, setReports] = useState<VerificationSummaryItem[]>([]);
  const [reportsError, setReportsError] = useState("");

  const [sourceRevisionId, setSourceRevisionId] = useState("");
  const [sourceBuildOpId, setSourceBuildOpId] = useState("");
  const [sourceAcceptanceId, setSourceAcceptanceId] = useState("");
  const [triggeringBuild, setTriggeringBuild] = useState(false);
  const [buildTriggerNotice, setBuildTriggerNotice] = useState("");
  const [buildTriggerError, setBuildTriggerError] = useState("");
  const [triggeringTest, setTriggeringTest] = useState(false);
  const [testTriggerNotice, setTestTriggerNotice] = useState("");
  const [testTriggerError, setTestTriggerError] = useState("");

  const tasksQuery = useScopedQuery<TaskPage>({
    hub,
    route: projectBase ? `${projectBase}/tasks?limit=50` : undefined,
    enabled: Boolean(projectBase && sourceKind === "task_merge"),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0release-prep-tasks`,
    deps: [hub.domainRevs.tasks],
  });
  const taskItems = tasksQuery.data?.items ?? [];

  const effectiveTaskId = useMemo(() => {
    if (taskId && taskItems.some(t => t.task_id === taskId)) return taskId;
    return (taskItems.find(t => t.state === "completed") ?? taskItems[0])?.task_id ?? "";
  }, [taskId, taskItems]);

  const taskDetailQuery = useScopedQuery<Task>({
    hub,
    route: effectiveTaskId ? taskPath(effectiveTaskId) : undefined,
    enabled: Boolean(effectiveTaskId && sourceKind === "task_merge"),
    resetKey: `${hub.generation ?? ""}\0release-prep-task\0${effectiveTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = taskDetailQuery.data;

  const queue = useTaskMergeQueue(hub, sourceKind === "task_merge" ? task : undefined);
  const merged = queue.view?.entries.filter(e => e.task_id === effectiveTaskId && e.state === "merged") ?? [];
  const eligibleReports = reports.filter(r => r.usable && merged.some(e => e.verification_report_id === r.report_id));
  const selectedReport = eligibleReports.find(r => r.report_id === reportId)
    ?? eligibleReports.find(r => r.report_id === queue.view?.selected_report_id) ?? eligibleReports[0];
  const eligibleTaskBuilds = merged.filter(e => !e.verification_report_id && !!e.build_operation_id);
  const selectedTaskBuild = !selectedReport
    ? (eligibleTaskBuilds.find(e => e.build_operation_id === taskBuildOpId)
      ?? eligibleTaskBuilds.find(e => e.build_operation_id === queue.view?.selected_build_operation_id)
      ?? eligibleTaskBuilds[0])
    : undefined;
  const taskBuildOperationId = selectedReport
    ? merged.find(entry => entry.verification_report_id === selectedReport.report_id)?.build_operation_id ?? ""
    : selectedTaskBuild?.build_operation_id ?? "";

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectBase ? `${projectBase}/source-revisions` : undefined,
    enabled: Boolean(projectBase && sourceKind === "source_revision"),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0release-prep-revs`,
    deps: [hub.domainRevs.project],
  });
  const revisions = revisionsQuery.data?.items ?? [];
  const effectiveRevisionId = sourceRevisionId && revisions.some(r => r.source_revision_id === sourceRevisionId)
    ? sourceRevisionId
    : revisions[0]?.source_revision_id ?? "";

  const sourceBuildsQuery = useScopedQuery<BuildListView>({
    hub,
    route: projectBase && effectiveRevisionId
      ? `${projectBase}/builds?source_revision_id=${encodeURIComponent(effectiveRevisionId)}&limit=50`
      : undefined,
    enabled: Boolean(projectBase && sourceKind === "source_revision" && effectiveRevisionId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${effectiveRevisionId}\0release-prep-builds`,
    deps: [hub.domainRevs.releases, hub.domainRevs.tasks],
  });
  const allRevisionBuilds = useMemo(
    () => sourceBuildsQuery.data?.items ?? [],
    [sourceBuildsQuery.data],
  );
  const succeededSourceBuilds = useMemo(
    () => allRevisionBuilds.filter(b => b.state === "succeeded"),
    [allRevisionBuilds],
  );
  const runningSourceBuild = useMemo(
    () => allRevisionBuilds.find(b => b.state === "accepted" || b.state === "running") ?? null,
    [allRevisionBuilds],
  );
  const reusableDefinitionBuild = useMemo(
    () => allRevisionBuilds.find(b => Boolean(b.record.fixed_inputs?.definition)) ?? null,
    [allRevisionBuilds],
  );
  const selectedSourceBuild = succeededSourceBuilds.find(b => b.record.operation_id === sourceBuildOpId)
    ?? succeededSourceBuilds[0];

  const acceptancesQuery = useScopedQuery<{ items: SourceAcceptanceRecord[] }>({
    hub,
    route: projectBase && effectiveRevisionId
      ? `${projectBase}/source-acceptances?source_revision_id=${encodeURIComponent(effectiveRevisionId)}`
      : undefined,
    enabled: Boolean(projectBase && sourceKind === "source_revision" && effectiveRevisionId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${effectiveRevisionId}\0release-prep-acceptances`,
    deps: [hub.domainRevs.releases, hub.domainRevs.project],
  });
  const allAcceptances = useMemo(
    () => acceptancesQuery.data?.items ?? [],
    [acceptancesQuery.data],
  );
  const passedAcceptances = useMemo(
    () => allAcceptances.filter(
      item => item.status === "passed" && !item.revoked_at
        && (!selectedSourceBuild || item.build_operation_id === selectedSourceBuild.record.operation_id),
    ),
    [allAcceptances, selectedSourceBuild],
  );
  const effectiveAcceptanceId = sourceAcceptanceId && passedAcceptances.some(a => a.acceptance_id === sourceAcceptanceId)
    ? sourceAcceptanceId
    : passedAcceptances[0]?.acceptance_id ?? "";

  const activeBuildOperationId = sourceKind === "task_merge"
    ? taskBuildOperationId
    : selectedSourceBuild?.record.operation_id ?? "";

  const validation = useReleaseValidation(hub, activeBuildOperationId || undefined);
  const readyRecord = validation.record?.state === "succeeded" && !validation.record.revoked_at
    ? validation.record
    : null;
  const draft: ReleaseDraft | null = useMemo(
    () => (readyRecord
      ? {
          validation_operation_id: readyRecord.operation_id,
          delivery_id: readyRecord.delivery_id ?? null,
          validation: readyRecord,
        }
      : null),
    [readyRecord],
  );

  useEffect(() => {
    setDraft(draft);
  }, [draft, setDraft]);

  useEffect(() => {
    setReports([]);
    setReportsError("");
    if (sourceKind !== "task_merge" || !effectiveTaskId) return;
    let current = true;
    void hub.query<VerificationListView>(`${taskPath(effectiveTaskId)}/verifications`, () => current)
      .then(result => { if (current) setReports(result.items); })
      .catch(reason => { if (current && !sessionChanged(reason)) setReportsError(codeOf(reason)); });
    return () => { current = false; };
  }, [sourceKind, effectiveTaskId, task?.version, hub.generation]);

  const reason = hub.whyCannot("project.manage") ?? hub.whyCannot("resource.read")
    ?? hub.whyCannot("fact.archive") ?? hub.whyCannot("operation.query")
    ?? (!activeBuildOperationId
      ? (sourceKind === "task_merge"
        ? "需要已合入的正式验收报告或成功构建记录。"
        : "所选源码版本还没有已成功的构建记录。")
      : validation.active
        ? "请等待原发布验证结束。"
        : undefined);

  const handleStartValidation = () => {
    if (!project || !activeBuildOperationId) return;
    const body: Record<string, unknown> = {
      build_operation_id: activeBuildOperationId,
      source_kind: sourceKind,
      expected_project_revision: project.revision,
    };
    if (sourceKind === "task_merge") {
      if (selectedReport?.report_id) body.report_id = selectedReport.report_id;
    } else if (effectiveAcceptanceId) {
      body.source_acceptance_id = effectiveAcceptanceId;
    }
    void validation.start(body);
  };

  const quickActionPermReason = hub.whyCannot("project.manage") ?? hub.whyCannot("resource.read");

  const handleStartSourceBuild = async () => {
    if (!projectBase || !effectiveRevisionId || triggeringBuild || quickActionPermReason) return;
    setTriggeringBuild(true);
    setBuildTriggerError("");
    setBuildTriggerNotice("");
    try {
      const existingDefinition = reusableDefinitionBuild?.record.fixed_inputs?.definition;
      const outcome = existingDefinition
        ? await hub.command(
            `${projectBase}/builds`,
            {
              source_kind: "source_revision",
              source_revision_id: effectiveRevisionId,
              definition: existingDefinition,
            },
            "POST",
            { lockKey: `project:${projectId}:build:${effectiveRevisionId}`, suppressErrorToast: true },
          )
        : await hub.command(
            `${projectBase}/deliveries`,
            {
              source_revision_id: effectiveRevisionId,
              stop_after: "release",
              auto_run_acceptance: false,
            },
            "POST",
            { lockKey: `project:${projectId}:build:${effectiveRevisionId}`, suppressErrorToast: true },
          );
      if (outcome.ok) {
        const res = outcome.receipt?.result;
        const opId = typeof res?.build_operation_id === "string"
          ? res.build_operation_id
          : typeof res?.operation_id === "string"
            ? res.operation_id
            : "";
        setBuildTriggerNotice(
          opId ? `镜像构建已发起（操作 ${shortenId(opId, 16, 6)}），构建完成后点击刷新即可选中。` : "镜像构建已发起，请稍候刷新构建列表。",
        );
        sourceBuildsQuery.reload();
      } else if (outcome.error) {
        setBuildTriggerError(outcome.error);
      }
    } finally {
      setTriggeringBuild(false);
    }
  };

  const handleStartSourceVerification = async () => {
    const permReason = quickActionPermReason ?? hub.whyCannot("fact.archive");
    if (!projectBase || !effectiveRevisionId || triggeringTest || permReason) return;
    setTriggeringTest(true);
    setTestTriggerError("");
    setTestTriggerNotice("");
    try {
      const outcome = await hub.command(
        `${projectBase}/source-verifications`,
        {
          source_revision_id: effectiveRevisionId,
          mode: "acceptance",
        },
        "POST",
        { lockKey: `project:${projectId}:src-verify:${effectiveRevisionId}`, suppressErrorToast: true },
      );
      if (outcome.ok) {
        const verId = typeof outcome.receipt?.result?.verification_id === "string"
          ? outcome.receipt.result.verification_id
          : "";
        setTestTriggerNotice(
          verId ? `独立验收测试已启动（${shortenId(verId, 14, 6)}），通过后会自动写入源码验收记录。` : "独立验收测试已启动，通过后请刷新验收记录。",
        );
        acceptancesQuery.reload();
      } else if (outcome.error) {
        setTestTriggerError(outcome.error);
      }
    } finally {
      setTriggeringTest(false);
    }
  };

  return (
    <div className="ch-form-stack">
      <SegmentedControl<ReleaseSourceKind>
        ariaLabel="发布版本来源"
        value={sourceKind}
        onChange={next => {
          setSourceKind(next);
          setDraft(null);
        }}
        options={[
          { value: "task_merge", label: "开发任务合入构建" },
          { value: "source_revision", label: "已有源码提交构建" },
        ]}
      />

      {sourceKind === "task_merge" ? (
        <>
          <label className="ch-field">
            <span className="ch-field-label">来源任务</span>
            <select
              className="ch-select"
              value={effectiveTaskId}
              onChange={e => { setTaskId(e.target.value); setReportId(""); setTaskBuildOpId(""); }}
            >
              {taskItems.length === 0 && (
                <option value="">{tasksQuery.loading ? "正在加载开发任务…" : "当前项目暂无开发任务"}</option>
              )}
              {taskItems.map(t => (
                <option key={t.task_id} value={t.task_id}>
                  {t.title} · {shortenId(t.task_id)}
                </option>
              ))}
            </select>
          </label>
          {(tasksQuery.error || reportsError || queue.error) && (
            <ErrorNotice code={tasksQuery.error || reportsError || queue.error} />
          )}
          {selectedReport ? (
            <label className="ch-field">
              <span className="ch-field-label">已合入的正式报告</span>
              <select className="ch-select" value={selectedReport.report_id} onChange={e => setReportId(e.target.value)}>
                {eligibleReports.map(r => (
                  <option key={r.report_id} value={r.report_id}>
                    通过 {r.passed_count} 项 · {r.report_id}
                  </option>
                ))}
              </select>
            </label>
          ) : selectedTaskBuild ? (
            <label className="ch-field">
              <span className="ch-field-label">已合入的构建操作（无自动验收）</span>
              <select
                className="ch-select ch-input-mono"
                value={selectedTaskBuild.build_operation_id ?? ""}
                onChange={e => setTaskBuildOpId(e.target.value)}
              >
                {eligibleTaskBuilds.map(entry => (
                  <option key={entry.build_operation_id!} value={entry.build_operation_id!}>
                    {entry.build_operation_id} · {shortenId(entry.candidate.candidate_commit, 10)}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <Callout tone="info">请选择已完成构建验收并合入的任务，或切换到「已有源码提交构建」。</Callout>
          )}
        </>
      ) : (
        <>
          {revisionsQuery.error && <ErrorNotice code={revisionsQuery.error} prefix="读取源码版本失败" />}
          <label className="ch-field">
            <span className="ch-field-label">已登记源码版本</span>
            <select
              className="ch-select ch-input-mono"
              value={effectiveRevisionId}
              onChange={e => {
                setSourceRevisionId(e.target.value);
                setSourceBuildOpId("");
                setSourceAcceptanceId("");
                setBuildTriggerNotice("");
                setBuildTriggerError("");
                setTestTriggerNotice("");
                setTestTriggerError("");
              }}
            >
              {revisions.length === 0 && <option value="">当前项目尚无已登记的源码版本</option>}
              {revisions.map(rev => (
                <option key={rev.source_revision_id} value={rev.source_revision_id}>
                  {rev.commit_sha.slice(0, 8)} · {rev.branch.replace(/^refs\/heads\//, "")}
                  {rev.commit_summary?.subject ? ` · ${rev.commit_summary.subject.slice(0, 32)}` : ""}
                </option>
              ))}
            </select>
          </label>

          {sourceBuildsQuery.error && <ErrorNotice code={sourceBuildsQuery.error} prefix="读取构建列表失败" />}
          {succeededSourceBuilds.length > 0 ? (
            <label className="ch-field">
              <span className="ch-field-label">已成功的构建记录</span>
              <select
                className="ch-select ch-input-mono"
                value={selectedSourceBuild?.record.operation_id ?? ""}
                onChange={e => { setSourceBuildOpId(e.target.value); setSourceAcceptanceId(""); }}
              >
                {succeededSourceBuilds.map(item => (
                  <option key={item.record.operation_id} value={item.record.operation_id}>
                    {shortenId(item.record.operation_id, 18, 6)} · {item.record.source.commit_sha.slice(0, 8)}
                    {item.record.source_kind === "source_revision" ? " · 源码构建" : " · 候选构建"}
                  </option>
                ))}
              </select>
            </label>
          ) : effectiveRevisionId && !sourceBuildsQuery.loading ? (
            <Callout
              tone="info"
              title={runningSourceBuild ? "当前源码版本有构建正在执行" : "该源码版本尚无成功构建记录"}
              action={(
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs"
                    onClick={sourceBuildsQuery.reload}
                  >
                    <IconRefresh size={12} />
                    <span>刷新</span>
                  </button>
                  <ActionButton
                    type="button"
                    size="sm"
                    variant="primary"
                    disabled={triggeringBuild || Boolean(runningSourceBuild) || Boolean(quickActionPermReason)}
                    disabledReason={runningSourceBuild ? "已有构建正在执行中，请等待完成" : quickActionPermReason}
                    onClick={() => void handleStartSourceBuild()}
                  >
                    <IconPlay size={12} />
                    <span>{triggeringBuild ? "正在发起构建…" : "立即发起构建"}</span>
                  </ActionButton>
                </div>
              )}
            >
              {runningSourceBuild
                ? <>正在执行构建 <IdChip value={runningSourceBuild.record.operation_id} />，完成后刷新即可发起发布验证。</>
                : "点击「立即发起构建」为所选源码提交编译镜像，构建通过后即可继续发布验证。"}
            </Callout>
          ) : null}

          {buildTriggerNotice && <Callout tone="success">{buildTriggerNotice}</Callout>}
          {buildTriggerError && <ErrorNotice code={buildTriggerError} prefix="发起镜像构建失败" />}

          {acceptancesQuery.error && <ErrorNotice code={acceptancesQuery.error} prefix="读取源码验收记录失败" />}
          {passedAcceptances.length > 0 ? (
            <label className="ch-field">
              <span className="ch-field-label">源码验收记录（已通过 {passedAcceptances.length} 条）</span>
              <select
                className="ch-select ch-input-mono"
                value={effectiveAcceptanceId}
                onChange={e => setSourceAcceptanceId(e.target.value)}
              >
                <option value="">不指定独立源码验收记录</option>
                {passedAcceptances.map(acc => (
                  <option key={acc.acceptance_id} value={acc.acceptance_id}>
                    {shortenId(acc.acceptance_id, 14, 6)} · 通过 {acc.passed_checks.length} 项
                    {acc.summary ? ` · ${acc.summary.slice(0, 28)}` : ""}
                  </option>
                ))}
              </select>
            </label>
          ) : effectiveRevisionId && !acceptancesQuery.loading ? (
            <div className="ch-card-subtle" style={{ gap: 8 }}>
              <div className="ch-row-between ch-row-wrap">
                <div className="ch-row ch-gap-xs">
                  <IconFileCheck size={14} />
                  <strong style={{ fontSize: 12 }}>源码验收记录</strong>
                  {allAcceptances.length > 0 && (
                    <StatusBadge value={allAcceptances[0].status} />
                  )}
                </div>
                <div className="ch-btn-group">
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs"
                    onClick={acceptancesQuery.reload}
                  >
                    <IconRefresh size={12} />
                    <span>刷新</span>
                  </button>
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={triggeringTest || Boolean(quickActionPermReason ?? hub.whyCannot("fact.archive"))}
                    disabledReason={quickActionPermReason ?? hub.whyCannot("fact.archive")}
                    onClick={() => void handleStartSourceVerification()}
                  >
                    <IconFileCheck size={12} />
                    <span>{triggeringTest ? "正在启动测试…" : "立即跑一次独立测试"}</span>
                  </ActionButton>
                </div>
              </div>
              <span className="ch-field-hint">
                {allAcceptances.length > 0
                  ? `该提交共有 ${allAcceptances.length} 条验收记录，但暂无有效通过记录；可重新跑一次独立验收测试。`
                  : "该提交暂未查到通过的源码验收记录；如果项目配置了验收要求，可先跑一次独立测试。"}
              </span>
            </div>
          ) : null}

          {testTriggerNotice && <Callout tone="success">{testTriggerNotice}</Callout>}
          {testTriggerError && <ErrorNotice code={testTriggerError} prefix="发起独立测试失败" />}
        </>
      )}

      {!draft && (
        <ActionButton
          type="button"
          variant="primary"
          disabled={!!reason}
          disabledReason={reason}
          onClick={handleStartValidation}
        >
          {validation.active ? "正在验证服务镜像…" : "发起发布验证"}
        </ActionButton>
      )}

      <ReleaseValidationProgress validation={validation} />

      {draft && (
        <div className="ch-card-subtle">
          <strong>发布验证已通过，可提交创建 Release</strong>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <IdChip value={draft.validation_operation_id} label="发布验证" />
            <IdChip value={draft.validation.build_operation_id} label="构建" />
            <IdChip value={draft.validation.source_revision_id} label="源码版本" />
            {draft.validation.variant_digest && <IdChip value={draft.validation.variant_digest} label="变体摘要" />}
            {draft.validation.artifacts.length > 0 && (
              <span className="ch-code-tag">已核验 {draft.validation.artifacts.length} 个制品</span>
            )}
          </div>
          {draft.validation.verification_refs.length > 0 && (
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {draft.validation.verification_refs.map(ref => (
                <IdChip key={ref.object_id} value={ref.object_id} label="验证证据" />
              ))}
            </div>
          )}
          <span className="ch-field-hint">
            发布验证仅使用隔离测试输入验证镜像启动与健康状态，不会把测试参数带入正式部署环境。
          </span>
        </div>
      )}
    </div>
  );
}
