import { useState } from "react";
import type { AgentSummary } from "../../hub-contract.generated";
import type { AppNavigation } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import type { CommandReceipt, Task } from "../../types";
import type { Hub } from "../../useHub";
import { InterfaceProposalList } from "./InterfaceProposalList";
import { ReworkIssuePanel } from "./ReworkIssuePanel";
import { SpecialistLaunchForm } from "./SpecialistLaunchForm";
import { SpecialistReviewList } from "./SpecialistReviewList";
import { useReworkAndProposals, type TaskVersionGuard } from "./useReworkAndProposals";

export interface AgentSpecialistAndReworkProps {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  agent: AgentSummary;
  version: TaskVersionGuard;
  currency: string;
  initialResumeTarget?: { role: "reviewer" | "verifier"; sessionId: string } | null;
  onClearResumeTarget?: () => void;
  onRunQueued: (receipt?: CommandReceipt) => void;
}

export function AgentSpecialistAndRework({
  hub,
  task,
  nav,
  agent,
  version,
  currency,
  initialResumeTarget,
  onClearResumeTarget,
  onRunQueued,
}: AgentSpecialistAndReworkProps) {
  const { isExpert, toggleMode } = useUxMode();
  const [role, setRole] = useState<"reviewer" | "verifier">(initialResumeTarget?.role ?? "reviewer");
  const [resolveOpen, setResolveOpen] = useState(false);

  const data = useReworkAndProposals({
    hub,
    task,
    agent,
    version,
    currency,
    loadVerifierEnvs: role === "verifier",
    loadResolveOptions: resolveOpen,
    onRunQueued,
  });

  const isMultiOrHasProposals = task.collaboration_mode === "multi"
    || task.work_items.length > 1
    || data.proposals.length > 0;

  const retryActionPending = (action: typeof data.launchAction) => {
    const pending = data.findPending(action);
    if (!pending) return;
    void hub.retry(pending).then(outcome => {
      if (outcome.ok) action.clearError();
      else if (outcome.error) action.setError(outcome.error);
    });
  };

  const launchForm = (
    <SpecialistLaunchForm
      hub={hub}
      taskId={task.task_id}
      agent={agent}
      currency={currency}
      canRead={data.canRead}
      taskProgressOpen={data.taskProgressOpen}
      role={role}
      onRoleChange={setRole}
      initialResumeTarget={initialResumeTarget}
      onClearResumeTarget={onClearResumeTarget}
      catalog={data.catalog}
      availableConfigs={data.availableConfigs}
      candidateOptions={data.candidateOptions}
      verificationOptions={data.verificationOptions}
      setupEvidenceOptions={data.setupEvidenceOptions}
      launching={data.launchAction.isRunning("launch")}
      launchError={data.launchAction.error}
      launchPending={data.findPending(data.launchAction)}
      onRetryPending={() => retryActionPending(data.launchAction)}
      onSubmit={data.launchSpecialist}
    />
  );

  return (
    <div className="ch-stack-lg">
      {!isExpert && (
        <div className="ch-expert-banner">
          <span>
            当前处于日常模式，优先展示审查结论、待处理接口提案与返工问题；手动发起专家运行与底层证据标识已折叠收纳。
          </span>
          <button type="button" className="ch-btn ch-btn-sm" onClick={toggleMode}>
            切到专家模式
          </button>
        </div>
      )}

      {isMultiOrHasProposals && (
        <InterfaceProposalList
          hub={hub}
          task={task}
          canQuery={data.canQuery}
          canResolveState={data.canResolveProposalState}
          proposals={data.proposals}
          pendingCount={data.pendingProposalCount}
          loading={data.proposalsLoading}
          error={data.proposalsError}
          refreshError={data.proposalsRefreshError}
          onReload={data.reloadProposals}
          isResolvingProposal={id => data.proposalAction.isRunning(`proposal:${id}`)}
          proposalError={data.proposalAction.error}
          proposalPending={data.findPending(data.proposalAction)}
          onRetryProposalPending={() => retryActionPending(data.proposalAction)}
          onResolveProposal={data.resolveProposal}
        />
      )}

      <ReworkIssuePanel
        hub={hub}
        task={task}
        nav={nav}
        canQuery={data.canQuery}
        taskProgressOpen={data.taskProgressOpen}
        issues={data.issues}
        openCount={data.openIssueCount}
        reworkLoading={data.reworkLoading}
        reworkError={data.reworkError}
        reworkRefreshError={data.reworkRefreshError}
        onReload={data.reloadRework}
        reviewRunOptions={data.reviewRunOptions}
        verificationOptions={data.verificationOptions}
        buildOpOptions={data.buildOpOptions}
        humanTestOptions={data.humanTestOptions}
        receiving={data.receiveAction.isRunning("receive")}
        receiveError={data.receiveAction.error}
        receivePending={data.findPending(data.receiveAction)}
        onRetryReceivePending={() => retryActionPending(data.receiveAction)}
        onReceive={data.receiveRework}
        isResolvingIssue={issueId => data.resolveAction.isRunning(`resolve:${issueId}`)}
        resolveError={data.resolveAction.error}
        resolvePending={data.findPending(data.resolveAction)}
        onRetryResolvePending={() => retryActionPending(data.resolveAction)}
        onResolve={data.resolveRework}
        onToggleResolveOpen={setResolveOpen}
      />

      <SpecialistReviewList
        task={task}
        specialistSessions={data.specialistSessions}
        verificationSummaries={data.verificationSummaries}
        nav={nav}
        forceOpenLaunch={Boolean(initialResumeTarget)}
        launchForm={launchForm}
      />
    </div>
  );
}
