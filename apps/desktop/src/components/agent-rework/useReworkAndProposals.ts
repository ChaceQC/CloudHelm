import { useEffect, useMemo, useState } from "react";
import type { AgentSummary } from "../../hub-contract.generated";
import { taskPath } from "../../api";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import { useTaskMergeQueue } from "../../lib/useTaskMergeQueue";
import type {
  CommandReceipt,
  HumanTestSession,
  InterfaceChangeDecision,
  InterfaceChangeProposalView,
  InterfaceProposalListView,
  ModelConfigCatalogView,
  ModelConfigView,
  PendingCommand,
  ProjectOperationListView,
  Task,
  TaskReworkView,
  VerificationEnvironmentListView,
  VerificationListView,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  buildBuildOpOptions,
  buildCandidateOptions,
  buildHumanTestOptions,
  buildReviewRunOptions,
  buildSetupEvidenceOptions,
  buildVerificationOptions,
} from "./reworkOptions";

export type { SelectOption, SetupEvidenceOption } from "./reworkOptions";

export interface TaskVersionGuard {
  expected_version: number;
  expected_control_revision: number;
  expected_input_validity_revision: number;
}

export function useReworkAndProposals({
  hub,
  task,
  agent,
  version,
  currency,
  loadVerifierEnvs,
  loadResolveOptions,
  onRunQueued,
}: {
  hub: Hub;
  task: Task;
  agent: AgentSummary;
  version: TaskVersionGuard;
  currency: string;
  loadVerifierEnvs: boolean;
  loadResolveOptions: boolean;
  onRunQueued: (receipt?: CommandReceipt) => void;
}) {
  const route = taskPath(task.task_id);
  const canRead = hub.availableActions.includes("operation.query")
    && hub.availableActions.includes("resource.read");
  const canQuery = Boolean(hub.generation && canRead);
  const taskProgressOpen = (currency === "USD" || currency === "CNY")
    && task.state === "active"
    && task.input_status === "valid"
    && !task.ordinary_progress_closed
    && !task.cancellation;
  const canResolveProposalState = (task.state === "active" || task.state === "paused")
    && task.input_status === "valid"
    && !task.ordinary_progress_closed
    && !task.cancellation;

  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);

  const launchAction = useCommandAction(hub);
  const receiveAction = useCommandAction(hub);
  const resolveAction = useCommandAction(hub);
  const proposalAction = useCommandAction(hub);

  const reworkQuery = useScopedQuery<TaskReworkView>({
    hub,
    route: `${route}/rework`,
    enabled: canQuery,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0rework`,
    deps: [hub.domainRevs.tasks],
  });

  const proposalsQuery = useScopedQuery<InterfaceProposalListView>({
    hub,
    route: `${route}/interface-proposals?state=all&limit=64`,
    enabled: canQuery,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0proposals`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  const mergeQueue = useTaskMergeQueue(hub, canQuery ? task : undefined);

  const verificationsQuery = useScopedQuery<VerificationListView>({
    hub,
    route: `${route}/verifications`,
    enabled: canQuery,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0verifications`,
    deps: [task.version, hub.domainRevs.tasks, hub.domainRevs.mergeQueue],
  });

  const verificationEnvsQuery = useScopedQuery<VerificationEnvironmentListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/verification-environments`,
    enabled: canQuery && loadVerifierEnvs,
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0verification-envs`,
    deps: [hub.domainRevs.tasks],
  });

  const buildOpsQuery = useScopedQuery<ProjectOperationListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(task.project_id)}/operations?limit=50&kind=build`,
    enabled: canQuery && loadResolveOptions,
    resetKey: `${hub.generation ?? ""}\0${task.project_id}\0build-ops`,
    deps: [hub.domainRevs.tasks, hub.domainRevs.mergeQueue],
  });

  const humanTestsQuery = useScopedQuery<HumanTestSession[]>({
    hub,
    route: `${route}/human-tests`,
    enabled: canQuery && loadResolveOptions,
    resetKey: `${hub.generation ?? ""}\0${task.task_id}\0human-tests`,
    deps: [task.version, hub.domainRevs.tasks],
  });

  useEffect(() => {
    launchAction.clearError();
    receiveAction.clearError();
    resolveAction.clearError();
    proposalAction.clearError();
  }, [task.task_id, launchAction.clearError, receiveAction.clearError, resolveAction.clearError, proposalAction.clearError]);

  useEffect(() => {
    if (!canQuery) return;
    let cancelled = false;
    void hub.query<ModelConfigCatalogView>(
      `/api/projects/${encodeURIComponent(task.project_id)}/model-configs`,
      () => !cancelled,
    ).then(value => {
      if (!cancelled) setCatalog(value);
    }, () => {});
    return () => { cancelled = true; };
  }, [hub, task.project_id, canQuery]);

  const availableConfigs = useMemo<ModelConfigView[]>(() => (
    catalog
      ? [...catalog.project_configs.filter(i => i.enabled), ...catalog.global_configs.filter(i => i.enabled)]
      : []
  ), [catalog]);

  const candidateOptions = useMemo(
    () => buildCandidateOptions(task, mergeQueue.view, verificationsQuery.data),
    [task, mergeQueue.view, verificationsQuery.data],
  );
  const verificationOptions = useMemo(
    () => buildVerificationOptions(verificationsQuery.data),
    [verificationsQuery.data],
  );
  const setupEvidenceOptions = useMemo(
    () => buildSetupEvidenceOptions(agent, verificationEnvsQuery.data, verificationsQuery.data),
    [agent, verificationEnvsQuery.data, verificationsQuery.data],
  );
  const reviewRunOptions = useMemo(() => buildReviewRunOptions(agent), [agent]);
  const buildOpOptions = useMemo(
    () => buildBuildOpOptions(task.task_id, buildOpsQuery.data, mergeQueue.view),
    [task.task_id, buildOpsQuery.data, mergeQueue.view],
  );
  const humanTestOptions = useMemo(() => buildHumanTestOptions(humanTestsQuery.data), [humanTestsQuery.data]);

  const specialistSessions = useMemo(
    () => agent.sessions.filter(s => s.policy?.role === "reviewer" || s.policy?.role === "verifier"),
    [agent.sessions],
  );
  const proposals: InterfaceChangeProposalView[] = proposalsQuery.data?.proposals ?? agent.interface_proposals ?? [];
  const issues = reworkQuery.data?.issues ?? [];

  const launchSpecialist = async (targetRole: "reviewer" | "verifier", body: Record<string, unknown>) => {
    const targetRoute = targetRole === "reviewer" ? `${route}/review-runs` : `${route}/verification-runs`;
    const outcome = await launchAction.run(targetRoute, { ...version, ...body }, "POST", {
      actionKey: "launch",
      lockKey: `specialist:${task.task_id}:${targetRole}`,
    });
    if (outcome.ok) onRunQueued(outcome.receipt);
    return outcome.ok;
  };

  const receiveRework = async (mode: "review" | "verification", sourceId: string) => {
    const body = {
      ...version,
      ...(mode === "review" ? { source_run_id: sourceId } : { verification_report_id: sourceId }),
    };
    const outcome = await receiveAction.run(`${route}/rework/receive`, body, "POST", {
      actionKey: "receive",
      lockKey: `rework-receive:${task.task_id}`,
    });
    if (outcome.ok) reworkQuery.reload();
    return outcome.ok;
  };

  const resolveRework = async (
    issueId: string,
    payload: { verification_report_id?: string; build_operation_id?: string; review_run_id?: string; human_test_session_id?: string },
  ) => {
    const body: Record<string, unknown> = { ...version, issue_id: issueId };
    if (payload.verification_report_id) body.verification_report_id = payload.verification_report_id;
    if (payload.build_operation_id) body.build_operation_id = payload.build_operation_id;
    if (payload.review_run_id) body.review_run_id = payload.review_run_id;
    if (payload.human_test_session_id) body.human_test_session_id = payload.human_test_session_id;
    const outcome = await resolveAction.run(`${route}/rework/resolve`, body, "POST", {
      actionKey: `resolve:${issueId}`,
      lockKey: `rework-resolve:${task.task_id}:${issueId}`,
    });
    if (outcome.ok) reworkQuery.reload();
    return outcome.ok;
  };

  const resolveProposal = async (proposalId: string, decision: InterfaceChangeDecision) => {
    const outcome = await proposalAction.run(
      `${route}/interface-proposals/${encodeURIComponent(proposalId)}/resolve`,
      { ...version, decision },
      "POST",
      { actionKey: `proposal:${proposalId}`, lockKey: `proposal-resolve:${task.task_id}:${proposalId}` },
    );
    if (outcome.ok) {
      proposalsQuery.reload();
      void hub.refresh(undefined, undefined, { silent: true });
    }
    return outcome.ok;
  };

  const findPending = (action: ReturnType<typeof useCommandAction>): PendingCommand | null => (
    action.pendingConflict
      ? hub.pending.find(item => item.idempotency_key === action.pendingConflict!.idempotency_key) ?? null
      : null
  );

  return {
    canRead,
    canQuery,
    taskProgressOpen,
    canResolveProposalState,
    catalog,
    availableConfigs,
    candidateOptions,
    verificationOptions,
    setupEvidenceOptions,
    reviewRunOptions,
    buildOpOptions,
    humanTestOptions,
    specialistSessions,
    verificationSummaries: verificationsQuery.data?.items ?? [],
    issues,
    openIssueCount: issues.filter(item => item.state !== "resolved").length,
    reworkLoading: reworkQuery.loading || reworkQuery.refreshing,
    reworkError: reworkQuery.error,
    reworkRefreshError: reworkQuery.refreshError,
    reloadRework: reworkQuery.reload,
    proposals,
    pendingProposalCount: proposals.filter(p => p.state === "open" || p.state === "reviewing" || p.state === "escalated").length,
    proposalsLoading: proposalsQuery.loading || proposalsQuery.refreshing,
    proposalsError: proposalsQuery.error,
    proposalsRefreshError: proposalsQuery.refreshError,
    reloadProposals: proposalsQuery.reload,
    launchAction,
    receiveAction,
    resolveAction,
    proposalAction,
    launchSpecialist,
    receiveRework,
    resolveRework,
    resolveProposal,
    findPending,
  };
}
