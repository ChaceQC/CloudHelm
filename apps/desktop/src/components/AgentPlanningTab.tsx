import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import type { Task } from "../types";
import type { CommandOutcome, Hub } from "../useHub";
import { CompositionPanel } from "./CompositionPanel";
import { Callout } from "./Primitives";
import { RequirementRevision } from "./RequirementRevision";
import { WorkItemProgress } from "./WorkItemProgress";
import { WorkPlanPanel } from "./WorkPlanPanel";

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
  onSelectWorkItem,
  onOpenWorkspace,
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
  onSelectWorkItem: (id: string | null) => void;
  onOpenWorkspace: (workspaceId: string) => void;
  onReloadSummary: () => void;
}) {
  return (
    <div className="ch-form-stack">
      {!isMultiMode && (
        <Callout tone="info">
          当前是单开发任务，一般直接在「会话与运行」推进即可；如需修订需求或拆分成多 Agent 协作，可在下方配置。
        </Callout>
      )}
      {agent && (
        <WorkItemProgress
          task={task}
          agent={agent}
          selectedId={selectedWorkItemId}
          onSelect={onSelectWorkItem}
          onWorkspace={onOpenWorkspace}
        />
      )}
      <RequirementRevision
        key={`requirement:${task.task_id}:${task.input_validity_revision}`}
        task={task}
        disabledReason={hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write")
          ?? hub.whyCannot("project.manage") ?? hub.whyCannot("fact.archive")
          ?? (task.input_status !== "valid" ? "请先核对任务输入" : undefined)}
        onInspect={id => nav.openOperation(buildOperationJump(id, { taskId: task.task_id }))}
        onSave={change => hub.command(`${route}/work-plan/revise`, { ...version, ...change })}
      />
      <WorkPlanPanel
        key={`work-plan:${task.task_id}`}
        task={task}
        agent={agent}
        coordinator={{
          run: coordinatorRun,
          result: coordinatorResult,
          disabledReason: coordinating ? "协调 Agent 正在生成分工建议" : coordinateDisabledReason,
          onStart: async (workItemId): Promise<CommandOutcome> => {
            const outcome = await hub.command(runRoute, { ...version, work_item_id: workItemId, role: "coordinator" });
            if (outcome.ok) onReloadSummary();
            return outcome;
          },
        }}
        disabledReason={advanceDisabledReason}
        onSave={plan => hub.command(`${route}/work-plan`, { ...version, plan })}
        onExpand={plan => hub.command(`${route}/work-plan/expand`, { ...version, plan })}
        onConsolidate={decision => hub.command(`${route}/work-plan/consolidate`, { ...version, ...decision })}
        onTransfer={transfer => hub.command(`${route}/work-plan/transfer`, { ...version, ...transfer })}
      />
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
    </div>
  );
}
