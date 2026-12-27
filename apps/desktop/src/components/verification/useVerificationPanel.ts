import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../../api";
import type { VerificationJumpTarget } from "../../lib/navigation";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import { useTaskMergeQueue } from "../../lib/useTaskMergeQueue";
import type {
  FixedCandidateView,
  ProjectOperationListView,
  Task,
  VerificationListView,
  VerificationView,
  WorkItem,
} from "../../types";
import type { Hub } from "../../useHub";
import { useProductCheck } from "../ProductCheck";
import {
  diagnoseCheckFailure,
  extractFailedEntries,
  isVerificationAttentionCode,
  sectionHasFailure,
  translateReasonCode,
} from "./verificationHelpers";

export function useVerificationPanel({
  hub,
  task,
  jumpTarget,
}: {
  hub: Hub;
  task: Task;
  jumpTarget?: VerificationJumpTarget | null;
}) {
  const [reportIdInput, setReportIdInput] = useState("");
  const [activeReportId, setActiveReportId] = useState("");
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [candidate, setCandidate] = useState<FixedCandidateView | null>(null);
  const [viewMode, setViewMode] = useState<"structured" | "markdown">("structured");
  const [loadingMd, setLoadingMd] = useState(false);
  const [loadingCand, setLoadingCand] = useState(false);
  const [mdError, setMdError] = useState("");
  const [candError, setCandError] = useState("");
  const [copiedMd, setCopiedMd] = useState(false);
  const [history, setHistory] = useState<string[]>([]);
  const [acceptTarget, setAcceptTarget] = useState<WorkItem | null>(null);
  const [expandedSections, setExpandedSections] = useState<Record<string, boolean>>({});
  const lastNonce = useRef(0);
  const mdSeqRef = useRef(0);
  const candSeqRef = useRef(0);
  const expandedReportRef = useRef("");

  const selectAction = useCommandAction(hub);
  const canRead = hub.availableActions.includes("resource.read")
    && hub.availableActions.includes("operation.query");
  const closed = task.ordinary_progress_closed || !!task.cancellation;

  const listQuery = useScopedQuery<VerificationListView>({
    hub,
    route: `${taskPath(task.task_id)}/verifications`,
    enabled: canRead,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  const reportQuery = useScopedQuery<VerificationView>({
    hub,
    route: activeReportId
      ? `${taskPath(task.task_id)}/verifications/${encodeURIComponent(activeReportId)}`
      : undefined,
    enabled: canRead && Boolean(activeReportId),
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0${activeReportId}`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  const reportList = listQuery.data?.items ?? [];
  const view = reportQuery.data ?? null;

  const { view: taskMergeView, acceptances, error: queueError } = useTaskMergeQueue(hub, canRead ? task : undefined);
  const toAccept = !closed && view?.usable
    ? acceptances.filter(({ entry }) => entry.verification_report_id === view.report.report_id)
    : [];

  const latestMergeEntry = useMemo(() => {
    const entries = taskMergeView?.entries ?? [];
    const activeEntries = entries.filter(e => e.state !== "withdrawn" && e.state !== "merged");
    return activeEntries.at(-1) ?? entries.filter(e => e.state !== "withdrawn").at(-1) ?? null;
  }, [taskMergeView]);

  const finalCheck = useProductCheck(hub, task.task_id, latestMergeEntry?.attempt_id ?? "", "final");

  const recentBuildsQuery = useScopedQuery<ProjectOperationListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/operations?limit=20&kind=build`,
    enabled: canRead && reportList.length === 0,
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0${task.task_id}\0verify-builds`,
    deps: [task.version, hub.domainRevs.tasks, hub.domainRevs.mergeQueue],
  });

  const latestFailedBuildOp = useMemo(() => (
    (recentBuildsQuery.data?.items ?? []).find(
      op => op.task_id === task.task_id && (op.state === "failed" || op.state === "unknown"),
    ) ?? null
  ), [recentBuildsQuery.data, task.task_id]);

  const canTriggerRerunHere = Boolean(
    latestMergeEntry
    && latestMergeEntry.state === "awaiting_evidence"
    && latestMergeEntry.attempt_id
    && task.state === "active"
    && !closed
    && !finalCheck.active
    && finalCheck.run?.state !== "unknown"
    && hub.can("operation.request")
    && hub.can("operation.query")
    && hub.can("candidate.submit")
    && hub.can("project.manage")
    && hub.can("fact.archive"),
  );

  const rerunDisabledReason = hub.whyCannot("operation.request")
    ?? hub.whyCannot("operation.query")
    ?? hub.whyCannot("candidate.submit")
    ?? hub.whyCannot("project.manage")
    ?? hub.whyCannot("fact.archive")
    ?? (finalCheck.active ? "正在执行构建与验收，请等待结束"
      : finalCheck.run?.state === "unknown" ? "原操作结果尚未确认，请先核对原操作" : undefined);

  const triggerRerunFinalCheck = () => {
    if (!latestMergeEntry || !latestMergeEntry.attempt_id || !canTriggerRerunHere) return;
    void finalCheck.start({
      entry_id: latestMergeEntry.entry_id,
      attempt_id: latestMergeEntry.attempt_id,
      expected_version: task.version,
    }).then(() => {
      listQuery.reload();
      reportQuery.reload();
    });
  };

  useEffect(() => {
    setReportIdInput("");
    setActiveReportId("");
    setMarkdown(null);
    setCandidate(null);
    setMdError("");
    setCandError("");
    setExpandedSections({});
    expandedReportRef.current = "";
    setViewMode("structured");
    setAcceptTarget(null);
    selectAction.clearError();
  }, [task.task_id, hub.generation]);

  useEffect(() => {
    ++mdSeqRef.current;
    ++candSeqRef.current;
    setMarkdown(null);
    setCandidate(null);
    setMdError("");
    setCandError("");
    setLoadingMd(false);
    setLoadingCand(false);
    setExpandedSections({});
    expandedReportRef.current = "";
    setViewMode("structured");
    selectAction.clearError();
  }, [activeReportId, task.task_id]);

  useEffect(() => {
    if (!jumpTarget?.reportId && !activeReportId && !reportIdInput.trim() && reportList.length > 0) {
      const firstId = reportList[0].report_id;
      setReportIdInput(firstId);
      setActiveReportId(firstId);
    }
  }, [reportList, jumpTarget?.reportId, activeReportId, reportIdInput]);

  useEffect(() => {
    if (!view) return;
    const rid = view.report.report_id;
    setHistory(prev => [rid, ...prev.filter(x => x !== rid)].slice(0, 10));
    if (expandedReportRef.current === rid) return;
    expandedReportRef.current = rid;
    const initialExpanded: Record<string, boolean> = {};
    for (const section of view.report.phases) {
      if (sectionHasFailure(section)) {
        initialExpanded[section.phase_id] = true;
      }
    }
    setExpandedSections(initialExpanded);
  }, [view]);

  const failedEntries = useMemo(() => extractFailedEntries(view), [view]);

  const openReport = (rawId: string) => {
    const clean = rawId.trim();
    if (!clean) return;
    if (clean === activeReportId) {
      reportQuery.reload();
    } else {
      setActiveReportId(clean);
    }
  };

  const loadMarkdown = (reportId: string) => {
    setViewMode("markdown");
    if (markdown !== null) return;
    const seq = ++mdSeqRef.current;
    setLoadingMd(true);
    setMdError("");
    void hub.query<{ markdown: string }>(
      `${taskPath(task.task_id)}/verifications/${encodeURIComponent(reportId)}/markdown`,
      () => mdSeqRef.current === seq,
    )
      .then(data => { if (mdSeqRef.current === seq) setMarkdown(data.markdown); })
      .catch(reason => { if (mdSeqRef.current === seq && !sessionChanged(reason)) setMdError(codeOf(reason)); })
      .finally(() => { if (mdSeqRef.current === seq) setLoadingMd(false); });
  };

  const loadCandidate = (candidateId: string) => {
    const seq = ++candSeqRef.current;
    setLoadingCand(true);
    setCandError("");
    void hub.query<FixedCandidateView>(
      `${taskPath(task.task_id)}/candidates/${encodeURIComponent(candidateId)}`,
      () => candSeqRef.current === seq,
    )
      .then(data => { if (candSeqRef.current === seq) setCandidate(data); })
      .catch(reason => { if (candSeqRef.current === seq && !sessionChanged(reason)) setCandError(codeOf(reason)); })
      .finally(() => { if (candSeqRef.current === seq) setLoadingCand(false); });
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.taskId !== task.task_id || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    if (jumpTarget.reportId) {
      setReportIdInput(jumpTarget.reportId);
      openReport(jumpTarget.reportId);
    }
  }, [jumpTarget?.nonce, task.task_id]);

  useEffect(() => {
    if (!copiedMd) return;
    const t = setTimeout(() => setCopiedMd(false), 1400);
    return () => clearTimeout(t);
  }, [copiedMd]);

  const selectLockKey = `task:${task.task_id}:verification-selection`;
  const selecting = selectAction.isRunning("select");
  const activeSelectPending = selectAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === selectAction.pendingConflict?.idempotency_key)
    ? selectAction.pendingConflict
    : null;

  const reasonText = view ? translateReasonCode(view.reason_code) : "";
  const selectDisabledReason = hub.whyCannot("task.command", selectLockKey)
    ?? (closed ? "当前任务已暂停或正在取消"
      : !view ? "请先选择正式验收报告"
        : !view.usable ? `当前报告不可用：${reasonText}`
          : view.report.evidence.result !== "passed" ? "仅全部通过且适用的报告可选用" : undefined);

  const selectReportAsOfficial = () => {
    if (!view) return;
    void selectAction.run(
      `${taskPath(task.task_id)}/verification-selection`,
      {
        expected_version: task.version,
        expected_control_revision: task.control_revision,
        expected_input_validity_revision: task.input_validity_revision,
        report_id: view.report.report_id,
      },
      "POST",
      { actionKey: "select", lockKey: selectLockKey },
    );
  };

  const retrySelectPending = () => {
    if (!activeSelectPending) return;
    void hub.retry(activeSelectPending).then(res => {
      if (res.ok) selectAction.clearError();
      else if (res.error) selectAction.setError(res.error);
    });
  };

  const toggleSection = (sectionId: string) => {
    setExpandedSections(prev => ({ ...prev, [sectionId]: !prev[sectionId] }));
  };

  const copyMarkdown = () => {
    if (!markdown) return;
    void navigator.clipboard?.writeText(markdown).then(() => setCopiedMd(true)).catch(() => {});
  };

  const failedCheckRun = finalCheck.run && (finalCheck.run.state === "failed" || finalCheck.run.state === "unknown")
    ? finalCheck.run
    : null;
  const verificationAttention = task.state !== "completed" && isVerificationAttentionCode(task.attention?.code)
    ? task.attention
    : null;
  const preReportDiagnosis = diagnoseCheckFailure(
    failedCheckRun?.reason_code ?? verificationAttention?.code ?? null,
  );

  return {
    canRead,
    listQuery,
    reportQuery,
    recentBuildsQuery,
    reportList,
    view,
    activeReportId,
    reportIdInput,
    setReportIdInput,
    markdown,
    candidate,
    viewMode,
    setViewMode,
    loadingMd,
    loadingCand,
    mdError,
    candError,
    copiedMd,
    history,
    acceptTarget,
    setAcceptTarget,
    expandedSections,
    toggleSection,
    toAccept,
    queueError,
    latestMergeEntry,
    finalCheck,
    latestFailedBuildOp,
    canTriggerRerunHere,
    rerunDisabledReason,
    triggerRerunFinalCheck,
    failedEntries,
    openReport,
    loadMarkdown,
    loadCandidate,
    copyMarkdown,
    selectAction,
    selectLockKey,
    selecting,
    activeSelectPending,
    selectDisabledReason,
    selectReportAsOfficial,
    retrySelectPending,
    reasonText,
    failedCheckRun,
    verificationAttention,
    preReportDiagnosis,
  };
}
