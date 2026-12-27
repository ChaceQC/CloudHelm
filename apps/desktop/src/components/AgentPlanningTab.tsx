import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import type { Task } from "../types";
import type { CommandOutcome, Hub } from "../useHub";
import { CompositionPanel } from "./CompositionPanel";
import { Callout } from "./Primitives";
import { RequirementRevision } from "./RequirementRevision";
import { WorkItemProgress } from "./WorkItemProgress";
import { WorkPlanPanel } from "./WorkPlanPanel";

export type PlanningSection = "all" | "work_plan" | "requirement" | "composition";

export function AgentPlanningTab({
  hub,
  task,
  agent,
  nav,
  route,
  runRoute,
  version,
  isMultiMode,
  selectedWorkItemId,
  canQuery,
  coordinatorRun,
  coordinatorResult,
  coordinating,
  coordinateDisabledReason,
  advanceDisabledReason,
  section = "all",
  onSelectWorkItem,
  onOpenWorkspace,
  onCoordinatorStarted,
  onReloadSummary,
}: {
  hub: Hub;
  task: Task;
  agent: AgentSummary | undefined;
  nav: AppNavigation;
  route: string;
  runRoute: string;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  isMultiMode: boolean;
  selectedWorkItemId: string | null;
  canQuery: boolean;
  coordinatorRun?: AgentSummary["sessions"][number]["runs"][number];
  coordinatorResult: { loading: boolean; value?: AgentRunDetail; error?: string } | null;
  coordinating: boolean;
  coordinateDisabledReason?: string;
  advanceDisabledReason?: string;
  section?: PlanningSection;
  onSelectWorkItem: (id: string | null) => void;
  onOpenWorkspace: (workspaceId: string) => void;
  onCoordinatorStarted?: (receipt: CommandOutcome["receipt"], workItemId: string, sessionId?: string) => void;
  onReloadSummary: () => void;
}) {
  const showWorkPlan = section === "all" || section === "work_plan";
  const showRequirement = section === "all" || section === "requirement";
  const showComposition = section === "all" || section === "composition";
  const hasIntegrationPlan = task.work_items.some(item => item.assignment?.key === "integration");

  return (
    <div className="ch-form-stack">
      {section === "all" && !isMultiMode && (
        <Callout tone="info">
          当前是单开发任务，日常直接在会话分栏推进即可；如需修订需求或拆分成多 Agent 协作，可在下方配置。
        </Callout>
      )}

      {showWorkPlan && agent && (
        <WorkItemProgress
          task={task}
          agent={agent}
          selectedId={selectedWorkItemId}
          onSelect={onSelectWorkItem}
          onWorkspace={onOpenWorkspace}
        />
      )}

      {showRequirement && (
        <RequirementRevision
          key={`requirement:${task.task_id}:${task.input_validity_revision}`}
          task={task}
          disabledReason={hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write")
            ?? hub.whyCannot("project.manage") ?? hub.whyCannot("fact.archive")
            ?? (task.input_status !== "valid" ? "请先核对任务输入" : undefined)}
          onInspect={id => nav.openOperation(buildOperationJump(id, { taskId: task.task_id }))}
          onSave={change => hub.command(`${route}/work-plan/revise`, { ...version, ...change })}
        />
      )}

      {showWorkPlan && (
        <WorkPlanPanel
          key={`work-plan:${task.task_id}`}
          hub={hub}
          task={task}
          agent={agent}
          coordinator={{
            run: coordinatorRun,
            result: coordinatorResult,
            disabledReason: coordinating ? "协调 Agent 正在生成分工建议" : coordinateDisabledReason,
            onStart: async (workItemId, options): Promise<CommandOutcome> => {
              const targetWorkItem = task.work_items.find(item => item.work_item_id === workItemId);
              const summaryWorkItem = agent?.work_items.find(item => item.work_item_id === workItemId);
              const ownerSessionId = targetWorkItem?.owner_session_id ?? summaryWorkItem?.owner_session_id ?? null;
              const latestRunOf = (session: AgentSummary["sessions"][number]) =>
                [...session.runs].sort((a, b) =>
                  (Date.parse(b.created_at) - Date.parse(a.created_at)) || b.run_id.localeCompare(a.run_id),
                )[0];
              const resumableCoordinator = agent?.sessions
                .map(session => ({ session, latestRun: latestRunOf(session) }))
                .filter(({ session, latestRun }) => {
                  if (session.work_item_id !== workItemId || session.policy?.role !== "coordinator") return false;
                  if (!latestRun) return false;
                  if (["running", "queued", "completed", "failed", "cancelled"].includes(session.state)) return false;
                  if (session.runs.some(run => run.state === "running" || run.state === "queued")) return false;
                  if (agent.waits.some(wait => session.runs.some(run => run.run_id === wait.from_run_id))) return false;
                  // 已有其他会话（例如单人扩展场景中的开发会话）占用了工作项时，不能复用协调会话 ID
                  if (ownerSessionId !== null && ownerSessionId !== session.session_id) return false;
                  // 分工已变更或工作项修订已推进时，不复用旧阶段的协调会话
                  if (targetWorkItem && latestRun.work_item_revision !== targetWorkItem.revision) return false;
                  // 已成功产出完整规划、返工建议或提案复核结论的协调会话不再复用，由用户重发时开启全新会话
                  const completedPlan = latestRun.state === "succeeded"
                    && (latestRun.reason_code === "agent_plan_ready"
                      || latestRun.reason_code === "agent_rework_suggested"
                      || latestRun.reason_code === "agent_proposal_decided");
                  return !completedPlan;
                })
                .sort((a, b) =>
                  (Date.parse(b.latestRun!.created_at) - Date.parse(a.latestRun!.created_at))
                  || b.latestRun!.run_id.localeCompare(a.latestRun!.run_id),
                )[0]?.session;
              const body: Record<string, unknown> = {
                ...version,
                work_item_id: workItemId,
                role: "coordinator",
              };
              if (resumableCoordinator) {
                body.session_id = resumableCoordinator.session_id;
                body.expected_session_version = resumableCoordinator.version;
              }
              const outcome = await hub.command(runRoute, body, "POST", options);
              if (outcome.ok) {
                if (onCoordinatorStarted) {
                  onCoordinatorStarted(outcome.receipt, workItemId, resumableCoordinator?.session_id);
                } else {
                  onReloadSummary();
                }
              }
              return outcome;
            },
          }}
          disabledReason={advanceDisabledReason}
          onSave={plan => hub.command(`${route}/work-plan`, { ...version, plan })}
          onExpand={plan => hub.command(`${route}/work-plan/expand`, { ...version, plan })}
          onConsolidate={decision => hub.command(`${route}/work-plan/consolidate`, { ...version, ...decision })}
          onTransfer={transfer => hub.command(`${route}/work-plan/transfer`, { ...version, ...transfer })}
        />
      )}

      {showComposition && (
        hasIntegrationPlan ? (
          <CompositionPanel
            key={`composition:${task.task_id}`}
            task={task}
            disabledReason={hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write")
              ?? hub.whyCannot("candidate.submit") ?? hub.whyCannot("operation.query")}
            onSave={candidate_ids => hub.command(`${route}/work-plan/compose`, { ...version, candidate_ids })}
            onRefresh={() => void hub.refresh()}
            onInspect={canQuery
              ? id => nav.openDrawer({ kind: "diff", taskId: task.task_id, workItemId: id, title: "候选工作区代码改动" }) : undefined}
          />
        ) : section === "composition" ? (
          <Callout tone="info">
            完成多 Agent 分工拆解并生成各工作项候选后，可在此组合并联调集成候选。
          </Callout>
        ) : null
      )}
    </div>
  );
}
